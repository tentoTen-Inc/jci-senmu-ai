"""会議ボット M-1: 予約・取り消し・状態の更新・Webhook（docs/meeting-bot-design.md §3・§8）。"""
import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import main
from app.deps import set_repo
from app.meeting_bot import recall
from app.meeting_bot import service as mbs
from app.meeting_bot.provider import ProviderError
from app.models import (
    Event,
    EventStatus,
    EventType,
    MeetingBotSetting,
    MeetingBotStatus,
    Member,
    QuietHours,
    Settings,
)
from app.repository import InMemoryRepository
from tests.conftest import ADMIN_AUTH

T0 = datetime(2026, 12, 8, 17, 0)
MEET = "https://meet.google.com/abc-defg-hij"
SECRET = "whsec_" + base64.b64encode(b"test-signing-key-32-bytes-long!!").decode()


class FakeProvider:
    name = "fake"

    def __init__(self, configured=True, fail=False):
        self.configured = configured
        self.fail = fail
        self.calls: list[tuple] = []
        self.n = 0

    def is_configured(self):
        return self.configured

    def schedule(self, *, meeting_url, join_at, event_id, setting, realtime_url):
        if self.fail:
            raise ProviderError("boom")
        self.n += 1
        self.calls.append(("schedule", event_id, join_at, realtime_url))
        return f"bot{self.n}"

    def cancel(self, bot_id):
        self.calls.append(("cancel", bot_id))

    def leave(self, bot_id):
        self.calls.append(("leave", bot_id))

    def parse_webhook(self, body):
        return recall.RecallProvider().parse_webhook(body)


def _event(event_id="e1", *, start=T0 + timedelta(hours=2), type_=EventType.理事会,
           meet=MEET, **kw):
    return Event(event_id=event_id, type=type_, title=f"会議{event_id}", datetime_start=start,
                 meet_url=meet, status=EventStatus.open, **kw)


@pytest.fixture
def repo():
    r = InMemoryRepository()
    r.save_settings(Settings(quiet_hours=QuietHours(start="00:00", end="00:00"),
                             meeting_bot=MeetingBotSetting(enabled=True)))
    r.upsert_member(Member(member_id="sed", name="専務 太郎", officer_role="専務理事",
                           line_user_id="Used"))
    set_repo(r)
    yield r
    set_repo(None)


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(mbs, "notify_sed", lambda repo, text, now, kind: out.append(text) or True)
    return out


# --- 予約 -----------------------------------------------------------------
def test_wants_bot_by_type_and_override():
    s = MeetingBotSetting(enabled=True)
    assert mbs.wants_bot(_event(), s)
    assert not mbs.wants_bot(_event(type_=EventType.例会), s)
    assert mbs.wants_bot(_event(type_=EventType.例会, meeting_bot=True), s)
    assert not mbs.wants_bot(_event(meeting_bot=False), s)
    assert not mbs.wants_bot(_event(meet=None), s)
    assert not mbs.wants_bot(_event(), MeetingBotSetting(enabled=False))
    cancelled = _event()
    cancelled.status = EventStatus.cancelled
    assert not mbs.wants_bot(cancelled, s)


def test_schedule_due_books_once_with_lead_time(repo):
    repo.upsert_event(_event("e1"))  # 2時間後 → 予約する
    repo.upsert_event(_event("e2", start=T0 + timedelta(hours=3)))  # まだ先
    repo.upsert_event(_event("e3", type_=EventType.例会))  # 対象外の種類
    p = FakeProvider()
    res = mbs.schedule_due(repo, T0, provider=p)
    assert res["scheduled"] == ["e1"]
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.scheduled
    assert bot.join_at == T0 + timedelta(hours=2) - timedelta(minutes=3)
    # 次の tick でも二重に予約しない
    assert mbs.schedule_due(repo, T0 + timedelta(minutes=30), provider=p)["scheduled"] == []
    assert [c[0] for c in p.calls] == ["schedule"]


def test_schedule_due_reschedules_when_time_changes(repo):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.schedule_due(repo, T0, provider=p)
    moved = repo.get_event("e1")
    moved.datetime_start = T0 + timedelta(hours=1, minutes=30)
    repo.upsert_event(moved)
    res = mbs.schedule_due(repo, T0 + timedelta(minutes=5), provider=p)
    assert res["cancelled"] == ["e1"] and res["scheduled"] == ["e1"]
    assert [c[0] for c in p.calls] == ["schedule", "cancel", "schedule"]
    assert repo.get_meeting_bot("e1").bot_id == "bot2"


def test_schedule_due_cancels_when_turned_off(repo):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.schedule_due(repo, T0, provider=p)
    off = repo.get_event("e1")
    off.meeting_bot = False
    repo.upsert_event(off)
    res = mbs.schedule_due(repo, T0 + timedelta(minutes=5), provider=p)
    assert res["cancelled"] == ["e1"] and res["scheduled"] == []
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.cancelled


def test_schedule_due_skips_when_disabled_or_unconfigured(repo):
    repo.upsert_event(_event("e1"))
    assert mbs.schedule_due(repo, T0, provider=FakeProvider(configured=False)) == {
        "skipped": "not_configured"}
    s = repo.get_settings()
    s.meeting_bot.enabled = False
    repo.save_settings(s)
    assert mbs.schedule_due(repo, T0, provider=FakeProvider()) == {"skipped": "disabled"}


def test_schedule_due_keeps_going_on_provider_error(repo):
    repo.upsert_event(_event("e1"))
    res = mbs.schedule_due(repo, T0, provider=FakeProvider(fail=True))
    assert res["errors"] == ["e1"]
    assert repo.get_meeting_bot("e1") is None


def test_join_now_and_leave(repo):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    bot = mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    assert bot.join_at == T0
    mbs.leave(repo, "e1", T0, provider=p)
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.cancelled
    assert p.calls[-1] == ("cancel", "bot1")  # まだ入っていないので取り消し


def test_leave_in_call_bot_calls_leave(repo):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    bot = mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    bot.status = MeetingBotStatus.in_call
    repo.save_meeting_bot(bot)
    mbs.leave(repo, "e1", T0, provider=p)
    assert p.calls[-1] == ("leave", "bot1")


def test_enforce_limits(repo):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    bot = mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    bot.status = MeetingBotStatus.in_call
    bot.joined_at = T0
    repo.save_meeting_bot(bot)
    assert mbs.enforce_limits(repo, T0 + timedelta(minutes=239), provider=p)["left"] == []
    assert mbs.enforce_limits(repo, T0 + timedelta(minutes=241), provider=p)["left"] == ["e1"]


# --- Recall の本文 ---------------------------------------------------------
def _status_body(bot_id, code, sub=None, at="2026-12-08T09:57:00Z"):
    return {"event": f"bot.{code}", "data": {"bot": {"id": bot_id, "metadata": {}},
                                             "data": {"code": code, "sub_code": sub,
                                                      "updated_at": at}}}


def test_recall_create_body_merges_options():
    s = MeetingBotSetting(enabled=True, create_options={
        "google_meet": {"login_required": True}, "automatic_leave": {"noone_joined_timeout": 600}})
    body = recall.build_create_body(meeting_url=MEET, join_at=T0, event_id="e1", setting=s,
                                    realtime_url="https://x/rt/t")
    assert body["join_at"].endswith("+09:00")
    assert body["metadata"] == {"event_id": "e1"}
    assert body["automatic_leave"]["waiting_room_timeout"] == 300
    assert body["automatic_leave"]["noone_joined_timeout"] == 600
    assert body["recording_config"]["realtime_endpoints"][0]["url"] == "https://x/rt/t"
    assert body["google_meet"] == {"login_required": True}


def test_recall_parse_status_and_participant():
    p = recall.RecallProvider()
    [ev] = p.parse_webhook(_status_body("b1", "in_waiting_room"))
    assert ev.kind == "status" and ev.status == MeetingBotStatus.waiting_room
    [ev] = p.parse_webhook(_status_body("b1", "fatal", "meeting_not_found"))
    assert ev.status == MeetingBotStatus.failed and ev.detail == "fatal (meeting_not_found)"
    [ev] = p.parse_webhook({"event": "participant_events.join", "data": {
        "bot": {"id": "b1"}, "data": {"participant": {"id": 7, "name": "山田"},
                                      "timestamp": {"absolute": "2026-12-08T10:00:00Z"}}}})
    assert ev.kind == "participant_join" and ev.data["participant"]["name"] == "山田"
    [ev] = p.parse_webhook({"event": "something.else", "data": {}})
    assert ev.kind == "other"


# --- 状態の更新と知らせ -------------------------------------------------------
def test_apply_events_updates_and_notifies_once(repo, sent):
    repo.upsert_event(_event("e1"))
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=FakeProvider())
    p = recall.RecallProvider()
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "in_waiting_room")), T0)
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "in_waiting_room")), T0)
    assert len(sent) == 1 and "承認" in sent[0]
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "in_call_recording")), T0)
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.in_call and bot.joined_at is not None
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "done")), T0)
    # 終わった後に遅れて届いた状態では戻さない
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "in_call_recording")), T0)
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.left


def test_apply_events_notifies_failure(repo, sent):
    repo.upsert_event(_event("e1"))
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=FakeProvider())
    mbs.apply_events(repo, recall.RecallProvider().parse_webhook(
        _status_body("bot1", "fatal", "bot_kicked_from_waiting_room")), T0)
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.failed
    assert "入れませんでした" in sent[0]


# --- Webhook の受け口 ------------------------------------------------------
def _sign(body: bytes, ts: int, msg_id="msg_1"):
    key = base64.b64decode(SECRET.removeprefix("whsec_"))
    sig = base64.b64encode(hmac.new(key, f"{msg_id}.{ts}.".encode() + body,
                                    hashlib.sha256).digest()).decode()
    return {"webhook-id": msg_id, "webhook-timestamp": str(ts), "webhook-signature": f"v1,{sig}"}


def test_verify_signature():
    body = b'{"a":1}'
    ts = 1_800_000_000
    assert mbs.verify_signature(SECRET, _sign(body, ts), body, ts + 10)
    assert not mbs.verify_signature(SECRET, _sign(body, ts), b'{"a":2}', ts)
    assert not mbs.verify_signature(SECRET, _sign(body, ts), body, ts + 1000)  # 古い
    assert not mbs.verify_signature(SECRET, {}, body, ts)


def test_status_webhook_requires_signature(repo, monkeypatch, sent):
    monkeypatch.setenv("MEETING_BOT_WEBHOOK_SECRET", SECRET)
    repo.upsert_event(_event("e1"))
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=FakeProvider())
    client = TestClient(main.app)
    body = json.dumps(_status_body("bot1", "in_call_recording")).encode()
    assert client.post("/webhooks/meeting-bot/status", content=body).status_code == 401
    import time
    ts = int(time.time())
    res = client.post("/webhooks/meeting-bot/status", content=body, headers=_sign(body, ts))
    assert res.status_code == 200 and res.json()["updated"] == 1
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.in_call
    # 同じイベントの再送は捨てる
    res = client.post("/webhooks/meeting-bot/status", content=body,
                      headers=_sign(body, ts, msg_id="msg_2"))
    assert res.json()["updated"] == 0


def test_realtime_webhook_checks_token(repo, monkeypatch):
    monkeypatch.setenv("MEETING_BOT_WEBHOOK_TOKEN", "tok123")
    client = TestClient(main.app)
    body = {"event": "participant_events.join", "data": {"bot": {"id": "b1"}, "data": {}}}
    assert client.post("/webhooks/meeting-bot/rt/wrong", json=body).status_code == 404
    res = client.post("/webhooks/meeting-bot/rt/tok123", json=body)
    assert res.status_code == 200 and res.json()["received"] == 1


def test_realtime_url_uses_public_base(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://agent.example.org/")
    monkeypatch.setenv("MEETING_BOT_WEBHOOK_TOKEN", "tok123")
    assert mbs.realtime_url() == "https://agent.example.org/webhooks/meeting-bot/rt/tok123"


# --- 管理 API --------------------------------------------------------------
def test_admin_toggle_join_leave(repo, monkeypatch):
    p = FakeProvider()
    monkeypatch.setattr(mbs, "get_provider", lambda name: p)
    repo.upsert_event(_event("e1", type_=EventType.例会))
    client = TestClient(main.app, headers=ADMIN_AUTH)
    view = client.get("/api/events/e1/bot").json()
    assert view["wanted"] is False and view["bot"] is None
    view = client.put("/api/events/e1/bot", json={"enabled": True}).json()
    assert view["wanted"] is True and view["override"] is True
    view = client.post("/api/events/e1/bot/join").json()
    assert view["bot"]["status"] == "scheduled"
    view = client.post("/api/events/e1/bot/leave").json()
    assert view["bot"]["status"] == "cancelled"
    assert client.get("/api/events/nope/bot").status_code == 404
