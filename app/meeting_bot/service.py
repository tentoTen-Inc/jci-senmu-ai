"""会議ボットの予約・退出・状態の更新・文字起こし（docs/meeting-bot-design.md §3・§6・§8）。

段階1では会議に何も出さない。知らせは専務の LINE（sed_notice）だけ。

予約は「意図を先に記録 → 業者に頼む → ボット ID を記録」の順にする。業者への要求には
意図の ID を冪等キーとして付けるので、通信が切れても同じキーでやり直せば二重に入らない。
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta

from .. import config, lom
from ..file_links import public_base_url
from ..models import (
    Event,
    EventStatus,
    MeetingBot,
    MeetingBotSetting,
    MeetingBotStatus,
    MeetingBotTranscript,
    MeetingBotWebhook,
    MeetingBotWebhookStatus,
    TranscriptStatus,
)
from ..repository import Repository
from ..sed_notice import notify_sed
from . import presence
from .provider import AmbiguousError, BotEvent, MeetingBotProvider, ProviderError, get_provider

logger = logging.getLogger("jci-agent")

#: この時間内に始まる会議のボットを予約する。業者は10分より先の予約なら必ず時間どおりに
#: 入れる（直前の依頼は空きのボットの取り合いになる）。毎時の tick は 8〜21 時だけ動くので、
#: 翌朝の会議も前の晩のうちに予約できるよう24時間先まで見る
SCHEDULE_WINDOW = timedelta(hours=24)
#: 終わった状態（ここから戻さない。届く順番が前後した Webhook で状態を巻き戻さない）
TERMINAL = (MeetingBotStatus.left, MeetingBotStatus.failed, MeetingBotStatus.cancelled)
#: 結果の分からない予約を同じ冪等キーでやり直せる間（業者は1時間覚えている。余裕を見て50分）
INTENT_RETRY_WINDOW = timedelta(minutes=50)
#: Webhook の受信箱のやり直しの上限（回）
WEBHOOK_MAX_ATTEMPTS = 5
#: 受け取った直後は受け口の後ろの処理に任せ、この時間を過ぎても残っている分だけ拾い直す
WEBHOOK_SWEEP_DELAY = timedelta(seconds=60)

#: 「URL で入れる（テスト）」で受け付ける会議の URL（https のみ）
MEETING_URL_PATTERN = re.compile(
    r"^https://(meet\.google\.com/|([\w-]+\.)?zoom\.us/|teams\.microsoft\.com/|"
    r"teams\.live\.com/|([\w-]+\.)?webex\.com/)\S+$")


def webhook_token() -> str | None:
    """リアルタイムの受け口の URL に入れる照合用トークン（Secret Manager）。

    受け口は業者の署名でも確かめる。トークンは URL を推測されにくくするための二重の鍵。
    """
    return config.get_secret("MEETING_BOT_WEBHOOK_TOKEN", "meeting-bot-webhook-token")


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


def _require_configured(prov: MeetingBotProvider) -> None:
    if not prov.is_configured():
        missing = ", ".join(prov.config_status().get("missing") or []) or "業者の設定"
        raise ProviderError(f"会議ボットの設定が足りません（{missing}）")


# --------------------------------------------------------------------------- #
# 予約（意図 → 業者 → ボット ID）
# --------------------------------------------------------------------------- #
def _new_intent(*, event_id: str, provider: MeetingBotProvider, meeting_url: str,
                event_start: datetime, join_at: datetime, now: datetime,
                adhoc: bool = False, title: str | None = None) -> MeetingBot:
    return MeetingBot(event_id=event_id, provider=provider.name, bot_id="",
                      intent_id=uuid.uuid4().hex, status=MeetingBotStatus.requested,
                      meeting_url=meeting_url, event_start=event_start, join_at=join_at,
                      created_at=now, updated_at=now, adhoc=adhoc, title=title)


def _dispatch(repo: Repository, bot: MeetingBot, setting: MeetingBotSetting, now: datetime,
              provider: MeetingBotProvider) -> MeetingBot:
    """記録済みの意図（requested）を業者に頼み、ボット ID を記録する。"""
    try:
        bot_id = provider.schedule(meeting_url=bot.meeting_url, join_at=max(bot.join_at, now),
                                   event_id=bot.event_id, setting=setting,
                                   realtime_url=realtime_url(), intent_id=bot.intent_id)
    except AmbiguousError as e:
        # 通ったか分からない。requested のまま残し、次の処理で同じ冪等キーでやり直す
        bot.status_detail = f"予約の結果を確認中（{e}）"[:300]
        bot.updated_at = now
        repo.save_meeting_bot(bot)
        raise
    except ProviderError as e:
        bot.status = MeetingBotStatus.failed
        bot.status_detail = str(e)[:300]
        bot.updated_at = now
        repo.save_meeting_bot(bot)
        raise
    bot.bot_id = bot_id
    bot.status = MeetingBotStatus.scheduled
    bot.status_detail = None
    bot.updated_at = now
    repo.save_meeting_bot(bot)
    return bot


def _create(repo: Repository, event: Event, setting: MeetingBotSetting, now: datetime,
            join_at: datetime, provider: MeetingBotProvider) -> MeetingBot:
    bot = _new_intent(event_id=event.event_id, provider=provider, meeting_url=event.meet_url or "",
                      event_start=event.datetime_start, join_at=join_at, now=now)
    # 業者に頼む前に意図を記録する（頼んだ後に落ちても、ボットの行方を追える）
    repo.save_meeting_bot(bot)
    return _dispatch(repo, bot, setting, now, provider)


def _cancel(repo: Repository, bot: MeetingBot, now: datetime,
            provider: MeetingBotProvider) -> None:
    if bot.bot_id:
        if bot.status == MeetingBotStatus.scheduled:
            provider.cancel(bot.bot_id)
        elif bot.status != MeetingBotStatus.requested:
            provider.leave(bot.bot_id)

    def change(b: MeetingBot) -> bool:
        if b.status in TERMINAL:
            return False  # 業者に頼んでいる間に、退出の知らせが先に届いた
        b.status = MeetingBotStatus.cancelled
        b.updated_at = now
        return True
    repo.update_meeting_bot(bot.event_id, change)


def reconcile_intent(repo: Repository, bot: MeetingBot, setting: MeetingBotSetting,
                     now: datetime, provider: MeetingBotProvider) -> MeetingBot:
    """結果の分からない予約（requested）を片付ける。

    業者が冪等キーを覚えている間は同じキーでやり直す（作られていれば同じボット ID が返る）。
    それを過ぎたら、二重に入れないよう新しくは頼まず、失敗として専務に確かめてもらう。
    """
    if now - bot.created_at <= INTENT_RETRY_WINDOW:
        return _dispatch(repo, bot, setting, now, provider)
    bot.status = MeetingBotStatus.failed
    bot.status_detail = ("予約の結果を確かめられませんでした。"
                         "業者の管理画面で、この会議のボットを確認してください")
    bot.updated_at = now
    repo.save_meeting_bot(bot)
    _notify_once(repo, bot, "intent_unknown",
                 f"【会議ボット】「{_title(repo, bot)}」のボットの予約の結果が分かりません。"
                 "業者の管理画面で確認し、必要なら管理画面から入れ直してください。", now)
    return bot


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
            if bot and bot.status == MeetingBotStatus.requested:
                bot = reconcile_intent(repo, bot, setting, now, prov)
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
    prov = _provider(setting, provider)
    _require_configured(prov)
    bot = repo.get_meeting_bot(event.event_id)
    if bot and bot.status == MeetingBotStatus.requested:
        return reconcile_intent(repo, bot, setting, now, prov)
    if bot and bot.active and bot.status != MeetingBotStatus.scheduled:
        return bot
    if bot and bot.status == MeetingBotStatus.scheduled:
        _cancel(repo, bot, now, prov)
    return _create(repo, event, setting, now, now, prov)


def join_url(repo: Repository, meeting_url: str, title: str | None, now: datetime,
             provider: MeetingBotProvider | None = None) -> MeetingBot:
    """管理画面の「URL で入れる（テスト）」。会議（Event）の無い会議にボットを入れる。

    本番の入れ方は会議の予定からの予約（schedule_due）。これは確かめ・臨時の会議用。
    """
    url = (meeting_url or "").strip()
    if not MEETING_URL_PATTERN.match(url):
        raise ProviderError("Google Meet・Zoom・Teams・Webex の会議の URL（https://…）を入れてください")
    setting = repo.get_settings().meeting_bot
    prov = _provider(setting, provider)
    _require_configured(prov)
    event_id = f"adhoc-{now:%Y%m%d%H%M}-{uuid.uuid4().hex[:6]}"
    bot = _new_intent(event_id=event_id, provider=prov, meeting_url=url, event_start=now,
                      join_at=now, now=now, adhoc=True,
                      title=(title or "").strip()[:80] or "URL で入れた会議")
    repo.save_meeting_bot(bot)
    return _dispatch(repo, bot, setting, now, prov)


def leave(repo: Repository, event_id: str, now: datetime,
          provider: MeetingBotProvider | None = None) -> MeetingBot | None:
    """管理画面の「退出させる」（キルスイッチ）。予約中なら取り消す。"""
    bot = repo.get_meeting_bot(event_id)
    if bot is None or not bot.active:
        return bot
    _cancel(repo, bot, now, _provider(repo.get_settings().meeting_bot, provider))
    return repo.get_meeting_bot(event_id)


# --------------------------------------------------------------------------- #
# 状態・録音・文字起こしの更新
# --------------------------------------------------------------------------- #
def _notify_once(repo: Repository, bot: MeetingBot, key: str, text: str,
                 now: datetime, *, urgent: bool = False) -> None:
    """urgent は会議の最中の知らせ（待合室・入れない）。夜の会議でも静音時間で止めない。"""
    if key in (repo.get_meeting_bot(bot.event_id) or bot).notified:
        return
    if not notify_sed(repo, text, now, kind="meeting_bot", urgent=urgent):
        return

    def mark(b: MeetingBot) -> bool:
        if key in b.notified:
            return False
        b.notified.append(key)
        return True
    # 送信には数十秒かかることがあり、その間にほかの Webhook が状態を進める。手元の bot を丸ごと
    # 保存すると古い状態に戻る（本番で「参加中」が「待合室」に戻った）ので、印だけを足す
    repo.update_meeting_bot(bot.event_id, mark)
    if key not in bot.notified:
        bot.notified.append(key)


def _title(repo: Repository, bot: MeetingBot) -> str:
    if bot.title:
        return bot.title
    event = repo.get_event(bot.event_id)
    return event.title if event else bot.event_id


def _apply_status(repo: Repository, bot: MeetingBot, ev: BotEvent, now: datetime) -> bool:
    if ev.status is None:
        return False
    applied = False

    def change(b: MeetingBot) -> bool:
        nonlocal applied
        applied, at, touched = False, ev.at or now, False
        # 参加・録音開始の時刻は、知らせが遅れて届いて状態を進めないときも残す
        if ev.status == MeetingBotStatus.in_call and (b.joined_at is None or at < b.joined_at):
            b.joined_at, touched = at, True
        if ev.recording_started and b.recording_started_at is None:
            b.recording_started_at, touched = at, True
        # 業者は状態の Webhook を数秒のうちに続けて送るので、届く順・処理する順が前後する
        # （本番で、待合室 → 参加中 → 録音中が逆順に処理され「待合室」に戻った）。
        # 業者側の時刻で比べ、いまの状態より古い知らせでは戻さない
        if b.status in TERMINAL or (ev.at is not None and b.status_at is not None
                                    and ev.at < b.status_at):
            return touched
        b.status = ev.status
        b.status_detail = ev.detail
        b.status_at = ev.at or b.status_at
        b.updated_at = now
        if ev.status in (MeetingBotStatus.left, MeetingBotStatus.failed):
            b.left_at = at
        applied = True
        return True

    bot = repo.update_meeting_bot(bot.event_id, change) or bot
    if not applied:
        return False
    if ev.status in TERMINAL:
        # 会議が終わった。定足数の推移を退出の時刻までで締める（知らせはもう出さない）
        presence.evaluate(repo, bot, now, notify=False)
    title = _title(repo, bot)
    if ev.status == MeetingBotStatus.waiting_room:
        _notify_once(repo, bot, "waiting_room",
                     f"【会議ボット】「{title}」の待合室でボットが待っています。"
                     "Meet で参加を承認してください。", now, urgent=True)
    elif ev.status == MeetingBotStatus.failed:
        _notify_once(repo, bot, "failed",
                     f"【会議ボット】「{title}」にボットが入れませんでした（{ev.detail}）。"
                     "管理画面から入れ直せます。", now, urgent=True)
    elif ev.status == MeetingBotStatus.left and "waiting_room" in (ev.detail or ""):
        _notify_once(repo, bot, "waiting_room_timeout",
                     f"【会議ボット】「{title}」の待合室で承認されず、ボットは退出しました。"
                     "管理画面から入れ直せます。", now, urgent=True)
    return True


def _apply_recording_done(repo: Repository, bot: MeetingBot, ev: BotEvent,
                          setting: MeetingBotSetting, now: datetime,
                          provider: MeetingBotProvider) -> bool:
    if not ev.recording_id:
        return False
    transcript_id = None
    if setting.transcribe and bot.transcript_status not in (TranscriptStatus.requested,
                                                            TranscriptStatus.done):
        # 業者の文字起こしを頼む（冪等キーは録音の ID。再送・やり直しでも1つだけ）
        transcript_id = provider.request_transcript(ev.recording_id, setting)

    def change(b: MeetingBot) -> bool:
        b.recording_id = ev.recording_id
        b.updated_at = now
        # 頼んでいる間に取り込みまで済んでいたら「作成中」に戻さない
        if transcript_id and b.transcript_status != TranscriptStatus.done:
            b.transcript_id = transcript_id
            b.transcript_status = TranscriptStatus.requested
            b.transcript_detail = None
        return True
    repo.update_meeting_bot(bot.event_id, change)
    return True


def _apply_transcript_done(repo: Repository, bot: MeetingBot, ev: BotEvent, now: datetime,
                           provider: MeetingBotProvider) -> bool:
    transcript_id = ev.transcript_id or bot.transcript_id
    if not transcript_id:
        return False
    result = provider.fetch_transcript(transcript_id)
    repo.save_meeting_bot_transcript(MeetingBotTranscript(
        event_id=bot.event_id, transcript_id=transcript_id, language=result.language,
        utterances=result.utterances, fetched_at=now))

    def change(b: MeetingBot) -> bool:
        b.transcript_id = transcript_id
        b.transcript_status = TranscriptStatus.done
        b.transcript_detail = None
        b.utterance_count = len(result.utterances)
        b.updated_at = now
        return True
    _notify_transcript(repo, repo.update_meeting_bot(bot.event_id, change) or bot, now)
    return True


#: 静音時間で送れなかった「文字起こしが届いた」の知らせを、毎時の tick で送り直す間
TRANSCRIPT_NOTICE_WINDOW = timedelta(days=2)


def _notify_transcript(repo: Repository, bot: MeetingBot, now: datetime) -> None:
    """文字起こしが届いたことを専務に知らせる（議事録づくりの入口。M-4）。

    議事録の案づくりは専務が管理画面のボタンで始める（費用がかかり、内々の会議もあるため）。
    会議（Event）が無い「URL で入れる（テスト）」のボットは議事録を作れないので知らせない。
    """
    if bot.adhoc or not bot.utterance_count or repo.get_event(bot.event_id) is None:
        return
    url = lom.admin_url(f"/app/events?id={bot.event_id}")
    text = (f"【会議ボット】「{_title(repo, bot)}」の文字起こしが届きました"
            f"（{bot.utterance_count}発言）。議事録の案は、管理画面の会議の「議事録」で"
            "［会議ボットの文字起こしから作る］を押すと作れます。")
    _notify_once(repo, bot, "transcript_done", f"{text}\n\n{url}" if url else text, now)


def housekeeping(repo: Repository, now: datetime) -> dict:
    """毎時の tick: 送れなかった文字起こしの知らせを送り直し、日に1回、保存期間を過ぎた
    文字起こしを消す（docs/meeting-bot-design.md §7）。"""
    resent = 0
    for bot in repo.list_meeting_bots_by_status(MeetingBotStatus.left.value):
        pending = (bot.transcript_status == TranscriptStatus.done
                   and "transcript_done" not in bot.notified)
        if pending and now - bot.updated_at <= TRANSCRIPT_NOTICE_WINDOW:
            _notify_transcript(repo, bot, now)
            resent += "transcript_done" in bot.notified
    purged = 0
    if repo.claim_once(f"meeting-bot-transcripts:{now:%Y%m%d}"):
        purged = purge_transcripts(repo, now)
    return {"transcript_notices": resent, "transcripts_purged": purged}


def purge_transcripts(repo: Repository, now: datetime) -> int:
    """保存期間（設定の日数）を過ぎた文字起こしを消す。

    数え始めは、取り込んだ時刻と議事録の最後の更新（案の修正・保存・送信）の遅いほう。
    議事録を作っている最中の会議は消さない。議事録の書き起こし（meetingMinutes の中）は
    議事録の側の保存期間に従い、ここでは消さない。
    """
    from ..minutes import ACTIVE  # 議事録の部品は会議ボットの部品より後に読み込まれる

    days = repo.get_settings().meeting_bot.transcript_retention_days
    if days <= 0:
        return 0
    purged = 0
    for event_id, fetched_at in repo.list_meeting_bot_transcript_heads():
        base = fetched_at
        minutes = repo.get_minutes(event_id)
        if minutes is not None:
            if minutes.status in ACTIVE:
                continue
            if minutes.updated_at and minutes.updated_at > base:
                base = minutes.updated_at
        if now - base < timedelta(days=days):
            continue
        repo.delete_meeting_bot_transcript(event_id)

        def change(b: MeetingBot) -> bool:
            b.transcript_status = TranscriptStatus.deleted
            b.transcript_detail = f"保存期間（{days}日）を過ぎたので消しました"
            b.updated_at = now
            return True
        repo.update_meeting_bot(event_id, change)
        logger.info("会議ボットの文字起こしを保存期間で消しました: %s", event_id)
        purged += 1
    return purged


def _apply_artifact_failed(repo: Repository, bot: MeetingBot, ev: BotEvent,
                           now: datetime) -> bool:
    def change(b: MeetingBot) -> bool:
        b.transcript_status = TranscriptStatus.failed
        b.transcript_detail = ev.detail
        if ev.transcript_id:
            b.transcript_id = ev.transcript_id
        b.updated_at = now
        return True
    bot = repo.update_meeting_bot(bot.event_id, change) or bot
    _notify_once(repo, bot, "transcript_failed",
                 f"【会議ボット】「{_title(repo, bot)}」の文字起こしを作れませんでした"
                 f"（{ev.detail}）。", now)
    return True


def apply_events(repo: Repository, events: list[BotEvent], now: datetime,
                 provider: MeetingBotProvider | None = None) -> dict:
    """業者の Webhook を記録する。状態の変化を反映し、録音ができたら文字起こしを頼み、
    文字起こしができたら取り込む。業者の API の失敗は例外のまま返す（受信箱がやり直す）。
    """
    setting = repo.get_settings().meeting_bot
    updated = 0
    attended: dict[str, MeetingBot] = {}
    for ev in events:
        if not ev.bot_id:
            continue
        bot = repo.get_meeting_bot_by_bot_id(ev.bot_id)
        if bot is None:
            continue
        if ev.kind in ("participant_join", "participant_leave"):
            changed = presence.record_participant_event(repo, bot, ev, now)
            if changed:
                attended[bot.event_id] = bot
        elif ev.kind == "status":
            changed = _apply_status(repo, bot, ev, now)
        elif ev.kind == "recording_done":
            changed = _apply_recording_done(repo, bot, ev, setting, now,
                                            _provider(setting, provider))
        elif ev.kind == "transcript_done":
            changed = _apply_transcript_done(repo, bot, ev, now, _provider(setting, provider))
        elif ev.kind in ("recording_failed", "transcript_failed"):
            changed = _apply_artifact_failed(repo, bot, ev, now)
        else:
            changed = False
        updated += int(changed)
    # 入退室が変わった会議の定足数を数え直す（欠けた・戻ったを知らせる）
    for bot in attended.values():
        presence.evaluate(repo, repo.get_meeting_bot(bot.event_id) or bot, now)
    return {"updated": updated}


# --------------------------------------------------------------------------- #
# Webhook の受信箱（署名を確かめたら先に置き、2xx を返してから処理する）
# --------------------------------------------------------------------------- #
def receive_webhook(repo: Repository, *, source: str, webhook_id: str, body: dict,
                    now: datetime) -> MeetingBotWebhook | None:
    """署名を確かめた Webhook を受信箱に置く。同じ webhook-id の再送なら None。"""
    hook = MeetingBotWebhook(webhook_id=webhook_id, source=source,
                             event=str(body.get("event") or ""), body=body, received_at=now)
    return hook if repo.add_meeting_bot_webhook(hook) else None


def process_webhook(repo: Repository, hook: MeetingBotWebhook, now: datetime,
                    provider: MeetingBotProvider | None = None) -> dict:
    """受信箱の1件を処理する。失敗したら回数を数えて残し、後でやり直す。"""
    setting = repo.get_settings().meeting_bot
    prov = _provider(setting, provider)
    hook.attempts += 1
    try:
        result = apply_events(repo, prov.parse_webhook(hook.body), now, prov)
    except Exception as e:  # noqa: BLE001 - 業者の一時障害も形の違う本文も、記録して後で
        hook.last_error = f"{type(e).__name__}: {str(e)[:200]}"
        if hook.attempts >= WEBHOOK_MAX_ATTEMPTS:
            hook.status = MeetingBotWebhookStatus.failed
        repo.save_meeting_bot_webhook(hook)
        logger.warning("会議ボットの Webhook の処理に失敗しました: id=%s event=%s attempts=%s %s",
                       hook.webhook_id, hook.event, hook.attempts, type(e).__name__)
        return {"ok": False}
    hook.status = MeetingBotWebhookStatus.done
    hook.last_error = None
    hook.processed_at = now
    repo.save_meeting_bot_webhook(hook)
    logger.info("会議ボットの Webhook を処理しました: id=%s event=%s result=%s",
                hook.webhook_id, hook.event, result)
    return {"ok": True, **result}


def process_pending(repo: Repository, now: datetime,
                    provider: MeetingBotProvider | None = None, limit: int = 50) -> dict:
    """受信箱に残っている分を処理する（5分おきの処理から呼ぶ。受け口の後ろの処理の取りこぼし・
    業者の一時障害のやり直し）。受け取った直後のものは受け口の後ろの処理に任せる。
    """
    done = failed = 0
    for hook in repo.list_pending_meeting_bot_webhooks(limit):
        received = hook.received_at.replace(tzinfo=None) if hook.received_at.tzinfo \
            else hook.received_at
        if now - received < WEBHOOK_SWEEP_DELAY:
            continue
        if process_webhook(repo, hook, now, provider)["ok"]:
            done += 1
        else:
            failed += 1
    return {"processed": done, "failed": failed}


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
