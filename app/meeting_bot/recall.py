"""Recall.ai の会議ボット（docs/meeting-bot-design.md §3・§8）。

- API キー: Secret Manager の meeting-bot-api-key（環境変数 MEETING_BOT_API_KEY でも可）
- リージョン: 環境変数 RECALL_REGION（既定 ap-northeast-1。ワークスペースのリージョンに合わせる）
- 状態の変化は、ワークスペースの Webhook（Svix の署名付き）で届く。
  入退室・発言はボットごとのリアルタイムの受け口（realtime_endpoints）で届く。
"""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime

from .. import config
from ..models import MeetingBotSetting, MeetingBotStatus
from .provider import BotEvent, ProviderError

logger = logging.getLogger("jci-agent")

TIMEOUT_SECONDS = 20

#: Recall のボットの状態コード → こちらの状態
STATUS_MAP = {
    "joining_call": MeetingBotStatus.joining,
    "in_waiting_room": MeetingBotStatus.waiting_room,
    "in_call_not_recording": MeetingBotStatus.in_call,
    "in_call_recording": MeetingBotStatus.in_call,
    "recording_permission_allowed": MeetingBotStatus.in_call,
    "call_ended": MeetingBotStatus.left,
    "done": MeetingBotStatus.left,
    "fatal": MeetingBotStatus.failed,
}

#: 段階1で受け取るリアルタイムのイベント（入退室）。発言は M-4 で足す
REALTIME_EVENTS = ["participant_events.join", "participant_events.leave"]


def api_key() -> str | None:
    return config.get_secret("MEETING_BOT_API_KEY", "meeting-bot-api-key")


def base_url() -> str:
    region = os.environ.get("RECALL_REGION", "ap-northeast-1")
    return f"https://{region}.recall.ai/api/v1"


def _iso(dt: datetime) -> str:
    """業者に渡す時刻。タイムゾーンの無い時刻は日本時間とみなす。"""
    if dt.tzinfo is None:
        from ..jpdate import JST
        dt = dt.replace(tzinfo=JST)
    return dt.isoformat()


def build_create_body(*, meeting_url: str, join_at: datetime, event_id: str,
                      setting: MeetingBotSetting, realtime_url: str | None) -> dict:
    body: dict = {
        "meeting_url": meeting_url,
        "bot_name": setting.bot_name,
        "join_at": _iso(join_at),
        "metadata": {"event_id": event_id},
        "automatic_leave": {
            "waiting_room_timeout": setting.waiting_room_minutes * 60,
            "everyone_left_timeout": {"timeout": setting.leave_after_alone_minutes * 60},
        },
        "recording_config": {},
    }
    if realtime_url:
        body["recording_config"]["realtime_endpoints"] = [
            {"type": "webhook", "url": realtime_url, "events": REALTIME_EVENTS}]
    # 業者の追加の指定（ログインしたボットなど）。上の値より優先する
    for key, value in (setting.create_options or {}).items():
        if isinstance(value, dict) and isinstance(body.get(key), dict):
            body[key] = {**body[key], **value}
        else:
            body[key] = value
    return body


class RecallProvider:
    name = "recall"

    def is_configured(self) -> bool:
        return bool(api_key())

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        key = api_key()
        if not key:
            raise ProviderError("Recall の API キーが設定されていません（meeting-bot-api-key）")
        req = urllib.request.Request(
            f"{base_url()}{path}", method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Token {key}", "Content-Type": "application/json",
                     "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as res:
                raw = res.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise ProviderError(f"Recall API {method} {path}: HTTP {e.code} {detail}") from e
        except OSError as e:
            raise ProviderError(f"Recall API {method} {path}: {e}") from e
        return json.loads(raw) if raw else {}

    def schedule(self, *, meeting_url: str, join_at: datetime, event_id: str,
                 setting: MeetingBotSetting, realtime_url: str | None) -> str:
        res = self._call("POST", "/bot/", build_create_body(
            meeting_url=meeting_url, join_at=join_at, event_id=event_id,
            setting=setting, realtime_url=realtime_url))
        bot_id = res.get("id")
        if not bot_id:
            raise ProviderError("Recall の応答にボット ID がありません")
        return bot_id

    def cancel(self, bot_id: str) -> None:
        self._call("DELETE", f"/bot/{bot_id}/")

    def leave(self, bot_id: str) -> None:
        self._call("POST", f"/bot/{bot_id}/leave_call/")

    def parse_webhook(self, body: dict) -> list[BotEvent]:
        """Recall の Webhook の本文を BotEvent にする。知らない形は kind=other。"""
        event = str(body.get("event") or "")
        data = body.get("data") or {}
        bot = data.get("bot") or {}
        bot_id = bot.get("id") or data.get("bot_id") or ""
        inner = data.get("data") or {}
        at = _parse_time(inner.get("updated_at") or (inner.get("timestamp") or {}).get("absolute"))
        if event.startswith("bot."):
            code = inner.get("code") or event.removeprefix("bot.")
            sub = inner.get("sub_code")
            status = STATUS_MAP.get(code)
            return [BotEvent(kind="status" if status else "other", bot_id=bot_id, at=at,
                             status=status, detail=f"{code}{f' ({sub})' if sub else ''}",
                             event_id=_event_key(event, bot_id, inner), data=inner)]
        if event in ("participant_events.join", "participant_events.leave"):
            kind = "participant_join" if event.endswith("join") else "participant_leave"
            return [BotEvent(kind=kind, bot_id=bot_id, at=at, data=inner,
                             event_id=_event_key(event, bot_id, inner))]
        if event == "transcript.data":
            return [BotEvent(kind="transcript", bot_id=bot_id, at=at, data=inner,
                             event_id=_event_key(event, bot_id, inner))]
        return [BotEvent(kind="other", bot_id=bot_id, at=at, detail=event, data=inner)]


def _parse_time(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _event_key(event: str, bot_id: str, inner: dict) -> str:
    """再送の重複を見分けるキー（イベント名・ボット・時刻・参加者）。"""
    ts = inner.get("updated_at") or (inner.get("timestamp") or {}).get("absolute") or ""
    pid = (inner.get("participant") or {}).get("id") or ""
    return f"{event}:{bot_id}:{pid}:{ts}"
