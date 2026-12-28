"""Project locations, independent of the process working directory."""
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
REPO_ROOT = BASE.parent
PLUGIN = REPO_ROOT / "plugin"
