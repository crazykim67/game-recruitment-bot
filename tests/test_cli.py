import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_check_config_does_not_connect_or_print_token():
    state = ROOT / "recruitment.sqlite3"
    prior = state.stat().st_mtime_ns if state.exists() else None
    env = dict(os.environ, DISCORD_BOT_TOKEN="fake-token-never-use", DISCORD_GUILD_ID="1",
               BOT_RUN_MINUTES="330", PYTHONUTF8="1")
    result = subprocess.run([sys.executable, "run_bot.py", "--check-config"], cwd=ROOT, env=env,
                            capture_output=True, timeout=10)
    assert result.returncode == 0
    assert b"fake-token-never-use" not in result.stdout + result.stderr
    assert (state.stat().st_mtime_ns if state.exists() else None) == prior


def test_missing_secret_is_an_error_without_connecting():
    env = dict(os.environ, DISCORD_BOT_TOKEN="", DISCORD_GUILD_ID="1", PYTHONUTF8="1")
    result = subprocess.run([sys.executable, "run_bot.py", "--check-config"], cwd=ROOT, env=env,
                            capture_output=True, timeout=10)
    assert result.returncode == 1
