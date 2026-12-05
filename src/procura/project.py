"""Loads the project's files (mailbox, logs, schedule, bids, spec). Read-only."""
from __future__ import annotations

import csv
import json
from datetime import date, timedelta
from pathlib import Path


class Project:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.meta = self._json("project.json")
        self.overlays: dict[str, dict] = {}   # live updates on top of the files, set by the engine

    def _json(self, name: str):
        return json.loads((self.root / name).read_text())

    def _csv(self, name: str) -> list[dict]:
        with open(self.root / name, newline="") as f:
            return list(csv.DictReader(f))

    def today(self, sim_day: int = 0) -> date:
        return date.fromisoformat(self.meta["start_date"]) + timedelta(days=sim_day)

    def package(self, name: str) -> dict:
        return self.meta["packages"][name]

    def bids(self, package: str) -> list[dict]:
        files = self.package(package).get("bid_files")
        if files:  # real documents: read the PDFs (cached, verified against each page)
            from .extract import extract_bid
            missing = {k for k, v in self.overlays.get("document", {}).items() if v.get("status") == "missing"}
            bids = [{**extract_bid(self.root / f, self.root / "extracted"), "package": package}
                    for f in files if Path(f).name not in missing]
            return [self._amend(b) for b in bids]
        out = []
        for p in sorted((self.root / "bids").glob("*.json")):
            b = json.loads(p.read_text())
            if b.get("package") == package:
                out.append(b)
        return out

    def _amend(self, b: dict) -> dict:
        """Applies vendor answers to clarification requests (RFIs) on top of the quote, with the email as evidence."""
        am = self.overlays.get("bid_amendment", {}).get(b["vendor"])
        if not am:
            return b
        import copy
        b = copy.deepcopy(b)
        src = am.get("source", "vendor reply")
        for f in ("sccr_ka", "main_bus_a", "warranty_months", "voltage_v"):
            if f in am:
                b.setdefault("offered", {})[f] = int(am[f])
                b.setdefault("evidence", {})[f] = {"page": None, "quote": am.get("quote", ""), "email": src}
        if am.get("price_add"):
            b["lines"] = b["lines"] + [{"desc": "Amendment per RFI reply", "qty": 1, "unit_usd": int(am["price_add"]),
                                        "page": None, "quote": am.get("quote", "")}]
            b.pop("arithmetic_ok", None)
        if am.get("delivery_weeks"):
            b["delivery_weeks"] = int(am["delivery_weeks"])
        b["amended_by"] = src
        return b

    def spec(self, package: str) -> dict:
        f = self.package(package).get("spec_file")
        if f:
            from .extract import extract_spec
            return extract_spec(self.root / f, self.root / "extracted")
        return self._json(self.package(package)["spec"])

    def missing_documents(self, package: str) -> list[str]:
        missing = {k for k, v in self.overlays.get("document", {}).items() if v.get("status") == "missing"}
        return [Path(f).name for f in self.package(package).get("bid_files", []) if Path(f).name in missing]

    def allowances(self) -> dict:
        return self.meta.get("allowances", {})

    def submittals(self) -> list[dict]:
        """The submittal log as it stands now: the file plus every update Clerk of Works has recorded."""
        if not self.has("submittals.csv"):
            return []
        ov = self.overlays.get("submittal", {})
        return [{**r, **ov.get(r["id"], {})} for r in self._csv("submittals.csv")]

    def schedule(self) -> list[dict]:
        return self._csv("schedule.csv")

    def mailbox(self) -> list[dict]:
        return self._json("mailbox.json") if self.has("mailbox.json") else []

    def events_script(self) -> list[dict]:
        p = self.root / "events.json"
        return json.loads(p.read_text()) if p.exists() else []

    def has(self, name: str) -> bool:
        return (self.root / name).exists()
