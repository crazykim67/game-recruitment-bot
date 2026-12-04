import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    guild_id: int
    run_minutes: int = 330
    sync_commands: bool = False

    @classmethod
    def from_env(cls):
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        guild = os.environ.get("DISCORD_GUILD_ID", "").strip()
        if not token:
            raise ValueError("DISCORD_BOT_TOKEN이 필요합니다.")
        if not guild.isdecimal() or int(guild) <= 0:
            raise ValueError("DISCORD_GUILD_ID에 대상 디스코드 서버 ID를 입력하세요.")
        raw = os.environ.get("BOT_RUN_MINUTES", "330")
        if not raw.isdecimal() or not 1 <= int(raw) <= 330:
            raise ValueError("BOT_RUN_MINUTES는 1~330 사이의 분 단위 숫자여야 합니다.")
        return cls(token, int(guild), int(raw), os.environ.get("SYNC_COMMANDS", "false").lower() == "true")
