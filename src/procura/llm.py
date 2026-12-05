"""One place to talk to a language model.

PROCURA_LLM chooses the provider:
  auto (default)  Claude if ANTHROPIC_API_KEY is set, else Ollama if it is running on this machine, else off
  ollama          a free, open model running locally (nothing leaves the machine)
  anthropic       Claude via the API
  off             no model: Clerk of Works uses its built-in rules only
PROCURA_OFFLINE=1 also forces "off".

Whatever the provider, the caller's checks still apply: extracted values must be found on the cited
page, recipes may only use safe building blocks, and plans may only use registered skills.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
_ollama_ok: tuple[float, bool] | None = None


def _ollama_running() -> bool:
    global _ollama_ok
    if _ollama_ok and time.time() - _ollama_ok[0] < 30:
        return _ollama_ok[1]
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=1.5) as r:
            ok = r.status == 200
    except Exception:
        ok = False
    _ollama_ok = (time.time(), ok)
    return ok


def provider() -> str:
    if os.getenv("PROCURA_OFFLINE") == "1":
        return "off"
    p = os.getenv("PROCURA_LLM", "auto").lower()
    if p != "auto":
        return p
    if os.getenv("ANTHROPIC_API_KEY"):
        return "anthropic"
    if _ollama_running():
        return "ollama"
    return "off"


def model_name() -> str:
    p = provider()
    if p == "ollama":
        return os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
    if p == "anthropic":
        return os.getenv("PROCURA_MODEL", "claude-sonnet-5-5")
    return "offline rules"


def available() -> bool:
    return provider() != "off"


def complete(prompt: str, purpose: str = "", max_tokens: int = 1500, json_mode: bool = True) -> str:
    """Returns the model's text reply. Raises if no model is available or the call fails."""
    from . import meter
    p = provider()
    if p == "anthropic":
        import anthropic
        msg = anthropic.Anthropic().messages.create(model=model_name(), max_tokens=max_tokens,
                                                    messages=[{"role": "user", "content": prompt}])
        meter.record(msg.usage, purpose)
        return msg.content[0].text
    if p == "ollama":
        body = {"model": model_name(), "stream": False, "messages": [{"role": "user", "content": prompt}],
                "options": {"temperature": 0, "num_predict": max_tokens, "num_ctx": 8192}}
        if json_mode:
            body["format"] = "json"
        req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=float(os.getenv("OLLAMA_TIMEOUT", "180"))) as r:
            out = json.loads(r.read())

        class _U:  # token counts for the meter; local models cost nothing
            input_tokens = out.get("prompt_eval_count", 0)
            output_tokens = out.get("eval_count", 0)
        meter.record(_U, purpose, free=True)
        return out["message"]["content"]
    raise RuntimeError("No language model available (PROCURA_LLM=off)")


def parse_json(text: str):
    """Pulls the first JSON object or list out of a model reply."""
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        raise ValueError("no JSON in reply")
    i = min(starts)
    j = text.rfind("}" if text[i] == "{" else "]")
    return json.loads(text[i:j + 1])
