import os

os.environ["PROCURA_OFFLINE"] = "1"


def test_workspace_api_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("PROCURA_DB", str(tmp_path / "ui.db"))
    import importlib
    import procura.ui as ui
    importlib.reload(ui)
    from fastapi.testclient import TestClient
    c = TestClient(ui.app)
    assert c.get("/").status_code == 200
    assert c.get("/app").status_code == 200
    assert c.get("/static/vendor/bootstrap.min.css").status_code == 200
    st = c.get("/api/state").json()
    for d in st["demo_jobs"]:
        jid = c.post("/api/jobs", json={"text": d["text"]}).json()["job_id"]
        assert c.post(f"/api/jobs/{jid}/confirm").status_code == 200
    pending = c.get("/api/state").json()["pending"]
    assert pending
    c.post(f"/api/actions/{pending[0]['id']}", json={"approve": True})
    assert c.post("/api/day").json()["day"] == 1
    assert c.post("/api/restart").json()["ok"]
    assert c.get("/api/report").json()["jobs"]
    assert c.get("/api/ledger").json()
