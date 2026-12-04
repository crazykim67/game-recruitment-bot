import subprocess

import pytest
from cryptography.fernet import Fernet

import state_sync
from recruitment.store import Store


def git(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True).stdout


@pytest.fixture
def repo(tmp_path):
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare", "--initial-branch=main")
    local = tmp_path / "local"
    git(tmp_path, "clone", str(remote), str(local))
    (local / "README.md").write_text("reference")
    git(local, "add", "README.md")
    git(local, "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit", "-m", "init")
    git(local, "push", "origin", "main")
    return local, remote


def test_encrypted_state_roundtrip_contains_no_plaintext(repo, tmp_path):
    local, remote = repo
    key = Fernet.generate_key()
    state_sync.restore(local, key)
    store = Store(local / state_sync.STATE_FILE)
    store.set_config("private", "sensitive-participant-12345")
    state_sync.save(local, key)
    files = git(remote, "ls-tree", "--name-only", "recruit-state").decode().splitlines()
    assert files == ["recruitment.sqlite3.enc"]
    blob = git(remote, "show", "recruit-state:recruitment.sqlite3.enc")
    assert b"SQLite format" not in blob
    assert b"sensitive-participant" not in blob
    second = tmp_path / "second"
    git(tmp_path, "clone", str(remote), str(second))
    state_sync.restore(second, key)
    assert Store(second / state_sync.STATE_FILE).get_config("private") == "sensitive-participant-12345"
    old = git(remote, "rev-parse", "recruit-state")
    state_sync.save(second, key)
    assert git(remote, "rev-parse", "recruit-state") == old


def test_wrong_key_or_corrupt_ciphertext_does_not_reset_history(repo, tmp_path):
    local, remote = repo
    key = Fernet.generate_key()
    Store(local / state_sync.STATE_FILE).set_config("private", 1)
    state_sync.save(local, key)
    second = tmp_path / "second"
    git(tmp_path, "clone", str(remote), str(second))
    with pytest.raises(ValueError, match="복호화"):
        state_sync.restore(second, Fernet.generate_key())
    assert not (second / state_sync.STATE_FILE).exists()


def test_concurrent_state_push_is_rejected(repo, tmp_path):
    local, remote = repo
    key = Fernet.generate_key()
    Store(local / state_sync.STATE_FILE).set_config("version", 1)
    state_sync.save(local, key)
    second = tmp_path / "second"
    git(tmp_path, "clone", str(remote), str(second))
    state_sync.restore(second, key)
    Store(local / state_sync.STATE_FILE).set_config("version", 2)
    state_sync.save(local, key)
    Store(second / state_sync.STATE_FILE).set_config("version", 999)
    with pytest.raises(RuntimeError, match="git push"):
        state_sync.save(second, key)
    assert Fernet(key).decrypt(git(remote, "show", "recruit-state:recruitment.sqlite3.enc"))


def test_existing_local_state_is_not_overwritten(repo):
    local, _ = repo
    Store(local / state_sync.STATE_FILE)
    with pytest.raises(RuntimeError, match="이미"):
        state_sync.restore(local, Fernet.generate_key())


def test_missing_key_fails_clearly(monkeypatch):
    monkeypatch.delenv("STATE_ENCRYPTION_KEY", raising=False)
    with pytest.raises(ValueError, match="STATE_ENCRYPTION_KEY"):
        state_sync.environment_key()
