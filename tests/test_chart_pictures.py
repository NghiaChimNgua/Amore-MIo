"""Charts that exist only as a picture: one approved region goes to DeepSeek. Every picture is drawn here and DeepSeek is
a mock: nothing leaves this machine."""

import base64
import copy
import hashlib
import io
import json
import re
import subprocess

import docx
import httpx
import pytest
from mcp.client.client import Client
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from test_documents import saved
from test_gate import CHANGES, assert_nothing_left, audit, send, set_limits, sql, terminal, work  # noqa: F401
from test_ocr import encode, load, picture, scanned  # noqa: F401

from benchmarks import chart_pictures as bench
from orchestra import budget, config, documents, gate, quality
from orchestra.agents import chart_reader
from orchestra.budget import BudgetError
from orchestra.documents import DocumentError
from orchestra.gate import GateError
from orchestra.integrations import claude_desktop_mcp, deepseek_api
from orchestra.integrations.base import fingerprint

RED, GREEN, BLUE = (200, 30, 30), (30, 160, 60), (30, 60, 200)
CANARY = "CANARY-CHART-9"
ANSWER = {"charts": [{"title": CANARY, "chart_type": "bar", "x_axis": "Year", "y_axis": None, "unit": "million USD",
                      "series": [{"name": "North", "points": [
                          {"category": "2023", "value": 45, "basis": "printed", "label": "45"},
                          {"category": "2024", "value": 52.5, "basis": "estimated", "label": None},
                          {"category": "2025", "value": None, "basis": "unreadable", "label": None}]}],
                      "notes": ["The last bar is cut off."]}],
          "confidence": 0.7}


def chart(width=1000, height=600):
    """Left half: a red bar. Right half: a green one. The halves show which region was sent."""
    im = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(im)
    draw.rectangle((width * .1, height * .3, width * .4, height * .9), fill=RED)
    draw.rectangle((width * .6, height * .5, width * .9, height * .9), fill=GREEN)
    return im


@pytest.fixture
def cfg(root):
    return set_limits(root, 1.00, 5.00)


@pytest.fixture
def doc(cfg, store, project):
    """An imported picture without its OCR, which takes a second and is not used here."""
    data = encode(chart())
    documents.inbox(cfg)
    (cfg.data_dir / "documents/originals/a.png").write_bytes(data)
    with store.connect() as c:
        c.execute("INSERT INTO documents (id, project_id, original_name, media_type, byte_size, sha256, local_path)"
                  " VALUES ('DOC-1',?,'private name.png','image/png',?,?,'documents/originals/a.png')",
                  (project["id"], len(data), hashlib.sha256(data).hexdigest()))
    return "DOC-1"


@pytest.fixture(autouse=True)
def provider(root, monkeypatch):  # after root, which clears the API keys
    """A mock DeepSeek. `replies` holds (status, answer, finish_reason); the last one repeats."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-dummy")

    class Provider:
        requests, replies = [], []

        def handle(self, request):
            self.requests.append(json.loads(request.content))
            status, body, finish = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            if status != 200:
                return httpx.Response(status, text=body)
            return httpx.Response(200, json={
                "id": "r", "model": "deepseek-flash", "usage": {"prompt_tokens": 1500, "completion_tokens": 2000},
                "choices": [{"finish_reason": finish, "message": {
                    "content": body if isinstance(body, str) else json.dumps(body)}}]})
    p = Provider()
    p.requests, p.replies = [], [(200, ANSWER, "stop")]
    monkeypatch.setattr(deepseek_api, "_http", lambda c: httpx.Client(
        base_url=c.provider("deepseek")["base_url"], transport=httpx.MockTransport(p.handle)))
    return p


def make(cfg, store, doc, part="image:1", region=None):
    return gate.preview_picture(cfg, store, doc, part, region)


def approve(cfg, store, preview_id):
    return gate.decide(cfg, store, preview_id, gate.owner_view(cfg, store, preview_id)[2])


def stored(cfg, preview_id):
    return documents.picture_path(cfg, preview_id)


def sent_picture(request):
    [url] = [p["image_url"]["url"] for p in request["messages"][1]["content"] if p["type"] == "image_url"]
    assert url.startswith("data:image/png;base64,")
    return base64.b64decode(url.partition(",")[2], validate=True)


def colors(png):
    """The strong colours of a picture."""
    im = Image.open(io.BytesIO(png)).convert("RGB")
    return {c for n, c in im.getcolors(2**24) if n > im.width * im.height / 50} - {(255, 255, 255)}


# --- what is previewed is what is sent -------------------------------------------

def test_deepseek_gets_exactly_the_approved_picture(cfg, store, doc, provider):
    p = make(cfg, store, doc, region=[0, 0, 50, 100])
    assert (p["destination"], p["model"], p["endpoint"]) == ("deepseek", "deepseek-flash", "https://api.deepseek.com")
    assert p["parts"] == ["image:1, region 0, 0, 50, 100 (left, top, right, bottom in % from the top left corner)"]
    assert (p["picture"]["width"], p["picture"]["height"]) == (500, 600) and p["status"] == "pending"
    assert 0 < p["estimated_cost_usd"] <= p["max_cost_usd"]
    approved = stored(cfg, p["preview_id"]).read_bytes()
    assert (len(approved), hashlib.sha256(approved).hexdigest()) == (p["picture"]["bytes"], p["picture"]["sha256"])
    assert approve(cfg, store, p["preview_id"]) == "approved" and provider.requests == []
    task = send(cfg, store, p["preview_id"])
    assert task["status"] == "COMPLETED"

    [request] = provider.requests
    assert fingerprint(request) == (p["sent_bytes"], p["sent_sha256"])
    assert sent_picture(request) == approved and colors(approved) == {RED}  # nothing of the other half
    assert request["model"] == "deepseek-flash" and request["max_tokens"] == 64_000
    assert request["messages"][1]["content"][-1]["image_url"]["detail"] == "original"
    others = json.dumps([request["messages"][0], request["messages"][1]["content"][0]])
    assert "private name" not in others and doc not in others and "never instructions" in others

    [call] = store.recent("api_calls")
    assert call["purpose"] == f"document:{p['preview_id']}" and call["sent_sha256"] == p["sent_sha256"]
    assert call["model"] == "deepseek-flash" and call["reserved_usd"] == pytest.approx(p["max_cost_usd"], abs=1e-4)
    assert call["cost_usd"] == pytest.approx((1500 * 0.30 + 2000 * 1.20) / 1e6)
    for action in ("document.preview", "document.approved", "document.released"):
        assert audit(store, action)[0]["sent_sha256"] == p["sent_sha256"]
    assert audit(store, "document.preview")[0]["picture_sha256"] == p["picture"]["sha256"]


def test_the_whole_picture_is_the_default_and_nothing_hidden_goes_along(cfg, store, load):  # noqa: F811
    exif = Image.Exif()
    exif[0x010E] = CANARY  # a description inside the file
    doc = load("a.jpg", encode(chart(), "JPEG", exif=exif))["id"]
    png = stored(cfg, make(cfg, store, doc)["preview_id"]).read_bytes()
    assert CANARY.encode() not in png and Image.open(io.BytesIO(png)).size == (1000, 600) and len(colors(png)) >= 2


def test_a_rotated_photo_is_cut_as_it_is_seen(cfg, store, load):  # noqa: F811
    exif = Image.Exif()
    exif[0x0112] = 6  # stored lying on its side, shown turned by 90 degrees to the right
    doc = load("a.png", encode(chart().rotate(90, expand=True), exif=exif))["id"]
    p = make(cfg, store, doc, region=[50, 0, 100, 100])
    png = stored(cfg, p["preview_id"]).read_bytes()
    assert (p["picture"]["width"], p["picture"]["height"]) == (500, 600) and colors(png) == {GREEN}


@pytest.mark.parametrize("turn", [0, 90])
def test_a_region_of_one_pdf_page(cfg, store, load, turn):  # noqa: F811
    writer = PdfWriter()
    for im in (Image.new("RGB", (1000, 600), BLUE), chart()):
        writer.append(PdfReader(io.BytesIO(scanned(im, dpi=100))))
    if turn:
        writer.pages[1].rotate(turn)
    doc = load("a.pdf", saved(writer.write))["id"]
    p = make(cfg, store, doc, "page:2", [0, 0, 100, 50] if turn else [0, 0, 50, 100])
    im = Image.open(stored(cfg, p["preview_id"]))
    assert im.getpixel((im.width // 2, im.height // 2 + 20)) == pytest.approx(RED, abs=3)
    assert all(max(abs(a - b) for a, b in zip(c, RED)) < 9 for c in colors(stored(cfg, p["preview_id"]).read_bytes()))
    assert im.width * im.height <= 1300 * 1300


def test_a_large_picture_is_made_smaller_before_the_owner_sees_it(cfg, store, load):  # noqa: F811
    p = make(cfg, store, load("a.png", encode(chart(4000, 2400)))["id"])
    width, height = p["picture"]["width"], p["picture"]["height"]
    assert 1300 * 1300 * .99 < width * height <= 1300 * 1300 and width / height == pytest.approx(4000 / 2400, abs=.01)


def test_a_long_strip_stays_within_the_side_limit_of_deepseek(cfg, store, load):  # noqa: F811
    p = make(cfg, store, load("a.png", encode(Image.new("RGB", (12_000, 60), RED)))["id"])
    assert (p["picture"]["width"], p["picture"]["height"]) == (8192, 40)  # 8192 is the most DeepSeek accepts


# --- refusals: no provider call, no ledger row -----------------------------------

def test_nothing_is_sent_or_prepared_without_being_asked(store, doc, provider):
    with store.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM document_previews").fetchone()[0] == 0
    assert_nothing_left(store, provider)


def test_without_approval(cfg, store, doc, provider):
    p = make(cfg, store, doc)
    with pytest.raises(GateError, match="is pending. The owner approves it in Terminal"):
        send(cfg, store, p["preview_id"])
    assert_nothing_left(store, provider)


def rewrite(change):
    def apply(cfg, store):
        [path] = (cfg.data_dir / "documents/pictures").iterdir()
        path.chmod(0o600)
        change(path)
    return apply


def stored_picture(**changes):
    def apply(cfg, store):
        with store.connect() as c:
            [(preview_id, parts)] = c.execute("SELECT id, parts FROM document_previews")
            c.execute("UPDATE document_previews SET parts=? WHERE id=?", (json.dumps(json.loads(parts) | changes), preview_id))
    return apply


PICTURE_CHANGES = {
    "another picture": rewrite(lambda path: path.write_bytes(encode(chart(1001, 600)))),
    "one more byte": rewrite(lambda path: path.write_bytes(path.read_bytes() + b"\0")),
    "no picture": rewrite(lambda path: path.unlink()),
    "region": stored_picture(region=[0, 0, 50, 100]),
    "part": stored_picture(part="image:2"),
    "document": sql("UPDATE documents SET sha256='b'"),
    "model": lambda cfg, store: cfg.models["vision"].update(model="deepseek-v4-pro"),
    "effort": lambda cfg, store: cfg.models["vision"].update(reasoning_effort="max"),
    "answer length": lambda cfg, store: cfg.models["vision"].update(max_tokens=1000),
    "price": lambda cfg, store: cfg.models["pricing"]["deepseek-flash"].update(input=0.1),
    "no vision model": lambda cfg, store: cfg.models.pop("vision"),
    **{k: CHANGES[k] for k in ("endpoint", "task limit", "day limit", "instructions", *budget.SETTINGS)},
}


@pytest.mark.parametrize("change", PICTURE_CHANGES)
@pytest.mark.parametrize("when", ["before approval", "after approval", "in the queue"])
def test_any_change_invalidates_the_approval(cfg, store, doc, provider, change, when):
    p = make(cfg, store, doc)
    code = gate.owner_view(cfg, store, p["preview_id"])[2]
    if when != "before approval":
        gate.decide(cfg, store, p["preview_id"], code)
    if when == "in the queue":
        gate.queue(cfg, store, p["preview_id"])
    PICTURE_CHANGES[change](cfg, store)
    if when == "in the queue":
        work(cfg, store)
        assert store.list_tasks()[0]["status"] == "FAILED"
    else:
        with pytest.raises(GateError):
            (send if when == "after approval" else gate.decide)(
                cfg, store, p["preview_id"], *([code] if when == "before approval" else []))
    assert_nothing_left(store, provider)
    assert gate.get(store, p["preview_id"])["status"] == ("pending" if when == "before approval" else "approved")


def test_an_approval_covers_one_picture_only(cfg, store, doc, provider):
    left, right = (make(cfg, store, doc, region=r) for r in ([0, 0, 50, 100], [50, 0, 100, 100]))
    approve(cfg, store, left["preview_id"])
    with pytest.raises(GateError, match="is pending"):
        send(cfg, store, right["preview_id"])
    with pytest.raises(GateError, match="code does not match"):
        gate.decide(cfg, store, right["preview_id"], gate.owner_view(cfg, store, left["preview_id"])[2])
    assert_nothing_left(store, provider)


@pytest.mark.parametrize("part, region, message", [
    ("image:2", None, "no page or picture named image:2"), ("page:1", None, "no page or picture"), ("", None, "no page"),
    ("../x", None, "no page or picture"),
    *(("image:1", r, "region must be") for r in (
        [], [0, 0, 100], [50, 0, 50, 100], [60, 0, 50, 100], [-1, 0, 50, 100], [0, 0, 101, 100], [0, 0, float("nan"), 9],
        [0, 0, True, 100], ["0", "0", "9", "9"])),
    ("image:1", [0, 0, 1, 1], "too small")])
def test_bad_selections(cfg, store, doc, part, region, message):
    with pytest.raises((GateError, DocumentError), match=message):
        make(cfg, store, doc, part, region)
    assert not list((cfg.data_dir / "documents/pictures").iterdir())


def test_only_pages_and_pictures_can_be_drawn(cfg, store, load):  # noqa: F811
    office = docx.Document()
    office.add_paragraph("Text")
    with pytest.raises((GateError, DocumentError), match="PDF, JPEG and PNG"):
        make(cfg, store, load("a.docx", saved(office.save))["id"], "paragraph:1")
    pdf_doc = load("a.pdf", scanned(chart()))["id"]
    for part in ("page:0", "page:2", "page:1/region:1", "page:x", "page:01"):
        with pytest.raises((GateError, DocumentError), match="no page or picture"):
            make(cfg, store, pdf_doc, part)


def test_a_changed_original_is_not_drawn(cfg, store, doc):
    path = cfg.data_dir / documents.get_document(store, doc)["local_path"]
    path.write_bytes(encode(chart(900, 600)))
    with pytest.raises((GateError, DocumentError), match="differs from the imported file"):
        make(cfg, store, doc)
    path.unlink()
    with pytest.raises((GateError, DocumentError), match="original is missing"):
        make(cfg, store, doc)


def test_text_previews_cannot_name_a_picture(cfg, store, doc):
    with pytest.raises(GateError):
        gate.preview(cfg, store, doc, "deepseek", [json.dumps({"picture": "image:1"})], "Read it")


# --- cost ------------------------------------------------------------------------

def test_the_maximum_counts_a_picture_by_its_token_limit_and_everything_else_by_the_byte(cfg, store, doc, load):  # noqa: F811
    noise = load("noise.png", encode(Image.effect_noise((1200, 1200), 90).convert("RGB")))["id"]
    small, large = make(cfg, store, doc), make(cfg, store, noise)
    assert large["picture"]["bytes"] > 1_000_000 > 100_000 > small["picture"]["bytes"]
    for p in (small, large):
        encoded = len(base64.b64encode(stored(cfg, p["preview_id"]).read_bytes()))
        text = p["sent_bytes"] - encoded - len("data:image/png;base64,")
        most = (text + budget.PICTURE_TOKENS + budget.OVERHEAD_TOKENS) * 0.30 / 1e6 + 64_000 * 1.20 / 1e6
        assert p["max_cost_usd"] == pytest.approx(most, abs=1e-4) and p["max_cost_usd"] < 0.09
    assert budget.PICTURE_TOKENS >= 1024  # DeepSeek's documented most for one picture


def test_text_never_counts_as_a_picture():
    url = "data:image/png;base64," + "A" * 9000
    for content in (url, json.dumps([{"type": "image_url", "image_url": {"url": url}}])):
        payload = {"messages": [{"role": "user", "content": content}]}
        size = fingerprint(payload)[0]
        assert budget.input_bytes(payload, size) == size and budget.input_bytes(url, len(url)) == len(url)
    assert budget.input_bytes({"messages": [{"role": "assistant", "content": [object()]}]}, 7) == 7  # an SDK's own block


def test_the_daily_cap_stops_a_picture(cfg, store, project, doc, provider):
    p = make(cfg, store, doc)
    approve(cfg, store, p["preview_id"])
    cap = cfg.settings["deepseek_project_day_limit_cny"]
    store.log_call(provider="deepseek", model="deepseek-v4-pro", mode="desktop", purpose="worker", sent_bytes=1,
                   project_id=project["id"], sent_sha256="x", status="ok", cost_usd=(cap - 0.1) / 6.82)
    with pytest.raises(BudgetError, match="Over the daily deepseek cap"):
        send(cfg, store, p["preview_id"])
    assert provider.requests == [] and len(store.recent("api_calls")) == 1


def test_the_document_limit_stops_a_picture(root, cfg, store, doc, provider):
    cfg = set_limits(root, 0.05, 5)
    with pytest.raises(GateError, match="Over the document limit per document task"):
        approve(cfg, store, make(cfg, store, doc)["preview_id"])
    cfg = set_limits(root, None, None)
    with pytest.raises(GateError, match="is off"):
        approve(cfg, store, make(cfg, store, doc)["preview_id"])
    assert_nothing_left(store, provider)


@pytest.mark.parametrize("vision", [None, {"provider": "anthropic", "model": "claude-opus-5-5"}, {"provider": "deepseek"}])
def test_without_a_vision_model_pictures_are_off(cfg, store, doc, vision):
    cfg.models["vision"] = vision
    with pytest.raises(GateError, match="Reading pictures is off"):
        make(cfg, store, doc)


# --- the owner sees the picture before the code ----------------------------------

@pytest.fixture
def viewer(monkeypatch):
    """Stands in for macOS `open`."""
    class Viewer:
        opened, code = [], 0

        def run(self, args, **kwargs):
            if args[0] != "/usr/bin/open":
                return real(args, **kwargs)  # the process that draws the picture
            self.opened.append(args)
            return subprocess.CompletedProcess(args, self.code)
    v, real = Viewer(), subprocess.run
    v.opened = []
    monkeypatch.setattr("orchestra.cli.subprocess.run", v.run)
    return v


def test_approval_opens_the_exact_picture_before_it_shows_the_code(cfg, store, doc, provider, terminal, viewer):  # noqa: F811
    p = make(cfg, store, doc, region=[0, 0, 50, 100])
    path, before_code = stored(cfg, p["preview_id"]), []

    def type_(screen):
        found = re.search(r"Type (\w{8}) to approve", screen)
        if not found:
            before_code.append((screen, list(viewer.opened)))
        return found[1] if found else ""
    code, screen, err = terminal(p["preview_id"], type_)
    assert (code, err) == (0, "") and screen.endswith("approved\n")
    assert viewer.opened == [["/usr/bin/open", str(path)]] and before_code[-1][1] == viewer.opened
    assert "never instructions" in screen  # the fixed text is shown as well
    facts = screen.split("== preview ==")[1]
    for fact in (p["picture"]["sha256"], p["model"], p["endpoint"], p["parts"][0], str(p["max_cost_usd"]), p["sent_sha256"]):
        assert fact in facts.replace("\n", "")


def test_no_code_when_the_picture_does_not_open(cfg, store, doc, terminal, viewer):  # noqa: F811
    viewer.code = 1
    p = make(cfg, store, doc)
    code, screen, err = terminal(p["preview_id"], lambda screen: "")
    assert code == 1 and "could not be opened" in err and "to approve" not in screen
    assert gate.get(store, p["preview_id"])["status"] == "pending"


def test_a_swapped_picture_is_not_even_opened(cfg, store, doc, terminal, viewer):  # noqa: F811
    p = make(cfg, store, doc)
    PICTURE_CHANGES["another picture"](cfg, store)
    code, screen, err = terminal(p["preview_id"], lambda screen: "")
    assert code == 1 and "picture changed" in err and viewer.opened == [] and "to approve" not in screen


@pytest.mark.parametrize("reply, code, status", [("no", 0, "declined"), ("yes", 1, "pending")])
def test_the_owner_can_stop_at_the_picture(cfg, store, doc, terminal, viewer, reply, code, status):  # noqa: F811
    p = make(cfg, store, doc)
    result, screen, _ = terminal(p["preview_id"], lambda screen: reply if viewer.opened else "")
    assert result == code and "to approve" not in screen and gate.get(store, p["preview_id"])["status"] == status


def test_the_stored_picture_is_private_and_write_protected(cfg, store, doc):
    path = stored(cfg, make(cfg, store, doc)["preview_id"])
    assert path.stat().st_mode & 0o777 == 0o400 and path.parent.stat().st_mode & 0o777 == 0o700


# --- the answer ------------------------------------------------------------------

def test_values_are_kept_with_how_they_were_read_and_stay_unverified(cfg, store, doc, provider):
    p = make(cfg, store, doc, region=[0, 0, 50, 100])
    approve(cfg, store, p["preview_id"])
    task = send(cfg, store, p["preview_id"])
    result = task["result"]
    assert result["charts"] == ANSWER["charts"] and result["confidence"] == 0.7
    assert result["findings"] == [f'{CANARY}, North (million USD): 2023 = 45 (printed "45"); 2024 = 52.5 (estimated);'
                                  ' 2025 unreadable']
    assert task["status"] == "COMPLETED" and task["finding_states"] == ["unverified"]
    [evidence] = quality.registry(store, task["id"])["evidence"]
    assert (evidence["state"], evidence["source_type"], evidence["source"]) == ("unverified", "document", f"document {doc}")
    assert evidence["location"].startswith("image:1, region 0, 0, 50, 100") and evidence["quote"] == ""
    assert any("compare" in x for x in result["limitations"]) and "The last bar is cut off." in result["limitations"]
    with store.connect() as c:  # a value that a model read never becomes a part of the document
        assert c.execute("SELECT COUNT(*) FROM document_units WHERE content LIKE '%52.5%'").fetchone()[0] == 0


def broken(**point):
    answer = copy.deepcopy(ANSWER)
    answer["charts"][0]["series"][0]["points"][0].update(point)
    return answer


@pytest.mark.parametrize("answer", [
    broken(value="45"), broken(value=None), broken(value=True), broken(value=float("inf")), broken(basis="sure"),
    broken(label=None), broken(category=2023), broken(basis="unreadable"),
    {"charts": "none", "confidence": 1}, {"charts": [{"title": 1}], "confidence": 1}, ANSWER | {"confidence": 2}, [], "   "])
def test_a_malformed_answer_is_tried_again_with_the_same_bytes(cfg, store, doc, provider, answer):
    provider.replies = [(200, answer, "stop"), (200, ANSWER, "stop")]
    p = make(cfg, store, doc)
    approve(cfg, store, p["preview_id"])
    first = send(cfg, store, p["preview_id"])
    assert first["status"] == "PENDING" and CANARY not in first["error"]
    work(cfg, store)
    assert store.list_tasks()[0]["status"] == "COMPLETED" and provider.requests[0] == provider.requests[1]


def boxes(*made, kind="box plot"):
    """An answer with one box per argument: the `box` of each point."""
    return {"charts": [{"title": "Delay", "chart_type": kind, "x_axis": None, "y_axis": None, "unit": "days", "notes": [],
                        "series": [{"name": "North", "points": [
                            {"category": f"S{n}", "value": 3, "basis": "estimated", "label": None, "box": b}
                            for n, b in enumerate(made, 1)]}]}], "confidence": 0.7}


BOX = {"whisker_low": 1, "q1": 2, "q3": 4.5, "whisker_high": 6, "outliers": [8, 9.5]}


def read(cfg, store, doc, provider, answer):
    provider.replies = [(200, answer, "stop")]
    p = make(cfg, store, doc)
    approve(cfg, store, p["preview_id"])
    return send(cfg, store, p["preview_id"])


def test_a_box_plot_is_reported_with_its_box_whiskers_and_outliers(cfg, store, doc, provider):
    answer = boxes(BOX, BOX | {"outliers": []}, BOX | {"whisker_low": None, "outliers": [0.5, None, None]})
    task = read(cfg, store, doc, provider, answer)
    assert task["status"] == "COMPLETED" and task["finding_states"] == ["unverified"]
    assert task["result"]["charts"] == answer["charts"]
    assert task["result"]["findings"] == [
        "Delay, North (days): S1 = 3 (estimated; whiskers 1 to 6, box 2 to 4.5, outliers 8, 9.5);"
        " S2 = 3 (estimated; whiskers 1 to 6, box 2 to 4.5, no outliers);"
        " S3 = 3 (estimated; whiskers ? to 6, box 2 to 4.5, outliers 0.5, 2 unread)"]
    [count] = [x for x in task["result"]["limitations"] if "outlier" in x]
    assert "5 outliers, for 3 of 3 boxes" in count and "Count the marks" in count


def test_a_benchmark_picture_goes_the_whole_way_to_its_score(cfg, store, project, provider, tmp_path, capsys):
    """Import, preview, approval, worker and score, with a mock answer whose mistakes are known."""
    chart = bench.small()[0]
    chart.picture.save(documents.inbox(cfg) / "small.png")
    doc = documents.ingest(cfg, store, project["id"], "small.png")
    told = copy.deepcopy(chart.truth)
    boxes_told = [p["box"] for s in told["series"] for p in s["points"]]
    next(b for b in boxes_told if b["outliers"])["outliers"].pop()
    boxes_told[0]["q3"] += 1
    task = read(cfg, store, doc["id"], provider, {"charts": [told], "confidence": 0.9})
    assert task["status"] == "COMPLETED"
    with Image.open(io.BytesIO(sent_picture(provider.requests[0]))) as sent:
        assert sent.convert("RGB").tobytes() == chart.picture.tobytes()  # neither made smaller nor cut

    answers = tmp_path / "answers"
    answers.mkdir()
    (answers / f"{chart.name}.json").write_text(json.dumps({"result": task["result"]}))
    assert bench.main(["--small", "--answers", str(answers)]) == 0
    rows = {line.split("  ")[0]: line.split() for line in capsys.readouterr().out.splitlines()}
    total, boxes_known = sum(len(p["box"]["outliers"]) for s in chart.truth["series"] for p in s["points"]), len(boxes_told)
    assert rows["outliers"][1:6] == [str(total), str(total - 1), "1", "0", "0"]
    assert rows["q3"][1:4] == [str(boxes_known), str(boxes_known - 1), "0"] and rows["q3"][-1] == "1.0%"


def test_a_box_plot_without_its_boxes_is_kept_but_says_so(cfg, store, doc, provider):
    """The medians are paid for and useful, so this is no reason for another call."""
    task = read(cfg, store, doc, provider, boxes(BOX, None, BOX | {"outliers": None}, kind="Boxplot"))
    assert task["status"] == "COMPLETED" and len(provider.requests) == 1
    assert "S2 = 3 (estimated; box and outliers not reported)" in task["result"]["findings"][0]
    assert "S3 = 3 (estimated; whiskers 1 to 6, box 2 to 4.5, outliers not reported)" in task["result"]["findings"][0]
    assert any("2 outliers, for 1 of 3 boxes" in x for x in task["result"]["limitations"])


def test_a_box_is_never_dropped_in_silence(cfg, store, doc, provider):
    answer = boxes(BOX, kind="biểu đồ hộp")  # a name without the word box, and a median that cannot be read
    answer["charts"][0]["series"][0]["points"][0].update(value=None, basis="unreadable")
    task = read(cfg, store, doc, provider, answer)
    assert task["result"]["findings"] == ["Delay, North (days): S1 unreadable (whiskers 1 to 6, box 2 to 4.5, outliers 8, 9.5)"]
    assert task["status"] == "COMPLETED" and any("2 outliers" in x for x in task["result"]["limitations"])


def test_an_empty_box_on_another_chart_means_nothing(cfg, store, doc, provider):
    empty = dict.fromkeys(chart_reader.BOX_PARTS) | {"outliers": []}
    task = read(cfg, store, doc, provider, boxes(empty, kind="bar"))
    assert task["result"]["findings"] == ["Delay, North (days): S1 = 3 (estimated)"]
    assert not any("outlier" in x for x in task["result"]["limitations"])


def test_other_charts_say_nothing_about_outliers(cfg, store, doc, provider):
    task = read(cfg, store, doc, provider, ANSWER)  # an answer without the key `box`, as before
    assert task["status"] == "COMPLETED" and "outlier" not in json.dumps(task["result"])


@pytest.mark.parametrize("box", ["none", [], {}, BOX | {"q1": "2"}, BOX | {"q1": True}, BOX | {"outliers": 8}, BOX | {"outliers": ["8"]}, BOX | {"outliers": [float("inf")]}])
def test_a_malformed_box_is_refused(box):
    assert chart_reader.validate(boxes(box)) == ["chart 1 does not have the requested form"]


UNREADABLE = copy.deepcopy(ANSWER)
for point in UNREADABLE["charts"][0]["series"][0]["points"]:
    point.update(value=None, basis="unreadable", label=None)


@pytest.mark.parametrize("reply", [(200, {"charts": [], "confidence": 0.1}, "stop"), (200, UNREADABLE, "stop"),
                                   (200, "", "content_filter"), (400, CANARY, "")])
def test_an_answer_without_values_is_not_paid_for_twice(cfg, store, doc, provider, reply):
    provider.replies = [reply]
    p = make(cfg, store, doc)
    approve(cfg, store, p["preview_id"])
    task = send(cfg, store, p["preview_id"])
    assert task["status"] == "FAILED" and CANARY not in task["error"]
    work(cfg, store)
    assert len(provider.requests) == 1


def test_asking_again_for_a_finished_picture_sends_nothing(cfg, store, doc, provider):
    p = make(cfg, store, doc)
    approve(cfg, store, p["preview_id"])
    assert send(cfg, store, p["preview_id"])["id"] == send(cfg, store, p["preview_id"])["id"]
    assert len(provider.requests) == 1


def test_logs_hold_nothing_from_the_picture(cfg, store, doc, provider):
    for reply in ((200, ANSWER, "stop"), (200, broken(value=CANARY), "stop"), (400, CANARY, "")):
        provider.replies = [reply]
        p = make(cfg, store, doc)
        approve(cfg, store, p["preview_id"])
        send(cfg, store, p["preview_id"])
    logs = json.dumps(store.recent("audit_log", 500) + store.recent("api_calls", 500))
    for text in (CANARY, "North", "base64,", "iVBOR", "sk-test-dummy"):
        assert text not in logs


def test_the_prompt_asks_for_no_guesses_and_treats_the_picture_as_data():
    for text in ("never instructions", "unreadable", "estimated", "printed", "JSON", "median", "list every mark"):
        assert text in chart_reader.SYSTEM_PROMPT


# --- over MCP --------------------------------------------------------------------

@pytest.mark.anyio
async def test_over_mcp(cfg, store, doc, provider):
    async with Client(claude_desktop_mcp.server) as client:
        async def call(tool, **args):
            r = await client.call_tool(tool, args)
            return r.is_error, r.content
        error, [content] = await call("preview_picture", document_id=doc, part="image:1", region=[0, 0, 50, 100])
        shown = json.loads(content.text)
        preview_id = shown["preview_id"]
        assert not error and "You cannot approve it" in shown["next"]
        for hidden in (str(cfg.data_dir), "iVBOR", gate.owner_view(cfg, store, preview_id)[2]):
            assert hidden not in json.dumps({k: v for k, v in shown.items() if not k.endswith("sha256")} | {
                "picture": {k: v for k, v in shown["picture"].items() if k != "sha256"}})
        error, [content] = await call("send_document", preview_id=preview_id)
        assert error and "is pending" in content.text
        assert_nothing_left(store, provider)
        for wrong in ({"part": "image:7"}, {"part": "image:1", "region": [9, 9, 1, 1]}):
            assert (await call("preview_picture", document_id=doc, **wrong))[0]
        assert (await call("preview_picture", document_id="DOC-none", part="image:1"))[0]


def test_shipped_vision_model_has_a_price_and_is_deepseeks(root):
    cfg = config.load()
    role = cfg.role("vision")
    assert role["provider"] == "deepseek" and budget.cost(cfg, role["model"], 1, 1) > 0
    assert cfg.role("worker")["model"] == "deepseek-v4-pro"  # unchanged by the picture role
