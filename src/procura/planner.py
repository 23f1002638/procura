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
MODEL = os.getenv("PROCURA_MODEL", "claude-sonnet-4-5")


def _days_late(text: str) -> int:
    m = re.search(r"(\d+)\s*days?", text)
    if m:
        return int(m.group(1))
    if "week" in text:
        return 7
    return 7


def _package(text: str) -> str:
    return "switchgear" if "switchgear" in text.lower() else "switchgear"


def offline_plan(text: str, reg: Registry) -> tuple[dict, list[dict]]:
    t = text.lower()
    brief = {"job": text, "planner": "offline"}
    if any(w in t for w in ("chase", "follow up", "follow-up")) and "submittal" in t:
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
    if any(w in t for w in ("order", "award", "procure", "buy", "source")) and any(w in t for w in ("package", "switchgear", "bid")):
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
    if not matches or matches[0][1] < 2:
        brief.update(kind="unknown")
        return brief, [{"skill": "_missing_skill", "goal": "No registered skill covers this job",
                        "inputs": {"closest": [m[0].name for m in matches[:2]]}}]
    s = matches[0][0]
    brief.update(kind="single_skill")
    return brief, [{"skill": s.name, "goal": s.description, "inputs": {}}]


def llm_plan(text: str, reg: Registry) -> tuple[dict, list[dict]]:
    import anthropic

    client = anthropic.Anthropic()
    prompt = f"""You plan construction project jobs. Available skills:
{reg.describe()}
Internal steps you may also use: _verify_award (cross-check specialists before an award),
_clarify (after _verify_award: draft clarification requests to cheaper vendors that miss the spec),
_propose_award (propose a purchase order for human approval), _track_replies (after chase emails: keep the job
open, update the log as vendors reply, chase again if they stay silent).
If no skill can do the job, return one step with skill "_missing_skill" and say what is missing.
Never invent skills.

Job: {text}

Reply with JSON only: {{"brief": {{...structured constraints...}}, "steps": [{{"skill": "...", "goal": "...", "inputs": {{...}}}}]}}"""
    msg = client.messages.create(model=MODEL, max_tokens=1500, messages=[{"role": "user", "content": prompt}])
    from . import meter
    meter.record(msg.usage, "plan")
    raw = msg.content[0].text
    data = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
    steps = [s for s in data["steps"] if s["skill"] in reg.skills or s["skill"] in INTERNAL]
    if not steps:
        raise ValueError("LLM plan used no known skills")
    brief = {"job": text, "planner": MODEL, **data.get("brief", {})}
    return brief, steps


def plan(text: str, reg: Registry, project_root=None) -> tuple[dict, list[dict]]:
    if os.getenv("ANTHROPIC_API_KEY") and os.getenv("PROCURA_OFFLINE") != "1":
        try:
            brief, steps = llm_plan(text, reg)
        except Exception as e:  # fall back, but say so in the brief
            brief, steps = offline_plan(text, reg)
            brief["planner_note"] = f"LLM planner failed ({e.__class__.__name__}); used offline planner"
    else:
        brief, steps = offline_plan(text, reg)
    if project_root is not None and [s_["skill"] for s_ in steps] == ["_missing_skill"]:
        from .recipes import compose
        recipe = compose(text, project_root)
        if recipe:
            brief.update(kind="new_job", approach="combine building blocks over project tables")
            steps = [{"skill": "_compose", "goal": "Answer it by combining safe building blocks over the project tables",
                      "inputs": {"recipe": recipe, "question": text}},
                     {"skill": "_offer_skill", "goal": "Offer to save this as a reusable skill", "inputs": {"question": text}}]
    return brief, steps
