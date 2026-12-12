"""Hardening checks: concurrent API calls and the two-person rule's edge cases."""
from concurrent.futures import ThreadPoolExecutor

import pytest
import socket
import threading
import time

import httpx
import uvicorn

from procura import policy, ui


def test_two_person_rule_needs_a_named_approver(tmp_path):
    from procura.store import Store
    s = Store(tmp_path / "p.db")
    policy.request_auto(s, "send_email", "PM")
    for who in ("", "   ", " pm "):
        with pytest.raises(ValueError):
            policy.decide_request(s, "send_email", who, True)
    assert policy.get(s)["send_email"] == "ask"
    policy.decide_request(s, "send_email", "Deputy PM", True)
    assert policy.get(s)["send_email"] == "auto"


def _serve():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(ui.app, port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server, f"http://127.0.0.1:{port}"


def test_double_click_approve_executes_once():
    """Eight simultaneous approvals of one action, through a real server: it runs exactly once."""
    server, base = _serve()
    try:
        c = httpx.Client(base_url=base, timeout=60)
        c.post("/api/reset")
        jid = c.post("/api/jobs", json={"text": ui.DEMO_JOBS[1]["text"]}).json()["job_id"]
        c.post(f"/api/jobs/{jid}/confirm")
        pending = [a for a in c.get(f"/api/jobs/{jid}").json()["actions"] if a["status"] == "pending_approval"]
        assert pending, "the switchgear job should stop for an approval"
        aid = pending[0]["id"]
        with ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(lambda _: c.post(f"/api/actions/{aid}", json={"approve": True}).status_code, range(8)))
        assert codes == [200] * 8
        led = ui.S.engine.store.ledger(jid)
        assert sum(1 for l in led if l["kind"] == "approved" and aid in l["detail"]) == 1
    finally:
        server.should_exit = True
