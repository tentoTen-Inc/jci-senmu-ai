"""会議の進行表と時間の見張り（docs/meeting-bot-design.md §5）。

- 進行表は、議案台帳でその会議に上程される議案から下書きし、管理画面で直して保存する。
  保存した会議だけを見張る（下書きのままでは知らせない）
- いまの議題は、専務が「会議の進行」画面の［次の議題へ］で確定する。
  一度も確定していなければ、進行表の予定時刻（会議の開始から持ち時間を積んだ時刻）で推し量る。
  確定した議題は、次を押すまで続いているとみなす。持ち時間を超えたら知らせる（押し忘れの合図にもなる）
- 会議中の文字起こしは使わない（Recall の日本語は会議中だと3〜10分遅れて届き、
  議題の推定に間に合わない）
- 知らせは議題ごとに「残り N 分」と「超過」を1回ずつ。会議ボットの知らせの印（原子的）で
  二重に出さない
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..meeting_package import proposals_for
from ..models import (
    AgendaStart,
    Event,
    EventStatus,
    MeetingAgenda,
    MeetingAgendaItem,
    MeetingBotSetting,
    MeetingBotStatus,
)
from ..repository import Repository
from ..sed_notice import notify_sed

#: 知らせの期限。処理が止まっていた間の知らせを、後からまとめて出さない
LATE = timedelta(minutes=10)
#: 進行表の予定の終わりから、これだけ過ぎたら見張りをやめる（［進行を終える］の押し忘れ）
WATCH_AFTER = timedelta(hours=2)
#: 見張る会議の範囲（開始からこの時間のうち）。毎分の処理で全部の進行表を読まないため
WATCH_WINDOW = timedelta(hours=12)
MAX_ITEMS = 50
MAX_MINUTES = 240

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(event_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(event_id, threading.Lock())


class AgendaError(Exception):
    """管理画面の操作の誤り。conflict は画面が古い（ほかの人・別の画面が先に進めた）。"""

    def __init__(self, message: str, *, conflict: bool = False, not_found: bool = False) -> None:
        super().__init__(message)
        self.conflict = conflict
        self.not_found = not_found


def new_item_id() -> str:
    return uuid.uuid4().hex[:12]


# --------------------------------------------------------------------------- #
# 下書き（§5.1）
# --------------------------------------------------------------------------- #
def draft_items(repo: Repository, event: Event,
                setting: MeetingBotSetting) -> list[MeetingAgendaItem]:
    """議案台帳から進行表を下書きする（決まった議題 → 議案（番号の順）→ 決まった議題）。"""
    items = [MeetingAgendaItem(item_id=new_item_id(), title=p.title, minutes=p.minutes)
             for p in setting.agenda_opening]
    for i, p in enumerate(proposals_for(repo, event), start=1):
        no = p.number or f"第{i}号議案"
        items.append(MeetingAgendaItem(
            item_id=new_item_id(), title=f"{no} {p.title}",
            minutes=setting.agenda_proposal_minutes,
            presenter_member_id=p.owner_member_id, proposal_id=p.proposal_id))
    items += [MeetingAgendaItem(item_id=new_item_id(), title=p.title, minutes=p.minutes)
              for p in setting.agenda_closing]
    return items


# --------------------------------------------------------------------------- #
# 議題の進み（§5.2。純粋な計算）
# --------------------------------------------------------------------------- #
@dataclass
class Row:
    item: MeetingAgendaItem
    #: 始まった時刻（確定）または始まる・始まった予定の時刻（推定）。飛ばした議題は None
    start: datetime | None = None
    #: 持ち時間の終わり（start + 持ち時間）
    end: datetime | None = None
    #: 実際に終わった時刻（次の議題を確定した時刻）
    actual_end: datetime | None = None
    confirmed: bool = False
    #: done（終わった）/ current（いま）/ upcoming（これから）/ skipped（確定せずに飛ばした）
    state: str = "upcoming"


@dataclass
class Timeline:
    rows: list[Row]
    #: いまの議題の位置。始まる前・終わった後・議題が無いときは None
    current: int | None
    #: confirmed（確定した議題で進めている）/ estimated（予定時刻で推し量っている）/
    #: before（開始前）/ ended（進行を終えた）/ empty（議題が無い）
    mode: str
    #: 進行表の終わりの見込み（確定した議題の後は、いま以降に持ち時間を積んだ時刻）
    planned_end: datetime | None


def timeline(agenda: MeetingAgenda, event_start: datetime, now: datetime) -> Timeline:
    items = agenda.items
    rows = [Row(item=it) for it in items]
    if not items:
        return Timeline(rows=rows, current=None, mode="empty", planned_end=None)
    index = {it.item_id: i for i, it in enumerate(items)}
    log = [s for s in agenda.starts if s.item_id in index]

    if not log:
        t = event_start
        for r in rows:
            r.start, r.end = t, t + timedelta(minutes=r.item.minutes)
            t = r.end
        planned_end = rows[-1].end
        if agenda.ended_at is not None:
            for r in rows:
                if r.start is not None and r.start <= agenda.ended_at:
                    r.state = "done"
            return Timeline(rows=rows, current=None, mode="ended", planned_end=planned_end)
        if now < event_start:
            return Timeline(rows=rows, current=None, mode="before", planned_end=planned_end)
        current = max(i for i, r in enumerate(rows) if r.start is not None and r.start <= now)
        for i, r in enumerate(rows):
            r.state = "done" if i < current else "current" if i == current else "upcoming"
        return Timeline(rows=rows, current=current, mode="estimated", planned_end=planned_end)

    # 確定した始まり。同じ議題に戻ったときは最後の記録を使い、終わりは次の記録の時刻
    for j, s in enumerate(log):
        r = rows[index[s.item_id]]
        r.start, r.confirmed = s.at, True
        r.end = s.at + timedelta(minutes=r.item.minutes)
        r.actual_end = log[j + 1].at if j + 1 < len(log) else None
        r.state = "done"
    k = index[log[-1].item_id]
    for i, r in enumerate(rows):
        if not r.confirmed:
            r.state = "skipped" if i < k else "upcoming"
    cur = rows[k]
    t = max(now, cur.end or now)
    for r in rows[k + 1:]:
        if not r.confirmed:
            r.start, r.end = t, t + timedelta(minutes=r.item.minutes)
            t = r.end
    planned_end = t
    if agenda.ended_at is not None:
        cur.actual_end = agenda.ended_at
        return Timeline(rows=rows, current=None, mode="ended", planned_end=planned_end)
    cur.state = "current"
    return Timeline(rows=rows, current=k, mode="confirmed", planned_end=planned_end)


# --------------------------------------------------------------------------- #
# 知らせ
# --------------------------------------------------------------------------- #
def _hhmm(dt: datetime) -> str:
    return f"{dt:%H:%M}"


def _label(row: Row, names: dict[str, str]) -> str:
    who = names.get(row.item.presenter_member_id or "")
    return f"{row.item.title}（{who}さん）" if who else row.item.title


def due_notices(tl: Timeline, event: Event, setting: MeetingBotSetting, names: dict[str, str],
                now: datetime) -> list[tuple[str, str]]:
    """いま出すべき知らせ（印のキー, 文面）。出した・出さないの判定は呼び出し側（印）で行う。"""
    if tl.current is None:
        return []
    r = tl.rows[tl.current]
    if r.start is None or r.end is None:
        return []
    out: list[tuple[str, str]] = []
    warn = max(0, setting.agenda_warn_minutes)
    stamp = f"{r.item.item_id}_{r.start:%Y%m%d%H%M%S}"
    head = f"【会議の進行】「{event.title}」"
    label = _label(r, names)
    warn_due = (warn > 0 and r.item.minutes > warn
                and r.end - timedelta(minutes=warn) <= now < r.end)
    over_due = r.end <= now < r.end + LATE
    if tl.mode == "confirmed":
        if warn_due:
            out.append((f"agenda_warn_{stamp}",
                        f"{head}{label}の持ち時間は残り{warn}分です（{_hhmm(r.end)}まで）。"))
        if over_due:
            out.append((f"agenda_over_{stamp}",
                        f"{head}{label}の持ち時間（{r.item.minutes}分、{_hhmm(r.end)}まで）を"
                        "過ぎました。次の議題に進んでいたら、「会議の進行」画面で"
                        "［次の議題へ］を押してください。"))
    elif tl.mode == "estimated":
        if warn_due:
            out.append((f"agenda_warn_{stamp}",
                        f"{head}進行表の予定では、{label}の残りが{warn}分です"
                        f"（{_hhmm(r.end)}まで）。「会議の進行」画面で［次の議題へ］を押すと、"
                        "押した時刻から数えます。"))
        if over_due and tl.current == len(tl.rows) - 1:
            out.append((f"agenda_over_{stamp}",
                        f"{head}進行表の予定の終了時刻（{_hhmm(r.end)}）を過ぎました。"))
    return out


def _send(repo: Repository, event_id: str, key: str, text: str, now: datetime) -> bool:
    if not repo.claim_meeting_bot_notice(event_id, key):
        return False
    if notify_sed(repo, text, now, kind="meeting_bot_agenda", urgent=True):
        return True
    repo.release_meeting_bot_notice(event_id, key)  # 送れなかった。次の判定で送り直す
    return False


def _meeting_over(repo: Repository, event: Event, agenda: MeetingAgenda, tl: Timeline,
                  now: datetime) -> bool:
    """会議が終わった（見張りをやめる）か。"""
    if agenda.ended_at is not None or event.status == EventStatus.cancelled:
        return True
    bot = repo.get_meeting_bot(event.event_id)
    if bot is not None and bot.status == MeetingBotStatus.left and bot.left_at \
            and bot.left_at <= now:
        return True  # ボットが会議の終わりを見届けた
    return tl.planned_end is not None and now > tl.planned_end + WATCH_AFTER


def evaluate(repo: Repository, event: Event, agenda: MeetingAgenda, now: datetime) -> list[str]:
    """いまの議題の持ち時間を見て、知らせるべきことを専務に知らせる。送った印のキーを返す。"""
    tl = timeline(agenda, event.datetime_start, now)
    if _meeting_over(repo, event, agenda, tl, now):
        return []
    setting = repo.get_settings().meeting_bot
    names = {m.member_id: m.name for m in repo.list_members()}
    return [key for key, text in due_notices(tl, event, setting, names, now)
            if _send(repo, event.event_id, key, text, now)]


def watch(repo: Repository, now: datetime) -> dict:
    """進行表を保存した会議の持ち時間を見張る（1分おき・5分おきの処理から呼ぶ）。"""
    checked = sent = 0
    for event in repo.list_events():
        if event.status == EventStatus.cancelled:
            continue
        if not (event.datetime_start - timedelta(minutes=5) <= now
                <= event.datetime_start + WATCH_WINDOW):
            continue
        agenda = repo.get_meeting_agenda(event.event_id)
        if agenda is None or not agenda.items:
            continue
        checked += 1
        sent += len(evaluate(repo, event, agenda, now))
    return {"agenda_checked": checked, "agenda_sent": sent}


# --------------------------------------------------------------------------- #
# 管理画面からの操作
# --------------------------------------------------------------------------- #
def _event(repo: Repository, event_id: str) -> Event:
    event = repo.get_event(event_id)
    if event is None:
        raise AgendaError("会議が見つかりません", not_found=True)
    return event


def _saved(repo: Repository, event_id: str) -> MeetingAgenda:
    agenda = repo.get_meeting_agenda(event_id)
    if agenda is None or not agenda.items:
        raise AgendaError("先に進行表を保存してください")
    return agenda


def save_items(repo: Repository, event_id: str, items: list[dict], *, actor: str | None,
               now: datetime) -> MeetingAgenda:
    """進行表を保存する。消した議題の確定の記録は捨てる（残した議題の記録はそのまま）。"""
    _event(repo, event_id)
    if len(items) > MAX_ITEMS:
        raise AgendaError(f"議題は{MAX_ITEMS}件までにしてください")
    cleaned: list[MeetingAgendaItem] = []
    seen: set[str] = set()
    for raw in items:
        title = str(raw.get("title") or "").strip()
        if not title:
            raise AgendaError("題名が空の議題があります")
        try:
            minutes = int(raw.get("minutes") or 0)
        except (TypeError, ValueError) as e:
            raise AgendaError(f"「{title}」の持ち時間は分の数で入れてください") from e
        if not 1 <= minutes <= MAX_MINUTES:
            raise AgendaError(f"「{title}」の持ち時間は1〜{MAX_MINUTES}分にしてください")
        item_id = str(raw.get("item_id") or "")
        if not item_id or item_id in seen:
            item_id = new_item_id()
        seen.add(item_id)
        cleaned.append(MeetingAgendaItem(
            item_id=item_id, title=title[:200], minutes=minutes,
            presenter_member_id=raw.get("presenter_member_id") or None,
            proposal_id=raw.get("proposal_id") or None))
    with _lock(event_id):
        agenda = repo.get_meeting_agenda(event_id) or MeetingAgenda(event_id=event_id,
                                                                    updated_at=now)
        agenda.items = cleaned
        agenda.starts = [s for s in agenda.starts if s.item_id in seen]
        agenda.updated_at, agenda.updated_by = now, actor
        repo.save_meeting_agenda(agenda)
    return agenda


def advance(repo: Repository, event_id: str, expected_item_id: str | None, *,
            actor: str | None, now: datetime) -> MeetingAgenda:
    """［次の議題へ］。いまの議題の次を、いま始まったと確定する。最後の議題なら進行を終える。

    expected_item_id は画面に出ていた「いまの議題」（開始前なら None）。違えば画面が古いので断る
    （二度押し・別の画面で先に進めたときに、議題を2つ飛ばさない）。
    """
    event = _event(repo, event_id)
    with _lock(event_id):
        agenda = _saved(repo, event_id)
        tl = timeline(agenda, event.datetime_start, now)
        if tl.mode == "ended":
            raise AgendaError("進行はもう終えています（［戻す］で取り消せます）")
        current_id = agenda.items[tl.current].item_id if tl.current is not None else None
        if current_id != expected_item_id:
            raise AgendaError("議題がほかの画面で進んでいます。読み直してください", conflict=True)
        nxt = 0 if tl.current is None else tl.current + 1
        if nxt >= len(agenda.items):
            agenda.ended_at = now
        else:
            agenda.starts.append(AgendaStart(item_id=agenda.items[nxt].item_id, at=now,
                                             by=actor))
        agenda.updated_at, agenda.updated_by = now, actor
        repo.save_meeting_agenda(agenda)
    return agenda


def jump(repo: Repository, event_id: str, item_id: str, *, actor: str | None,
         now: datetime) -> MeetingAgenda:
    """選んだ議題を、いま始まったと確定する（推定がずれていた・順番を変えたとき）。"""
    _event(repo, event_id)
    with _lock(event_id):
        agenda = _saved(repo, event_id)
        if item_id not in {it.item_id for it in agenda.items}:
            raise AgendaError("議題が見つかりません", not_found=True)
        agenda.starts.append(AgendaStart(item_id=item_id, at=now, by=actor))
        agenda.ended_at = None
        agenda.updated_at, agenda.updated_by = now, actor
        repo.save_meeting_agenda(agenda)
    return agenda


def undo(repo: Repository, event_id: str, *, actor: str | None,
         now: datetime) -> MeetingAgenda:
    """直前の確定を取り消す（押し間違い）。進行を終えていたら、まずそれを取り消す。"""
    _event(repo, event_id)
    with _lock(event_id):
        agenda = _saved(repo, event_id)
        if agenda.ended_at is not None:
            agenda.ended_at = None
        elif agenda.starts:
            agenda.starts.pop()
        else:
            raise AgendaError("取り消す操作がありません")
        agenda.updated_at, agenda.updated_by = now, actor
        repo.save_meeting_agenda(agenda)
    return agenda


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _item_json(it: MeetingAgendaItem) -> dict:
    return it.model_dump(mode="json")


def view(repo: Repository, event_id: str, now: datetime) -> dict:
    """「会議の進行」画面の進行表。保存した進行表があれば、開いている間に知らせも進める。"""
    event = _event(repo, event_id)
    setting = repo.get_settings().meeting_bot
    draft = draft_items(repo, event, setting)
    agenda = repo.get_meeting_agenda(event_id)
    saved = agenda is not None and bool(agenda.items)
    if saved:
        evaluate(repo, event, agenda, now)
    else:
        agenda = MeetingAgenda(event_id=event_id, items=draft, updated_at=now)
    tl = timeline(agenda, event.datetime_start, now)
    members = [m for m in repo.list_members() if m.is_current]
    names = {m.member_id: m.name for m in repo.list_members()}
    rows = [{
        **_item_json(r.item),
        "presenter_name": names.get(r.item.presenter_member_id or ""),
        "start": _iso(r.start), "end": _iso(r.end), "actual_end": _iso(r.actual_end),
        "confirmed": r.confirmed, "state": r.state,
    } for r in tl.rows]
    current = tl.rows[tl.current] if tl.current is not None else None
    return {
        "saved": saved,
        "event": {"event_id": event.event_id, "title": event.title, "type": str(event.type),
                  "start": event.datetime_start.isoformat(),
                  "end": _iso(event.datetime_end)},
        "mode": tl.mode,
        "current_item_id": current.item.item_id if current else None,
        "ended_at": _iso(agenda.ended_at),
        "planned_end": _iso(tl.planned_end),
        "total_minutes": sum(it.minutes for it in agenda.items),
        "warn_minutes": setting.agenda_warn_minutes,
        "rows": rows,
        "draft": [_item_json(it) for it in draft],
        "updated_at": _iso(agenda.updated_at) if saved else None,
        "members": [{"member_id": m.member_id, "name": m.name}
                    for m in sorted(members, key=lambda m: m.kana or m.name)],
    }
