"""Human review gates.

A gate file records *what* was approved (a hash). If the thing changes after approval:
- gate `final` is always bound to the MP4's sha256: a new cut is not approved until someone looks at it, because
  approving final can also mean "post it";
- other gates only warn ("đã đổi sau khi duyệt"), unless the pack sets gates.strict.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .util import read_json, write_json


class Gates:
    def __init__(self, directory: Path, names: list[str], yes: bool = False, strict: bool = False):
        self.dir = Path(directory)
        self.names = list(names)
        self.yes = yes
        self.strict = strict

    def file(self, name: str) -> Path:
        return self.dir / f"{name}.approved"

    def record(self, name: str) -> dict | None:
        f = self.file(name)
        if not f.exists():
            return None
        try:
            return read_json(f)
        except ValueError:  # plain "approved" text file from an older tool
            return {"hash": None}

    def approve(self, name: str, h: str | None, by: str = "cli") -> None:
        if name not in self.names:
            raise SystemExit(f"Cổng `{name}` không có trong pack (gates.list: {', '.join(self.names)}).")
        write_json(self.file(name), {"approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                     "hash": h, "by": by})

    def status(self, name: str, current_hash: str | None) -> str:
        """'approved' | 'pending' | 'changed' (approved, but the content changed since)."""
        if name not in self.names:
            return "approved"  # the pack does not use this gate
        rec = self.record(name)
        if rec is None:
            return "pending"
        if current_hash and rec.get("hash") and rec["hash"] != current_hash:
            return "changed"
        return "approved"

    def ok(self, name: str, current_hash: str | None) -> tuple[bool, str]:
        """--yes passes every gate (posting still needs its own consent record, see stages/publish.py)."""
        st = self.status(name, current_hash)
        if st == "approved" or self.yes:
            return True, st
        if st == "changed" and name != "final" and not self.strict:
            return True, st
        return False, st
