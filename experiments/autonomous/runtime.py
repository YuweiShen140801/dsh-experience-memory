"""Use a version-checked CLI and a private home for each DSH invocation."""
import os
from pathlib import Path
import subprocess

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "config"
VERSION = "0.4.0-rc.1"
DSH_BIN = Path(os.environ.get("PEM_DSH_BIN",
    "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"))


def verify_runtime():
    if not DSH_BIN.is_absolute() or not DSH_BIN.is_file():
        raise FileNotFoundError("Set PEM_DSH_BIN to an absolute DSH CLI path")
    proc = subprocess.run([DSH_BIN, "--version"], capture_output=True, text=True,
                          check=True, timeout=20)
    if proc.stdout.strip() != VERSION:
        raise RuntimeError(f"Expected DSH {VERSION}, got {proc.stdout.strip()}")


def environment(home, provider):
    return {**os.environ, **provider, "DSH_HOME": str(home),
            "npm_config_store_dir": str(home / ".pnpm-store")}


def provider():
    names = {"DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL"}
    values = {}
    for line in (BASE.parents[1] / ".env.local").read_text().splitlines():
        key, _, value = line.partition("=")
        if key in names and value.strip():
            values[key] = value.strip()
    if values.keys() != names:
        raise ValueError("Incomplete project .env.local")
    return values
