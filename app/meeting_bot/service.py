"""会議ボットの予約・退出・状態の更新（docs/meeting-bot-design.md §3）。

段階1では会議に何も出さない。知らせは専務の LINE（sed_notice）だけ。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from datetime import datetime, timedelta

from .. import config
from ..file_links import public_base_url
from ..models import Event, EventStatus, MeetingBot, MeetingBotSetting, MeetingBotStatus
from ..repository import Repository
from ..sed_notice import notify_sed
from .provider import BotEvent, MeetingBotProvider, ProviderError, get_provider

logger = logging.getLogger("jci-agent")

#: この時間内に始まる会議のボットを予約する（tick は毎時なので2時間）
SCHEDULE_WINDOW = timedelta(hours=2)
#: 終わった状態（ここから戻さない。届く順番が前後した Webhook で状態を巻き戻さない）
TERMINAL = (MeetingBotStatus.left, MeetingBotStatus.failed, MeetingBotStatus.cancelled)
#: Svix の署名の時刻の許容（秒）
SIGNATURE_TOLERANCE = 300


def webhook_token() -> str | None:
    """リアルタイムの受け口の URL に入れる照合用トークン（Secret Manager）。"""
    return config.get_secret("MEETING_BOT_WEBHOOK_TOKEN", "meeting-bot-webhook-token")


def webhook_secret() -> str | None:
    """業者のワークスペースの Webhook の署名鍵（whsec_...）。"""
    return config.get_secret("MEETING_BOT_WEBHOOK_SECRET", "meeting-bot-webhook-secret")


def realtime_url() -> str | None:
    base, token = public_base_url(), webhook_token()
    if not base or not token:
        return None
    return f"{base.rstrip('/')}/webhooks/meeting-bot/rt/{token}"


def wants_bot(event: Event, setting: MeetingBotSetting) -> bool:
    if not setting.enabled or not event.meet_url or event.status == EventStatus.cancelled:
        return False
    if event.meeting_bot is not None:
        return event.meeting_bot
    return str(event.type) in setting.event_types


def _provider(setting: MeetingBotSetting, provider: MeetingBotProvider | None):
    return provider or get_provider(setting.provider)


def _create(repo: Repository, event: Event, setting: MeetingBotSetting, now: datetime,
            join_at: datetime, provider: MeetingBotProvider) -> MeetingBot:
    bot_id = provider.schedule(meeting_url=event.meet_url or "", join_at=join_at,
                               event_id=event.event_id, setting=setting,
                               realtime_url=realtime_url())
    bot = MeetingBot(event_id=event.event_id, provider=provider.name, bot_id=bot_id,
                     meeting_url=event.meet_url or "", event_start=event.datetime_start,
                     join_at=join_at, created_at=now, updated_at=now)
    repo.save_meeting_bot(bot)
    return bot


def _cancel(repo: Repository, bot: MeetingBot, now: datetime,
            provider: MeetingBotProvider) -> None:
    if bot.status == MeetingBotStatus.scheduled:
        provider.cancel(bot.bot_id)
    else:
        provider.leave(bot.bot_id)
    bot.status = MeetingBotStatus.cancelled
    bot.updated_at = now
    repo.save_meeting_bot(bot)


def schedule_due(repo: Repository, now: datetime,
                 provider: MeetingBotProvider | None = None) -> dict:
    """もうすぐ始まる会議のボットを予約する。日時が変わった・不要になった予約は取り消す。

    毎時の tick から呼ぶ。同じ会議に二重に予約しない（会議ごとに1件・ID は event_id）。
    """
    setting = repo.get_settings().meeting_bot
    if not setting.enabled:
        return {"skipped": "disabled"}
    prov = _provider(setting, provider)
    if not prov.is_configured():
        return {"skipped": "not_configured"}
    scheduled, cancelled, errors = [], [], []
    for event in repo.list_events():
        bot = repo.get_meeting_bot(event.event_id)
        upcoming = now < event.datetime_start <= now + SCHEDULE_WINDOW
        want = wants_bot(event, setting)
        try:
            if bot and bot.status == MeetingBotStatus.scheduled and (
                    not want or bot.event_start != event.datetime_start
                    or bot.meeting_url != event.meet_url):
                _cancel(repo, bot, now, prov)
                cancelled.append(event.event_id)
                bot = None
            if want and upcoming and (bot is None or bot.status == MeetingBotStatus.cancelled):
                join_at = event.datetime_start - timedelta(minutes=setting.join_lead_minutes)
                _create(repo, event, setting, now, max(join_at, now), prov)
                scheduled.append(event.event_id)
        except ProviderError as e:
            logger.warning("会議ボットの予約に失敗しました: %s %s", event.event_id, e)
            errors.append(event.event_id)
    return {"scheduled": scheduled, "cancelled": cancelled, "errors": errors}


def join_now(repo: Repository, event: Event, now: datetime,
             provider: MeetingBotProvider | None = None) -> MeetingBot:
    """管理画面の「いますぐ入れる」。予約済み・参加中なら何もしない。"""
    setting = repo.get_settings().meeting_bot
    if not event.meet_url:
        raise ProviderError("この会議には Meet がありません")
    bot = repo.get_meeting_bot(event.event_id)
    if bot and bot.active and bot.status != MeetingBotStatus.scheduled:
        return bot
    prov = _provider(setting, provider)
    if bot and bot.status == MeetingBotStatus.scheduled:
        _cancel(repo, bot, now, prov)
    return _create(repo, event, setting, now, now, prov)


def leave(repo: Repository, event_id: str, now: datetime,
          provider: MeetingBotProvider | None = None) -> MeetingBot | None:
    """管理画面の「退出させる」（キルスイッチ）。予約中なら取り消す。"""
    bot = repo.get_meeting_bot(event_id)
    if bot is None or not bot.active:
        return bot
    _cancel(repo, bot, now, _provider(repo.get_settings().meeting_bot, provider))
    return repo.get_meeting_bot(event_id)


def _notify_once(repo: Repository, bot: MeetingBot, key: str, text: str,
                 now: datetime) -> None:
    if key in bot.notified:
        return
    if notify_sed(repo, text, now, kind="meeting_bot"):
        bot.notified.append(key)


def _title(repo: Repository, bot: MeetingBot) -> str:
    event = repo.get_event(bot.event_id)
    return event.title if event else bot.event_id


def apply_events(repo: Repository, events: list[BotEvent], now: datetime) -> dict:
    """業者の Webhook（状態の変化）を記録し、待合室・失敗を専務に知らせる。"""
    updated = 0
    for ev in events:
        if ev.kind != "status" or ev.status is None or not ev.bot_id:
            continue
        bot = repo.get_meeting_bot_by_bot_id(ev.bot_id)
        if bot is None or bot.status in TERMINAL:
            continue
        bot.status = ev.status
        bot.status_detail = ev.detail
        bot.updated_at = now
        if ev.status == MeetingBotStatus.in_call and bot.joined_at is None:
            bot.joined_at = ev.at or now
        if ev.status in (MeetingBotStatus.left, MeetingBotStatus.failed):
            bot.left_at = ev.at or now
        title = _title(repo, bot)
        if ev.status == MeetingBotStatus.waiting_room:
            _notify_once(repo, bot, "waiting_room",
                         f"【会議ボット】「{title}」の待合室でボットが待っています。"
                         "Meet で参加を承認してください。", now)
        elif ev.status == MeetingBotStatus.failed:
            _notify_once(repo, bot, "failed",
                         f"【会議ボット】「{title}」にボットが入れませんでした（{ev.detail}）。"
                         "管理画面から入れ直せます。", now)
        repo.save_meeting_bot(bot)
        updated += 1
    return {"updated": updated}


def enforce_limits(repo: Repository, now: datetime,
                   provider: MeetingBotProvider | None = None) -> dict:
    """1回の上限時間を超えたボットを退出させる（費用の上限。5分おきの処理から呼ぶ）。"""
    setting = repo.get_settings().meeting_bot
    left = []
    for bot in repo.list_meeting_bots():
        if bot.status != MeetingBotStatus.in_call or bot.joined_at is None:
            continue
        joined = bot.joined_at.replace(tzinfo=None) if bot.joined_at.tzinfo else bot.joined_at
        if joined + timedelta(minutes=setting.max_minutes) > now:
            continue
        try:
            _cancel(repo, bot, now, _provider(setting, provider))
            left.append(bot.event_id)
        except ProviderError as e:
            logger.warning("会議ボットを退出させられませんでした: %s %s", bot.event_id, e)
    return {"left": left}


def verify_signature(secret: str, headers: dict[str, str], body: bytes, now_ts: float) -> bool:
    """Svix 形式の署名（webhook-id / webhook-timestamp / webhook-signature）を確かめる。"""
    h = {k.lower(): v for k, v in headers.items()}
    msg_id = h.get("webhook-id") or h.get("svix-id")
    ts = h.get("webhook-timestamp") or h.get("svix-timestamp")
    sigs = h.get("webhook-signature") or h.get("svix-signature")
    if not (msg_id and ts and sigs):
        return False
    try:
        if abs(now_ts - int(ts)) > SIGNATURE_TOLERANCE:
            return False
        key = base64.b64decode(secret.removeprefix("whsec_"))
    except ValueError:
        return False
    expected = base64.b64encode(hmac.new(key, f"{msg_id}.{ts}.".encode() + body,
                                         hashlib.sha256).digest()).decode()
    return any(hmac.compare_digest(expected, part.split(",", 1)[-1])
               for part in sigs.split() if part.startswith("v1,"))
