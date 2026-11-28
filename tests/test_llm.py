"""Procura talking to a local model (Ollama), tested against a pretend Ollama server."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPLIES = {}


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"models": []}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = body["messages"][0]["content"]
        reply = next((v for k, v in REPLIES.items() if k in prompt), {"steps": []})
        out = {"message": {"content": json.dumps(reply)}, "prompt_eval_count": 1200, "eval_count": 300}
        self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(out).encode())


@pytest.fixture
def ollama(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.delenv("PROCURA_OFFLINE", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("PROCURA_LLM", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "fake-local")
    import procura.llm as llm
    monkeypatch.setattr(llm, "OLLAMA_URL", f"http://127.0.0.1:{srv.server_port}")
    yield llm
    srv.shutdown(); REPLIES.clear()


def test_provider_auto_finds_local_ollama(ollama, monkeypatch):
    monkeypatch.setenv("PROCURA_LLM", "auto")
    ollama._ollama_ok = None
    assert ollama.provider() == "ollama" and ollama.model_name() == "fake-local"


def test_local_model_drafts_a_new_recipe_and_it_is_validated(ollama, tmp_path):
    from procura.engine import Engine
    from procura import meter
    REPLIES["Question: How many purchase orders per vendor"] = {"steps": [
        {"op": "load", "table": "pos"}, {"op": "count", "table": "pos", "by": "vendor"}]}
    before = meter.snapshot()
    e = Engine(ROOT / "data" / "project_alpha", ROOT / "skills", tmp_path / "l.db")
    j = e.confirm_brief(e.start_job("How many purchase orders per vendor do we have")["job_id"])
    comp = [s for s in e.store.steps(j["job_id"]) if s["skill"] == "_compose"][0]["result"]
    assert comp["data"]["count"] == 6
    used = meter.diff(before, meter.snapshot())
    assert used["calls"] >= 1 and used["cost_usd"] == 0          # local model: free


def test_bad_model_recipe_is_rejected(ollama, tmp_path):
    from procura.engine import Engine
    REPLIES["Question: Delete all purchase orders"] = {"steps": [{"op": "drop_table", "table": "pos"}]}
    e = Engine(ROOT / "data" / "project_alpha", ROOT / "skills", tmp_path / "x.db")
    j = e.start_job("Delete all purchase orders")
    assert j["steps"][0]["skill"] == "_missing_skill"           # unknown building block: refused, not run


def test_model_cannot_invent_pdf_values(ollama, tmp_path):
    from procura.extract import extract_bid
    REPLIES["Extract this bid"] = {"vendor": "Vendor A (sample)", "offered": {"sccr_ka": 65},
                                   "evidence": {"sccr_ka": {"page": 3, "quote": "Short-circuit rating (SCCR): 65 kA"}}}
    b = extract_bid(ROOT / "data" / "project_alpha" / "docs" / "VendorA_quote.pdf", tmp_path)
    assert b["offered"]["sccr_ka"] == 50                         # the made-up 65 kA failed the page check
    assert b["extraction"]["method"] == "fake-local"
