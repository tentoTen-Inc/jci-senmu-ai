"""会議の出席者の記録と定足数の見張り（docs/meeting-bot-design.md §4・§9）。

- 入退室の Webhook ごとに参加者を記録し、会員に結び付ける（手で結び付けた表示名を先に見る）
- 定足数は入退室の記録から毎回数え直す（quorum.compute）。判定のきっかけは、入退室が届いたとき・
  5分おきの処理・管理画面「会議の進行」を開いている間（数秒おきに読み直す）
- 知らせは「欠けた」「戻った」をそれぞれ1回だけ。会議ごとの知らせの印を原子的に付けてから送る
"""
from __future__ import annotations

import hashlib
import threading
from datetime import datetime, timedelta

from ..models import (
    Event,
    MeetingBot,
    MeetingBotAlias,
    MeetingBotParticipant,
    MeetingBotStatus,
    Member,
    ParticipantMatch,
    PresenceEvent,
)
from ..repository import Repository
from ..sed_notice import notify_sed
from . import quorum as q
from .provider import BotEvent

#: ボットが会議を見始めてから知らせを出すまで。入った直後は、すでにいた参加者の入室が
#: 1件ずつ届く途中で、全員がそろう前に数えると「定足数に達していない」と誤って知らせてしまう
SETTLE = timedelta(seconds=60)

#: 会議ごとの処理の鍵（同じ会議の入退室が同時に届いても、参加者の記録を取りこぼさない）
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(event_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(event_id, threading.Lock())


def participant_doc_id(key: str) -> str:
    """参加者の文書 ID（Meet の固定 ID には「/」なども入るのでハッシュにする）。"""
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def _current_members(repo: Repository) -> list[Member]:
    return [m for m in repo.list_members() if m.is_current]


def _match(repo: Repository, members: list[Member], name: str, email: str | None
           ) -> tuple[str | None, ParticipantMatch]:
    key = q.name_key(name)
    alias = repo.get_meeting_bot_alias(key) if key else None
    if alias is not None:
        return alias.member_id, ParticipantMatch.alias
    return q.match_member(members, name, email)


# --------------------------------------------------------------------------- #
# 入退室の記録
# --------------------------------------------------------------------------- #
def record_participant_event(repo: Repository, bot: MeetingBot, ev: BotEvent,
                             now: datetime) -> bool:
    """業者の入退室を参加者に記録する。同じ入退室の再送なら False。"""
    info = ev.participant
    if info is None:
        return False
    setting = repo.get_settings().meeting_bot
    if q.name_key(info.name) and q.name_key(info.name) == q.name_key(setting.bot_name):
        return False  # ボット自身
    action = "join" if ev.kind == "participant_join" else "leave"
    pid = participant_doc_id(info.key)
    with _lock(bot.event_id):
        p = repo.get_meeting_bot_participant(bot.event_id, pid)
        if p is None:
            member_id, match = _match(repo, _current_members(repo), info.name, info.email)
            p = MeetingBotParticipant(event_id=bot.event_id, participant_id=pid, key=info.key,
                                      name=info.name, email=info.email, is_host=info.is_host,
                                      member_id=member_id, match=match, updated_at=now)
        elif info.name and info.name != p.name and p.match in (ParticipantMatch.none,
                                                                ParticipantMatch.surname):
            # 会議の途中で表示名を変えた。自動で推定した分だけ推定し直す
            p.name = info.name
            p.member_id, p.match = _match(repo, _current_members(repo), info.name, info.email)
        if info.platform_id not in p.platform_ids:
            p.platform_ids.append(info.platform_id)
        item = PresenceEvent(at=ev.at or now, action=action)
        if item in p.events:
            return False
        p.events.append(item)
        p.updated_at = now
        repo.save_meeting_bot_participant(p)
    return True


# --------------------------------------------------------------------------- #
# 定足数の判定と知らせ
# --------------------------------------------------------------------------- #
def _hhmm(dt: datetime) -> str:
    return f"{dt:%H:%M}"


def _send(repo: Repository, event_id: str, key: str, text: str, now: datetime) -> bool:
    if not repo.claim_meeting_bot_notice(event_id, key):
        return False
    if notify_sed(repo, text, now, kind="meeting_bot_quorum", urgent=True):
        return True
    repo.release_meeting_bot_notice(event_id, key)  # 送れなかった。次の判定で送り直す
    return False


def _notify(repo: Repository, bot: MeetingBot, event: Event, result: q.QuorumResult,
            members: list[Member], now: datetime) -> list[str]:
    snap = result.snapshot
    names = {m.member_id: m.name for m in members}
    sent: list[str] = []
    notices = repo.list_meeting_bot_notices(bot.event_id)
    count = f"出席 {snap.present}名／定足数 {snap.quorum}名"
    for lapse in snap.lapses:
        # 印は欠けた時刻で付ける（何番目かで付けると、後から届いた入室で前の欠けが消えたときに
        # ずれて、次の欠けを知らせそびれる）
        stamp = f"{lapse.start:%Y%m%d%H%M%S}"
        short, back = f"quorum_short_{stamp}", f"quorum_back_{stamp}"
        if lapse.end is None and short not in notices:
            if lapse.start == result.since:
                text = (f"【会議ボット】「{event.title}」は、開始時刻（{_hhmm(lapse.start)}）"
                        f"の時点で定足数に達していません（{count}）。")
            else:
                who = names.get(lapse.left_member_id or "", "")
                cause = f"。{who}さんが {_hhmm(lapse.start)} に退出" if who else ""
                text = (f"【会議ボット】「{event.title}」で定足数を欠きました（{count}{cause}）。"
                        "議長に休憩の判断をお願いします。")
            if _send(repo, bot.event_id, short, text, now):
                sent.append(short)
        elif lapse.end is not None and short in notices and back not in notices:
            text = (f"【会議ボット】「{event.title}」で定足数を満たしました（{count}。"
                    f"{_hhmm(lapse.start)}〜{_hhmm(lapse.end)} は欠けていました）。")
            if _send(repo, bot.event_id, back, text, now):
                sent.append(back)
    # 参加者を会員に結び付け直した・遅れて入室が届いたなどで、知らせた欠けが無かったことになった。
    # 「欠けました」のままにしないよう、満たしていることを知らせる
    if snap.met:
        stamps = {f"{lapse.start:%Y%m%d%H%M%S}" for lapse in snap.lapses}
        for key in sorted(notices):
            stamp = key.removeprefix("quorum_short_")
            if key.startswith("quorum_short_") and stamp not in stamps \
                    and f"quorum_back_{stamp}" not in notices:
                text = (f"【会議ボット】「{event.title}」は定足数を満たしています（{count}。"
                        "出席者の結び付けを直した結果です）。")
                if _send(repo, bot.event_id, f"quorum_back_{stamp}", text, now):
                    sent.append(f"quorum_back_{stamp}")
    return sent


def evaluate(repo: Repository, bot: MeetingBot, now: datetime, *,
             notify: bool = True) -> q.QuorumResult | None:
    """定足数を数え直し、結果をボットに記録する。参加中なら欠けた・戻ったを専務に知らせる。

    定足数を見張らない会議（URL で入れたボット・設定の種類でない会議）は None。
    """
    if bot.adhoc:
        return None
    event = repo.get_event(bot.event_id)
    setting = repo.get_settings().meeting_bot
    if event is None or not q.watches_quorum(event, setting):
        return None
    with _lock(bot.event_id):
        participants = repo.list_meeting_bot_participants(bot.event_id)
        members = repo.list_members()
        observed = bot.joined_at or min((e.at for p in participants for e in p.events),
                                        default=None)
        until = bot.left_at if bot.status in (MeetingBotStatus.left,
                                              MeetingBotStatus.failed,
                                              MeetingBotStatus.cancelled) else None
        result = q.compute(event=event, members=members, participants=participants,
                           setting=setting, observed_from=observed, until=until, now=now)
        old = bot.quorum.model_dump(exclude={"computed_at"}) if bot.quorum else None
        if old != result.snapshot.model_dump(exclude={"computed_at"}):
            repo.save_meeting_bot_quorum(bot.event_id, result.snapshot)
            bot.quorum = result.snapshot
    # ボットが入った直後は、それまでにいた参加者の入室が1件ずつ届く途中なので知らせない
    settled = observed is not None and now - observed >= SETTLE
    if notify and settled and bot.status == MeetingBotStatus.in_call and result.since is not None:
        _notify(repo, bot, event, result, members, now)
    return result


def watch(repo: Repository, now: datetime) -> dict:
    """参加中のボットの定足数を数え直す（1分おき・5分おきの処理から呼ぶ）。

    退出した人は、猶予の秒数が過ぎるまで出席として数える。その後に入退室の知らせは来ないので、
    欠けたことには定期の処理で気づく。
    """
    checked = 0
    for bot in repo.list_meeting_bots_by_status(MeetingBotStatus.in_call.value):
        if evaluate(repo, bot, now) is not None:
            checked += 1
    return {"quorum_checked": checked}


# --------------------------------------------------------------------------- #
# 管理画面からの操作（§4.2: 会員を選ぶ・会館の出席者）
# --------------------------------------------------------------------------- #
class PresenceError(Exception):
    """管理画面の操作の誤り（見つからない・できない）。"""


def _bot(repo: Repository, event_id: str) -> MeetingBot:
    bot = repo.get_meeting_bot(event_id)
    if bot is None:
        raise PresenceError("この会議のボットがありません")
    return bot


def assign_member(repo: Repository, event_id: str, participant_id: str,
                  member_id: str | None, *, actor: str | None, now: datetime
                  ) -> MeetingBotParticipant:
    """参加者を会員に結び付ける（None は「会員ではない」）。表示名を覚え、次の会議から自動に。"""
    bot = _bot(repo, event_id)
    if member_id is not None and repo.get_member(member_id) is None:
        raise PresenceError("会員が見つかりません")
    with _lock(event_id):
        p = repo.get_meeting_bot_participant(event_id, participant_id)
        if p is None:
            raise PresenceError("参加者が見つかりません")
        p.member_id, p.match, p.updated_at = member_id, ParticipantMatch.manual, now
        repo.save_meeting_bot_participant(p)
        key = q.name_key(p.name)
        if not p.room and key:
            repo.save_meeting_bot_alias(MeetingBotAlias(
                name_key=key, display_name=p.name, member_id=member_id, updated_at=now,
                updated_by=actor))
            # 同じ表示名でまだ分からない参加者（入り直しなど）にも当てる
            for other in repo.list_meeting_bot_participants(event_id):
                if (other.participant_id != p.participant_id
                        and other.match == ParticipantMatch.none
                        and q.name_key(other.name) == key):
                    other.member_id, other.match, other.updated_at = (
                        member_id, ParticipantMatch.alias, now)
                    repo.save_meeting_bot_participant(other)
    evaluate(repo, repo.get_meeting_bot(event_id) or bot, now)
    return p


def add_room_attendee(repo: Repository, event_id: str, member_id: str, at: datetime,
                      now: datetime) -> MeetingBotParticipant:
    """会館の出席者を加える（Meet に入っていない人。§4.2）。退出していた人なら再入室。"""
    bot = _bot(repo, event_id)
    member = repo.get_member(member_id)
    if member is None:
        raise PresenceError("会員が見つかりません")
    key = f"room:{member_id}"
    pid = participant_doc_id(key)
    with _lock(event_id):
        p = repo.get_meeting_bot_participant(event_id, pid) or MeetingBotParticipant(
            event_id=event_id, participant_id=pid, key=key, name=member.name,
            member_id=member_id, match=ParticipantMatch.manual, room=True, updated_at=now)
        spans = q.participant_spans(p)
        if not spans or spans[-1][1] is not None:
            p.events.append(PresenceEvent(at=at, action="join"))
        p.updated_at = now
        repo.save_meeting_bot_participant(p)
    evaluate(repo, bot, now)
    return p


def room_attendee_leave(repo: Repository, event_id: str, participant_id: str, at: datetime,
                        now: datetime) -> MeetingBotParticipant:
    """会館の出席者の退出を記録する。"""
    bot = _bot(repo, event_id)
    with _lock(event_id):
        p = repo.get_meeting_bot_participant(event_id, participant_id)
        if p is None or not p.room:
            raise PresenceError("会館の出席者が見つかりません")
        spans = q.participant_spans(p)
        if spans and spans[-1][1] is None:
            p.events.append(PresenceEvent(at=max(at, spans[-1][0]), action="leave"))
            p.updated_at = now
            repo.save_meeting_bot_participant(p)
    evaluate(repo, bot, now)
    return p


def remove_room_attendee(repo: Repository, event_id: str, participant_id: str,
                         now: datetime) -> None:
    """間違えて加えた会館の出席者を消す。"""
    bot = _bot(repo, event_id)
    with _lock(event_id):
        p = repo.get_meeting_bot_participant(event_id, participant_id)
        if p is None or not p.room:
            raise PresenceError("会館の出席者が見つかりません")
        repo.delete_meeting_bot_participant(event_id, participant_id)
    evaluate(repo, bot, now)


# --------------------------------------------------------------------------- #
# 管理画面「会議の進行」に出すもの（§9）
# --------------------------------------------------------------------------- #
def _state(intervals: list[q.Interval]) -> tuple[str, datetime | None]:
    """present（いる）/ left（退出した）/ absent（まだ来ていない）と、その時刻。"""
    if not intervals:
        return "absent", None
    start, end = intervals[-1]
    return ("present", start) if end is None else ("left", end)


def live_view(repo: Repository, event_id: str, now: datetime) -> dict:
    """出席者・定足数（会議中は開いている間に数秒おきに読む。判定と知らせもここで進む）。"""
    bot = _bot(repo, event_id)
    setting = repo.get_settings().meeting_bot
    event = repo.get_event(event_id)
    result = evaluate(repo, bot, now)
    bot = repo.get_meeting_bot(event_id) or bot
    participants = repo.list_meeting_bot_participants(event_id)
    members = _current_members(repo)
    by_id = {m.member_id: m for m in members}
    voting = q.voting_members(members, setting)
    voting_ids = {m.member_id for m in voting}
    grace = timedelta(seconds=max(0, setting.absence_grace_seconds))
    horizon = bot.left_at if bot.left_at and not bot.active else now
    intervals = q.member_intervals(participants, grace, horizon)

    def role_of(m: Member) -> str | None:
        roles = q.member_roles(m)
        return next((r for r in roles if r in setting.quorum_roles), roles[0] if roles else None)

    voting_rows = []
    for m in voting:
        state, since = _state(intervals.get(m.member_id, []))
        voting_rows.append({"member_id": m.member_id, "name": m.name, "role": role_of(m),
                            "state": state, "since": since.isoformat() if since else None,
                            "room": any(p.room and p.member_id == m.member_id
                                        for p in participants)})
    order = {"present": 0, "left": 1, "absent": 2}
    voting_rows.sort(key=lambda r: order[r["state"]])

    rows = []
    for p in participants:
        spans = q.merge_spans(q.participant_spans(p), grace, horizon)
        state, since = _state(spans)
        member = by_id.get(p.member_id or "")
        rows.append({
            "participant_id": p.participant_id, "name": p.name, "room": p.room,
            "is_host": p.is_host, "member_id": p.member_id,
            "member_name": member.name if member else None,
            "member_role": role_of(member) if member else None,
            "voting": p.member_id in voting_ids, "match": p.match.value,
            "state": state, "since": since.isoformat() if since else None,
            "first_joined": spans[0][0].isoformat() if spans else None,
        })
    # 会員を選んでほしい人を先に、次に理事、その他
    rows.sort(key=lambda r: (r["room"], r["match"] != "none" or r["member_id"] is not None,
                             order[r["state"]], not r["voting"], r["name"]))

    return {
        "event": ({"event_id": event.event_id, "title": event.title, "type": str(event.type),
                   "start": event.datetime_start.isoformat(),
                   "end": event.datetime_end.isoformat() if event.datetime_end else None}
                  if event else None),
        "quorum": result.snapshot.model_dump(mode="json") if result else None,
        "quorum_since": result.since.isoformat() if result and result.since else None,
        "watches_quorum": result is not None,
        "grace_seconds": setting.absence_grace_seconds,
        "voting": voting_rows,
        "participants": rows,
        "members": [{"member_id": m.member_id, "name": m.name, "kana": m.kana,
                     "role": role_of(m), "voting": m.member_id in voting_ids}
                    for m in sorted(members, key=lambda m: (m.member_id not in voting_ids,
                                                            m.kana or m.name))],
    }
