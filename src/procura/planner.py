"""Turns a plain-English job into a brief and a step plan using the skill registry.

With ANTHROPIC_API_KEY set, Claude plans from the registry descriptions, so jobs
it was never built for can still be planned. Without a key, a simple offline
planner is used (keywords + templates), which keeps tests and demos runnable.
If no skill fits, the plan says so honestly instead of guessing.
"""
from __future__ import annotations

import json
import os
import re

from .registry import Registry

INTERNAL = {"_verify_award", "_clarify", "_propose_award", "_missing_skill", "_track_replies", "_compose", "_offer_skill"}


def _days_late(text: str) -> int:
    m = re.search(r"(\d+)\s*days?", text)
    if m:
        return int(m.group(1))
    if "week" in text:
        return 7
    return 7


def _package(text: str) -> str:
    return "switchgear" if "switchgear" in text.lower() else "switchgear"


def _has(text: str, *words: str) -> bool:
    """Whole-word match: 'purchase' must not count as 'chase', nor 'border' as 'order'."""
    return any(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text) for w in words)


def offline_plan(text: str, reg: Registry) -> tuple[dict, list[dict]]:
    t = text.lower()
    brief = {"job": text, "planner": "offline"}
    if _has(t, "chase", "chasing", "follow up", "follow-up", "remind") and _has(t, "submittal", "submittals"):
        d = _days_late(t)
        brief.update(kind="chase_submittals", days_late=d)
        return brief, [
            {"skill": "gather_context", "goal": "Pull together the log, schedule and related emails; list what's missing",
             "inputs": {"kind": "chase_submittals", "days_late": d}},
            {"skill": "followup_writer", "goal": f"Draft chase emails for submittals {d}+ days late", "inputs": {"days_late": d}},
            {"skill": "schedule_check", "goal": "Find which late submittals put the schedule at risk",
             "inputs": {"mode": "submittals", "days_late": d}},
            {"skill": "_track_replies", "goal": "Update the log as vendors reply; chase again if they stay silent",
             "inputs": {}},
        ]
    if _has(t, "order", "ordered", "award", "procure", "buy", "source") and _has(t, "package", "switchgear", "bid", "bids"):
        pkg = _package(t)
        brief.update(kind="procure_package", package=pkg)
        return brief, [
            {"skill": "gather_context", "goal": "Pull together quotes, spec, budget and related emails; list what's missing",
             "inputs": {"kind": "procure_package", "package": pkg}},
            {"skill": "bid_compare", "goal": "Level the bids and price in exclusions", "inputs": {"package": pkg}},
            {"skill": "spec_compliance", "goal": "Check every mandatory requirement per vendor", "inputs": {"package": pkg}},
            {"skill": "schedule_check", "goal": "Check each bid's delivery against required-on-site", "inputs": {"mode": "bids", "package": pkg}},
            {"skill": "_verify_award", "goal": "Cross-check specialists, open conflicts, pick a safe award", "inputs": {"package": pkg}},
            {"skill": "_clarify", "goal": "Ask cheaper vendors that miss the spec whether they can comply", "inputs": {"package": pkg}},
            {"skill": "_propose_award", "goal": "Propose the purchase order for approval", "inputs": {"package": pkg}},
        ]
    matches = reg.match(t)
    if matches and matches[0][0].recipe and matches[0][1] >= 2:
        sk = matches[0][0]
        brief.update(kind="learned_skill", skill=sk.name)
        return brief, [{"skill": "_compose", "goal": f"Run the learned skill '{sk.title}'",
                        "inputs": {"recipe": sk.recipe, "question": text, "skill": sk.name}}]
    # a loose keyword match may only pick a read-only specialist; anything that drafts or sends needs a real plan
    matches = [m for m in matches if m[0].action_class == "read" and not m[0].mock and m[0].name != "gather_context"]
    if not matches or matches[0][1] < 2:
        brief.update(kind="unknown")
        return brief, [{"skill": "_missing_skill", "goal": "No registered skill covers this job",
                        "inputs": {"closest": [m[0].name for m in matches[:2]]}}]
    s = matches[0][0]
    brief.update(kind="single_skill")
    return brief, [{"skill": s.name, "goal": s.description, "inputs": {}}]


def llm_plan(text: str, reg: Registry) -> tuple[dict, list[dict]]:
    from . import llm
    prompt = f"""You plan construction project jobs. Available skills:
{reg.describe()}
Internal steps you may also use: _verify_award (cross-check specialists before an award), _clarify (after
_verify_award: ask cheaper vendors that miss the spec), _propose_award (propose a purchase order for human approval),
_track_replies (after chase emails: keep the job open and follow up).
For procurement jobs use, in order: gather_context, bid_compare, spec_compliance, schedule_check, _verify_award,
_clarify, _propose_award. For chasing submittals use: gather_context, followup_writer, schedule_check, _track_replies.
If no skill can do the job, return one step with skill "_missing_skill". Never invent skills.

Job: {text}

Reply with JSON only, shaped like:
{{"brief": {{"kind": "procure_package | chase_submittals | other", "package": "...", "days_late": 7}},
  "steps": [{{"skill": "...", "goal": "...", "inputs": {{}}}}]}}"""
    data = llm.parse_json(llm.complete(prompt, "plan"))
    steps = [s_ for s_ in data.get("steps", []) if s_.get("skill") in reg.skills or s_.get("skill") in INTERNAL]
    if not steps:
        raise ValueError("model plan used no known skills")
    brief = {"job": text, "planner": llm.model_name(), **{k: v for k, v in (data.get("brief") or {}).items() if v not in (None, "")}}
    kind = brief.get("kind")
    for s_ in steps:   # fill the inputs the specialists need from the brief
        s_.setdefault("goal", s_["skill"].lstrip("_").replace("_", " "))
        s_["inputs"] = {**({"package": brief.get("package", "switchgear")} if kind == "procure_package" else {}),
                        **({"days_late": int(brief.get("days_late") or 7)} if kind == "chase_submittals" else {}),
                        **({"kind": kind} if s_["skill"] == "gather_context" else {}),
                        **({"mode": "submittals" if kind == "chase_submittals" else "bids"} if s_["skill"] == "schedule_check" else {}),
                        **(s_.get("inputs") or {})}
    return brief, steps


def plan(text: str, reg: Registry, project_root=None) -> tuple[dict, list[dict]]:
    from . import llm
    # Known job shapes go to the built-in rules (exact, instant). The model plans the jobs the rules don't know.
    brief, steps = offline_plan(text, reg)
    if [s_["skill"] for s_ in steps] == ["_missing_skill"] and llm.available():
        try:
            b2, s2 = llm_plan(text, reg)
            if [x["skill"] for x in s2] != ["_missing_skill"]:
                brief, steps = b2, s2
        except Exception as e:
            brief["planner_note"] = f"{llm.model_name()} could not plan this ({e.__class__.__name__})"
    if project_root is not None and [s_["skill"] for s_ in steps] == ["_missing_skill"]:
        from .recipes import compose
        recipe = compose(text, project_root)
        if recipe:
            brief.update(kind="new_job", approach="combine building blocks over project tables")
            steps = [{"skill": "_compose", "goal": "Answer it by combining safe building blocks over the project tables",
                      "inputs": {"recipe": recipe, "question": text}},
                     {"skill": "_offer_skill", "goal": "Offer to save this as a reusable skill", "inputs": {"question": text}}]
    return brief, steps
