"""日程調整（docs/schedule-poll-design.md）のテスト。"""
import pytest
from fastapi.testclient import TestClient

from app import main
from app import schedule_poll as sp
from app.deps import set_repo
from app.models import EventType, Member, PollStatus
from app.repository import InMemoryRepository
from tests.conftest import ADMIN_AUTH

admin = TestClient(main.app, headers=ADMIN_AUTH)
public = TestClient(main.app)
GROUP = "Cgroup"
USERS = {"tok-sed": ("U_sed", "たかゆき"), "tok-a": ("U_a", "さがわ"), "tok-b": ("U_b", "こひ"),
         "tok-x": ("U_x", "部外者")}
GROUP_MEMBERS = {"U_sed", "U_a", "U_b"}


@pytest.fixture
def repo(monkeypatch):
    r = InMemoryRepository()
    r.upsert_member(Member(member_id="m2", name="江口 隆之", officer_role="専務理事",
                           line_user_id="U_sed"))
    r.upsert_member(Member(member_id="m3", name="青木 一郎", officer_role="理事長"))
    r.upsert_member(Member(member_id="m5", name="上田 浩二", officer_role="副理事長"))
    r.upsert_member(Member(member_id="m10", name="杉山 正人"))
    set_repo(r)
    monkeypatch.setenv("LIFF_ID", "2000000000-abcdEFGH")
    monkeypatch.setenv("LINE_LOGIN_CHANNEL_ID", "2000000000")
    sp._token_cache.clear()
    sp._member_cache.clear()

    def verify(token, client_id):
        assert client_id == "2000000000"
        if token not in USERS:
            raise sp.PollError(401, "LINE ログインの確認に失敗しました。")
        sub, name = USERS[token]
        return {"sub": sub, "name": name}

    monkeypatch.setattr(sp, "_verify_id_token_raw", verify)
    monkeypatch.setattr(sp, "_is_group_member_raw", lambda g, u: g == GROUP and u in GROUP_MEMBERS)
    yield r
    set_repo(None)


@pytest.fixture
def pushed(monkeypatch):
    sent = []
    monkeypatch.setattr(sp.line_push, "push_messages",
                        lambda to, msgs: sent.append((to, msgs)) or True)
    return sent


def _create(**overrides) -> dict:
    body = {
        "title": "第2回五役予定者会議", "event_type": "五役会", "fiscal_year": 2027,
        "location": "JC会館 or オンライン", "audience": "五役の皆さま",
        "candidates": [{"start": "2026-11-06T19:00:00"}, {"start": "2026-11-05T19:00:00"}],
        "target_scope": {"kind": "officer", "value": ["理事長", "副理事長", "専務理事"]},
        "group_id": GROUP, "deadline": "2026-10-26T23:59:00",
    } | overrides
    res = admin.post("/api/polls", json=body)
    assert res.status_code == 200, res.text
    return res.json()


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _answer(poll_id, token, answers, **extra):
    return public.put(f"/liff/api/polls/{poll_id}/response", headers=_auth(token),
                      json={"answers": answers} | extra)


def test_create_sorts_candidates_and_lists_unlinked_targets(repo):
    data = _create()
    labels = [c["label"] for c in data["candidates"]]
    assert labels == ["11/5(木) 19:00〜", "11/6(金) 19:00〜"]
    # LINE 未連携の会員も対象者・未回答者に入る
    assert data["pending"] == ["江口 隆之", "青木 一郎", "上田 浩二"]


def test_liff_requires_login_and_group_membership(repo):
    poll_id = _create()["poll"]["poll_id"]
    assert public.get(f"/liff/api/polls/{poll_id}").status_code == 401
    assert public.get(f"/liff/api/polls/{poll_id}", headers=_auth("bad")).status_code == 401
    assert public.get(f"/liff/api/polls/{poll_id}", headers=_auth("tok-x")).status_code == 403
    res = public.get(f"/liff/api/polls/{poll_id}", headers=_auth("tok-a"))
    assert res.status_code == 200
    view = res.json()
    assert view["me"]["linked"] is False
    assert [m["name"] for m in view["members"]] == ["江口 隆之", "青木 一郎", "上田 浩二"]
    assert "line_user_id" not in str(view["responses"])  # 他人の userId は出さない


def test_linked_member_answers_without_choosing(repo):
    poll_id = _create()["poll"]["poll_id"]
    res = _answer(poll_id, "tok-sed", {"c1": "ok", "c2": "ng"}, comment="19:30から")
    assert res.status_code == 200
    view = res.json()
    assert view["me"]["member_name"] == "江口 隆之"
    assert view["responses"][0]["name"] == "江口 隆之"
    assert view["counts"]["c1"]["ok"] == 1
    assert admin.get(f"/api/polls/{poll_id}").json()["pending"] == ["青木 一郎", "上田 浩二"]


def test_unlinked_member_self_selects_once(repo):
    poll_id = _create()["poll"]["poll_id"]
    assert _answer(poll_id, "tok-a", {"c1": "maybe", "c2": "ok"}, member_id="m5").status_code == 200
    # 同じ人を別の LINE で選ぶことはできない
    res = _answer(poll_id, "tok-b", {"c1": "ok", "c2": "ok"}, member_id="m5")
    assert res.status_code == 409
    # 対象外の会員は選べない
    assert _answer(poll_id, "tok-b", {"c1": "ok", "c2": "ok"},
                   member_id="m10").status_code == 400
    # 選ばなければ LINE名で回答
    view = _answer(poll_id, "tok-b", {"c1": "ok", "c2": "ok"}).json()
    names = [r["name"] for r in view["responses"]]
    assert names == ["上田 浩二", "こひ（LINE名）"]
    summary = admin.get(f"/api/polls/{poll_id}").json()
    assert summary["pending"] == ["江口 隆之", "青木 一郎"]
    assert summary["others"][0]["name"] == "こひ（LINE名）"


def test_answer_validation(repo):
    poll_id = _create()["poll"]["poll_id"]
    assert _answer(poll_id, "tok-a", {"c1": "ok"}).status_code == 400  # 全候補に回答が必要
    assert _answer(poll_id, "tok-a", {"c1": "ok", "c2": "yes"}).status_code == 400


def test_closed_poll_rejects_answers(repo):
    poll_id = _create()["poll"]["poll_id"]
    assert admin.post(f"/api/polls/{poll_id}/close").status_code == 200
    assert _answer(poll_id, "tok-a", {"c1": "ok", "c2": "ok"}).status_code == 409


def test_announce_pushes_flex_to_group(repo, pushed):
    poll_id = _create()["poll"]["poll_id"]
    res = admin.post(f"/api/polls/{poll_id}/announce")
    assert res.status_code == 200
    (to, msgs), = pushed
    assert to == GROUP
    flex = msgs[0].to_dict()
    assert flex["type"] == "flex"
    uri = flex["contents"]["footer"]["contents"][0]["action"]["uri"]
    assert uri == f"https://liff.line.me/2000000000-abcdEFGH?poll={poll_id}"
    assert repo.get_poll(poll_id).announced_at is not None


def test_announce_requires_liff_settings(repo, pushed, monkeypatch):
    poll_id = _create()["poll"]["poll_id"]
    monkeypatch.delenv("LIFF_ID")
    assert admin.post(f"/api/polls/{poll_id}/announce").status_code == 400
    assert pushed == []


def test_remind_names_pending_members(repo, pushed):
    poll_id = _create()["poll"]["poll_id"]
    _answer(poll_id, "tok-sed", {"c1": "ok", "c2": "ok"})
    res = admin.post(f"/api/polls/{poll_id}/remind")
    assert res.json()["reminded"] == ["青木 一郎", "上田 浩二"]
    text = pushed[0][1][0].text
    assert "青木 一郎さん・上田 浩二さん" in text and "liff.line.me" in text


def test_decide_creates_event_and_notifies(repo, pushed):
    poll_id = _create()["poll"]["poll_id"]
    res = admin.post(f"/api/polls/{poll_id}/decide", json={"candidate_id": "c2"})
    assert res.status_code == 200
    event = repo.get_event(res.json()["event"]["event_id"])
    assert event.type == EventType.五役会
    assert event.title == "第2回五役予定者会議"
    assert event.fiscal_year == 2027
    assert event.datetime_start.isoformat() == "2026-11-06T19:00:00"
    assert event.status == "open"  # 下書きにしない（予定と出欠にすぐ出る）
    poll = repo.get_poll(poll_id)
    assert poll.status == PollStatus.decided and poll.event_id == event.event_id
    assert "11月6日(金) 19:00〜" in pushed[0][1][0].text
    # 二重に決定しない
    assert admin.post(f"/api/polls/{poll_id}/decide",
                      json={"candidate_id": "c1"}).status_code == 409


def test_decide_carries_answers_to_attendance(repo, pushed):
    """決定した候補日への回答を出欠に写す。○=出席・×=欠席・△=未回答（コメントはメモに）。"""
    poll_id = _create()["poll"]["poll_id"]
    _answer(poll_id, "tok-sed", {"c1": "ng", "c2": "ok"}, comment="19:30から")
    _answer(poll_id, "tok-a", {"c1": "ok", "c2": "maybe"}, member_id="m5")
    _answer(poll_id, "tok-b", {"c1": "ok", "c2": "ng"}, member_id="m3")
    event_id = admin.post(f"/api/polls/{poll_id}/decide",
                          json={"candidate_id": "c2"}).json()["event"]["event_id"]
    sed, vp, pres = (repo.get_attendance(event_id, m) for m in ("m2", "m5", "m3"))
    assert sed.status == "出席" and sed.free_text == "日程調整のコメント: 19:30から"
    assert sed.history[-1].by == "日程調整" and sed.responded_at is not None
    assert vp.status == "未回答" and vp.responded_at is None  # △は本人に答えてもらう
    assert pres.status == "欠席"
    assert pres.history[-1].by == "日程調整（自己申告・LINE未連携）"


def test_self_report_cannot_pick_linked_member(repo, pushed):
    """LINE 連携済みの会員は、別の LINE から自己申告で選べない（画面でも選べない表示）。"""
    poll_id = _create()["poll"]["poll_id"]
    res = _answer(poll_id, "tok-a", {"c1": "ok", "c2": "ok"}, member_id="m2")
    assert res.status_code == 409, res.text
    view = public.get(f"/liff/api/polls/{poll_id}", headers=_auth("tok-a")).json()
    assert next(m for m in view["members"] if m["member_id"] == "m2")["taken"] is True


def test_carry_skips_answers_for_member_linked_elsewhere(repo, pushed):
    """自己申告の後で会員が別の LINE と連携していたら、その回答は出欠に写さない。"""
    poll_id = _create()["poll"]["poll_id"]
    _answer(poll_id, "tok-a", {"c1": "ok", "c2": "ok"}, member_id="m10")
    member = repo.get_member("m10")
    repo.upsert_member(member.model_copy(update={"line_user_id": "U_other"}))
    event_id = admin.post(f"/api/polls/{poll_id}/decide",
                          json={"candidate_id": "c1"}).json()["event"]["event_id"]
    assert repo.get_attendance(event_id, "m10") is None


def test_liff_page_embeds_liff_id(repo, monkeypatch):
    res = public.get("/liff/poll")
    assert res.status_code == 200
    assert 'const LIFF_ID = "2000000000-abcdEFGH"' in res.text
    monkeypatch.delenv("LINE_LOGIN_CHANNEL_ID")
    assert public.get("/liff/poll").status_code == 503


def test_admin_poll_api_is_protected(repo):
    assert public.get("/api/polls").status_code == 401
    assert not "/liff/api/polls/x".startswith(main.PROTECTED_PREFIXES)


# --------------------------------------------------------------------------- #
# 日付だけの候補（京都会議のような終日の行事）
# --------------------------------------------------------------------------- #
ALL_DAY = [{"start": "2027-01-22T19:00:00", "all_day": True},
           {"start": "2027-01-21T00:00:00", "all_day": True}]


def test_all_day_candidates_have_no_time(repo, pushed):
    data = _create(title="2027京都会議", candidates=ALL_DAY)
    assert [c["label"] for c in data["candidates"]] == ["1/21(木)", "1/22(金)"]
    poll = repo.get_poll(data["poll"]["poll_id"])
    # 時刻は 0:00 に揃え、終了時刻は持たない
    assert [(c.start.isoformat(), c.end, c.all_day) for c in poll.candidates] == [
        ("2027-01-21T00:00:00", None, True), ("2027-01-22T00:00:00", None, True)]

    admin.post(f"/api/polls/{poll.poll_id}/announce")
    flex = str(pushed[0][1][0].to_dict())
    assert "・1/21(木)" in flex and "00:00" not in flex

    view = public.get(f"/liff/api/polls/{poll.poll_id}", headers=_auth("tok-a")).json()
    assert [c["label"] for c in view["poll"]["candidates"]] == ["1/21(木)", "1/22(金)"]


def test_all_day_decide_notifies_without_event(repo, pushed):
    poll_id = _create(title="2027京都会議", candidates=ALL_DAY)["poll"]["poll_id"]
    res = admin.post(f"/api/polls/{poll_id}/decide", json={"candidate_id": "c2"})
    assert res.status_code == 200 and res.json()["event"] is None
    poll = repo.get_poll(poll_id)
    assert poll.status == PollStatus.decided and poll.event_id is None
    assert repo.list_events() == []  # 時刻が無いので予定は作らない
    text = pushed[0][1][0].text
    assert "\n1月22日(金)（JC会館 or オンライン）に決まりました" in text and "00:00" not in text


def test_duplicate_candidates_are_rejected(repo):
    body = {"title": "x", "event_type": "五役会", "group_id": GROUP,
            "candidates": [{"start": "2027-01-21T00:00:00", "all_day": True},
                           {"start": "2027-01-21T10:00:00", "all_day": True}]}
    assert admin.post("/api/polls", json=body).status_code == 400


# ---------------------------------------------------------------- 候補日を足す
def _add(poll_id, candidates, **extra):
    return admin.post(f"/api/polls/{poll_id}/candidates",
                      json={"candidates": candidates} | extra)


def test_add_candidates_keeps_answers_and_sorts(repo, pushed):
    poll_id = _create(title="2027京都会議", candidates=ALL_DAY)["poll"]["poll_id"]
    _answer(poll_id, "tok-sed", {"c1": "ok", "c2": "ng"})
    res = _add(poll_id, [{"start": "2027-01-20T09:30:00", "all_day": True}])
    assert res.status_code == 200, res.text
    data = res.json()
    # 既存の ID は回答に使われているので変えず、新しい候補は空いている ID で日付順に並べる
    assert [(c["candidate_id"], c["label"]) for c in data["candidates"]] == [
        ("c3", "1/20(水)"), ("c1", "1/21(木)"), ("c2", "1/22(金)")]
    assert repo.get_poll(poll_id).candidates[0].start.isoformat() == "2027-01-20T00:00:00"
    row = next(r for r in data["rows"] if r["member_id"] == "m2")
    assert row["answers"] == {"c1": "ok", "c2": "ng"}
    assert data["incomplete"] == ["江口 隆之"]
    assert "江口 隆之" not in data["pending"]
    assert pushed == []  # まだ案内していないので送らない
    assert any(a.action == "poll.add_candidates" for a in repo.list_audit())

    # 本人は足した日にも答えれば回答し直せる（足した日が空欄のままでは送れない）
    assert _answer(poll_id, "tok-sed", {"c1": "ok", "c2": "ng"}).status_code == 400
    assert _answer(poll_id, "tok-sed", {"c1": "ok", "c2": "ng", "c3": "maybe"}).status_code == 200
    assert admin.get(f"/api/polls/{poll_id}").json()["incomplete"] == []


def test_add_candidates_after_announce_notifies_group(repo, pushed):
    poll_id = _create()["poll"]["poll_id"]
    admin.post(f"/api/polls/{poll_id}/announce")
    pushed.clear()
    res = _add(poll_id, [{"start": "2026-11-04T19:30:00"}])
    assert res.status_code == 200, res.text
    (to, msgs), = pushed
    assert to == GROUP
    text, flex = msgs[0].text, str(msgs[1].to_dict())
    assert "候補日に 11/4(水) 19:30〜 を追加しました" in text
    assert "すでに回答済みの方も" in text and "締切: 10月26日" in text
    assert "・11/4(水) 19:30〜" in flex and "・11/5(木) 19:00〜" in flex


def test_add_candidates_without_notify_sends_nothing(repo, pushed):
    poll_id = _create()["poll"]["poll_id"]
    admin.post(f"/api/polls/{poll_id}/announce")
    pushed.clear()
    assert _add(poll_id, [{"start": "2026-11-04T19:00:00"}], notify=False).status_code == 200
    assert pushed == []


def test_add_candidates_validation(repo, pushed):
    poll_id = _create()["poll"]["poll_id"]
    # 既存と同じ日時・追加分どうしの重複
    assert _add(poll_id, [{"start": "2026-11-05T19:00:00"}]).status_code == 400
    assert _add(poll_id, [{"start": "2026-11-04T19:00:00"},
                          {"start": "2026-11-04T19:00:00"}]).status_code == 400
    # 合わせて 10 件まで
    many = [{"start": f"2026-11-{d:02d}T19:00:00"} for d in range(10, 19)]
    assert _add(poll_id, many).status_code == 400
    assert _add(poll_id, []).status_code == 422
    admin.post(f"/api/polls/{poll_id}/close")
    assert _add(poll_id, [{"start": "2026-11-04T19:00:00"}]).status_code == 409
    assert len(repo.get_poll(poll_id).candidates) == 2


def test_remind_includes_members_missing_added_candidates(repo, pushed):
    poll_id = _create()["poll"]["poll_id"]
    _answer(poll_id, "tok-sed", {"c1": "ok", "c2": "ok"})
    _add(poll_id, [{"start": "2026-11-04T19:00:00"}], notify=False)
    res = admin.post(f"/api/polls/{poll_id}/remind")
    assert res.json()["reminded"] == ["青木 一郎", "上田 浩二", "江口 隆之"]
    text = pushed[0][1][0].text
    assert "未回答の方: 青木 一郎さん・上田 浩二さん" in text
    assert "追加した候補日が未回答の方: 江口 隆之さん" in text
