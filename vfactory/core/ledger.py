"""Cost ledger (append-only JSONL, one row per paid call) and the budget guard.

Same row shape as phong302-pipeline: ts, kind, model, cost_usd, cost_source ("api" | "estimate" | "credits" |
"mock"), plus details. ElevenLabs bills credits, not USD: those rows carry `credits`.

The guard is checked by providers *before* every paid call: spent so far + this call's estimate must stay under
the episode's budget (pack `budget.max_usd`, `budget.max_credits`). Over budget -> BudgetExceeded, nothing is sent.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path


class BudgetExceeded(SystemExit):
    pass


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def add(self, kind: str, model: str, cost_usd: float, source: str, **detail) -> dict:
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, "model": model,
               "cost_usd": round(float(cost_usd), 6), "cost_source": source, **detail}
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def rows(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(l) for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]

    def total_usd(self) -> float:
        return sum(r.get("cost_usd", 0.0) for r in self.rows())

    def total_credits(self) -> int:
        return sum(int(r.get("credits") or 0) for r in self.rows())

    def summary(self) -> dict:
        out: dict[str, float] = {}
        for r in self.rows():
            out[r["kind"]] = out.get(r["kind"], 0.0) + r["cost_usd"]
        out["TOTAL"] = sum(out.values())
        res = {k: round(v, 4) for k, v in out.items()}
        cr = self.total_credits()
        if cr:
            res["credits"] = cr
        return res


class SpendGuard:
    """Stops a paid call that would push the episode past its budget. None = no cap for that unit."""

    def __init__(self, ledger: Ledger, max_usd: float | None = None, max_credits: int | None = None, mock: bool = False):
        self.ledger = ledger
        self.max_usd = max_usd
        self.max_credits = max_credits
        self.mock = mock
        self._reserved_usd = 0.0  # estimates of calls in flight (parallel clip jobs)
        self._lock = threading.Lock()

    def check(self, what: str, est_usd: float = 0.0, est_credits: int = 0, reserve: bool = False) -> None:
        """Raise BudgetExceeded if the call would pass the cap. reserve=True also books est_usd until release()
        (for long jobs that run in parallel, e.g. video clips, whose cost lands in the ledger only at the end)."""
        if self.mock:
            return
        with self._lock:
            spent = self.ledger.total_usd() + self._reserved_usd
            if self.max_usd is not None and spent + est_usd > self.max_usd + 1e-9:
                raise BudgetExceeded(
                    f"Dừng trước khi gọi {what}: đã tiêu ${spent:.2f} + ước tính ${est_usd:.2f} sẽ vượt trần "
                    f"${self.max_usd:.2f} của tập (budget.max_usd trong pack hoặc --max-usd). Không có gì được gửi đi.")
            cr = self.ledger.total_credits()
            if self.max_credits is not None and cr + est_credits > self.max_credits:
                raise BudgetExceeded(
                    f"Dừng trước khi gọi {what}: {cr} credit + ước tính {est_credits} sẽ vượt trần {self.max_credits} "
                    f"credit của tập (budget.max_credits). Không có gì được gửi đi.")
            if reserve:
                self._reserved_usd += est_usd

    def release(self, est_usd: float) -> None:
        with self._lock:
            self._reserved_usd = max(0.0, self._reserved_usd - est_usd)
