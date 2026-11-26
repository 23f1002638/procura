"""Command line for local runs and the demo.

  procura start "Chase every submittal more than a week late ..."
  procura confirm J-xxxx
  procura status J-xxxx
  procura approve A-xxxx
  procura day            # advance one simulated day
  procura report
  procura ledger J-xxxx
  procura extract FILE.pdf [bid|spec]   # read a PDF into structured data
  procura ui             # opens the job workspace in your browser
  procura demo           # runs the full scripted demo
"""
from __future__ import annotations

import json
import sys

from .config import make_engine
from .report import as_text, daily_report


def _p(x):
    print(json.dumps(x, indent=2, default=str))


def main(argv: list[str] | None = None):
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print(__doc__); return
    cmd, args = argv[0], argv[1:]
    if cmd == "ui":
        e = None
    else:
        e = make_engine()
    if cmd == "start":
        _p(e.start_job(" ".join(args)))
    elif cmd == "confirm":
        _p(e.confirm_brief(args[0]))
    elif cmd == "status":
        _p(e.status(args[0]))
    elif cmd == "approve":
        _p(e.approve(args[0]))
    elif cmd == "reject":
        _p(e.approve(args[0], approve=False))
    elif cmd == "day":
        _p(e.advance_day())
    elif cmd == "report":
        print(as_text(daily_report(e)))
    elif cmd == "ledger":
        for l in e.store.ledger(args[0]):
            print(f"{l['seq']:>4} {l['at']} {l['actor']:<16} {l['kind']:<24} {l['detail']}")
    elif cmd == "extract":
        from .extract import extract_bid, extract_spec
        kind = args[1] if len(args) > 1 else "bid"
        _p((extract_spec if kind == "spec" else extract_bid)(args[0]))
    elif cmd == "ui":
        import subprocess
        from pathlib import Path
        subprocess.run([sys.executable, "-m", "streamlit", "run", str(Path(__file__).with_name("ui.py"))])
        return
    elif cmd == "demo":
        from .demo import run_demo
        run_demo(e)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
