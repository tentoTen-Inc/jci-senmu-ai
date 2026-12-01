"""会議ボットの業者に依存しない操作（docs/meeting-bot-design.md §8.3）。

段階1は Recall.ai だけ。将来 Attendee（OSS・自前運用）を同じ形で足す。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from ..models import MeetingBotSetting, MeetingBotStatus


class ProviderError(Exception):
    """業者の API が失敗した（未設定・通信・業者側の拒否）。"""


@dataclass
class BotEvent:
    """業者の Webhook を、業者に依存しない形にしたもの。"""

    #: status（ボットの状態の変化）/ participant_join / participant_leave / transcript / other
    kind: str
    bot_id: str
    #: 業者側のイベントの ID（再送の重複を捨てる）。無ければ None
    event_id: str | None = None
    at: datetime | None = None
    #: kind=status のときの新しい状態
    status: MeetingBotStatus | None = None
    #: 業者の状態コード・理由（表示・知らせ用）
    detail: str | None = None
    data: dict = field(default_factory=dict)


class MeetingBotProvider(Protocol):
    name: str

    def is_configured(self) -> bool: ...

    def schedule(self, *, meeting_url: str, join_at: datetime, event_id: str,
                 setting: MeetingBotSetting, realtime_url: str | None) -> str:
        """ボットを予約して業者のボット ID を返す。"""
        ...

    def cancel(self, bot_id: str) -> None:
        """まだ入っていないボットの予約を取り消す。"""
        ...

    def leave(self, bot_id: str) -> None:
        """会議から退出させる。"""
        ...

    def parse_webhook(self, body: dict) -> list[BotEvent]: ...


def get_provider(name: str) -> MeetingBotProvider:
    if name == "recall":
        from .recall import RecallProvider
        return RecallProvider()
    raise ProviderError(f"未対応の業者です: {name}")
