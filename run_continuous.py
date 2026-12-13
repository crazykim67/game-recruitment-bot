"""Persistent host entry point. Activation is explicit; never use this in Actions."""
import argparse
import asyncio
import logging
import os
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

import state_sync
from recruitment.config import Settings
from recruitment.store import validate_database
from run_bot import run

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("recruitment.continuous")
MAX_BOOTSTRAP_BYTES = 16 * 1024 * 1024


def data_directory():
    mount = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    selected = os.environ.get("BOT_DATA_DIR", "").strip() or mount
    if os.environ.get("RAILWAY_SERVICE_ID"):
        if not mount or not Path(mount).is_absolute() or not Path(mount).is_dir():
            raise ValueError("Railway 영구 볼륨을 연결해야 합니다. 임시 디스크로 시작하지 않습니다.")
        if not selected or not Path(selected).is_absolute() or not Path(selected).resolve().is_relative_to(Path(mount).resolve()):
            raise ValueError("데이터 경로는 Railway 영구 볼륨 안이어야 합니다.")
    if not selected or not Path(selected).is_absolute():
        raise ValueError("BOT_DATA_DIR에 영구 데이터 폴더의 절대 경로를 지정하세요.")
    return Path(selected).resolve()


def download_state(url):
    if urlparse(url).scheme != "https":
        raise ValueError("초기 상태 복구 URL은 HTTPS여야 합니다.")
    request = urllib.request.Request(url, headers={"User-Agent": "game-recruitment-bootstrap/1"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = response.read(MAX_BOOTSTRAP_BYTES + 1)
    if len(data) > MAX_BOOTSTRAP_BYTES:
        raise ValueError("초기 상태 파일이 허용 크기를 초과했습니다.")
    return data


def bootstrap_state(folder, url, key):
    folder = Path(folder)
    target = folder / state_sync.STATE_FILE
    if target.exists():
        validate_database(target, recover=True)
        return
    if not url or urlparse(url).scheme != "https":
        raise ValueError("기존 기록 복구를 위한 STATE_BOOTSTRAP_URL이 필요합니다. 빈 DB로 초기화하지 않습니다.")
    plain = state_sync.decrypt(key, download_state(url))
    folder.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".bootstrap-", suffix=".tmp", dir=folder)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(plain)
            stream.flush()
            os.fsync(stream.fileno())
        validate_database(temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def host_lock(folder, timeout=45):
    """Wait for a prior deployment to release the same persistent SQLite host."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".bot-host.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()

            def lock():
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)

            def unlock():
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def lock():
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            def unlock():
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

        deadline = time.monotonic() + timeout
        while True:
            try:
                lock()
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("같은 데이터 폴더를 쓰는 이전 봇이 아직 실행 중입니다.") from None
                time.sleep(0.25)
        try:
            yield
        finally:
            unlock()


def main():
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-config", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("discord").setLevel(logging.WARNING)
    if not args.check_config and os.environ.get("BOT_CONTINUOUS_ENABLED", "false").lower() != "true":
        LOG.info("상시 호스트 준비 모드입니다. 기존 호스트 중지 후 BOT_CONTINUOUS_ENABLED=true로 활성화하세요.")
        return 0
    try:
        settings = Settings.from_env()
        folder = data_directory()
        target = folder / state_sync.STATE_FILE
        url = os.environ.get("STATE_BOOTSTRAP_URL", "").strip()
        key = b""
        if not target.exists():
            if not url or urlparse(url).scheme != "https":
                raise ValueError("기존 암호화 상태의 STATE_BOOTSTRAP_URL이 필요합니다.")
            key = state_sync.environment_key()
        if args.check_config:
            if target.exists():
                validate_database(target)
            print("상시 실행 설정 형식 확인 완료. 로그인·복구·무료 사용량은 아직 확인하지 않았습니다.")
            return 0
        with host_lock(folder):
            bootstrap_state(folder, url, key)
            LOG.info("영구 데이터 확인 완료; 예약 종료 없이 봇을 실행합니다.")
            asyncio.run(run(settings, data_dir=folder, continuous=True))
    except (Exception, KeyboardInterrupt) as error:
        # Never log HTTP response bodies, environment variables or credentials.
        detail = str(error) if type(error) in (ValueError, RuntimeError) else type(error).__name__
        LOG.error("상시 실행 중단: %s", detail)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
