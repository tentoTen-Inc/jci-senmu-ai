"""Recall.ai の会議ボット（docs/meeting-bot-design.md §3・§6・§8）。

設定（サーバー側だけに置く。画面やリポジトリには出さない）:

- ``RECALL_REGION``: ワークスペースのリージョン（既定 ``ap-northeast-1``）。API の宛先を決める。
  API キー・照合用の秘密・Webhook はすべて同じリージョンのものを使う。
- ``RECALL_API_KEY``: REST API キー（環境変数。無ければ Secret Manager の ``meeting-bot-api-key``）
- ``RECALL_WEBHOOK_VERIFICATION_SECRET``: ワークスペースの照合用の秘密 ``whsec_...``
  （環境変数。無ければ Secret Manager の ``meeting-bot-webhook-secret``）。
  ワークスペースの Webhook・ボットごとのリアルタイムの受け口のどちらも、この秘密の署名で届く。

ボットの状態・録音・文字起こしの変化はワークスペースの Webhook で、入退室はボットごとの
リアルタイムの受け口（realtime_endpoints）で届く。Recall の API を定期的に問い合わせはしない。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import random
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from .. import config
from ..models import MeetingBotSetting, MeetingBotStatus, Utterance
from .provider import (
    AmbiguousError,
    BotEvent,
    ParticipantInfo,
    ProviderError,
    TranscriptResult,
)

logger = logging.getLogger("jci-agent")

DEFAULT_REGION = "ap-northeast-1"
TIMEOUT_SECONDS = 20
#: 429・5xx・507 のやり直しの上限（回）
MAX_ATTEMPTS = 6
#: 署名の時刻の許容（秒）
SIGNATURE_TOLERANCE = 300

#: Recall のボットの状態コード → こちらの状態。知らないコードは状態を変えない（Recall は
#: コードを予告なく足すことがあるので、列挙として扱わない）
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

#: ボットごとのリアルタイムの受け口で受け取るイベント（入退室。定足数の見張り M-2 で使う）
REALTIME_EVENTS = ["participant_events.join", "participant_events.leave"]

#: ワークスペースの Webhook で購読するイベント（docs/meeting-bot-design.md §8.1）
WEBHOOK_EVENTS = [
    "bot.joining_call", "bot.in_waiting_room", "bot.in_call_not_recording",
    "bot.recording_permission_allowed", "bot.recording_permission_denied",
    "bot.in_call_recording", "bot.call_ended", "bot.done", "bot.fatal",
    "recording.done", "recording.failed", "transcript.done", "transcript.failed",
]

#: 録音・文字起こしの Webhook のイベント → BotEvent の kind
ARTIFACT_KINDS = {
    "recording.done": "recording_done",
    "recording.failed": "recording_failed",
    "transcript.done": "transcript_done",
    "transcript.failed": "transcript_failed",
}


@dataclass(frozen=True)
class RecallConfig:
    """Recall の設定（サーバーの実行環境から読む。テストでは偽の値を渡す）。"""

    region: str
    api_key: str | None
    verification_secret: str | None

    @property
    def base_url(self) -> str:
        return f"https://{self.region}.recall.ai/api/v1"

    def missing(self) -> list[str]:
        """足りない設定の名前（値は出さない）。"""
        out = []
        if not self.api_key:
            out.append("RECALL_API_KEY")
        if not self.verification_secret:
            out.append("RECALL_WEBHOOK_VERIFICATION_SECRET")
        return out


def load_config() -> RecallConfig:
    region = (os.environ.get("RECALL_REGION") or DEFAULT_REGION).strip()
    return RecallConfig(
        region=region,
        api_key=config.get_secret("RECALL_API_KEY", "meeting-bot-api-key"),
        verification_secret=config.get_secret("RECALL_WEBHOOK_VERIFICATION_SECRET",
                                              "meeting-bot-webhook-secret"),
    )


# --------------------------------------------------------------------------- #
# HTTP（429・503・507 をやり直す。テストでは transport と sleep を差し替える）
# --------------------------------------------------------------------------- #
@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


Transport = Callable[[str, str, dict[str, str], bytes | None], HttpResponse]


def urllib_transport(method: str, url: str, headers: dict[str, str],
                     data: bytes | None) -> HttpResponse:
    req = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as res:
            return HttpResponse(res.status, {k.lower(): v for k, v in res.headers.items()},
                                res.read())
    except urllib.error.HTTPError as e:
        return HttpResponse(e.code, {k.lower(): v for k, v in (e.headers or {}).items()},
                            e.read())


def _retry_wait(status: int, headers: dict[str, str], attempt: int) -> float | None:
    """やり直すまでの秒数。やり直さないなら None。"""
    if status in (429, 507):
        try:
            after = float(headers.get("retry-after", ""))
        except ValueError:
            after = 30.0 if status == 507 else 2.0 ** attempt
        return after
    if status in (409, 502, 503, 504):
        # 409 は同じ Idempotency-Key の要求がまだ処理中のとき。間隔を広げて待つ
        return min(2.0 ** attempt, 30.0)
    return None


class RecallClient:
    """Recall の REST API（必要な分だけ）。"""

    def __init__(self, cfg: RecallConfig, *, transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 max_attempts: int = MAX_ATTEMPTS):
        self.cfg = cfg
        self.transport = transport or urllib_transport
        self.sleep = sleep
        self.max_attempts = max_attempts

    def request(self, method: str, path: str, body: dict | None = None, *,
                idempotency_key: str | None = None, absolute_url: str | None = None) -> dict:
        if absolute_url is None and not self.cfg.api_key:
            raise ProviderError("Recall の API キーが設定されていません（RECALL_API_KEY）")
        url = absolute_url or f"{self.cfg.base_url}{path}"
        headers = {"Accept": "application/json"}
        if absolute_url is None:
            headers["Authorization"] = f"Token {self.cfg.api_key}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        label = f"{method} {path or '(download)'}"
        last = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                res = self.transport(method, url, headers, data)
            except OSError as e:
                # 通信が切れた。Idempotency-Key があれば同じ鍵でやり直せる
                last = AmbiguousError(
                    f"Recall API {label}: 通信できませんでした（{type(e).__name__}）")
                if attempt < self.max_attempts:
                    self.sleep(min(2.0 ** attempt, 30.0) + random.uniform(0, 1))
                    continue
                raise last from e
            if 200 <= res.status < 300:
                return json.loads(res.body) if res.body else {}
            wait = _retry_wait(res.status, res.headers, attempt)
            if wait is not None and attempt < self.max_attempts:
                logger.info("Recall API %s: HTTP %s のため %.0f 秒後にやり直します",
                            label, res.status, wait)
                self.sleep(wait + random.uniform(0, 5))
                continue
            detail = res.body.decode("utf-8", "replace")[:300]
            err_cls = AmbiguousError if wait is not None else ProviderError
            last = err_cls(f"Recall API {label}: HTTP {res.status} {detail}")
            raise last
        raise last or ProviderError(f"Recall API {label}: やり直しの上限に達しました")


# --------------------------------------------------------------------------- #
# 署名（Recall の webhook-id / webhook-timestamp / webhook-signature）
# --------------------------------------------------------------------------- #
def verify_signature(secret: str, headers: dict[str, str], body: bytes, now_ts: float) -> bool:
    """Recall からの要求か確かめる（受け取ったままの本文で計算する）。"""
    h = {k.lower(): v for k, v in headers.items()}
    msg_id = h.get("webhook-id") or h.get("svix-id")
    ts = h.get("webhook-timestamp") or h.get("svix-timestamp")
    sigs = h.get("webhook-signature") or h.get("svix-signature")
    if not (secret and msg_id and ts and sigs):
        return False
    try:
        if abs(now_ts - int(ts)) > SIGNATURE_TOLERANCE:
            return False
        key = base64.b64decode(secret.removeprefix("whsec_"))
    except ValueError:
        return False
    expected = base64.b64encode(hmac.new(key, f"{msg_id}.{ts}.".encode() + body,
                                         hashlib.sha256).digest()).decode()
    # 秘密を入れ替えた直後は署名が複数並ぶ（v1,xxx v1,yyy）。どれかが合えばよい
    return any(hmac.compare_digest(expected, part.split(",", 1)[-1])
               for part in sigs.split() if part.startswith("v1,"))


# --------------------------------------------------------------------------- #
# 作成の本文
# --------------------------------------------------------------------------- #
def _iso(dt: datetime) -> str:
    """業者に渡す時刻。タイムゾーンの無い時刻は日本時間とみなす。"""
    if dt.tzinfo is None:
        from ..jpdate import JST
        dt = dt.replace(tzinfo=JST)
    return dt.isoformat()


def build_create_body(*, meeting_url: str, join_at: datetime, event_id: str,
                      setting: MeetingBotSetting, realtime_url: str | None,
                      intent_id: str = "") -> dict:
    body: dict = {
        "meeting_url": meeting_url,
        "bot_name": setting.bot_name,
        "join_at": _iso(join_at),
        # 個人情報は入れない（業者側で消えずに残る）。こちらの ID だけ
        "metadata": {"event_id": event_id, **({"intent_id": intent_id} if intent_id else {})},
        "automatic_leave": {
            "waiting_room_timeout": setting.waiting_room_minutes * 60,
            "everyone_left_timeout": {"timeout": setting.leave_after_alone_minutes * 60},
        },
        "recording_config": {
            # 業者側の録音・文字起こしは、こちらに取り込んだら要らない。期限で消させる
            "retention": {"type": "timed", "hours": setting.recording_retention_hours},
        },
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


def build_transcript_body(setting: MeetingBotSetting) -> dict:
    """会議の後の文字起こし（Recall.ai Transcription の recallai_async）。"""
    return {
        "provider": {"recallai_async": {"language_code": setting.transcript_language or "auto"}},
        # 参加者ごとの音声で話者を分ける（Meet の名前がそのまま発言者になる）
        "diarization": {"use_separate_streams_when_available": True},
    }


def parse_transcript(items: list) -> list[Utterance]:
    """Recall の文字起こしの JSON（download_url の中身）を発言の並びにする。"""
    out: list[Utterance] = []
    for item in items or []:
        words = item.get("words") or []
        text = "".join(w.get("text") or "" for w in words) if _is_cjk(words) else \
            " ".join((w.get("text") or "").strip() for w in words)
        text = text.strip()
        if not text:
            continue
        person = item.get("participant") or {}
        pid = person.get("id")
        first = (words[0].get("start_timestamp") or {}) if words else {}
        start = first.get("relative")
        end = (words[-1].get("end_timestamp") or {}).get("relative") if words else None
        out.append(Utterance(speaker=person.get("name") or "（名前なし）",
                             participant_id=str(pid) if pid is not None else None,
                             start=start, end=end, text=text,
                             at=_parse_time(first.get("absolute"))))
    return out


def _is_cjk(words: list) -> bool:
    """日本語などは単語の間に空白を入れない。"""
    sample = "".join((w.get("text") or "") for w in words[:5])
    return any("぀" <= ch <= "ヿ" or "一" <= ch <= "鿿" for ch in sample)


# --------------------------------------------------------------------------- #
# 業者の層の実装
# --------------------------------------------------------------------------- #
class RecallProvider:
    name = "recall"

    def __init__(self, cfg: RecallConfig | None = None, *, client: RecallClient | None = None):
        self._cfg = cfg
        self._client = client

    @property
    def cfg(self) -> RecallConfig:
        if self._cfg is None:
            self._cfg = load_config()
        return self._cfg

    @property
    def client(self) -> RecallClient:
        if self._client is None:
            self._client = RecallClient(self.cfg)
        return self._client

    def is_configured(self) -> bool:
        return not self.cfg.missing()

    def config_status(self) -> dict:
        """管理画面に出す設定の状態（値は出さない）。"""
        return {"provider": self.name, "region": self.cfg.region, "missing": self.cfg.missing()}

    def schedule(self, *, meeting_url: str, join_at: datetime, event_id: str,
                 setting: MeetingBotSetting, realtime_url: str | None,
                 intent_id: str = "") -> str:
        res = self.client.request("POST", "/bot/", build_create_body(
            meeting_url=meeting_url, join_at=join_at, event_id=event_id, setting=setting,
            realtime_url=realtime_url, intent_id=intent_id),
            idempotency_key=f"create-bot:{intent_id}" if intent_id else None)
        bot_id = res.get("id")
        if not bot_id:
            raise ProviderError("Recall の応答にボット ID がありません")
        return bot_id

    def cancel(self, bot_id: str) -> None:
        self.client.request("DELETE", f"/bot/{bot_id}/")

    def leave(self, bot_id: str) -> None:
        self.client.request("POST", f"/bot/{bot_id}/leave_call/",
                            idempotency_key=f"leave:{bot_id}")

    def request_transcript(self, recording_id: str, setting: MeetingBotSetting) -> str:
        res = self.client.request("POST", f"/recording/{recording_id}/create_transcript/",
                                  build_transcript_body(setting),
                                  idempotency_key=f"transcript:{recording_id}")
        transcript_id = res.get("id")
        if not transcript_id:
            raise ProviderError("Recall の応答に文字起こしの ID がありません")
        return transcript_id

    def fetch_transcript(self, transcript_id: str) -> TranscriptResult:
        meta = self.client.request("GET", f"/transcript/{transcript_id}/")
        url = (meta.get("data") or {}).get("download_url")
        if not url:
            raise ProviderError("文字起こしの取り出し先がまだありません")
        # 取り出し先は署名付きの一時 URL（API キーは付けない）
        items = self.client.request("GET", "", absolute_url=url)
        language = None
        if isinstance(items, list):
            for item in items:
                language = item.get("language_code") or language
                if language:
                    break
        return TranscriptResult(utterances=parse_transcript(items if isinstance(items, list)
                                                            else []), language=language)

    def verify_request(self, headers: dict[str, str], body: bytes, now_ts: float) -> bool:
        secret = self.cfg.verification_secret
        return bool(secret) and verify_signature(secret, headers, body, now_ts)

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
                             recording_started=code == "in_call_recording",
                             event_id=_event_key(event, bot_id, inner), data=inner)]
        if event in ARTIFACT_KINDS:
            sub = inner.get("sub_code")
            return [BotEvent(kind=ARTIFACT_KINDS[event], bot_id=bot_id, at=at,
                             detail=f"{inner.get('code') or event}{f' ({sub})' if sub else ''}",
                             event_id=_event_key(event, bot_id, inner),
                             recording_id=(data.get("recording") or {}).get("id"),
                             transcript_id=(data.get("transcript") or {}).get("id"),
                             data=inner)]
        if event in ("participant_events.join", "participant_events.leave"):
            kind = "participant_join" if event.endswith("join") else "participant_leave"
            return [BotEvent(kind=kind, bot_id=bot_id, at=at, data=inner,
                             participant=parse_participant(inner.get("participant") or {}),
                             event_id=_event_key(event, bot_id, inner))]
        if event == "transcript.data":
            return [BotEvent(kind="transcript", bot_id=bot_id, at=at, data=inner,
                             event_id=_event_key(event, bot_id, inner))]
        return [BotEvent(kind="other", bot_id=bot_id, at=at, detail=event, data=inner)]


def parse_participant(item: dict) -> ParticipantInfo | None:
    """Recall の参加者。Meet は入り直すと番号（id）が変わることがあるので、
    Meet の固定の参加者 ID（extra_data.google_meet.static_participant_id）で同じ人を見分ける。
    """
    pid = item.get("id")
    if pid is None:
        return None
    extra = item.get("extra_data") or {}
    static = (extra.get("google_meet") or {}).get("static_participant_id")
    return ParticipantInfo(key=f"meet:{static}" if static else f"id:{pid}",
                           platform_id=str(pid), name=str(item.get("name") or ""),
                           email=item.get("email") or None,
                           is_host=bool(item.get("is_host")))


def _parse_time(value) -> datetime | None:
    """業者の時刻（UTC）を、このアプリの時刻（日本時間・タイムゾーンなし）にする。"""
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    from ..jpdate import to_jst_naive
    return to_jst_naive(dt)


def _event_key(event: str, bot_id: str, inner: dict) -> str:
    """再送の重複を見分けるキー（イベント名・ボット・時刻・参加者）。"""
    ts = inner.get("updated_at") or (inner.get("timestamp") or {}).get("absolute") or ""
    pid = (inner.get("participant") or {}).get("id") or ""
    return f"{event}:{bot_id}:{pid}:{ts}"
