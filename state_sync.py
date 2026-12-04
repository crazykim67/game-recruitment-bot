"""Encrypted SQLite snapshots in an independent Git branch; never force-push."""
import argparse
import os
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from recruitment.store import validate_database

STATE_FILE = "recruitment.sqlite3"
ENCRYPTED_FILE = STATE_FILE + ".enc"
STATE_REF = "refs/remotes/origin/recruit-state"


def git(folder, *args, data=None, env=None):
    result = subprocess.run(["git", *args], cwd=folder, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, timeout=90)
    if result.returncode:
        raise RuntimeError(f"git {args[0]} 실패 (exit {result.returncode}). Actions 쓰기 권한과 상태 브랜치 충돌을 확인하세요.")
    return result.stdout


def environment_key():
    value = os.environ.get("STATE_ENCRYPTION_KEY", "").strip()
    if not value:
        raise ValueError("STATE_ENCRYPTION_KEY Secret이 필요합니다. 키 생성 스크립트로 생성하세요.")
    try:
        key = value.encode("ascii")
        Fernet(key)
    except (ValueError, UnicodeError):
        raise ValueError("STATE_ENCRYPTION_KEY 형식이 올바르지 않습니다.") from None
    return key


def parent_commit(folder):
    result = subprocess.run(["git", "show-ref", "--verify", "--quiet", STATE_REF], cwd=folder,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if result.returncode == 1:
        return None
    if result.returncode:
        raise RuntimeError("상태 브랜치를 확인할 수 없습니다. 초기화하지 않고 중단합니다.")
    return git(folder, "rev-parse", STATE_REF).decode().strip()


def decrypt(key, data):
    try:
        return Fernet(key).decrypt(data)
    except InvalidToken:
        raise ValueError("상태 DB 복호화 실패. 기존 STATE_ENCRYPTION_KEY를 복구하세요. 기록은 초기화하지 않습니다.") from None


def restore(folder, key):
    folder = Path(folder).resolve()
    Fernet(key)
    target = folder / STATE_FILE
    if target.exists():
        raise RuntimeError("로컬 상태 DB가 이미 있습니다. 복구는 새 checkout에서만 실행하세요.")
    # checkout fetch-depth:0 must have fetched every branch. Network failure is fatal.
    git(folder, "fetch", "origin", "+refs/heads/*:refs/remotes/origin/*", "--prune")
    parent = parent_commit(folder)
    if parent is None:
        print("첫 실행: recruit-state 브랜치는 첫 저장 때 생성됩니다.")
        return
    plain = decrypt(key, git(folder, "show", f"{parent}:{ENCRYPTED_FILE}"))
    fd, name = tempfile.mkstemp(prefix=".restore-", suffix=".tmp", dir=folder)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(plain)
        validate_database(temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    print("암호화된 모집 상태를 복구했습니다.")


def snapshot(path):
    # SQLite backup API produces a consistent snapshot even with an open writer.
    with tempfile.TemporaryDirectory(prefix="recruit-snapshot-") as directory:
        target = Path(directory) / STATE_FILE
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
        validate_database(target)
        return target.read_bytes()


def save(folder, key):
    folder = Path(folder).resolve()
    path = folder / STATE_FILE
    if not path.exists():
        return
    validate_database(path)
    plain = snapshot(path)
    parent = parent_commit(folder)
    if parent:
        previous = decrypt(key, git(folder, "show", f"{parent}:{ENCRYPTED_FILE}"))
        if plain == previous:
            return
    encrypted = Fernet(key).encrypt(plain)
    blob = git(folder, "hash-object", "-w", "--stdin", data=encrypted).decode().strip()
    with tempfile.TemporaryDirectory(prefix="recruit-index-") as directory:
        environment = dict(os.environ, GIT_INDEX_FILE=str(Path(directory) / "index"),
                           GIT_AUTHOR_NAME="github-actions[bot]",
                           GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
                           GIT_COMMITTER_NAME="github-actions[bot]",
                           GIT_COMMITTER_EMAIL="41898282+github-actions[bot]@users.noreply.github.com")
        git(folder, "read-tree", "--empty", env=environment)
        git(folder, "update-index", "--add", "--cacheinfo", f"100644,{blob},{ENCRYPTED_FILE}", env=environment)
        tree = git(folder, "write-tree", env=environment).decode().strip()
        args = ["commit-tree", tree]
        if parent:
            args += ["-p", parent]
        commit = git(folder, *args, "-m", "Save encrypted recruitment state", env=environment).decode().strip()
    git(folder, "push", "origin", f"{commit}:refs/heads/recruit-state")
    git(folder, "update-ref", STATE_REF, commit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["restore", "save"])
    args = parser.parse_args()
    try:
        (restore if args.command == "restore" else save)(Path(__file__).resolve().parent, environment_key())
    except (ValueError, RuntimeError, sqlite3.Error, OSError, subprocess.TimeoutExpired) as error:
        # Never print subprocess stderr, environment, remote URLs or credentials.
        print("상태 동기화 실패:", type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
