import asyncio
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

import run_bot
import state_sync
from recruitment.config import Settings
from recruitment.store import Store


@pytest.mark.parametrize("continuous,expected_timeout", [(True, None), (False, 19800)])
async def test_session_mode_uses_expected_timeout_and_volume_path(tmp_path, monkeypatch, continuous, expected_timeout):
    callbacks, timeouts, stores = {}, [], []
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, callback: callbacks.setdefault(sig, callback))
    original_wait = asyncio.wait

    async def wait(tasks, **kwargs):
        timeouts.append(kwargs["timeout"])
        callbacks[signal.SIGTERM]()
        return await original_wait(tasks, **kwargs)

    class Bot:
        def __init__(self, settings, store):
            stores.append(store)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def start(self, token):
            await asyncio.Event().wait()

        async def close(self):
            pass

    monkeypatch.setattr(run_bot, "RecruitBot", Bot)
    monkeypatch.setattr(run_bot.asyncio, "wait", wait)
    await run_bot.run(Settings("fake", 1), data_dir=tmp_path / "volume", continuous=continuous)
    assert timeouts == [expected_timeout]
    assert stores[0].path == (tmp_path / "volume" / state_sync.STATE_FILE).resolve()


async def test_continuous_unexpected_clean_disconnect_is_a_failure(tmp_path, monkeypatch):
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", lambda *args: None)

    class Bot:
        def __init__(self, *args):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def start(self, token):
            pass

        async def close(self):
            pass

    monkeypatch.setattr(run_bot, "RecruitBot", Bot)
    with pytest.raises(RuntimeError, match="예상"):
        await run_bot.run(Settings("fake", 1), data_dir=tmp_path, continuous=True)


def test_bootstrap_restores_records_and_never_overwrites_existing_volume(tmp_path, monkeypatch):
    import run_continuous as host

    source, volume = tmp_path / "source", tmp_path / "volume"
    store = Store(source / state_sync.STATE_FILE)
    store.set_config("preserved", "existing-party-records")
    key = Fernet.generate_key()
    ciphertext = Fernet(key).encrypt(state_sync.snapshot(store.path))
    downloads = []

    def fetch(url):
        downloads.append(url)
        return ciphertext

    monkeypatch.setattr(host, "download_state", fetch)
    host.bootstrap_state(volume, "https://example.invalid/state.enc", key)
    assert Store(volume / state_sync.STATE_FILE).get_config("preserved") == "existing-party-records"
    Store(volume / state_sync.STATE_FILE).set_config("preserved", "updated-locally")
    host.bootstrap_state(volume, "https://example.invalid/other.enc", Fernet.generate_key())
    assert Store(volume / state_sync.STATE_FILE).get_config("preserved") == "updated-locally"
    assert downloads == ["https://example.invalid/state.enc"]


@pytest.mark.parametrize("failure,error", [("wrong-key", ValueError), ("invalid-db", sqlite3.DatabaseError),
                                           ("network", OSError), ("missing-source", ValueError)])
def test_bootstrap_failure_never_initializes_empty_state(tmp_path, monkeypatch, failure, error):
    import run_continuous as host

    source, volume = tmp_path / "source", tmp_path / "volume"
    Store(source / state_sync.STATE_FILE).set_config("preserved", True)
    key = Fernet.generate_key()
    plaintext = b"not a database" if failure == "invalid-db" else state_sync.snapshot(source / state_sync.STATE_FILE)
    ciphertext = Fernet(key).encrypt(plaintext)

    def fetch(url):
        if failure == "network":
            raise OSError("download unavailable")
        return ciphertext

    monkeypatch.setattr(host, "download_state", fetch)
    with pytest.raises(error):
        host.bootstrap_state(volume, "" if failure == "missing-source" else "https://example.invalid/state.enc",
                             Fernet.generate_key() if failure == "wrong-key" else key)
    assert not (volume / state_sync.STATE_FILE).exists()
    assert not list(volume.glob(".bootstrap-*"))


def test_railway_storage_requires_a_real_mounted_directory(tmp_path, monkeypatch):
    import run_continuous as host

    monkeypatch.setenv("RAILWAY_SERVICE_ID", "test-service")
    monkeypatch.delenv("RAILWAY_VOLUME_MOUNT_PATH", raising=False)
    monkeypatch.setenv("BOT_DATA_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="볼륨"):
        host.data_directory()


def test_disabled_host_does_not_require_secrets_or_open_a_database(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, BOT_CONTINUOUS_ENABLED="false", DISCORD_BOT_TOKEN="", BOT_DATA_DIR=str(tmp_path),
               PYTHONUTF8="1")
    result = subprocess.run([sys.executable, "run_continuous.py"], cwd=root, env=env,
                            capture_output=True, timeout=10)
    assert result.returncode == 0
    assert not (tmp_path / state_sync.STATE_FILE).exists()


def test_volume_lock_prevents_two_local_hosts_and_is_released_on_exit(tmp_path):
    import run_continuous as host

    with host.host_lock(tmp_path, timeout=0):
        with pytest.raises(RuntimeError, match="이전 봇"):
            with host.host_lock(tmp_path, timeout=0):
                pytest.fail("second host acquired the same volume")
    with host.host_lock(tmp_path, timeout=0):
        pass


def test_continuous_config_check_has_no_download_or_secret_output(tmp_path):
    root = Path(__file__).resolve().parents[1]
    key = Fernet.generate_key().decode()
    env = dict(os.environ, BOT_CONTINUOUS_ENABLED="true", DISCORD_BOT_TOKEN="fake-secret-never-connect",
               DISCORD_GUILD_ID="1", BOT_DATA_DIR=str(tmp_path), PYTHONUTF8="1",
               STATE_BOOTSTRAP_URL="https://example.invalid/state.enc", STATE_ENCRYPTION_KEY=key)
    result = subprocess.run([sys.executable, "run_continuous.py", "--check-config"], cwd=root, env=env,
                            capture_output=True, timeout=10)
    assert result.returncode == 0
    assert b"fake-secret-never-connect" not in result.stdout + result.stderr
    assert key.encode() not in result.stdout + result.stderr
    assert not (tmp_path / state_sync.STATE_FILE).exists()


def test_crash_hot_journal_is_recovered_under_host_lock_before_login(tmp_path, monkeypatch):
    import run_continuous as host

    target = tmp_path / state_sync.STATE_FILE
    Store(target).set_config("preserved", "committed-record")
    crash = """import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA journal_mode=DELETE')
db.execute('PRAGMA cache_size=10')
db.execute('BEGIN IMMEDIATE')
for i in range(300):
    db.execute('INSERT INTO config VALUES(?,?)', ('unfinished-' + str(i), 'x' * 8192))
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", crash, str(target)], check=True, timeout=10)
    assert Path(str(target) + "-journal").exists()
    received = []

    async def run(settings, *, data_dir, continuous):
        received.append(Store(data_dir / state_sync.STATE_FILE).get_config("preserved"))

    monkeypatch.setenv("BOT_CONTINUOUS_ENABLED", "true")
    monkeypatch.setenv("BOT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "fake-never-connect")
    monkeypatch.setenv("DISCORD_GUILD_ID", "1")
    monkeypatch.delenv("RAILWAY_SERVICE_ID", raising=False)
    monkeypatch.setattr(sys, "argv", ["run_continuous.py"])
    monkeypatch.setattr(host, "run", run)
    assert host.main() == 0
    assert received == ["committed-record"]
    assert Store(target).get_config("unfinished-0") is None
