"""Skill registry: specialists are described in skills/*.yaml, not hard-coded.

Adding a new kind of job means adding a skill file plus a small function,
not rewriting the planner.
"""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class Skill(BaseModel):
    name: str
    title: str
    description: str
    keywords: list[str] = Field(default_factory=list)
    inputs: dict = Field(default_factory=dict)
    outputs: str = ""
    action_class: str = "read"
    mock: bool = False
    recipe: list[dict] | None = None      # learned skills: a saved recipe of safe building blocks
    learned_from: str | None = None
    created_by: str | None = None


class Registry:
    def __init__(self, folder: str | Path, learned: str | Path | None = None):
        """folder: the built-in skills. learned: skills this run learned or the PM built (kept with its database)."""
        self.folder = Path(folder)
        self.learned = Path(learned) if learned else self.folder
        self.skills: dict[str, Skill] = {}
        for f in {self.folder, self.learned}:
            for p in sorted(f.glob("*.yaml")):
                s = Skill(**yaml.safe_load(p.read_text()))
                self.skills[s.name] = s

    def get(self, name: str) -> Skill | None:
        return self.skills.get(name)

    def describe(self) -> str:
        return "\n".join(f"- {s.name}: {s.description}" for s in self.skills.values())

    def match(self, text: str) -> list[tuple[Skill, int]]:
        """Whole-word keyword matches, best first."""
        import re
        t = text.lower()
        def hits(s):
            return sum(1 for k in s.keywords if re.search(r"(?<![a-z0-9])" + re.escape(str(k).lower()) + r"(?![a-z0-9])", t))
        scored = [(s, hits(s)) for s in self.skills.values()]
        return sorted([x for x in scored if x[1] > 0], key=lambda x: -x[1])
