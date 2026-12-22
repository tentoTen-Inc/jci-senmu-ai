"""会議ボットの業者に依存しない操作（docs/meeting-bot-design.md §8.3）。

段階1は Recall.ai だけ。将来 Attendee（OSS・自前運用）を同じ形で足す。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from ..models import MeetingBotSetting, MeetingBotStatus, Utterance


class ProviderError(Exception):
    """業者の API が失敗した（未設定・通信・業者側の拒否）。"""


class AmbiguousError(ProviderError):
    """通信が切れた・業者が混んでいて、頼んだことが通ったか分からない。

    同じ冪等キーでやり直せば二重にならない（Recall は1時間、結果を覚えている）。
    """


@dataclass
class ParticipantInfo:
    """入退室した参加者（業者に依存しない形）。"""

    #: 同じ人を見分けるキー。Meet の固定 ID があればそれ（入り直しで業者の番号が変わるため）
    key: str
    #: 業者の参加者番号
    platform_id: str
    name: str
    email: str | None = None
    is_host: bool = False


@dataclass
class BotEvent:
    """業者の Webhook を、業者に依存しない形にしたもの。"""

    #: status（ボットの状態の変化）/ participant_join / participant_leave / transcript /
    #: recording_done / recording_failed / transcript_done / transcript_failed / other
    kind: str
    bot_id: str
    #: 業者側のイベントの ID（再送の重複を捨てる）。無ければ None
    event_id: str | None = None
    at: datetime | None = None
    #: kind=status のときの新しい状態
    status: MeetingBotStatus | None = None
    #: 業者の状態コード・理由（表示・知らせ用）
    detail: str | None = None
    #: 録音が始まった知らせか（kind=status。at が録音の開始時刻になる）
    recording_started: bool = False
    #: 録音・文字起こしの ID（recording_* / transcript_* のとき）
    recording_id: str | None = None
    transcript_id: str | None = None
    #: 入退室した参加者（participant_join / participant_leave のとき）
    participant: ParticipantInfo | None = None
    data: dict = field(default_factory=dict)


@dataclass
class TranscriptResult:
    utterances: list[Utterance]
    language: str | None = None


class MeetingBotProvider(Protocol):
    name: str

    def is_configured(self) -> bool: ...

    def config_status(self) -> dict:
        """管理画面に出す設定の状態（秘密の値は含めない）。"""
        ...

    def schedule(self, *, meeting_url: str, join_at: datetime, event_id: str,
                 setting: MeetingBotSetting, realtime_url: str | None,
                 intent_id: str = "") -> str:
        """ボットを予約して業者のボット ID を返す。

        intent_id が同じなら、通信が切れてやり直しても業者側でボットは1つ（冪等）。
        """
        ...

    def cancel(self, bot_id: str) -> None:
        """まだ入っていないボットの予約を取り消す。"""
        ...

    def leave(self, bot_id: str) -> None:
        """会議から退出させる。"""
        ...

    def request_transcript(self, recording_id: str, setting: MeetingBotSetting) -> str:
        """会議の後の文字起こしを頼み、文字起こしの ID を返す。"""
        ...

    def fetch_transcript(self, transcript_id: str) -> TranscriptResult:
        """できあがった文字起こしを取り出す。"""
        ...

    def verify_request(self, headers: dict[str, str], body: bytes, now_ts: float) -> bool:
        """業者からの要求か（署名）を、受け取ったままの本文で確かめる。"""
        ...

    def parse_webhook(self, body: dict) -> list[BotEvent]: ...


def get_provider(name: str) -> MeetingBotProvider:
    if name == "recall":
        from .recall import RecallProvider
        return RecallProvider()
    raise ProviderError(f"未対応の業者です: {name}")
