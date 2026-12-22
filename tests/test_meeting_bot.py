"""会議ボット: 予約・取り消し・状態の更新・Webhook・文字起こし（docs/meeting-bot-design.md）。

Recall の API には繋がない。業者の層は偽物（FakeProvider）か、HTTP の手前で差し替えた
RecallClient（偽の設定・偽の transport）で確かめる。
"""
import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import main
from app.deps import set_repo
from app.meeting_bot import presence, recall
from app.meeting_bot import service as mbs
from app.meeting_bot.provider import AmbiguousError, ProviderError, TranscriptResult
from app.models import (
    Event,
    EventStatus,
    EventType,
    MeetingBotSetting,
    MeetingBotStatus,
    MeetingBotWebhookStatus,
    Member,
    QuietHours,
    Settings,
    TranscriptStatus,
    Utterance,
)
from app.repository import InMemoryRepository
from tests.conftest import ADMIN_AUTH

T0 = datetime(2026, 12, 8, 17, 0)
MEET = "https://meet.google.com/abc-defg-hij"
SECRET = "whsec_" + base64.b64encode(b"test-signing-key-32-bytes-long!!").decode()
FAKE_CFG = recall.RecallConfig(region="ap-northeast-1", api_key="test-key",
                               verification_secret=SECRET)


class FakeProvider:
    """業者の層の偽物。schedule の時点で、意図が先に記録されているかも確かめる。"""

    name = "fake"

    def __init__(self, configured=True, fail=None, repo=None):
        self.configured = configured
        #: None / "error"（業者が断った）/ "ambiguous"（通ったか分からない）
        self.fail = fail
        self.repo = repo
        self.calls: list[tuple] = []
        self.n = 0
        self.transcript = TranscriptResult(
            utterances=[Utterance(speaker="山田", participant_id="7", start=1.0, end=2.5,
                                  text="第1号議案に入ります")], language="ja")

    def is_configured(self):
        return self.configured

    def config_status(self):
        return {"provider": self.name, "region": "test",
                "missing": [] if self.configured else ["RECALL_API_KEY"]}

    def schedule(self, *, meeting_url, join_at, event_id, setting, realtime_url, intent_id=""):
        if self.repo is not None:
            saved = self.repo.get_meeting_bot(event_id)
            assert saved is not None and saved.intent_id == intent_id
            assert saved.status == MeetingBotStatus.requested
        self.calls.append(("schedule", event_id, join_at, realtime_url, intent_id))
        if self.fail == "error":
            raise ProviderError("boom")
        if self.fail == "ambiguous":
            raise AmbiguousError("timeout")
        self.n += 1
        return f"bot{self.n}"

    def cancel(self, bot_id):
        self.calls.append(("cancel", bot_id))

    def leave(self, bot_id):
        self.calls.append(("leave", bot_id))

    def request_transcript(self, recording_id, setting):
        self.calls.append(("transcript", recording_id, setting.transcript_language))
        return f"tr-{recording_id}"

    def fetch_transcript(self, transcript_id):
        self.calls.append(("fetch", transcript_id))
        return self.transcript

    def verify_request(self, headers, body, now_ts):
        return recall.verify_signature(SECRET, headers, body, now_ts)

    def parse_webhook(self, body):
        return recall.RecallProvider(FAKE_CFG).parse_webhook(body)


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

    def fake_notify(repo, text, now, kind, urgent=False):
        out.append(text)
        return True
    monkeypatch.setattr(mbs, "notify_sed", fake_notify)
    monkeypatch.setattr(presence, "notify_sed", fake_notify)
    return out


@pytest.fixture
def fake(repo, monkeypatch):
    """アプリ全体（受け口・管理 API）で使う業者を偽物にする。"""
    p = FakeProvider(repo=repo)
    monkeypatch.setattr(mbs, "get_provider", lambda name: p)
    monkeypatch.setattr(main, "get_meeting_bot_provider", lambda name: p)
    return p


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
    repo.upsert_event(_event("e2", start=T0 + timedelta(hours=25)))  # 24時間より先
    repo.upsert_event(_event("e3", type_=EventType.例会))  # 対象外の種類
    p = FakeProvider(repo=repo)
    res = mbs.schedule_due(repo, T0, provider=p)
    assert res["scheduled"] == ["e1"]
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.scheduled and bot.bot_id == "bot1"
    assert bot.join_at == T0 + timedelta(hours=2) - timedelta(minutes=3)
    assert bot.intent_id and p.calls[0][4] == bot.intent_id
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
    # 予約し直すときは新しい意図（新しい冪等キー）
    assert p.calls[0][4] != p.calls[2][4]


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


def test_schedule_due_records_refusal_as_failed(repo):
    repo.upsert_event(_event("e1"))
    res = mbs.schedule_due(repo, T0, provider=FakeProvider(fail="error"))
    assert res["errors"] == ["e1"]
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.failed and "boom" in bot.status_detail


def test_ambiguous_create_retries_with_same_intent(repo):
    """通信が切れたら requested のまま残し、次の tick で同じ冪等キーでやり直す。"""
    repo.upsert_event(_event("e1"))
    p = FakeProvider(fail="ambiguous", repo=repo)
    assert mbs.schedule_due(repo, T0, provider=p)["errors"] == ["e1"]
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.requested and bot.bot_id == ""
    first_intent = bot.intent_id
    p.fail = None
    res = mbs.schedule_due(repo, T0 + timedelta(minutes=10), provider=p)
    assert res["errors"] == [] and res["scheduled"] == []  # 新しくは作らない
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.scheduled and bot.bot_id == "bot1"
    assert [c[4] for c in p.calls] == [first_intent, first_intent]


def test_ambiguous_intent_too_old_is_not_recreated(repo, sent):
    """業者が冪等キーを忘れた後は、二重に入れないよう作り直さず専務に確かめてもらう。"""
    repo.upsert_event(_event("e1", start=T0 + timedelta(hours=5)))
    p = FakeProvider(fail="ambiguous")
    mbs.schedule_due(repo, T0, provider=p)
    p.fail = None
    mbs.schedule_due(repo, T0 + timedelta(hours=1), provider=p)
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.failed
    assert len(p.calls) == 1 and "結果が分かりません" in sent[0]


def test_join_now_and_leave(repo):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    bot = mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    assert bot.join_at == T0
    mbs.leave(repo, "e1", T0, provider=p)
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.cancelled
    assert p.calls[-1] == ("cancel", "bot1")  # まだ入っていないので取り消し


def test_join_now_requires_configuration(repo):
    repo.upsert_event(_event("e1"))
    with pytest.raises(ProviderError, match="RECALL_API_KEY"):
        mbs.join_now(repo, repo.get_event("e1"), T0, provider=FakeProvider(configured=False))


def test_leave_in_call_bot_calls_leave(repo):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    bot = mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    bot.status = MeetingBotStatus.in_call
    repo.save_meeting_bot(bot)
    mbs.leave(repo, "e1", T0, provider=p)
    assert p.calls[-1] == ("leave", "bot1")


def test_join_url_creates_adhoc_bot(repo):
    p = FakeProvider(repo=repo)
    bot = mbs.join_url(repo, f"  {MEET}  ", "テストの会議", T0, provider=p)
    assert bot.adhoc and bot.event_id.startswith("adhoc-") and bot.title == "テストの会議"
    assert bot.status == MeetingBotStatus.scheduled and bot.meeting_url == MEET
    for bad in ("http://meet.google.com/x", "https://example.com/meet", "javascript:alert(1)", ""):
        with pytest.raises(ProviderError, match="URL"):
            mbs.join_url(repo, bad, None, T0, provider=p)


def test_enforce_limits(repo):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    bot = mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    bot.status = MeetingBotStatus.in_call
    bot.joined_at = T0
    repo.save_meeting_bot(bot)
    assert mbs.enforce_limits(repo, T0 + timedelta(minutes=239), provider=p)["left"] == []
    assert mbs.enforce_limits(repo, T0 + timedelta(minutes=241), provider=p)["left"] == ["e1"]


def test_joined_at_from_webhook_is_jst(repo, sent):
    """業者の UTC の時刻を日本時間で記録する（ずれると上限時間の判定ですぐ退出させてしまう）。"""
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    # 17:00 JST = 08:00 UTC
    mbs.apply_events(repo, p.parse_webhook(
        _status_body("bot1", "in_call_recording", at="2026-12-08T08:00:00Z")), T0, p)
    assert repo.get_meeting_bot("e1").joined_at == T0
    assert mbs.enforce_limits(repo, T0 + timedelta(minutes=5), provider=p)["left"] == []


# --- Recall の API（HTTP の手前で差し替える） ---------------------------------------
class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[tuple] = []

    def __call__(self, method, url, headers, data):
        self.requests.append((method, url, dict(headers), data))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _res(status, body=None, headers=None):
    raw = json.dumps(body).encode() if body is not None else b""
    return recall.HttpResponse(status, headers or {}, raw)


def _client(responses, sleeps):
    t = FakeTransport(responses)
    return recall.RecallClient(FAKE_CFG, transport=t, sleep=sleeps.append), t


def test_client_sends_token_region_and_idempotency_key():
    sleeps = []
    client, t = _client([_res(201, {"id": "b1"})], sleeps)
    p = recall.RecallProvider(FAKE_CFG, client=client)
    assert p.schedule(meeting_url=MEET, join_at=T0, event_id="e1",
                      setting=MeetingBotSetting(), realtime_url=None, intent_id="i1") == "b1"
    method, url, headers, data = t.requests[0]
    assert method == "POST" and url == "https://ap-northeast-1.recall.ai/api/v1/bot/"
    assert headers["Authorization"] == "Token test-key"
    assert headers["Idempotency-Key"] == "create-bot:i1"
    assert json.loads(data)["metadata"] == {"event_id": "e1", "intent_id": "i1"}


def test_client_respects_retry_after_and_retries_transient():
    sleeps = []
    client, t = _client([_res(429, headers={"retry-after": "7"}), _res(503),
                         _res(507, headers={"retry-after": "30"}), _res(200, {"ok": 1})], sleeps)
    assert client.request("GET", "/bot/") == {"ok": 1}
    assert len(t.requests) == 4
    assert 7 <= sleeps[0] <= 12 and sleeps[1] >= 4 and 30 <= sleeps[2] <= 35


def test_client_errors_are_classified():
    sleeps = []
    client, _ = _client([_res(400, {"detail": "bad"})], sleeps)
    with pytest.raises(ProviderError) as e:
        client.request("POST", "/bot/", {}, idempotency_key="k")
    assert not isinstance(e.value, AmbiguousError) and sleeps == []
    client, t = _client([OSError("reset")] * recall.MAX_ATTEMPTS, sleeps)
    with pytest.raises(AmbiguousError):
        client.request("POST", "/bot/", {}, idempotency_key="k")
    # やり直しはすべて同じ冪等キー
    assert {r[2]["Idempotency-Key"] for r in t.requests} == {"k"}
    client, _ = _client([_res(503)] * recall.MAX_ATTEMPTS, sleeps)
    with pytest.raises(AmbiguousError):
        client.request("POST", "/bot/", {})


def test_client_without_key_fails_before_network():
    t = FakeTransport([])
    client = recall.RecallClient(recall.RecallConfig("ap-northeast-1", None, None), transport=t)
    with pytest.raises(ProviderError, match="RECALL_API_KEY"):
        client.request("GET", "/bot/")
    assert t.requests == []


def test_load_config_reads_environment(monkeypatch):
    monkeypatch.setenv("RECALL_REGION", "us-west-2")
    monkeypatch.setenv("RECALL_API_KEY", "k")
    monkeypatch.setenv("RECALL_WEBHOOK_VERIFICATION_SECRET", SECRET)
    cfg = recall.load_config()
    assert cfg.base_url == "https://us-west-2.recall.ai/api/v1" and cfg.missing() == []
    monkeypatch.delenv("RECALL_API_KEY")
    monkeypatch.delenv("RECALL_WEBHOOK_VERIFICATION_SECRET")
    monkeypatch.delenv("RECALL_REGION")
    status = recall.RecallProvider().config_status()
    assert status["region"] == "ap-northeast-1"
    assert status["missing"] == ["RECALL_API_KEY", "RECALL_WEBHOOK_VERIFICATION_SECRET"]
    assert "k" not in json.dumps(status)


def test_transcript_request_and_fetch():
    sleeps = []
    download = [
        {"participant": {"id": 7, "name": "山田 太郎"}, "language_code": "ja",
         "words": [{"text": "第1号議案", "start_timestamp": {
                       "relative": 1.0, "absolute": "2026-12-08T10:00:01Z"},
                    "end_timestamp": {"relative": 1.8}},
                   {"text": "に入ります", "start_timestamp": {"relative": 1.8},
                    "end_timestamp": {"relative": 2.5}}]},
        {"participant": {"id": 8, "name": None}, "words": [{"text": "  "}]},
        {"participant": {"id": 9, "name": "Ken"},
         "words": [{"text": "Thank", "start_timestamp": {"relative": 3}},
                   {"text": "you", "end_timestamp": {"relative": 4}}]},
    ]
    client, t = _client([_res(200, {"id": "tr1"}),
                         _res(200, {"id": "tr1", "data": {"download_url": "https://dl/x?sig=1"}}),
                         _res(200, download)], sleeps)
    p = recall.RecallProvider(FAKE_CFG, client=client)
    assert p.request_transcript("rec1", MeetingBotSetting()) == "tr1"
    body = json.loads(t.requests[0][3])
    assert body["provider"] == {"recallai_async": {"language_code": "ja"}}
    assert t.requests[0][2]["Idempotency-Key"] == "transcript:rec1"
    result = p.fetch_transcript("tr1")
    assert result.language == "ja"
    assert [(u.speaker, u.text) for u in result.utterances] == [
        ("山田 太郎", "第1号議案に入ります"), ("Ken", "Thank you")]
    assert result.utterances[0].start == 1.0 and result.utterances[0].end == 2.5
    # 話し始めの絶対時刻は日本時間に直す（進行表の議題と突き合わせる）
    assert result.utterances[0].at == datetime(2026, 12, 8, 19, 0, 1)
    assert result.utterances[1].at is None
    # 署名付きの取り出し先には API キーを付けない
    assert t.requests[2][1] == "https://dl/x?sig=1" and "Authorization" not in t.requests[2][2]


# --- Recall の本文 ---------------------------------------------------------
def _status_body(bot_id, code, sub=None, at="2026-12-08T09:57:00Z"):
    return {"event": f"bot.{code}", "data": {"bot": {"id": bot_id, "metadata": {}},
                                             "data": {"code": code, "sub_code": sub,
                                                      "updated_at": at}}}


def _artifact_body(event, bot_id, *, recording="rec1", transcript=None, sub=None):
    data = {"data": {"code": event.split(".")[1], "sub_code": sub,
                     "updated_at": "2026-12-08T10:30:00Z"},
            "bot": {"id": bot_id, "metadata": {}}, "recording": {"id": recording}}
    if transcript:
        data["transcript"] = {"id": transcript}
    return {"event": event, "data": data}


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
    assert body["recording_config"]["retention"] == {"type": "timed", "hours": 72}
    assert body["google_meet"] == {"login_required": True}
    assert "chat" not in body  # 段階1は会議に何も出さない


def test_recall_parse_status_participant_and_artifacts():
    p = recall.RecallProvider(FAKE_CFG)
    [ev] = p.parse_webhook(_status_body("b1", "in_waiting_room"))
    assert ev.kind == "status" and ev.status == MeetingBotStatus.waiting_room
    assert ev.at == datetime(2026, 12, 8, 18, 57)  # 日本時間
    [ev] = p.parse_webhook(_status_body("b1", "fatal", "meeting_not_found"))
    assert ev.status == MeetingBotStatus.failed and ev.detail == "fatal (meeting_not_found)"
    [ev] = p.parse_webhook(_status_body("b1", "some_new_code"))
    assert ev.kind == "other"  # 知らないコードで状態を変えない
    [ev] = p.parse_webhook({"event": "participant_events.join", "data": {
        "bot": {"id": "b1"}, "data": {"participant": {"id": 7, "name": "山田"},
                                      "timestamp": {"absolute": "2026-12-08T10:00:00Z"}}}})
    assert ev.kind == "participant_join" and ev.data["participant"]["name"] == "山田"
    [ev] = p.parse_webhook(_artifact_body("recording.done", "b1"))
    assert ev.kind == "recording_done" and ev.recording_id == "rec1"
    [ev] = p.parse_webhook(_artifact_body("transcript.done", "b1", transcript="tr1"))
    assert ev.kind == "transcript_done" and ev.transcript_id == "tr1"
    [ev] = p.parse_webhook({"event": "something.else", "data": {}})
    assert ev.kind == "other"


# --- 状態の更新と知らせ -------------------------------------------------------
def test_apply_events_updates_and_notifies_once(repo, sent):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "in_waiting_room")), T0, p)
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "in_waiting_room")), T0, p)
    assert len(sent) == 1 and "承認" in sent[0]
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "in_call_recording")), T0, p)
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.in_call and bot.joined_at is not None
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "done")), T0, p)
    # 終わった後に遅れて届いた状態では戻さない
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "in_call_recording")), T0, p)
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.left


def test_apply_events_notifies_failure_and_waiting_room_timeout(repo, sent):
    p = FakeProvider()
    repo.upsert_event(_event("e1"))
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    mbs.apply_events(repo, p.parse_webhook(
        _status_body("bot1", "fatal", "bot_kicked_from_waiting_room")), T0, p)
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.failed
    assert "入れませんでした" in sent[0]
    repo.upsert_event(_event("e2"))
    mbs.join_now(repo, repo.get_event("e2"), T0, provider=p)
    mbs.apply_events(repo, p.parse_webhook(
        _status_body("bot2", "call_ended", "timeout_exceeded_waiting_room")), T0, p)
    assert "承認されず" in sent[1]


def test_recording_done_requests_transcript_and_transcript_done_saves_it(repo, sent):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "done")), T0, p)
    # 録音ができたら文字起こしを頼む（終わった状態のボットでも）
    mbs.apply_events(repo, p.parse_webhook(_artifact_body("recording.done", "bot1")), T0, p)
    bot = repo.get_meeting_bot("e1")
    assert bot.recording_id == "rec1" and bot.transcript_id == "tr-rec1"
    assert bot.transcript_status == TranscriptStatus.requested
    assert ("transcript", "rec1", "ja") in p.calls
    # 再送が届いても二度は頼まない
    mbs.apply_events(repo, p.parse_webhook(_artifact_body("recording.done", "bot1")), T0, p)
    assert [c[0] for c in p.calls].count("transcript") == 1
    mbs.apply_events(repo, p.parse_webhook(
        _artifact_body("transcript.done", "bot1", transcript="tr-rec1")), T0, p)
    bot = repo.get_meeting_bot("e1")
    assert bot.transcript_status == TranscriptStatus.done and bot.utterance_count == 1
    saved = repo.get_meeting_bot_transcript("e1")
    assert saved.utterances[0].text == "第1号議案に入ります" and saved.language == "ja"
    # 議事録づくりの入口を専務に知らせる（1回だけ。再送が届いても二度は知らせない）
    assert len(sent) == 1 and "文字起こしが届きました（1発言）" in sent[0]
    assert "会議ボットの文字起こしから作る" in sent[0]
    mbs.apply_events(repo, p.parse_webhook(
        _artifact_body("transcript.done", "bot1", transcript="tr-rec1")), T0, p)
    assert len(sent) == 1


def test_transcript_notice_waits_for_quiet_hours_and_skips_adhoc(repo, monkeypatch):
    out, quiet = [], [True]

    def fake_notify(repo, text, now, kind, urgent=False):
        if quiet[0]:
            return False  # 静音時間
        out.append(text)
        return True
    monkeypatch.setattr(mbs, "notify_sed", fake_notify)
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "done")), T0, p)
    mbs.apply_events(repo, p.parse_webhook(
        _artifact_body("transcript.done", "bot1", transcript="tr1")), T0, p)
    assert out == [] and "transcript_done" not in repo.get_meeting_bot("e1").notified
    # 静音時間が明けたら毎時の tick で送り直す（1回だけ）
    quiet[0] = False
    later = T0 + timedelta(hours=10)
    assert mbs.housekeeping(repo, later)["transcript_notices"] == 1
    assert mbs.housekeeping(repo, later + timedelta(hours=1))["transcript_notices"] == 0
    assert len(out) == 1
    # 2日を過ぎたら送り直さない
    bot = repo.get_meeting_bot("e1")
    bot.notified.remove("transcript_done")
    repo.save_meeting_bot(bot)
    assert mbs.housekeeping(repo, later + timedelta(days=3))["transcript_notices"] == 0
    # URL で入れたボット（会議が無い）は議事録を作れないので知らせない
    mbs.join_url(repo, MEET, "テスト", T0, provider=p)
    adhoc = next(b for b in repo.list_meeting_bots() if b.adhoc)
    mbs.apply_events(repo, p.parse_webhook(
        _artifact_body("transcript.done", adhoc.bot_id, transcript="tr2")), T0, p)
    assert len(out) == 1


def test_transcripts_are_purged_after_retention(repo, sent):
    from app.models import MeetingBotTranscript, MeetingMinutes, MinutesStatus
    for eid in ("e1", "e2", "e3"):
        repo.upsert_event(_event(eid))
        mbs.join_now(repo, repo.get_event(eid), T0, provider=FakeProvider())
        repo.save_meeting_bot_transcript(MeetingBotTranscript(
            event_id=eid, transcript_id=f"tr-{eid}", fetched_at=T0,
            utterances=[Utterance(speaker="山田", text="発言")]))
        bot = repo.get_meeting_bot(eid)
        bot.transcript_status = TranscriptStatus.done
        repo.save_meeting_bot(bot)
    # e2 は議事録を後で直した（数え始めが遅くなる）。e3 は議事録を作っている最中
    repo.save_minutes(MeetingMinutes(event_id="e2", status=MinutesStatus.ready,
                                     updated_at=T0 + timedelta(days=30)))
    repo.save_minutes(MeetingMinutes(event_id="e3", status=MinutesStatus.drafting,
                                     updated_at=T0))
    assert mbs.purge_transcripts(repo, T0 + timedelta(days=89)) == 0
    assert mbs.purge_transcripts(repo, T0 + timedelta(days=91)) == 1
    assert repo.get_meeting_bot_transcript("e1") is None
    bot = repo.get_meeting_bot("e1")
    assert bot.transcript_status == TranscriptStatus.deleted and "90日" in bot.transcript_detail
    assert repo.get_meeting_bot_transcript("e2") is not None
    assert repo.get_meeting_bot_transcript("e3") is not None
    assert mbs.purge_transcripts(repo, T0 + timedelta(days=121)) == 1
    assert repo.get_meeting_bot_transcript("e2") is None
    # 0 日の設定なら消さない。毎時の tick からは日に1回だけ
    s = repo.get_settings()
    s.meeting_bot.transcript_retention_days = 0
    repo.save_settings(s)
    assert mbs.purge_transcripts(repo, T0 + timedelta(days=999)) == 0
    s.meeting_bot.transcript_retention_days = 90
    repo.save_settings(s)
    day = T0 + timedelta(days=999)
    repo.upsert_event(_event("e3"))
    repo.save_minutes(MeetingMinutes(event_id="e3", status=MinutesStatus.ready, updated_at=T0))
    assert mbs.housekeeping(repo, day)["transcripts_purged"] == 1
    repo.save_meeting_bot_transcript(MeetingBotTranscript(
        event_id="e9", transcript_id="tr9", fetched_at=T0))
    assert mbs.housekeeping(repo, day + timedelta(hours=1))["transcripts_purged"] == 0


def test_transcription_off_and_failures(repo, sent):
    s = repo.get_settings()
    s.meeting_bot.transcribe = False
    repo.save_settings(s)
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    mbs.apply_events(repo, p.parse_webhook(_artifact_body("recording.done", "bot1")), T0, p)
    assert "transcript" not in [c[0] for c in p.calls]
    mbs.apply_events(repo, p.parse_webhook(_artifact_body(
        "transcript.failed", "bot1", transcript="tr9", sub="provider_error")), T0, p)
    bot = repo.get_meeting_bot("e1")
    assert bot.transcript_status == TranscriptStatus.failed
    assert "provider_error" in bot.transcript_detail and "文字起こし" in sent[0]


# --- Webhook の受け口 ------------------------------------------------------
def _sign(body: bytes, ts: int, msg_id="msg_1", secret=SECRET):
    key = base64.b64decode(secret.removeprefix("whsec_"))
    sig = base64.b64encode(hmac.new(key, f"{msg_id}.{ts}.".encode() + body,
                                    hashlib.sha256).digest()).decode()
    return {"webhook-id": msg_id, "webhook-timestamp": str(ts), "webhook-signature": f"v1,{sig}"}


def test_verify_signature():
    body = b'{"a":1}'
    ts = 1_800_000_000
    assert recall.verify_signature(SECRET, _sign(body, ts), body, ts + 10)
    assert not recall.verify_signature(SECRET, _sign(body, ts), b'{"a":2}', ts)
    assert not recall.verify_signature(SECRET, _sign(body, ts), body, ts + 1000)  # 古い
    assert not recall.verify_signature(SECRET, {}, body, ts)
    assert not recall.verify_signature("", _sign(body, ts), body, ts)
    # 秘密を入れ替えた直後は署名が2つ並ぶ。どちらかが合えばよい
    other = "whsec_" + base64.b64encode(b"another-key-32-bytes-long-xxxxx!").decode()
    both = _sign(body, ts)
    both["webhook-signature"] = (_sign(body, ts, secret=other)["webhook-signature"] + " "
                                 + both["webhook-signature"])
    assert recall.verify_signature(SECRET, both, body, ts)


def test_provider_verify_request_uses_configured_secret():
    body = b"{}"
    ts = int(time.time())
    assert recall.RecallProvider(FAKE_CFG).verify_request(_sign(body, ts), body, ts)
    unset = recall.RecallConfig("ap-northeast-1", "k", None)
    assert not recall.RecallProvider(unset).verify_request(_sign(body, ts), body, ts)


def test_status_webhook_verifies_stores_and_processes(repo, fake, sent):
    repo.upsert_event(_event("e1"))
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=fake)
    client = TestClient(main.app)
    body = json.dumps(_status_body("bot1", "in_call_recording")).encode()
    assert client.post("/webhooks/meeting-bot/status", content=body).status_code == 401
    ts = int(time.time())
    bad = _sign(body, ts)
    bad["webhook-signature"] = "v1,AAAA"
    assert client.post("/webhooks/meeting-bot/status", content=body,
                       headers=bad).status_code == 401
    assert repo.list_pending_meeting_bot_webhooks() == []  # 照合前は何も置かない
    res = client.post("/webhooks/meeting-bot/status", content=body, headers=_sign(body, ts))
    assert res.status_code == 200 and res.json() == {"ok": True, "duplicate": False}
    # 応答の後ろの処理で反映される（TestClient は後ろの処理を終えてから返る）
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.in_call
    hook = repo._meeting_bot_webhooks["msg_1"]
    assert hook.status == MeetingBotWebhookStatus.done and hook.event == "bot.in_call_recording"
    # 同じ webhook-id の再送は置かない・処理しない
    res = client.post("/webhooks/meeting-bot/status", content=body, headers=_sign(body, ts))
    assert res.json()["duplicate"] is True


def test_status_webhook_transcript_lifecycle_end_to_end(repo, fake, sent):
    """録音 → 文字起こしを頼む → できあがり → 管理 API で見える、を受け口から通す。"""
    repo.upsert_event(_event("e1"))
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=fake)
    client = TestClient(main.app)
    ts = int(time.time())
    for i, payload in enumerate([_status_body("bot1", "done"),
                                 _artifact_body("recording.done", "bot1"),
                                 _artifact_body("transcript.done", "bot1", transcript="tr-rec1")]):
        raw = json.dumps(payload).encode()
        res = client.post("/webhooks/meeting-bot/status", content=raw,
                          headers=_sign(raw, ts, msg_id=f"msg_{i}"))
        assert res.status_code == 200
    admin = TestClient(main.app, headers=ADMIN_AUTH)
    view = admin.get("/api/meeting-bot/bots/e1").json()
    assert view["bot"]["transcript_status"] == "done" and view["bot"]["title"] == "会議e1"
    assert view["transcript"]["utterances"][0]["speaker"] == "山田"


def test_failed_processing_is_retried_by_sweeper(repo, fake, sent):
    repo.upsert_event(_event("e1"))
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=fake)

    def broken(transcript_id):
        raise AmbiguousError("timeout")

    fake.fetch_transcript = broken
    client = TestClient(main.app)
    raw = json.dumps(_artifact_body("transcript.done", "bot1", transcript="tr1")).encode()
    res = client.post("/webhooks/meeting-bot/status", content=raw,
                      headers=_sign(raw, int(time.time())))
    assert res.status_code == 200  # 処理の失敗で業者に再送させない（受信箱でやり直す）
    [hook] = repo.list_pending_meeting_bot_webhooks()
    assert hook.attempts == 1 and "AmbiguousError" in hook.last_error
    later = hook.received_at + timedelta(minutes=5)
    # 直後の分は拾わない
    assert mbs.process_pending(repo, hook.received_at, provider=fake) == {
        "processed": 0, "failed": 0}
    del fake.fetch_transcript  # 業者が直った
    assert mbs.process_pending(repo, later, provider=fake)["processed"] == 1
    assert repo.get_meeting_bot("e1").transcript_status == TranscriptStatus.done


def test_sweeper_gives_up_after_max_attempts(repo, fake):
    hook = mbs.receive_webhook(repo, source="status", webhook_id="m1",
                               body={"event": "transcript.done", "data": {"bot": {"id": "bot1"}}},
                               now=T0)
    repo.upsert_event(_event("e1"))
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=fake)
    fake.fetch_transcript = lambda tid: (_ for _ in ()).throw(ProviderError("x"))
    b = repo.get_meeting_bot("e1")
    b.transcript_id = "tr1"
    repo.save_meeting_bot(b)
    for i in range(mbs.WEBHOOK_MAX_ATTEMPTS):
        mbs.process_pending(repo, T0 + timedelta(minutes=5 * (i + 1)), provider=fake)
    assert repo.list_pending_meeting_bot_webhooks() == []
    assert repo._meeting_bot_webhooks[hook.webhook_id].status == MeetingBotWebhookStatus.failed


def test_relay_task_runs_sweeper(repo, fake, monkeypatch):
    called = []
    monkeypatch.setattr(mbs, "process_pending", lambda repo, now: called.append(now) or {})
    monkeypatch.setattr(main.relay, "process", lambda repo, now: {})
    client = TestClient(main.app, headers=ADMIN_AUTH)
    assert client.post("/tasks/relay").status_code == 200
    assert called


def test_realtime_webhook_checks_token_and_signature(repo, fake, monkeypatch):
    monkeypatch.setenv("MEETING_BOT_WEBHOOK_TOKEN", "tok123")
    client = TestClient(main.app)
    raw = json.dumps({"event": "participant_events.join",
                      "data": {"bot": {"id": "b1"}, "data": {}}}).encode()
    signed = _sign(raw, int(time.time()), msg_id="rt_1")
    assert client.post("/webhooks/meeting-bot/rt/wrong", content=raw,
                       headers=signed).status_code == 404
    assert client.post("/webhooks/meeting-bot/rt/tok123", content=raw).status_code == 401
    res = client.post("/webhooks/meeting-bot/rt/tok123", content=raw, headers=signed)
    assert res.status_code == 200 and res.json()["duplicate"] is False
    assert repo._meeting_bot_webhooks["rt_1"].source == "realtime"


def test_realtime_url_uses_public_base(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://agent.example.org/")
    monkeypatch.setenv("MEETING_BOT_WEBHOOK_TOKEN", "tok123")
    assert mbs.realtime_url() == "https://agent.example.org/webhooks/meeting-bot/rt/tok123"


# --- 管理 API --------------------------------------------------------------
def test_admin_toggle_join_leave(repo, fake):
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


def test_admin_join_by_url_list_and_leave(repo, fake):
    client = TestClient(main.app, headers=ADMIN_AUTH)
    assert client.post("/api/meeting-bot/bots",
                       json={"meeting_url": "https://example.com/x"}).status_code == 400
    bot = client.post("/api/meeting-bot/bots",
                      json={"meeting_url": MEET, "title": "テスト"}).json()
    assert bot["adhoc"] is True and bot["status"] == "scheduled" and bot["title"] == "テスト"
    items = client.get("/api/meeting-bot/bots").json()["items"]
    assert [b["event_id"] for b in items] == [bot["event_id"]]
    view = client.post(f"/api/meeting-bot/bots/{bot['event_id']}/leave").json()
    assert view["bot"]["status"] == "cancelled" and view["transcript"] is None
    assert client.get("/api/meeting-bot/bots/nope").status_code == 404
    audit = [a.action for a in repo.list_audit_logs()] if hasattr(repo, "list_audit_logs") else []
    assert not audit or "meeting_bot.join_url" in audit


def test_admin_status_lists_missing_names_only(repo, monkeypatch):
    monkeypatch.setenv("RECALL_API_KEY", "super-secret-key")
    monkeypatch.delenv("RECALL_WEBHOOK_VERIFICATION_SECRET", raising=False)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("PUBSUB_PUSH_AUDIENCE", raising=False)
    monkeypatch.delenv("MEETING_BOT_WEBHOOK_TOKEN", raising=False)
    client = TestClient(main.app, headers=ADMIN_AUTH)
    res = client.get("/api/meeting-bot/status")
    data = res.json()
    assert data["ready"] is False and data["region"] == "ap-northeast-1"
    assert data["missing"] == ["RECALL_WEBHOOK_VERIFICATION_SECRET", "PUBLIC_BASE_URL",
                               "meeting-bot-webhook-token"]
    assert "super-secret-key" not in res.text


def test_status_events_out_of_order_do_not_regress(repo, sent):
    """業者が数秒のうちに続けて送った状態が逆順に処理されても、新しい状態を保つ（本番で起きた）。"""
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    newer = _status_body("bot1", "in_call_recording", at="2026-12-08T09:43:43Z")
    older = _status_body("bot1", "in_waiting_room", at="2026-12-08T09:43:39Z")
    mbs.apply_events(repo, p.parse_webhook(newer), T0, p)
    mbs.apply_events(repo, p.parse_webhook(older), T0, p)
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.in_call
    assert bot.joined_at == datetime(2026, 12, 8, 18, 43, 43)
    assert sent == []  # 古い「待合室」で承認の知らせを出さない
    # 時刻の無い知らせは、届いた順に反映する（従来どおり）
    ended = {"event": "bot.call_ended",
             "data": {"bot": {"id": "bot1"}, "data": {"code": "call_ended"}}}
    mbs.apply_events(repo, p.parse_webhook(ended), T0, p)
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.left


@pytest.mark.parametrize("code", ["in_call_not_recording", "in_call_recording"])
def test_status_applied_while_notice_is_being_sent_is_kept(repo, monkeypatch, code):
    """待合室の知らせを送っている間に「参加中」が処理されても、参加中のまま残る（本番で起きた）。"""
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    sent = []

    def slow_notify(repo, text, now, kind, urgent=False):
        sent.append(text)
        mbs.apply_events(repo, p.parse_webhook(
            _status_body("bot1", code, at="2026-12-08T09:57:05Z")), T0, p)
        return True
    monkeypatch.setattr(mbs, "notify_sed", slow_notify)
    waiting = p.parse_webhook(_status_body("bot1", "in_waiting_room", at="2026-12-08T09:57:01Z"))
    mbs.apply_events(repo, waiting, T0, p)
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.in_call
    assert bot.joined_at == datetime(2026, 12, 8, 18, 57, 5)
    assert bot.notified == ["waiting_room"] and len(sent) == 1
    mbs.apply_events(repo, waiting, T0, p)  # 再送でも二度は知らせない
    assert len(sent) == 1
    # 参加中として残るので、上限時間の見張りが働く
    late = datetime(2026, 12, 8, 18, 57, 5) + timedelta(
        minutes=repo.get_settings().meeting_bot.max_minutes)
    assert mbs.enforce_limits(repo, late, p) == {"left": ["e1"]}


def test_failed_notice_is_not_marked_as_sent(repo, monkeypatch):
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    monkeypatch.setattr(mbs, "notify_sed", lambda *a, **k: False)
    mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "in_waiting_room")), T0, p)
    assert repo.get_meeting_bot("e1").notified == []


def test_recording_start_is_kept_even_when_processed_late(repo, sent):
    """録音の開始・参加の時刻は、知らせがどの順に処理されても業者の時刻で残る。"""
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    for code, at in [("call_ended", "2026-12-08T11:00:00Z"),
                     ("in_call_recording", "2026-12-08T09:57:06Z"),
                     ("in_call_not_recording", "2026-12-08T09:57:05Z")]:
        mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", code, at=at)), T0, p)
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.left
    assert bot.joined_at == datetime(2026, 12, 8, 18, 57, 5)
    assert bot.recording_started_at == datetime(2026, 12, 8, 18, 57, 6)


def test_status_applied_while_requesting_transcript_is_kept(repo, sent):
    """文字起こしを業者に頼んでいる間に届いた状態を、古い記録で上書きしない。"""
    repo.upsert_event(_event("e1"))
    p = FakeProvider()
    mbs.join_now(repo, repo.get_event("e1"), T0, provider=p)
    original = p.request_transcript

    def slow_request(recording_id, setting):
        mbs.apply_events(repo, p.parse_webhook(_status_body("bot1", "done")), T0, p)
        return original(recording_id, setting)
    p.request_transcript = slow_request
    mbs.apply_events(repo, p.parse_webhook(_artifact_body("recording.done", "bot1")), T0, p)
    bot = repo.get_meeting_bot("e1")
    assert bot.status == MeetingBotStatus.left
    assert bot.transcript_status == TranscriptStatus.requested and bot.recording_id == "rec1"


def test_firestore_update_retries_on_latest_record():
    """Firestore の更新は、取り合いになったら最新を読み直してから書く（通信は偽物）。"""
    from google.api_core.exceptions import Aborted
    from google.auth.credentials import AnonymousCredentials
    from google.cloud import firestore
    from google.cloud.firestore_v1 import _helpers
    from google.cloud.firestore_v1.types import document, write
    from google.cloud.firestore_v1.types import firestore as fs

    from app.firestore_repo import FirestoreRepository
    from app.models import MeetingBot

    client = firestore.Client(project="test-project", credentials=AnonymousCredentials())
    base = MeetingBot(event_id="e1", provider="fake", bot_id="b1", meeting_url=MEET,
                      status=MeetingBotStatus.waiting_room, event_start=T0, join_at=T0,
                      created_at=T0, updated_at=T0)
    store = {"doc": base.model_dump(mode="json")}
    written = []

    class FakeApi:
        def begin_transaction(self, **kw):
            return fs.BeginTransactionResponse(transaction=b"tx")

        def batch_get_documents(self, request, **kw):
            assert request["transaction"] == b"tx"
            yield fs.BatchGetDocumentsResponse(
                read_time=datetime(2026, 12, 8, tzinfo=UTC),
                found=document.Document(name=request["documents"][0],
                                        create_time=datetime(2026, 12, 8, tzinfo=UTC),
                                        update_time=datetime(2026, 12, 8, tzinfo=UTC),
                                        fields=_helpers.encode_dict(store["doc"])))

        def commit(self, request, **kw):
            writes = request["writes"]
            if not written:  # 1回目は、別の Webhook が先に「参加中」を書いた
                written.append(None)
                store["doc"] = base.model_copy(update={
                    "status": MeetingBotStatus.in_call, "joined_at": T0}).model_dump(mode="json")
                raise Aborted("contention")
            written.append(_helpers.decode_dict(writes[0].update.fields, client))
            return fs.CommitResponse(write_results=[write.WriteResult()],
                                     commit_time=datetime(2026, 12, 8, tzinfo=UTC))

        def rollback(self, **kw):
            pass

    client._firestore_api_internal = FakeApi()
    fr = FirestoreRepository.__new__(FirestoreRepository)
    fr._db = client

    def mark(b):
        b.notified.append("waiting_room")
        return True
    bot = fr.update_meeting_bot("e1", mark)
    assert bot.status == MeetingBotStatus.in_call and bot.notified == ["waiting_room"]
    assert written[-1]["status"] == "in_call" and written[-1]["joined_at"] == T0.isoformat()
    assert written[-1]["notified"] == ["waiting_room"]
