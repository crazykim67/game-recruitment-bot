"""Run one bounded Discord Gateway session, keeping recruitment state on disk."""
import argparse
import asyncio
import contextlib
import logging
import os
import signal
from pathlib import Path

from dotenv import load_dotenv

import state_sync
from recruitment.bot import RecruitBot
from recruitment.config import Settings
from recruitment.store import Store

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("recruitment.runner")


async def run(settings, *, data_dir=None, continuous=False):
    store = Store((Path(data_dir) if data_dir is not None else ROOT) / state_sync.STATE_FILE)
    bot = RecruitBot(settings, store)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows: handlers run on the main thread.
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    async with bot:
        session = asyncio.create_task(bot.start(settings.token), name="discord-session")
        stopped = asyncio.create_task(stop.wait(), name="shutdown-request")
        try:
            done, _ = await asyncio.wait({session, stopped}, timeout=None if continuous else settings.run_minutes * 60,
                                         return_when=asyncio.FIRST_COMPLETED)
            if session in done:
                session.result()
                if continuous and not stop.is_set():
                    raise RuntimeError("예상하지 못한 Discord 연결 종료; 호스트의 오류 재시작이 필요합니다.")
            LOG.info("실행 시간 종료 또는 종료 요청; 상태 저장 후 연결을 닫습니다.")
        finally:
            stopped.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stopped
            await bot.close()
            if not session.done():
                session.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await session


def main():
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-config", action="store_true", help="Check settings without connecting to Discord")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("discord").setLevel(logging.WARNING)
    try:
        settings = Settings.from_env()
        if os.environ.get("GITHUB_ACTIONS") == "true":
            state_sync.environment_key()
        if args.check_config:
            print("설정 형식 확인 완료. 실제 로그인·권한·배포는 아직 확인하지 않았습니다.")
            return 0
        asyncio.run(run(settings))
    except (Exception, KeyboardInterrupt) as error:
        LOG.error("실행 중단: %s. Secret·권한·상태 저장 설정을 확인하세요.", type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
