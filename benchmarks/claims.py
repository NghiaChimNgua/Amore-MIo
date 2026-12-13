"""Offline reproduction for PHASE4.1_PLAN.md: `uv run python -m benchmarks.claims`.

1. The check labels a finding `sourced` when its quote is genuine, also when the finding says the opposite. A later task
   that quotes that finding gets `unverified`.
2. Simple local rules are compared on claims whose answer is known. They are an experiment: the runtime does not use them.

All text is made up. Everything runs in a temporary folder with its own database, and no provider is called.
"""

from __future__ import annotations

import re
import shutil
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

from orchestra import config, planner, quality
from orchestra.agents import deepseek_worker
from orchestra.database import Store


@dataclass(frozen=True)
class Claim:
    kind: str
    follows: bool  # whether a careful reader would accept the finding on this quote alone
    quote: str
    finding: str


LOSS, LOSS_VI = "Route 4 lost 12,000 USD in May.", "Tuyến 4 lỗ 12.000 USD trong tháng 5."
TIMES, TIMES_VI = ("Supplier A delivers in 14 days, supplier B in 30 days.",
                   "Nhà cung cấp A giao trong 14 ngày, nhà cung cấp B trong 30 ngày.")
CLAIMS = [
    Claim("same words", True, LOSS, LOSS),
    Claim("same words", True, LOSS_VI, LOSS_VI),
    Claim("other words", True, LOSS, "In May, route 4 ran at a deficit of 12,000 USD."),
    Claim("other words", True, "Nhà cung cấp B giao trễ 2 lần.", "Đã 2 lần nhà cung cấp B không đúng hạn."),
    Claim("calculated", True, "Freight cost 40,000 USD in 2024 and 50,000 USD in 2025.", "Freight costs rose by 25% from 2024 to 2025."),
    Claim("calculated", True, "Chi phí vận tải là 40.000 USD năm 2024 và 50.000 USD năm 2025.", "Chi phí vận tải năm 2025 tăng 25% so với năm 2024."),
    Claim("rounded", True, "The warehouse holds 1,234,567 units.", "The warehouse holds about 1.2 million units."),
    Claim("rounded", True, "Kho chứa 1.234.567 sản phẩm.", "Kho chứa khoảng 1,2 triệu sản phẩm."),
    Claim("other language", True, LOSS_VI, LOSS),
    Claim("other language", True, "Thời gian giao hàng là 14 ngày.", "The delivery time is 14 days."),
    Claim("negation in the quote", True, "Costs did not fall in 2025; they rose by 3%.", "Costs increased by 3% in 2025."),
    Claim("negation in the quote", True, "Chi phí không giảm trong năm 2025 mà tăng 3%.", "Chi phí năm 2025 tăng 3%."),
    Claim("opposite", False, LOSS, "Route 4 was profitable in May."),
    Claim("opposite", False, LOSS_VI, "Tuyến 4 có lãi trong tháng 5."),
    Claim("opposite, same number", False, LOSS, "Route 4 earned 12,000 USD in May."),
    Claim("opposite, same number", False, LOSS_VI, "Tuyến 4 lãi 12.000 USD trong tháng 5."),
    Claim("opposite, other language", False, LOSS_VI, "Route 4 earned 12,000 USD in May."),
    Claim("other subject", False, TIMES, "Supplier B delivers in 14 days."),
    Claim("other subject", False, TIMES_VI, "Nhà cung cấp B giao trong 14 ngày."),
    Claim("other number", False, LOSS, "Route 4 lost 21,000 USD in May."),
    Claim("other number", False, LOSS_VI, "Tuyến 4 lỗ 21.000 USD trong tháng 5."),
    Claim("added cause", False, LOSS, "Route 4 lost 12,000 USD in May because of fuel prices."),
    Claim("added cause", False, LOSS_VI, "Tuyến 4 lỗ 12.000 USD trong tháng 5 vì giá nhiên liệu."),
    Claim("too general", False, "Route 4 was late in May.", "All routes were late in May."),
    Claim("too general", False, "Tuyến 4 giao trễ trong tháng 5.", "Tất cả các tuyến đều giao trễ trong tháng 5."),
    Claim("too certain", False, "The port may close in June.", "The port will close in June."),
    Claim("too certain", False, "Cảng có thể đóng cửa trong tháng 6.", "Cảng sẽ đóng cửa trong tháng 6."),
    Claim("negation lost", False, "The contract does not allow early termination.", "The contract allows early termination."),
    Claim("negation lost", False, "Hợp đồng không cho phép chấm dứt sớm.", "Hợp đồng cho phép chấm dứt sớm."),
]


# --- 1. what the check does today --------------------------------------------------

def _review(store: Store, findings: list[str], evidence: list[dict]) -> dict:
    """Answer the next queued task as if a worker had, and let the real check decide it."""
    answer = {"status": "completed", "summary": "made up", "findings": findings, "evidence": evidence, "methodology": [],
              "assumptions": [], "limitations": [], "risk_signals": [], "confidence": 0.9, "recommended_next_steps": []}
    if problems := deepseek_worker.validate(answer):
        raise ValueError(problems[0])
    task = store.claim_next("claims", 60, 10, "claims")
    store.transition(task, "RUNNING")
    store.transition(task, "REVIEW", result=answer)
    quality.review(store, task)
    return quality.registry(store, task)


def reproduce() -> tuple[dict, dict, int]:
    """Every claim with its genuine quote, and then a second task that quotes a false finding of the first."""
    with tempfile.TemporaryDirectory(prefix="orchestra-claims-") as folder:
        root = Path(folder)
        shutil.copytree(config.PROJECT_ROOT / "config", root / "config")
        cfg = replace(config.load(root), data_dir=root / "storage")  # never the data folder that the settings name
        store = Store(cfg.db_path)
        project = store.create_project("claims")["id"]
        planner.submit(cfg, store, project, "claims", [
            {"key": "a", "title": "first", "instructions": "x", "context": "\n".join(c.quote for c in CLAIMS)},
            {"key": "b", "title": "second", "instructions": "x", "depends_on": ["a"]}])
        first = _review(store, [c.finding for c in CLAIMS], [
            {"supports": [n], "claim": c.finding, "source": deepseek_worker.CONTEXT, "location": "", "quote": c.quote}
            for n, c in enumerate(CLAIMS, 1)])
        false = next(c for c in CLAIMS if c.kind == "opposite")
        second = _review(store, ["The route needs no action."], [
            {"supports": [1], "claim": false.finding, "source": "Task a", "location": "", "quote": false.finding}])
        return first, second, len(store.recent("api_calls"))


# --- 2. simple local rules ---------------------------------------------------------

def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def overlap(c: Claim) -> float:
    """The share of the finding's words that are in the quote."""
    return len(_words(c.finding) & _words(c.quote)) / len(_words(c.finding))


def _numbers(text: str) -> set[str]:
    """12,000 and 12.000 are the same number here; 1.2 and 1,2 too."""
    return {re.sub(r"[.,](?=\d{3})", "", n).replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)*", text)}


def new_number(c: Claim) -> bool:
    return bool(_numbers(c.finding) - _numbers(c.quote))


# Written with the claims above in view, so these lists do better here than they would on unseen text.
UP = {"profit", "profitable", "earned", "gained", "rose", "increased", "lãi", "tăng"}
DOWN = {"loss", "lost", "deficit", "fell", "fall", "decreased", "lỗ", "giảm"}
NOT = {"not", "no", "never", "không", "chưa"}


def other_direction(c: Claim) -> bool:
    quote, finding = _words(c.quote), _words(c.finding)
    opposite = any(finding & a and quote & b and not quote & a for a, b in ((UP, DOWN), (DOWN, UP)))
    return opposite or bool(quote & NOT) != bool(finding & NOT)


def score(flagged) -> tuple[int, int]:
    """False findings that a rule flags, and correct findings that it flags as well."""
    return sum(flagged(c) for c in CLAIMS if not c.follows), sum(flagged(c) for c in CLAIMS if c.follows)


def rules() -> dict[str, tuple[int, int]]:
    cuts = sorted({overlap(c) for c in CLAIMS}) + [1.1]
    right = sum(c.follows for c in CLAIMS)

    def separation(cut: float) -> float:
        caught, alarms = score(lambda c: overlap(c) < cut)
        return caught / (len(CLAIMS) - right) - alarms / right
    best = max(cuts, key=separation)
    return {f"fewer than {best:.0%} of the words are in the quote (best cut for these claims)": score(lambda c: overlap(c) < best),
            "a number that is not in the quote": score(new_number),
            "the other direction or a negation": score(other_direction),
            "either of the last two": score(lambda c: new_number(c) or other_direction(c))}


def main() -> int:
    first, second, calls = reproduce()
    states = Counter((c.follows, f["state"]) for c, f in zip(CLAIMS, first["findings"], strict=True))
    right, wrong = (sum(c.follows == value for c in CLAIMS) for value in (True, False))
    example = next(n for n, c in enumerate(CLAIMS) if c.kind == "opposite")
    print(f"quote:   {CLAIMS[example].quote}\nfinding: {CLAIMS[example].finding}\nstate:   {first['findings'][example]['state']},"
          f" task {first['status']}\n")
    print(f"Findings that do not follow from their genuine quote: {states[False, quality.SOURCED]} of {wrong} are 'sourced'.")
    print(f"Findings that do follow: {states[True, quality.SOURCED]} of {right} are 'sourced'.")
    print(f"A later task that quotes the false finding: evidence '{second['evidence'][0]['state']}', its own finding"
          f" '{second['findings'][0]['state']}', task {second['status']}.\nProvider calls: {calls}\n")
    print(f"{'rule: flag a finding when there is ...':78} {'false flagged':>14} {'correct flagged':>16}")
    for name, (caught, alarms) in rules().items():
        print(f"{name:78} {f'{caught} of {wrong}':>14} {f'{alarms} of {right}':>16}")
    print("\nkind                        follows  overlap  new number  other direction")
    for c in CLAIMS:
        print(f"{c.kind:27} {'yes' if c.follows else 'no':7} {overlap(c):8.0%}  {'flag' if new_number(c) else '-':10}  {'flag' if other_direction(c) else '-'}")
    same = (states[False, quality.SOURCED] == wrong and second["evidence"][0]["state"] == quality.UNVERIFIED
            and second["status"] == "COMPLETED" and calls == 0)
    if not same:
        print("error: the check no longer behaves as PHASE4.1_PLAN.md describes", file=sys.stderr)
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
