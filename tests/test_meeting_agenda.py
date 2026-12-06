"""会議ボット M-3: 進行表と時間の見張り（docs/meeting-bot-design.md §5）。

いまの議題は［次の議題へ］で確定し、確定していなければ進行表の予定時刻で推し量る。
知らせ（残り N 分・超過）が1回だけ出ること、二度押しで議題を飛ばさないことを確かめる。
現在時刻は引数で渡す。
"""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import main
from app.deps import set_repo
from app.meeting_bot import agenda as ag
from app.models import (
    AgendaPreset,
    Event,
    EventStatus,
    EventType,
    MeetingAgenda,
    MeetingAgendaItem,
    MeetingBot,
    MeetingBotSetting,
    MeetingBotStatus,
    Member,
    Proposal,
    QuietHours,
    Settings,
)
from app.repository import InMemoryRepository
from tests.conftest import ADMIN_AUTH

START = datetime(2026, 12, 8, 19, 0)
MEET = "https://meet.google.com/abc-defg-hij"


def at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


@pytest.fixture
def repo():
    r = InMemoryRepository()
    r.save_settings(Settings(quiet_hours=QuietHours(start="00:00", end="00:00"),
                             meeting_bot=MeetingBotSetting(enabled=True)))
    r.upsert_member(Member(member_id="sed", name="服部 健二", officer_role="専務理事",
                           line_user_id="Used"))
    r.upsert_member(Member(member_id="m5", name="難波 優子"))
    r.upsert_member(Member(member_id="m6", name="大野 亮"))
    r.upsert_event(Event(event_id="e1", type=EventType.理事会, title="第1回理事会",
                         datetime_start=START, meet_url=MEET, status=EventStatus.open))
    set_repo(r)
    yield r
    set_repo(None)


@pytest.fixture
def sent(monkeypatch):
    out = []

    def fake_notify(repo, text, now, kind, urgent=False):
        out.append((text, urgent, kind))
        return True
    monkeypatch.setattr(ag, "notify_sed", fake_notify)
    return out


def _save(repo, items: list[tuple[str, int]], presenters: dict[int, str] | None = None):
    presenters = presenters or {}
    return ag.save_items(repo, "e1", [
        {"item_id": f"i{n}", "title": t, "minutes": m, "presenter_member_id": presenters.get(n)}
        for n, (t, m) in enumerate(items)], actor="sed", now=at(-60))


THREE = [("開会", 5), ("第1号議案 新年会の件", 10), ("閉会", 5)]


# --- 下書き ---------------------------------------------------------------------
def test_draft_from_ledger_puts_proposals_between_opening_and_closing(repo):
    repo.save_settings(Settings(meeting_bot=MeetingBotSetting(
        agenda_proposal_minutes=15,
        agenda_opening=[AgendaPreset(title="開会・理事長挨拶", minutes=5)],
        agenda_closing=[AgendaPreset(title="その他", minutes=5),
                        AgendaPreset(title="閉会", minutes=3)])))
    repo.upsert_proposal(Proposal(proposal_id="p2", title="例会の件", number="第2号議案",
                                  event_id="e1", owner_member_id="m6"))
    repo.upsert_proposal(Proposal(proposal_id="p1", title="新年会の件", number="第1号議案",
                                  event_id="e1", owner_member_id="m5"))
    repo.upsert_proposal(Proposal(proposal_id="p3", title="ほかの会議", event_id="other"))
    repo.upsert_proposal(Proposal(proposal_id="p4", title="閉じた議案", event_id="e1",
                                  status="closed"))
    items = ag.draft_items(repo, repo.get_event("e1"), repo.get_settings().meeting_bot)
    assert [(i.title, i.minutes) for i in items] == [
        ("開会・理事長挨拶", 5), ("第1号議案 新年会の件", 15), ("第2号議案 例会の件", 15),
        ("その他", 5), ("閉会", 3)]
    assert items[1].presenter_member_id == "m5" and items[1].proposal_id == "p1"


def test_unsaved_agenda_shows_draft_and_never_notifies(repo, sent):
    view = ag.view(repo, "e1", at(19))  # 下書きのまま。開会（5分）の残り…でも知らせない
    assert view["saved"] is False and [r["title"] for r in view["rows"]] == ["開会", "閉会"]
    assert ag.watch(repo, at(4))["agenda_checked"] == 0
    assert sent == []


# --- 議題の進み -------------------------------------------------------------------
def test_without_pressing_the_schedule_decides_the_current_item(repo):
    agenda = _save(repo, THREE)
    tl = ag.timeline(agenda, START, at(-1))
    assert tl.mode == "before" and tl.current is None
    tl = ag.timeline(agenda, START, at(7))
    assert tl.mode == "estimated" and tl.current == 1
    assert [r.state for r in tl.rows] == ["done", "current", "upcoming"]
    assert tl.rows[1].start == at(5) and tl.rows[1].end == at(15) and tl.planned_end == at(20)
    # 予定を過ぎても最後の議題のまま（超過）
    assert ag.timeline(agenda, START, at(40)).current == 2


def test_pressed_item_continues_until_next_press_and_later_items_shift(repo):
    _save(repo, THREE)
    # 予定では 19:05 から第1号議案（推定）。開会が3分延び、19:08 に「第1号議案が始まった」
    assert ag.timeline(repo.get_meeting_agenda("e1"), START, at(8)).current == 1
    ag.jump(repo, "e1", "i1", actor="sed", now=at(8))
    tl = ag.timeline(repo.get_meeting_agenda("e1"), START, at(30))
    assert tl.mode == "confirmed" and tl.current == 1
    assert tl.rows[1].start == at(8) and tl.rows[1].end == at(18)
    assert tl.rows[1].confirmed and not tl.rows[0].confirmed and tl.rows[0].state == "skipped"
    # 閉会の見込みは、いま（30分）から積む
    assert tl.rows[2].start == at(30) and tl.planned_end == at(35)


def test_double_press_does_not_skip_an_item(repo):
    _save(repo, THREE)
    ag.jump(repo, "e1", "i1", actor="sed", now=at(5))
    ag.advance(repo, "e1", "i1", actor="sed", now=at(15))
    with pytest.raises(ag.AgendaError) as e:
        ag.advance(repo, "e1", "i1", actor="sed", now=at(15.1))  # 古い画面からの二度目
    assert e.value.conflict
    assert [s.item_id for s in repo.get_meeting_agenda("e1").starts] == ["i1", "i2"]


def test_advance_in_estimated_mode_goes_after_the_estimated_item(repo):
    _save(repo, THREE)
    ag.advance(repo, "e1", "i1", actor="sed", now=at(14))  # 推定の第1号議案の次 → 閉会
    assert [s.item_id for s in repo.get_meeting_agenda("e1").starts] == ["i2"]


def test_advance_before_start_starts_first_item_and_last_item_ends(repo):
    _save(repo, THREE)
    ag.advance(repo, "e1", None, actor="sed", now=at(-2))  # 早めに始めた
    ag.advance(repo, "e1", "i0", actor="sed", now=at(4))
    ag.advance(repo, "e1", "i1", actor="sed", now=at(16))
    ag.advance(repo, "e1", "i2", actor="sed", now=at(19))  # 最後 → 進行を終える
    agenda = repo.get_meeting_agenda("e1")
    assert agenda.ended_at == at(19)
    tl = ag.timeline(agenda, START, at(25))
    assert tl.mode == "ended" and tl.current is None
    assert tl.rows[1].actual_end == at(16) and tl.rows[2].actual_end == at(19)
    with pytest.raises(ag.AgendaError):
        ag.advance(repo, "e1", None, actor="sed", now=at(26))
    ag.undo(repo, "e1", actor="sed", now=at(26))  # 終えたのを取り消す
    assert ag.timeline(repo.get_meeting_agenda("e1"), START, at(26)).current == 2


def test_jump_and_undo(repo):
    _save(repo, THREE)
    ag.jump(repo, "e1", "i2", actor="sed", now=at(3))
    ag.jump(repo, "e1", "i1", actor="sed", now=at(4))  # 閉会を押し間違えた → 第1号議案
    tl = ag.timeline(repo.get_meeting_agenda("e1"), START, at(5))
    assert tl.current == 1 and tl.rows[2].state == "done" and tl.rows[2].actual_end == at(4)
    ag.undo(repo, "e1", actor="sed", now=at(5))
    assert ag.timeline(repo.get_meeting_agenda("e1"), START, at(5)).current == 2
    with pytest.raises(ag.AgendaError) as e:
        ag.jump(repo, "e1", "nope", actor="sed", now=at(5))
    assert e.value.not_found


def test_saving_keeps_records_of_items_that_remain(repo):
    _save(repo, THREE)
    ag.jump(repo, "e1", "i1", actor="sed", now=at(5))
    agenda = ag.save_items(repo, "e1", [
        {"item_id": "i0", "title": "開会", "minutes": 5},
        {"item_id": "i1", "title": "第1号議案 新年会の件", "minutes": 20},
        {"title": "第2号議案（追加）", "minutes": 10}], actor="sed", now=at(6))
    assert [s.item_id for s in agenda.starts] == ["i1"]
    assert agenda.items[2].item_id not in {"i0", "i1", "i2", ""}
    agenda = ag.save_items(repo, "e1", [{"item_id": "i0", "title": "開会", "minutes": 5}],
                           actor="sed", now=at(7))
    assert agenda.starts == []


@pytest.mark.parametrize("items,msg", [
    ([{"title": " ", "minutes": 5}], "題名"),
    ([{"title": "開会", "minutes": 0}], "1〜240分"),
    ([{"title": "開会", "minutes": "abc"}], "分の数"),
])
def test_save_rejects_bad_items(repo, items, msg):
    with pytest.raises(ag.AgendaError, match=msg):
        ag.save_items(repo, "e1", items, actor="sed", now=at(0))


# --- 知らせ -----------------------------------------------------------------------
def test_confirmed_item_warns_then_overruns_once_each(repo, sent):
    _save(repo, THREE, presenters={1: "m5"})
    ag.jump(repo, "e1", "i1", actor="sed", now=at(5))  # 第1号議案 19:05〜19:15
    ag.watch(repo, at(12))
    assert sent == []
    for m in (13, 13.5, 14):
        ag.watch(repo, at(m))
    assert len(sent) == 1
    text, urgent, kind = sent[0]
    assert urgent and kind == "meeting_bot_agenda"
    assert text == ("【会議の進行】「第1回理事会」第1号議案 新年会の件（難波 優子さん）の"
                    "持ち時間は残り2分です（19:15まで）。")
    for m in (15, 16, 20):
        ag.watch(repo, at(m))
    assert len(sent) == 2 and "持ち時間（10分、19:15まで）を過ぎました" in sent[1][0]
    assert "［次の議題へ］を押してください" in sent[1][0]


def test_estimated_mode_warns_each_item_and_overruns_only_at_the_end(repo, sent):
    _save(repo, THREE)
    for m in range(0, 30):
        ag.watch(repo, at(m))
    texts = [t for t, _, _ in sent]
    assert len(texts) == 4
    assert "進行表の予定では、開会の残りが2分です（19:05まで）" in texts[0]
    assert "第1号議案 新年会の件の残りが2分です（19:15まで）" in texts[1]
    assert "閉会の残りが2分です（19:20まで）" in texts[2]
    assert "進行表の予定の終了時刻（19:20）を過ぎました" in texts[3]


def test_pressing_again_restarts_the_clock_for_new_notices(repo, sent):
    _save(repo, THREE)
    ag.jump(repo, "e1", "i1", actor="sed", now=at(5))
    ag.watch(repo, at(13))
    ag.jump(repo, "e1", "i1", actor="sed", now=at(14))  # 同じ議題を始め直した
    ag.watch(repo, at(14))
    assert len(sent) == 1
    ag.watch(repo, at(22))
    assert len(sent) == 2 and "19:24まで" in sent[1][0]


def test_no_late_burst_after_downtime(repo, sent):
    _save(repo, THREE)
    ag.jump(repo, "e1", "i1", actor="sed", now=at(5))
    ag.watch(repo, at(40))  # 処理が止まっていた。超過から10分以上たった知らせは出さない
    assert sent == []


def test_short_item_and_zero_warn_minutes_skip_the_warning(repo, sent):
    s = repo.get_settings()
    s.meeting_bot.agenda_warn_minutes = 0
    repo.save_settings(s)
    _save(repo, [("開会", 2), ("閉会", 5)])
    ag.jump(repo, "e1", "i0", actor="sed", now=at(0))
    for m in range(0, 4):
        ag.watch(repo, at(m))
    assert len(sent) == 1 and "過ぎました" in sent[0][0]


def test_watch_stops_after_meeting_ends(repo, sent):
    _save(repo, THREE)
    repo.save_meeting_bot(MeetingBot(event_id="e1", provider="fake", bot_id="b",
                                     status=MeetingBotStatus.left, meeting_url=MEET,
                                     event_start=START, join_at=at(-3), created_at=at(-3),
                                     updated_at=at(10), joined_at=at(-3), left_at=at(10)))
    ag.watch(repo, at(18))
    assert sent == []


def test_watch_skips_cancelled_and_far_meetings(repo, sent):
    _save(repo, THREE)
    event = repo.get_event("e1")
    event.status = EventStatus.cancelled
    repo.upsert_event(event)
    assert ag.watch(repo, at(13))["agenda_checked"] == 0
    event.status = EventStatus.open
    repo.upsert_event(event)
    assert ag.watch(repo, at(-30))["agenda_checked"] == 0
    assert ag.watch(repo, at(13))["agenda_checked"] == 1


def test_failed_send_is_retried(repo, monkeypatch):
    calls = []

    def flaky(repo, text, now, kind, urgent=False):
        calls.append(text)
        return len(calls) > 1
    monkeypatch.setattr(ag, "notify_sed", flaky)
    _save(repo, THREE)
    ag.jump(repo, "e1", "i1", actor="sed", now=at(5))
    ag.watch(repo, at(13))
    ag.watch(repo, at(13.5))
    ag.watch(repo, at(14))
    assert len(calls) == 2  # 1回目は送れず印を外した → 2回目で送れた → 3回目は出さない


# --- 管理 API・定期の処理 -------------------------------------------------------------
def test_admin_agenda_api(repo, sent):
    # API は実際の時刻で動くので、会議を明日にする（開始前 → ［始める］で最初の議題）
    event = repo.get_event("e1")
    event.datetime_start = datetime.now() + timedelta(days=1)
    repo.upsert_event(event)
    client = TestClient(main.app, headers=ADMIN_AUTH)
    res = client.get("/api/meeting-bot/agendas/e1")
    assert res.status_code == 200 and res.json()["saved"] is False
    assert client.post("/api/meeting-bot/agendas/e1/advance", json={}).status_code == 400
    res = client.put("/api/meeting-bot/agendas/e1", json={"items": [
        {"title": "開会", "minutes": 5}, {"title": "第1号議案", "minutes": 10,
                                         "presenter_member_id": "m5"}]})
    body = res.json()
    assert res.status_code == 200 and body["saved"] and body["total_minutes"] == 15
    assert body["rows"][1]["presenter_name"] == "難波 優子"
    first = body["rows"][0]["item_id"]
    expected = body["current_item_id"]
    res = client.post("/api/meeting-bot/agendas/e1/advance",
                      json={"expected_item_id": expected})
    assert res.status_code == 200
    again = client.post("/api/meeting-bot/agendas/e1/advance",
                        json={"expected_item_id": expected})
    assert again.status_code == 409
    res = client.post(f"/api/meeting-bot/agendas/e1/items/{first}/start")
    assert res.status_code == 200 and res.json()["current_item_id"] == first
    assert client.post("/api/meeting-bot/agendas/e1/undo").status_code == 200
    assert client.put("/api/meeting-bot/agendas/e1",
                      json={"items": [{"title": "", "minutes": 5}]}).status_code == 400
    assert client.get("/api/meeting-bot/agendas/none").status_code == 404
    assert TestClient(main.app).get("/api/meeting-bot/agendas/e1").status_code in (401, 403)
    actions = [a.action for a in repo.list_audit(limit=20)]
    assert "meeting_agenda.save" in actions and "meeting_agenda.advance" in actions


def test_minute_task_runs_agenda_watch(repo, sent, monkeypatch):
    seen = []
    monkeypatch.setattr(ag, "watch", lambda repo, now: seen.append(now) or {"agenda_checked": 0})
    client = TestClient(main.app, headers=ADMIN_AUTH)
    res = client.post("/tasks/meeting-bot")
    assert res.status_code == 200 and len(seen) == 1 and "agenda_checked" in res.json()


def test_agenda_model_roundtrip():
    a = MeetingAgenda(event_id="e1", items=[MeetingAgendaItem(item_id="a", title="開会")],
                      updated_at=START)
    assert MeetingAgenda.model_validate(a.model_dump(mode="json")) == a
