"""Local-only document intake: inbox file -> stored original -> source-located units in SQLite.

Document text is untrusted data, never instructions. Nothing here contacts a provider. Extracted
content leaves this Mac only through gate.py, after the owner approves the exact request.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import subprocess
import sys
import uuid
from pathlib import Path

from orchestra.config import Config
from orchestra.database import NotFound, Store
from orchestra.extraction import MEDIA_TYPES, DocumentError

DRAWABLE = ("application/pdf", "image/jpeg", "image/png")
EXTRACT_TIMEOUT_S = 30  # with copying and storing, an import stays within the 45 s tool-call limit

_SUMMARY = ("SELECT d.id, d.project_id, d.original_name, d.media_type, d.byte_size, d.sha256, d.ingested_at,"
            " d.warnings, (SELECT COUNT(*) FROM document_units u WHERE u.document_id=d.id) AS unit_count"
            " FROM documents d")


def inbox(cfg: Config) -> Path:
    """The only folder documents are imported from. Created on first use, private to this user."""
    for folder in ("documents", "documents/inbox", "documents/originals", "documents/pictures"):
        (cfg.data_dir / folder).mkdir(mode=0o700, parents=True, exist_ok=True)
    return cfg.data_dir / "documents" / "inbox"


def _safe_name(name: str) -> str:
    # MCP callers provide a name, never a path. Reject separators and traversal.
    if not name or name in {".", ".."} or Path(name).name != name or "\\" in name or "\0" in name:
        raise DocumentError("Provide a filename located directly in the document inbox, not a path.")
    return name


def _stage(source: Path, staged: Path, limit: int) -> tuple[int, str]:
    """Copy the inbox file and return the size and SHA-256 of the bytes actually copied."""
    missing = "The inbox has no regular file with that name (links and folders are refused)."
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # no symlinks, no waiting on a pipe
    except OSError:
        raise DocumentError(missing) from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise DocumentError(missing)
    size, digest = 0, hashlib.sha256()
    with os.fdopen(fd, "rb") as src, open(staged, "xb") as out:
        os.fchmod(out.fileno(), 0o600)
        while block := src.read(2**20):
            size += len(block)
            if size > limit:
                raise DocumentError(f"The file exceeds the {limit // 2**20} MiB import limit.")
            digest.update(block)
            out.write(block)
        out.flush()
        os.fsync(out.fileno())
    return size, digest.hexdigest()


def _extract(path: Path, max_expanded: int, *selected: str) -> dict:
    """Run the parsers in a child process with no API keys in its environment. `selected` is the part and region of a
    picture to draw instead of reading the file."""
    # shortcut: no memory cap on the child (macOS ignores RLIMIT_AS); add one if large files cause trouble
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-m", "orchestra.extraction", str(path), path.suffix, str(max_expanded),
             *selected],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=EXTRACT_TIMEOUT_S, env={})
    except subprocess.TimeoutExpired:
        raise DocumentError(f"Extraction took longer than {EXTRACT_TIMEOUT_S} s and was stopped."
                            " Split the file into smaller ones.") from None
    if done.returncode != 0:
        raise DocumentError("The parser stopped unexpectedly. The file may be malformed.")
    result = json.loads(done.stdout)
    if "error" in result:
        raise DocumentError(result["error"])
    return result


def _summary(conn, where: str, args: tuple) -> list[dict]:
    rows = conn.execute(f"{_SUMMARY} WHERE {where} ORDER BY d.ingested_at DESC, d.rowid DESC", args)
    return [dict(r) | {"warnings": json.loads(r["warnings"])} for r in rows]


def ingest(cfg: Config, store: Store, project_id: str, filename: str, actor: str = "conductor:desktop") -> dict:
    """Import one inbox file into a project. All database rows are written in one transaction."""
    suffix = Path(_safe_name(filename)).suffix.lower()
    if suffix not in MEDIA_TYPES:
        raise DocumentError(f"Unsupported file type. Supported: {', '.join(sorted(MEDIA_TYPES))}.")
    store.get_project(project_id)
    source = inbox(cfg) / filename
    originals = cfg.data_dir / "documents" / "originals"
    staged = originals / f".{uuid.uuid4().hex}{suffix}"
    try:
        size, digest = _stage(source, staged, int(cfg.settings.get("document_max_file_mb", 50)) * 2**20)
        same_content = "d.project_id=? AND d.sha256=?", (project_id, digest)
        with store.connect() as c:
            if found := _summary(c, *same_content):
                return found[0] | {"duplicate": True}
        result = _extract(staged, int(cfg.settings.get("document_max_expanded_mb", 250)) * 2**20)
        original = originals / f"{digest}{suffix}"
        doc_id = f"DOC-{uuid.uuid4().hex[:8]}"
        with store.connect() as c:
            c.execute("BEGIN IMMEDIATE")  # another process may have imported the same file meanwhile
            if found := _summary(c, *same_content):
                return found[0] | {"duplicate": True}
            c.execute("INSERT INTO documents (id, project_id, original_name, media_type, byte_size, sha256,"
                      " local_path, metadata, warnings) VALUES (?,?,?,?,?,?,?,?,?)",
                      (doc_id, project_id, filename, MEDIA_TYPES[suffix], size, digest,
                       str(original.relative_to(cfg.data_dir)), json.dumps(result["metadata"]),
                       json.dumps(result["warnings"])))
            c.executemany("INSERT INTO document_units (document_id, unit_type, locator, content, extraction_method,"
                          " confidence, warnings) VALUES (?,?,?,?,?,?,?)",
                          [(doc_id, u["unit_type"], u["locator"], u["content"], u["method"], u["confidence"],
                            json.dumps(u["warnings"])) for u in result["units"]])
            store.audit(actor, "document.ingest", doc_id,
                        {"project": project_id, "sha256": digest, "units": len(result["units"])}, conn=c)
            os.replace(staged, original)  # last step before commit: a record never lacks its original
            return _summary(c, "d.id=?", (doc_id,))[0] | {"duplicate": False}
    finally:
        staged.unlink(missing_ok=True)


def picture_path(cfg: Config, preview_id: str) -> Path:
    return inbox(cfg).parent / "pictures" / f"{preview_id}.png"


def draw(cfg: Config, doc: dict, part: str, region: list[float]) -> dict:
    """One region of an imported PDF page or image as {"png", "width", "height"}. Nothing is stored or sent."""
    path = cfg.data_dir / doc["local_path"]
    if doc["media_type"] not in DRAWABLE:
        raise DocumentError("Only pages and pictures of PDF, JPEG and PNG files can be drawn.")
    names = [f"page:{n}" for n in range(1, doc["metadata"].get("page_count", 0) + 1)] or ["image:1"]
    if part not in names:
        raise DocumentError(f"The document has no page or picture named {part}. It has {names[0]}"
                            + (f" to {names[-1]}." if len(names) > 1 else "."))
    try:
        with open(path, "rb") as f:
            unchanged = hashlib.file_digest(f, "sha256").hexdigest() == doc["sha256"]
    except OSError:
        raise DocumentError("The stored original is missing.") from None
    if not unchanged:
        raise DocumentError("The stored original differs from the imported file.")
    drawn = _extract(path, int(cfg.settings.get("document_max_expanded_mb", 250)) * 2**20, part, json.dumps(region))
    return drawn | {"png": base64.b64decode(drawn["png"])}


def list_documents(store: Store, project_id: str) -> list[dict]:
    """File facts and parser warnings only: no extracted text and no embedded document properties."""
    with store.connect() as c:
        return _summary(c, "d.project_id=?", (project_id,))


def get_document(store: Store, document_id: str) -> dict:
    """The full local record, including extracted content. Never return this from an MCP tool: use gate.read."""
    with store.connect() as c:
        row = c.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
        if row is None:
            raise NotFound(f"document {document_id} not found")
        units = c.execute("SELECT id, document_id, unit_type, locator, content, extraction_method, confidence, warnings"
                          " FROM document_units WHERE document_id=? ORDER BY id", (document_id,)).fetchall()
    return dict(row) | {"metadata": json.loads(row["metadata"]), "warnings": json.loads(row["warnings"]),
                        "units": [dict(u) | {"warnings": json.loads(u["warnings"])} for u in units]}
