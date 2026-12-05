import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))


class DomainError(ValueError):
    """A validation error safe to show to the user."""


@dataclass
class Party:
    id: str
    guild_id: int
    owner_id: int
    game: str
    notes: str
    capacity: int | None
    start_at: float
    created_at: float
    participants: list[int] = field(default_factory=list)
    waiting: list[int] = field(default_factory=list)
    joined_at: dict[int, float] = field(default_factory=dict)
    text_id: int = 0
    category_id: int = 0
    voice_id: int = 0
    room_number: int = 0
    voice_label: str = ""
    voice_provisioning: bool = False
    voice_creation_name: str = ""
    voice_create_started: float = 0
    extra_voice_ids: list[int] = field(default_factory=list)
    message_id: int = 0
    status: str = "creating"
    close_reason: str = ""
    used: bool = False
    empty_since: float | None = None
    completed_stages: list[str] = field(default_factory=list)
    card_dirty: bool = False
    card_check_pending: bool = False
    card_time_started: bool = False

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        data["joined_at"] = {int(k): v for k, v in data.get("joined_at", {}).items()}
        return cls(**data)


def voice_title(p: Party):
    return " ".join(p.notes.split())[:100] or " ".join(p.game.split())[:100] or "게임"


def parse_start(day: str, clock: str, now: float) -> float:
    day, clock = day.strip(), clock.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not re.fullmatch(r"\d{2}:\d{2}", clock):
        raise DomainError("날짜는 YYYY-MM-DD, 시각은 HH:MM 형식으로 입력하세요. (한국 시간)")
    try:
        result = datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M").replace(tzinfo=KST).timestamp()
    except ValueError:
        raise DomainError("존재하는 날짜와 00:00~23:59 사이의 시각을 입력하세요.") from None
    if result <= now:
        raise DomainError("게임 시작 시간은 현재보다 미래여야 합니다.")
    return result


def parse_capacity(raw: str) -> int | None:
    if not raw.strip():
        return None
    if not re.fullmatch(r"[0-9]{1,3}", raw.strip()) or not 1 <= int(raw) <= 99:
        raise DomainError("인원은 1~99의 숫자로 입력하거나 비워 두세요. 모집자도 인원에 포함됩니다.")
    return int(raw)


def join(p: Party, user_id: int, now: float):
    if user_id in p.participants:
        return
    if p.capacity is not None and len(p.participants) >= p.capacity:
        wait(p, user_id)
        return
    if user_id in p.waiting:
        p.waiting.remove(user_id)
    p.participants.append(user_id)
    p.joined_at[user_id] = now


def wait(p: Party, user_id: int):
    if user_id in p.participants:
        raise DomainError("이미 참가 중입니다. 취소한 뒤 대기로 등록하세요.")
    if user_id not in p.waiting:
        p.waiting.append(user_id)


def promote(p: Party, now: float):
    while p.waiting and (p.capacity is None or len(p.participants) < p.capacity):
        user_id = p.waiting.pop(0)
        p.participants.append(user_id)
        p.joined_at[user_id] = now


def leave(p: Party, user_id: int, now: float):
    if user_id == p.owner_id:
        raise DomainError("모집자는 취소 대신 '삭제' 버튼으로 모집을 종료하세요.")
    was_participant = user_id in p.participants
    if was_participant:
        p.participants.remove(user_id)
        p.joined_at.pop(user_id, None)
    if user_id in p.waiting:
        p.waiting.remove(user_id)
    if was_participant:
        promote(p, now)


def edit(p: Party, editor_id: int, notes: str, capacity: int | None, start_at: float, now: float):
    if editor_id != p.owner_id:
        raise DomainError("모집 글은 작성자만 수정할 수 있습니다.")
    if capacity is not None and not len(p.participants) <= capacity <= 99:
        raise DomainError("정원은 현재 참가 인원 이상, 99명 이하로 입력하세요.")
    if start_at <= now:
        raise DomainError("시작 시간은 현재보다 미래여야 합니다.")
    if len(notes) > 500:
        raise DomainError("특이사항은 500자 이내로 입력하세요.")
    if start_at != p.start_at:
        # Re-evaluate skipped/expired stages; per-user delivery claims remain.
        p.completed_stages = []
    p.notes, p.capacity, p.start_at = notes, capacity, start_at
    promote(p, now)


def reminder_time(p: Party, stage: str) -> float:
    return p.start_at - (1800 if stage == "before" else 0)


def recipients(p: Party, stage: str) -> list[int]:
    due = reminder_time(p, stage)
    if p.created_at > due:
        return []
    return [u for u in p.participants if p.joined_at.get(u, p.created_at) <= due]
