"""会議ボット M-2: 参加者と会員の結び付け・定足数の見張り（docs/meeting-bot-design.md §4・§9）。

Recall のリアルタイムの受け口の本文（入退室）を固定データにして、結び付け・定足数の判定・
知らせの回数を確かめる。現在時刻は引数で渡す。
"""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import main
from app.deps import set_repo
from app.guardrails import decide_send
from app.meeting_bot import presence, recall
from app.meeting_bot import quorum as q
from app.meeting_bot import service as mbs
from app.models import (
    CommitteeSeat,
    Event,
    EventStatus,
    EventType,
    MeetingBot,
    MeetingBotParticipant,
    MeetingBotSetting,
    MeetingBotStatus,
    Member,
    MemberStatus,
    ParticipantMatch,
    PresenceEvent,
    QuietHours,
    Settings,
)
from app.repository import InMemoryRepository
from tests.conftest import ADMIN_AUTH

START = datetime(2026, 12, 8, 19, 0)  # 会議の開始（日本時間）
JOINED = START - timedelta(minutes=3)  # ボットが入った時刻
MEET = "https://meet.google.com/abc-defg-hij"
CFG = recall.RecallConfig(region="ap-northeast-1", api_key="k", verification_secret="whsec_eA==")

# 議決に加わる理事 7名（定足数は 2/3 の切り上げで 5名）と、数えない人
VOTING = [
    ("m1", "青木 太郎", "あおき たろう", "理事長", None),
    ("m2", "佐藤 翔平", "さとう しょうへい", "副理事長", None),
    ("m3", "伊藤 純一", "いとう じゅんいち", "副理事長", None),
    ("sed", "服部 健二", "はっとり けんじ", "専務理事", None),
    ("m5", "難波 優子", "なんば ゆうこ", None, "委員長"),
    ("m6", "大野 亮", "おおの りょう", None, "委員長"),
    ("m7", "千葉 康太", "ちば こうた", None, "委員長"),
]
OTHERS = [
    ("m8", "監事 一郎", "かんじ いちろう", "監事", None),
    ("m9", "直前 次郎", "ちょくぜん じろう", "直前理事長", None),
    ("m10", "委員 三郎", "いいん さぶろう", None, "副委員長"),
]


def _utc(dt: datetime) -> str:
    return (dt - timedelta(hours=9)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _pbody(action: str, pid: str, name: str, at: datetime, *, static: str | None = None,
           bot: str = "bot1") -> dict:
    participant = {"id": pid, "name": name, "is_host": False, "platform": "desktop",
                   "extra_data": ({"google_meet": {"static_participant_id": static}}
                                  if static else {})}
    return {"event": f"participant_events.{action}",
            "data": {"bot": {"id": bot, "metadata": {}},
                     "data": {"participant": participant, "action": action, "data": None,
                              "timestamp": {"absolute": _utc(at), "relative": 1.0}}}}


def _apply(repo, bodies: list[dict], now: datetime):
    prov = recall.RecallProvider(CFG)
    events = [ev for b in bodies for ev in prov.parse_webhook(b)]
    return mbs.apply_events(repo, events, now)


@pytest.fixture
def repo():
    r = InMemoryRepository()
    r.save_settings(Settings(quiet_hours=QuietHours(start="00:00", end="00:00"),
                             meeting_bot=MeetingBotSetting(enabled=True)))
    for mid, name, kana, officer, chair in VOTING + OTHERS:
        r.upsert_member(Member(
            member_id=mid, name=name, kana=kana, officer_role=officer,
            committees=[CommitteeSeat(committee="X委員会", role=chair)] if chair else [],
            line_user_id="Used" if mid == "sed" else None))
    r.upsert_event(Event(event_id="e1", type=EventType.理事会, title="第1回理事会",
                         datetime_start=START, meet_url=MEET, status=EventStatus.open))
    r.save_meeting_bot(MeetingBot(event_id="e1", provider="fake", bot_id="bot1",
                                  status=MeetingBotStatus.in_call, meeting_url=MEET,
                                  event_start=START, join_at=JOINED, created_at=JOINED,
                                  updated_at=JOINED, joined_at=JOINED))
    set_repo(r)
    yield r
    set_repo(None)


@pytest.fixture
def sent(monkeypatch):
    out = []

    def fake_notify(repo, text, now, kind, urgent=False):
        out.append((text, urgent))
        return True
    monkeypatch.setattr(presence, "notify_sed", fake_notify)
    monkeypatch.setattr(mbs, "notify_sed", fake_notify)
    return out


def _join_all(repo, names: list[str], at: datetime = JOINED):
    return _apply(repo, [_pbody("join", str(100 * (i + 1)), n, at, static=f"s{i}")
                         for i, n in enumerate(names)], at)


# --- 表示名と会員 --------------------------------------------------------------
def _members(repo):
    return [m for m in repo.list_members() if m.is_current]


def test_name_key_folds_width_space_brackets_and_kana():
    assert q.name_key("青木　太郎（猪苗代ＪＣ）") == "青木太郎"
    assert q.name_key("アオキ タロウ") == q.name_key("あおき たろう")
    assert q.name_key("ｱｵｷ") == "あおき"


@pytest.mark.parametrize("display,expected,how", [
    ("青木 太郎", "m1", ParticipantMatch.name),
    ("青木太郎（株式会社青木）", "m1", ParticipantMatch.name),
    ("あおき たろう", "m1", ParticipantMatch.name),
    ("Taro Aoki", "m1", ParticipantMatch.romaji),
    ("Shohei Sato", "m2", ParticipantMatch.romaji),
    ("ito junichi", "m3", ParticipantMatch.romaji),
    ("Kenji Hattori", "sed", ParticipantMatch.romaji),
    ("Yuko Namba", "m5", ParticipantMatch.romaji),
    ("Ryo Ohno", "m6", ParticipantMatch.romaji),
    ("千葉", "m7", ParticipantMatch.surname),
    ("Aoki", None, ParticipantMatch.none),  # ローマ字の1語は取り違えやすいので推定しない
    ("知らない人", None, ParticipantMatch.none),
    ("", None, ParticipantMatch.none),
])
def test_match_member(repo, display, expected, how):
    assert q.match_member(_members(repo), display, None) == (expected, how)


def test_match_member_by_email_nickname_and_ambiguity(repo):
    m = repo.get_member("m6")
    m.contact.email = "Ryo@Example.com"
    m.nicknames = ["りょうちゃん"]
    repo.upsert_member(m)
    members = _members(repo)
    assert q.match_member(members, "iPhone", "ryo@example.com") == ("m6", ParticipantMatch.email)
    assert q.match_member(members, "リョウチャン", None) == ("m6", ParticipantMatch.nickname)
    # 同じ名字が2人いれば、名字だけでは推定しない
    repo.upsert_member(Member(member_id="m11", name="千葉 次郎", status=MemberStatus.active))
    assert q.match_member(_members(repo), "千葉", None) == (None, ParticipantMatch.none)


# --- 理事と定足数 ----------------------------------------------------------------
def test_voting_members_and_quorum(repo):
    setting = MeetingBotSetting()
    voting = q.voting_members(_members(repo), setting)
    # 監事・直前理事長・副委員長は数えない
    assert {m.member_id for m in voting} == {v[0] for v in VOTING}
    event = repo.get_event("e1")
    assert q.quorum_for(event, 7, setting) == 5  # 7 × 2/3 = 4.67 → 5
    event.quorum = 6
    assert q.quorum_for(event, 7, setting) == 6  # 会議に定足数が入っていればそれ
    assert q.watches_quorum(event, setting)
    five = Event(event_id="g", type=EventType.五役会, title="五役会", datetime_start=START)
    assert not q.watches_quorum(five, setting)
    assert not q.watches_quorum(None, setting)


def _participant(member_id: str, *events: tuple[datetime, str]) -> MeetingBotParticipant:
    return MeetingBotParticipant(event_id="e1", participant_id=member_id, key=member_id,
                                 name=member_id, member_id=member_id, updated_at=START,
                                 events=[PresenceEvent(at=t, action=a) for t, a in events])


def _compute(repo, participants, now, until=None):
    return q.compute(event=repo.get_event("e1"), members=repo.list_members(),
                     participants=participants, setting=MeetingBotSetting(),
                     observed_from=JOINED, until=until, now=now)


def test_compute_short_reconnect_is_not_a_lapse(repo):
    ps = [_participant(v[0], (JOINED, "join")) for v in VOTING[:5]]  # ちょうど5名
    t = START + timedelta(minutes=10)
    ps[0].events += [PresenceEvent(at=t, action="leave"),
                     PresenceEvent(at=t + timedelta(seconds=15), action="join")]
    r = _compute(repo, ps, now=START + timedelta(minutes=30))
    assert r.snapshot.met is True and r.snapshot.present == 5 and r.snapshot.lapses == []


def test_compute_lapse_waits_for_grace_and_records_who_left(repo):
    ps = [_participant(v[0], (JOINED, "join")) for v in VOTING[:5]]
    t = START + timedelta(minutes=10)
    ps[1].events.append(PresenceEvent(at=t, action="leave"))
    # 退出から30秒: まだ回線の切断かもしれないので欠けたとしない
    r = _compute(repo, ps, now=t + timedelta(seconds=30))
    assert r.snapshot.met is True and r.snapshot.lapses == []
    # 60秒を過ぎて戻らない: 退出の時刻から欠けた
    r = _compute(repo, ps, now=t + timedelta(seconds=61))
    assert r.snapshot.met is False and r.snapshot.present == 4
    [lapse] = r.snapshot.lapses
    assert lapse.start == t and lapse.end is None and lapse.left_member_id == "m2"
    # 別の理事が来て戻った
    ps.append(_participant("m6", (t + timedelta(minutes=5), "join")))
    r = _compute(repo, ps, now=t + timedelta(minutes=6))
    assert r.snapshot.met is True
    assert r.snapshot.lapses[0].end == t + timedelta(minutes=5)


def test_compute_order_of_arrival_does_not_matter(repo):
    t = START + timedelta(minutes=10)
    a = _participant("m1", (JOINED, "join"), (t, "leave"), (t + timedelta(minutes=2), "join"))
    b = _participant("m1", (t + timedelta(minutes=2), "join"), (t, "leave"), (JOINED, "join"))
    assert q.participant_spans(a) == q.participant_spans(b)


def test_compute_short_at_start_and_before_start(repo):
    ps = [_participant(v[0], (JOINED, "join")) for v in VOTING[:3]]
    before = _compute(repo, ps, now=START - timedelta(minutes=1))
    assert before.since is None and before.snapshot.lapses == []  # 開始前は判定しない
    r = _compute(repo, ps, now=START + timedelta(minutes=1))
    assert r.since == START and r.snapshot.lapses[0].start == START
    assert r.snapshot.lapses[0].left_member_id is None


def test_one_member_on_two_devices_counts_once(repo):
    ps = [_participant(v[0], (JOINED, "join")) for v in VOTING[:4]]
    ps.append(_participant("m1", (JOINED, "join")))  # 理事長がスマホでも入った
    r = _compute(repo, ps, now=START + timedelta(minutes=1))
    assert r.snapshot.present == 4 and r.snapshot.met is False


# --- Webhook から知らせまで ----------------------------------------------------
def test_webhooks_record_participants_and_notify_lapse_once(repo, sent):
    _join_all(repo, ["青木 太郎", "Shohei Sato", "伊藤 純一", "服部 健二", "難波 優子",
                     "猪苗代青年会議所"])
    parts = repo.list_meeting_bot_participants("e1")
    assert len(parts) == 6
    assert {p.member_id for p in parts} == {"m1", "m2", "m3", "sed", "m5", None}
    bot = repo.get_meeting_bot("e1")
    assert bot.quorum is None or bot.quorum.met is not False  # 開始前は判定しない
    assert sent == []

    t = START + timedelta(minutes=20)
    _apply(repo, [_pbody("leave", "200", "Shohei Sato", t, static="s1")], t)
    assert sent == []  # 60秒は待つ
    # 5分おきの処理で、猶予が過ぎたことに気づく
    presence.watch(repo, t + timedelta(minutes=1, seconds=5))
    assert len(sent) == 1
    text, urgent = sent[0]
    assert "定足数を欠きました" in text and "出席 4名／定足数 5名" in text
    assert "佐藤 翔平さんが 19:20 に退出" in text and urgent is True
    # 同じ状態でもう一度判定しても、二度は知らせない
    presence.watch(repo, t + timedelta(minutes=2))
    assert len(sent) == 1

    # 入り直す（Meet の番号は変わるが、固定 ID で同じ人）
    back = t + timedelta(minutes=4)
    _apply(repo, [_pbody("join", "1200", "Shohei Sato", back, static="s1")], back)
    assert len(repo.list_meeting_bot_participants("e1")) == 6
    assert len(sent) == 2 and "定足数を満たしました" in sent[1][0]
    assert "19:20〜19:24 は欠けていました" in sent[1][0]
    snap = repo.get_meeting_bot("e1").quorum
    assert snap.met is True and len(snap.lapses) == 1


def test_reconnect_within_grace_sends_nothing(repo, sent):
    _join_all(repo, ["青木 太郎", "佐藤 翔平", "伊藤 純一", "服部 健二", "難波 優子"])
    t = START + timedelta(minutes=10)
    _apply(repo, [_pbody("leave", "100", "青木 太郎", t, static="s0")], t)
    rejoin = t + timedelta(seconds=15)  # 本番でも見た、15秒の切断
    _apply(repo, [_pbody("join", "1100", "青木 太郎", rejoin, static="s0")], rejoin)
    presence.watch(repo, t + timedelta(minutes=5))
    assert sent == []
    assert repo.get_meeting_bot("e1").quorum.lapses == []


def test_short_at_start_is_notified(repo, sent):
    _join_all(repo, ["青木 太郎", "佐藤 翔平", "伊藤 純一"])
    presence.watch(repo, START + timedelta(seconds=30))
    assert len(sent) == 1
    assert "開始時刻（19:00）の時点で定足数に達していません（出席 3名／定足数 5名）" in sent[0][0]


def test_duplicate_webhook_is_ignored(repo, sent):
    body = _pbody("join", "100", "青木 太郎", JOINED, static="s0")
    assert _apply(repo, [body], JOINED)["updated"] == 1
    assert _apply(repo, [body], JOINED)["updated"] == 0
    [p] = repo.list_meeting_bot_participants("e1")
    assert len(p.events) == 1


def test_no_notice_after_bot_left_and_lapse_closed_at_end(repo, sent):
    _join_all(repo, ["青木 太郎", "佐藤 翔平", "伊藤 純一", "服部 健二", "難波 優子"])
    end = START + timedelta(hours=1)
    bodies = [_pbody("leave", str(100 * (i + 1)), n, end, static=f"s{i}")
              for i, n in enumerate(["青木 太郎", "佐藤 翔平"])]
    _apply(repo, bodies, end)
    status = {"event": "bot.call_ended", "data": {"bot": {"id": "bot1"}, "data": {
        "code": "call_ended", "updated_at": _utc(end + timedelta(seconds=30))}}}
    _apply(repo, [status], end + timedelta(seconds=30))
    presence.watch(repo, end + timedelta(minutes=5))
    assert sent == []  # 会議が終わった後は知らせない
    assert repo.get_meeting_bot("e1").status == MeetingBotStatus.left


def test_adhoc_bot_lists_participants_without_quorum(repo, sent):
    repo.save_meeting_bot(MeetingBot(event_id="adhoc-1", provider="fake", bot_id="bot9",
                                     adhoc=True, title="テスト", status=MeetingBotStatus.in_call,
                                     meeting_url=MEET, event_start=START, join_at=START,
                                     created_at=START, updated_at=START, joined_at=START))
    _apply(repo, [_pbody("join", "1", "青木 太郎", START, static="x", bot="bot9")], START)
    view = presence.live_view(repo, "adhoc-1", START + timedelta(minutes=1))
    assert view["watches_quorum"] is False and view["quorum"] is None
    assert view["participants"][0]["member_id"] == "m1"
    assert sent == []


# --- 管理画面の操作 ------------------------------------------------------------
def test_assign_member_remembers_alias_for_next_meeting(repo, sent):
    _join_all(repo, ["Taro A.", "猪苗代青年会議所"])
    parts = {p.name: p for p in repo.list_meeting_bot_participants("e1")}
    assert parts["Taro A."].match == ParticipantMatch.none
    presence.assign_member(repo, "e1", parts["Taro A."].participant_id, "m1", actor="sed",
                           now=JOINED)
    presence.assign_member(repo, "e1", parts["猪苗代青年会議所"].participant_id, None,
                           actor="sed", now=JOINED)
    # 次の会議では自動で結び付く（会員ではないと決めた表示名も覚えている）
    repo.save_meeting_bot(MeetingBot(event_id="e2", provider="fake", bot_id="bot2",
                                     status=MeetingBotStatus.in_call, meeting_url=MEET,
                                     event_start=START, join_at=START, created_at=START,
                                     updated_at=START, joined_at=START))
    _apply(repo, [_pbody("join", "1", "Taro A.", START, static="y1", bot="bot2"),
                  _pbody("join", "2", "猪苗代青年会議所", START, static="y2", bot="bot2")], START)
    nxt = {p.name: p for p in repo.list_meeting_bot_participants("e2")}
    assert nxt["Taro A."].member_id == "m1" and nxt["Taro A."].match == ParticipantMatch.alias
    assert nxt["猪苗代青年会議所"].member_id is None
    assert nxt["猪苗代青年会議所"].match == ParticipantMatch.alias


def test_room_attendees_count_toward_quorum(repo, sent):
    _join_all(repo, ["青木 太郎", "佐藤 翔平", "伊藤 純一", "服部 健二"])
    presence.add_room_attendee(repo, "e1", "m5", JOINED, JOINED)
    now = START + timedelta(minutes=1)
    presence.watch(repo, now)
    assert sent == [] and repo.get_meeting_bot("e1").quorum.met is True
    [room] = [p for p in repo.list_meeting_bot_participants("e1") if p.room]
    left = START + timedelta(minutes=30)
    presence.room_attendee_leave(repo, "e1", room.participant_id, left, left)
    presence.watch(repo, left + timedelta(minutes=2))
    assert len(sent) == 1 and "難波 優子さんが 19:30 に退出" in sent[0][0]
    presence.remove_room_attendee(repo, "e1", room.participant_id, left)
    assert not any(p.room for p in repo.list_meeting_bot_participants("e1"))
    with pytest.raises(presence.PresenceError):
        presence.add_room_attendee(repo, "e1", "nobody", left, left)


def test_admin_live_view_and_actions(repo, sent):
    _join_all(repo, ["青木 太郎", "佐藤 翔平", "伊藤 純一", "服部 健二", "Taro A."])
    client = TestClient(main.app, headers=ADMIN_AUTH)
    res = client.get("/api/meeting-bot/bots/e1/live")
    assert res.status_code == 200
    view = res.json()
    assert view["watches_quorum"] is True and view["quorum"]["quorum"] == 5
    states = {r["member_id"]: r["state"] for r in view["voting"]}
    assert states["m1"] == "present" and states["m5"] == "absent"
    unknown = next(p for p in view["participants"] if p["name"] == "Taro A.")
    assert unknown["member_id"] is None and unknown["match"] == "none"
    assert view["members"][0]["voting"] is True  # 選ぶ一覧は理事が先

    res = client.put(f"/api/meeting-bot/bots/e1/participants/{unknown['participant_id']}",
                     json={"member_id": "m6"})
    assert res.status_code == 200
    assert {r["member_id"]: r["state"] for r in res.json()["voting"]}["m6"] == "present"

    res = client.post("/api/meeting-bot/bots/e1/room-attendees",
                      json={"member_id": "m7", "at": "18:58"})
    assert res.status_code == 200
    room = next(p for p in res.json()["participants"] if p["room"])
    assert room["member_id"] == "m7" and room["state"] == "present"
    res = client.post(f"/api/meeting-bot/bots/e1/room-attendees/{room['participant_id']}/leave",
                      json={})
    assert res.status_code == 200
    res = client.delete(f"/api/meeting-bot/bots/e1/room-attendees/{room['participant_id']}")
    assert res.status_code == 200 and not any(p["room"] for p in res.json()["participants"])

    assert client.get("/api/meeting-bot/bots/none/live").status_code == 404
    assert client.put("/api/meeting-bot/bots/e1/participants/zzz",
                      json={"member_id": "m1"}).status_code == 404
    assert client.post("/api/meeting-bot/bots/e1/room-attendees",
                       json={"member_id": "m7", "at": "7pm"}).status_code == 400


# --- 夜の会議でも届く知らせ -----------------------------------------------------
def test_urgent_notice_skips_quiet_hours_and_daily_limit_but_not_kill_switch(repo):
    s = repo.get_settings()
    s.quiet_hours = QuietHours(start="21:00", end="08:00")
    late = datetime(2026, 12, 8, 21, 30)
    assert decide_send(repo, "sed", now=late, settings=s).reason == "quiet_hours"
    assert decide_send(repo, "sed", now=late, settings=s, urgent=True).send is True
    s.kill_switch = True
    assert decide_send(repo, "sed", now=late, settings=s, urgent=True).reason == "kill_switch"


def test_burst_right_after_bot_joins_late_is_not_notified(repo, sent):
    """会議の途中でボットを入れると、すでにいた参加者の入室が1件ずつ届く。そろう前に知らせない。"""
    late = START + timedelta(minutes=10)
    bot = repo.get_meeting_bot("e1")
    bot.joined_at = late
    repo.save_meeting_bot(bot)
    names = ["青木 太郎", "佐藤 翔平", "伊藤 純一", "服部 健二", "難波 優子"]
    for i, n in enumerate(names):  # 1件ずつ、数秒おきに処理される
        at = late + timedelta(seconds=2 * i)
        _apply(repo, [_pbody("join", str(i), n, late, static=f"s{i}")], at)
    presence.watch(repo, late + timedelta(minutes=5))
    assert sent == []
    assert repo.get_meeting_bot("e1").quorum.lapses == []


def test_later_lapse_is_notified_even_if_an_earlier_one_vanished(repo, sent):
    """後から届いた入室で前の欠けが消えても、次の欠けを知らせそびれない。"""
    _join_all(repo, ["青木 太郎", "佐藤 翔平", "伊藤 純一", "服部 健二"])
    presence.watch(repo, START + timedelta(minutes=2))
    assert len(sent) == 1  # 開始時点で4名
    # 遅れて届いた入室（ボットが入ったときからいた）で、開始時点の欠けは無かったことになる
    _apply(repo, [_pbody("join", "900", "難波 優子", JOINED, static="s9")],
           START + timedelta(minutes=3))
    assert repo.get_meeting_bot("e1").quorum.lapses == []
    assert len(sent) == 2 and "定足数を満たしています" in sent[1][0]  # 欠けましたのままにしない
    t = START + timedelta(minutes=20)
    _apply(repo, [_pbody("leave", "100", "青木 太郎", t, static="s0")], t)
    presence.watch(repo, t + timedelta(minutes=2))
    assert len(sent) == 3 and "青木 太郎さんが 19:20 に退出" in sent[2][0]


def test_minute_task_watches_only_bots_in_call(repo, sent, monkeypatch):
    _join_all(repo, ["青木 太郎", "佐藤 翔平", "伊藤 純一"])
    seen = []
    real = presence.evaluate
    monkeypatch.setattr(presence, "evaluate",
                        lambda repo, bot, now, **kw: seen.append(bot.event_id) or real(
                            repo, bot, now, **kw))
    client = TestClient(main.app, headers=ADMIN_AUTH)
    res = client.post("/tasks/meeting-bot")
    assert res.status_code == 200 and seen == ["e1"]
    assert TestClient(main.app).post("/tasks/meeting-bot").status_code in (401, 403)


def test_relinking_that_erases_a_notified_lapse_sends_all_clear(repo, sent):
    _join_all(repo, ["青木 太郎", "佐藤 翔平", "伊藤 純一", "服部 健二", "Taro A."])
    presence.watch(repo, START + timedelta(minutes=2))
    assert len(sent) == 1 and "達していません" in sent[0][0]
    taro = next(p for p in repo.list_meeting_bot_participants("e1") if p.name == "Taro A.")
    presence.assign_member(repo, "e1", taro.participant_id, "m6", actor="sed",
                           now=START + timedelta(minutes=3))
    assert repo.get_meeting_bot("e1").quorum.lapses == []
    assert len(sent) == 2 and "定足数を満たしています（出席 5名／定足数 5名" in sent[1][0]
    presence.watch(repo, START + timedelta(minutes=4))
    assert len(sent) == 2
