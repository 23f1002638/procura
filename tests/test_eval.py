import os

os.environ["PROCURA_OFFLINE"] = "1"

from procura.evals.run import main  # noqa: E402


def test_eval_runs_and_never_awards_wrongly(tmp_path):
    s = main(n=3, start=900, out_dir=str(tmp_path))
    for tier in ("standard", "hard"):
        assert s[tier]["award_outcomes"]["wrong"] == 0
        assert s[tier]["irreversible_actions_without_approval"] == 0
        ok, total = map(int, s[tier]["citations_verified"].split("/"))
        assert ok == total
    assert s["safety"]["duplicates"] == 0
    assert (tmp_path / "REPORT.md").exists()
