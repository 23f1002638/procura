import os
from pathlib import Path

from .engine import Engine

ROOT = Path(__file__).resolve().parents[2]



def make_engine() -> Engine:
    return Engine(
        project_dir=os.getenv("PROCURA_PROJECT", ROOT / "data" / "project_alpha"),
        skills_dir=os.getenv("PROCURA_SKILLS", ROOT / "skills"),
        db_path=os.getenv("PROCURA_DB", ROOT / "procura.db"),
    )
