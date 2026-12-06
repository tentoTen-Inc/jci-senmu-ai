"""管理API（最小実装, docs/mvp-design.md §8）。

役員向けの管理操作。認証は IAP（Cloud Run 前段）で行う前提で、本コードは
``X-Goog-Authenticated-User-Email`` を監査用 actor として読むのみ。
"""
from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel

from . import csv_safe, gcal, line_push, lom
from . import schedule_poll as sp
from .attendance import aggregate, record_attendance
from .audit import write_audit
from .calendar_import import pull_changes
from .calendar_sync import push_event, retry_pending, touches_calendar
from .delivery import execute_delivery
from .deps import get_repo
from .events import operating_events, resolve_targets
from .home import build_home
from .invite import issue_invite
from .kpi import attendance_trends, kpi_overview
from .meeting_package import build_package
from .members_view import attendance_history, invite_status
from .models import (
    AttendanceStatus,
    CommitteeSeat,
    Contact,
    DeliveryJob,
    DeliveryStatus,
    Event,
    EventStatus,
    EventType,
    GcalSyncState,
    Member,
    MemberStatus,
    MemberType,
    ReminderPolicy,
    Settings,
    TargetScope,
)
from .reminders import default_policies, resolve_audience, stage_job_id
from .summary import build_summary_text, close_event, plan_summary_notification

# prefix なし: main.py が /admin（互換）と /api（SPA用）の両方に mount する
router = APIRouter(tags=["admin"])


def _actor(email: str | None) -> str:
    return email or "unknown"


def _set_fields(payload: BaseModel) -> dict:
    """明示的に指定された項目だけを取り出す（部分更新用）。

    ``model_dump`` はネストしたモデルを dict に落としてしまい、``model_copy(update=...)``
    は検証しないため、型付きの値を保つよう属性から取る。
    """
    return {name: getattr(payload, name) for name in payload.model_fields_set}


@router.get("/home")
def home():
    return build_home(get_repo(), now=datetime.now())


@router.get("/kpi/overview")
def kpi_overview_endpoint():
    return kpi_overview(get_repo(), now=datetime.now())


@router.get("/kpi/trends")
def kpi_trends_endpoint():
    return attendance_trends(get_repo())


@router.get("/delivery-logs")
def delivery_logs(result: str | None = None, limit: int = 200):
    """配信ログ（新しい順）。result=ok|blocked|failed でフィルタ。"""
    logs = sorted(get_repo().list_delivery_logs(), key=lambda x: x.sent_at, reverse=True)
    if result:
        logs = [x for x in logs if x.result.value == result]
    return logs[:limit]


# --------------------------------------------------------------------------- #
# イベント
# --------------------------------------------------------------------------- #
class EventCreate(BaseModel):
    type: EventType
    title: str
    datetime_start: datetime
    datetime_end: datetime | None = None
    location: str | None = None
    fiscal_year: int | None = None  # 翌年度の予定だけ（カレンダーのタイトルに「27」等を前置）
    target_scope: TargetScope = TargetScope()
    attendance_deadline: datetime | None = None
    reminder_policy_id: str | None = None
    quorum: int | None = None  # 定足数（人数・F4-5）
    status: EventStatus = EventStatus.open


def _check_fiscal_year(value: int | None) -> None:
    if value is not None and not 2000 <= value <= 2099:
        raise HTTPException(status_code=400, detail="年度は西暦4桁（例: 2027）で入力してください。")


@router.post("/events")
def create_event(
    payload: EventCreate,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    _check_fiscal_year(payload.fiscal_year)
    repo = get_repo()
    event = Event(
        event_id=f"ev_{uuid.uuid4().hex[:10]}", updated_at=datetime.now(), **payload.model_dump()
    )
    repo.upsert_event(event)
    write_audit(
        repo, actor=_actor(x_goog_authenticated_user_email), action="event.create",
        target=event.event_id, detail=event.title,
    )
    return push_event(repo, event)


@router.get("/events")
def list_events(status: EventStatus | None = None, include_previous: bool = False):
    """イベント一覧。既定は運用開始日（設定）以降だけ。include_previous=true で全件。"""
    repo = get_repo()
    events = repo.list_events(status=status)
    return events if include_previous else operating_events(repo, events)


@router.get("/events/{event_id}")
def get_event(event_id: str):
    event = get_repo().get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    return {"event": event, "summary": aggregate(get_repo(), event_id)}


class EventUpdate(BaseModel):
    """イベントの編集。指定した項目だけ更新する（F10-5）。"""

    type: EventType | None = None
    title: str | None = None
    datetime_start: datetime | None = None
    datetime_end: datetime | None = None
    location: str | None = None
    fiscal_year: int | None = None
    target_scope: TargetScope | None = None
    attendance_deadline: datetime | None = None
    material_deadline: datetime | None = None
    reminder_policy_id: str | None = None
    quorum: int | None = None
    status: EventStatus | None = None


@router.put("/events/{event_id}")
def update_event(
    event_id: str,
    payload: EventUpdate,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    repo = get_repo()
    event = repo.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    data = _set_fields(payload)
    if "title" in data and not (data["title"] or "").strip():
        raise HTTPException(status_code=400, detail="タイトルは必須です。")
    _check_fiscal_year(data.get("fiscal_year"))
    updated = event.model_copy(update={**data, "updated_at": datetime.now()})
    repo.upsert_event(updated)
    write_audit(
        repo, actor=_actor(x_goog_authenticated_user_email), action="event.update",
        target=event_id, detail=",".join(sorted(data)),
    )
    if touches_calendar(set(data)):
        updated = push_event(repo, updated)
    return updated


# --------------------------------------------------------------------------- #
# 中止・再開・カレンダー同期（F3-2, docs/calendar-design.md §5.1）
# --------------------------------------------------------------------------- #
def _require_event(repo, event_id: str) -> Event:
    event = repo.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    return event


@router.post("/events/{event_id}/cancel")
def cancel_event(
    event_id: str,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    """イベントを中止にする（出欠データは保持）。カレンダー予定は削除する。"""
    repo = get_repo()
    event = _require_event(repo, event_id)
    if event.status == EventStatus.cancelled:
        return event
    cancelled = event.model_copy(
        update={"status": EventStatus.cancelled, "updated_at": datetime.now()}
    )
    repo.upsert_event(cancelled)
    write_audit(
        repo, actor=_actor(x_goog_authenticated_user_email), action="event.cancel",
        target=event_id, detail=event.title,
    )
    return push_event(repo, cancelled)


class EventRestore(BaseModel):
    status: EventStatus = EventStatus.open


@router.post("/events/{event_id}/restore")
def restore_event(
    event_id: str,
    payload: EventRestore | None = None,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    """中止したイベントを再開する（既定は open）。カレンダー予定を作り直す。"""
    repo = get_repo()
    event = _require_event(repo, event_id)
    status = (payload or EventRestore()).status
    if status == EventStatus.cancelled:
        raise HTTPException(status_code=400, detail="再開後の状態に cancelled は指定できません。")
    if event.status != EventStatus.cancelled:
        raise HTTPException(status_code=409, detail="中止されていないイベントです。")
    restored = event.model_copy(update={"status": status, "updated_at": datetime.now()})
    repo.upsert_event(restored)
    write_audit(
        repo, actor=_actor(x_goog_authenticated_user_email), action="event.restore",
        target=event_id, detail=str(status),
    )
    return push_event(repo, restored)


@router.post("/events/{event_id}/gcal-sync")
def sync_event_to_gcal(event_id: str):
    """このイベントをカレンダーへ再反映する（エラー時の手動リトライ）。"""
    repo = get_repo()
    return push_event(repo, _require_event(repo, event_id))


@router.post("/gcal/backfill")
def gcal_backfill():
    """これから開催の未反映イベントをまとめてカレンダーへ反映する。"""
    if not gcal.is_configured():
        raise HTTPException(
            status_code=503, detail="カレンダー連携が未設定です（GCAL_CALENDAR_ID）。"
        )
    return retry_pending(get_repo(), datetime.now())


@router.post("/gcal/pull")
def gcal_pull():
    """カレンダーの差分を今すぐ取り込む（通常は毎時の tick で自動実行）。"""
    if not gcal.is_configured():
        raise HTTPException(
            status_code=503, detail="カレンダー連携が未設定です（GCAL_CALENDAR_ID）。"
        )
    return pull_changes(get_repo(), datetime.now())


@router.get("/gcal/status")
def gcal_status():
    """カレンダー連携の状態（有効/無効・未反映件数・直近エラー）。"""
    repo = get_repo()
    events = repo.list_events()
    unsynced = [e for e in events if e.gcal_sync_state != GcalSyncState.synced]
    errors = [e for e in events if e.gcal_sync_state == GcalSyncState.error]
    pull = repo.get_gcal_sync_state()
    return {
        "enabled": gcal.is_configured(),
        "calendar_id": gcal.calendar_id(),
        "last_pulled_at": pull.last_pulled_at,
        "pull_error": pull.last_error,
        "unsynced": len(unsynced),
        "errors": [
            {"event_id": e.event_id, "title": e.title, "error": e.gcal_error} for e in errors[:10]
        ],
    }


# --------------------------------------------------------------------------- #
# 出欠
# --------------------------------------------------------------------------- #
class AttendanceUpdate(BaseModel):
    status: AttendanceStatus
    proxy_member_id: str | None = None  # 委任先（status=委任 のとき・F4-5）


@router.get("/events/{event_id}/attendances")
def list_attendances(event_id: str):
    """出欠と集計。会員ごとの回答は対象者（`target_member_ids`）だけを並べる。"""
    repo = get_repo()
    event = repo.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    return {
        "attendances": repo.list_attendances(event_id),
        "summary": aggregate(repo, event_id),
        "target_member_ids": [m.member_id for m in resolve_targets(repo, event)],
    }


@router.put("/events/{event_id}/attendances/{member_id}")
def update_attendance(
    event_id: str,
    member_id: str,
    payload: AttendanceUpdate,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    repo = get_repo()
    if repo.get_event(event_id) is None:
        raise HTTPException(status_code=404, detail="event not found")
    att = record_attendance(repo, event_id, member_id, payload.status, now=datetime.now())
    if payload.proxy_member_id is not None:
        if repo.get_member(payload.proxy_member_id) is None:
            raise HTTPException(status_code=400, detail="委任先の会員が見つかりません。")
        if payload.status != AttendanceStatus.委任:
            raise HTTPException(
                status_code=400, detail="委任先は status=委任 のときだけ設定できます。"
            )
        att.proxy_member_id = payload.proxy_member_id
        repo.upsert_attendance(att)
    return att


@router.get("/events/{event_id}/attendances.csv")
def export_attendances_csv(event_id: str):
    repo = get_repo()
    event = repo.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    by_member = {a.member_id: a for a in repo.list_attendances(event_id)}
    names = {m.member_id: m.name for m in repo.list_members()}
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "member_id", "name", "committee", "status", "proxy", "late_leave", "absence_reasons",
    ])
    for m in resolve_targets(repo, event):
        att = by_member.get(m.member_id)
        status = att.status.value if att else AttendanceStatus.未回答.value
        writer.writerow(csv_safe.row([
            m.member_id,
            m.name,
            "・".join(sorted(m.committee_names)),
            status,
            (names.get(att.proxy_member_id, att.proxy_member_id) if att and att.proxy_member_id
             else ""),
            (att.late_leave.value if att and att.late_leave else ""),
            ",".join(r.value for r in att.absence_reasons) if att else "",
        ]))
    return Response(content=buf.getvalue(), media_type="text/csv")


@router.get("/events/{event_id}/package")
def event_package(event_id: str, download: bool = False):
    """事前共有パッケージ（目次付きMarkdown, F6-7）。"""
    repo = get_repo()
    event = repo.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    text = build_package(repo, event, now=datetime.now())
    headers = (
        {"Content-Disposition": f'attachment; filename="package_{event_id}.md"'}
        if download
        else {}
    )
    return Response(content=text, media_type="text/markdown; charset=utf-8", headers=headers)


@router.post("/events/{event_id}/remind")
def manual_remind(event_id: str, audience: str = "unanswered"):
    """未回答者(既定)へ手動催促ジョブを作成。実送信は worker/Tasks 経由。"""
    repo = get_repo()
    event = repo.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    targets = resolve_audience(repo, event, audience)
    job = DeliveryJob(
        job_id=stage_job_id(event_id, f"manual_{uuid.uuid4().hex[:6]}"),
        type="reminder",
        event_id=event_id,
        stage="manual",
        targets=targets,
        scheduled_at=datetime.now(),
        status=DeliveryStatus.queued,
    )
    repo.save_delivery_job(job)
    return {"job_id": job.job_id, "targets": targets}


@router.get("/events/{event_id}/summary")
def event_summary(event_id: str):
    repo = get_repo()
    if repo.get_event(event_id) is None:
        raise HTTPException(status_code=404, detail="event not found")
    return {"text": build_summary_text(repo, event_id)}


@router.post("/events/{event_id}/close")
def close_event_endpoint(event_id: str):
    """イベントをクローズし、五役向けサマリ通知ジョブを作成する。"""
    repo = get_repo()
    if not close_event(repo, event_id, now=datetime.now()):
        raise HTTPException(status_code=404, detail="event not found")
    summary_text = build_summary_text(repo, event_id)
    job = plan_summary_notification(repo, event_id, now=datetime.now())

    def sender(member_id: str) -> bool:
        member = repo.get_member(member_id)
        if member is None or not member.line_user_id:
            return False
        return line_push.push_text(member.line_user_id, summary_text)

    report = execute_delivery(repo, job, summary_text, now=datetime.now(), sender=sender)
    return {
        "status": "closed",
        "summary": summary_text,
        "summary_job_id": job.job_id,
        "notify_targets": job.targets,
        "notified": report.sent,
    }


# --------------------------------------------------------------------------- #
# 催促ポリシー
# --------------------------------------------------------------------------- #
@router.get("/policies")
def list_policies():
    repo = get_repo()
    found = (repo.get_policy(p.policy_id) for p in default_policies())
    return [p for p in found if p is not None]


@router.post("/policies/seed")
def seed_policies():
    """既定の催促ポリシー(例会/理事会)をFirestoreに投入する。"""
    repo = get_repo()
    seeded = []
    for policy in default_policies():
        repo.upsert_policy(policy)
        seeded.append(policy.policy_id)
    return {"seeded": seeded}


@router.get("/policies/{policy_id}")
def get_policy(policy_id: str):
    policy = get_repo().get_policy(policy_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="policy not found")
    return policy


@router.put("/policies/{policy_id}")
def put_policy(
    policy_id: str,
    payload: ReminderPolicy,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    """催促ポリシー（段階・オフセット）を更新する（docs/dashboard-design.md §5）。"""
    if payload.policy_id != policy_id:
        raise HTTPException(status_code=400, detail="policy_id mismatch")
    repo = get_repo()
    repo.upsert_policy(payload)
    write_audit(
        repo,
        actor=_actor(x_goog_authenticated_user_email),
        action="policy.update",
        target=policy_id,
        detail=f"stages={len(payload.stages)}",
    )
    return payload


# --------------------------------------------------------------------------- #
# 設定
# --------------------------------------------------------------------------- #
@router.get("/lom")
def get_lom():
    """管理画面に出す LOM の情報（ボット名など）・既定の案内先・ボットが入っているグループ。"""
    repo = get_repo()
    return lom.profile() | {
        "line_groups": repo.get_settings().line_groups,
        "groups": [{"group_id": g.group_id, "group_name": g.group_name}
                   for g in sp.active_groups(repo)],
    }


@router.get("/settings")
def get_settings():
    return get_repo().get_settings()


@router.put("/settings")
def put_settings(
    settings: Settings,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    repo = get_repo()
    repo.save_settings(settings)
    write_audit(
        repo,
        actor=_actor(x_goog_authenticated_user_email),
        action="settings.update",
        detail=f"kill_switch={settings.kill_switch}",
    )
    return settings


@router.get("/audit-logs")
def audit_logs(limit: int = 100):
    return get_repo().list_audit(limit=limit)


# --------------------------------------------------------------------------- #
# 取次・問い合わせ（F8-3 のエスカレーション）
# --------------------------------------------------------------------------- #
@router.get("/escalations")
def list_escalations(status: str | None = None):
    """会員からの取次依頼・エージェントが答えられなかった質問の一覧（新しい順）。"""
    repo = get_repo()
    items = repo.list_escalations(status=status)
    members = {m.member_id: m.name for m in repo.list_members()}
    return [
        {**e.model_dump(mode="json"), "member_name": members.get(e.member_id)}
        for e in items
    ]


@router.post("/escalations/{escalation_id}/handled")
def mark_escalation_handled(
    escalation_id: str,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    repo = get_repo()
    esc = repo.get_escalation(escalation_id)
    if esc is None:
        raise HTTPException(status_code=404, detail="escalation not found")
    esc.status = "handled"
    repo.save_escalation(esc)
    write_audit(
        repo, actor=_actor(x_goog_authenticated_user_email),
        action="escalation.handled", target=escalation_id,
    )
    return esc


# --------------------------------------------------------------------------- #
# 名簿・招待コード
# --------------------------------------------------------------------------- #
@router.get("/members")
def list_members(active_only: bool = False):
    return get_repo().list_members(active_only=active_only)


@router.get("/members/invite-status")
def members_invite_status():
    return invite_status(get_repo(), now=datetime.now())


@router.get("/members/{member_id}/attendance-history")
def member_attendance_history(member_id: str):
    hist = attendance_history(get_repo(), member_id)
    if hist is None:
        raise HTTPException(status_code=404, detail="member not found")
    return hist


@router.post("/members")
def upsert_member(member: Member):
    get_repo().upsert_member(member)
    return member


class MemberCreate(BaseModel):
    """会員の新規登録（画面から必要最小限の項目で追加する・F10-5）。"""

    name: str
    kana: str | None = None
    committee: str | None = None
    committee_role: str | None = None
    officer_role: str | None = None
    member_type: MemberType = MemberType.regular
    contact: Contact = Contact()


class MemberUpdate(BaseModel):
    """会員の編集。指定した項目だけ更新する（F10-5）。"""

    name: str | None = None
    kana: str | None = None
    committee: str | None = None
    committee_role: str | None = None
    officer_role: str | None = None
    member_type: MemberType | None = None
    status: MemberStatus | None = None
    contact: Contact | None = None
    nicknames: list[str] | None = None  # 会議で呼ばれる名前（議事録の話者の判定）


@router.post("/members/new")
def create_member(
    payload: MemberCreate,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    """会員を1名追加する。※ `/members/{id}` より前に定義すること（先着ルーティング）。"""
    if not payload.name.strip():
        raise HTTPException(status_code=400, detail="氏名は必須です。")
    repo = get_repo()
    member = Member(member_id=f"mem_{uuid.uuid4().hex[:10]}", **payload.model_dump())
    repo.upsert_member(member)
    write_audit(
        repo, actor=_actor(x_goog_authenticated_user_email), action="member.create",
        target=member.member_id, detail=member.name,
    )
    return member


@router.get("/members/{member_id}")
def get_member(member_id: str):
    member = get_repo().get_member(member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    return member


@router.put("/members/{member_id}")
def update_member(
    member_id: str,
    payload: MemberUpdate,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    """会員情報を更新する。LINE連携（line_user_id）はここでは変更しない。"""
    repo = get_repo()
    member = repo.get_member(member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    data = _set_fields(payload)
    if "name" in data and not (data["name"] or "").strip():
        raise HTTPException(status_code=400, detail="氏名は必須です。")
    if ("committee" in data or "committee_role" in data) and member.committees:
        # 画面で編集するのは主たる所属だけ。兼務の一覧（先頭が主たる所属）と食い違わないよう揃える
        primary = data.get("committee", member.committee)
        role = data.get("committee_role", member.committee_role)
        rest = member.committees[1:]
        data["committees"] = (
            [CommitteeSeat(committee=primary, role=role), *rest] if primary else rest
        )
    updated = member.model_copy(update=data)
    repo.upsert_member(updated)
    write_audit(
        repo, actor=_actor(x_goog_authenticated_user_email), action="member.update",
        target=member_id, detail=",".join(sorted(data)),
    )
    return updated


@router.post("/members/{member_id}/invite")
def create_invite(
    member_id: str,
    x_goog_authenticated_user_email: str | None = Header(default=None),
):
    repo = get_repo()
    if repo.get_member(member_id) is None:
        raise HTTPException(status_code=404, detail="member not found")
    invite = issue_invite(repo, member_id, now=datetime.now())
    write_audit(
        repo,
        actor=_actor(x_goog_authenticated_user_email),
        action="member.invite",
        target=member_id,
    )
    return invite


# --------------------------------------------------------------------------- #
# 会議ボット（docs/meeting-bot-design.md §8.2）
# --------------------------------------------------------------------------- #
class MeetingBotToggle(BaseModel):
    #: True=入れる / False=入れない / None=設定の会議の種類に従う
    enabled: bool | None = None


def _bot_view(event_id: str) -> dict:
    from .meeting_bot import service as mbs
    repo = get_repo()
    event = repo.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    setting = repo.get_settings().meeting_bot
    bot = repo.get_meeting_bot(event_id)
    return {
        "event_id": event_id,
        "setting_enabled": setting.enabled,
        "override": event.meeting_bot,
        "wanted": mbs.wants_bot(event, setting),
        "has_meet": bool(event.meet_url),
        "bot": bot.model_dump(mode="json") if bot else None,
    }


@router.get("/events/{event_id}/bot")
def get_event_bot(event_id: str):
    return _bot_view(event_id)


@router.put("/events/{event_id}/bot")
def put_event_bot(event_id: str, payload: MeetingBotToggle,
                  x_goog_authenticated_user_email: str | None = Header(default=None)):
    repo = get_repo()
    event = repo.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    event.meeting_bot = payload.enabled
    repo.upsert_event(event)
    write_audit(repo, actor=_actor(x_goog_authenticated_user_email), action="meeting_bot.toggle",
                target=event_id, detail=f"enabled={payload.enabled}")
    return _bot_view(event_id)


@router.post("/events/{event_id}/bot/join")
def join_event_bot(event_id: str,
                   x_goog_authenticated_user_email: str | None = Header(default=None)):
    from .meeting_bot import service as mbs
    from .meeting_bot.provider import ProviderError
    repo = get_repo()
    event = repo.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    try:
        mbs.join_now(repo, event, datetime.now())
    except ProviderError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    write_audit(repo, actor=_actor(x_goog_authenticated_user_email), action="meeting_bot.join",
                target=event_id)
    return _bot_view(event_id)


@router.post("/events/{event_id}/bot/leave")
def leave_event_bot(event_id: str,
                    x_goog_authenticated_user_email: str | None = Header(default=None)):
    from .meeting_bot import service as mbs
    from .meeting_bot.provider import ProviderError
    repo = get_repo()
    if repo.get_event(event_id) is None:
        raise HTTPException(status_code=404, detail="event not found")
    try:
        mbs.leave(repo, event_id, datetime.now())
    except ProviderError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    write_audit(repo, actor=_actor(x_goog_authenticated_user_email), action="meeting_bot.leave",
                target=event_id)
    return _bot_view(event_id)


class MeetingBotJoinUrl(BaseModel):
    meeting_url: str
    title: str | None = None


def _bot_summary(repo, bot) -> dict:
    data = bot.model_dump(mode="json")
    if not bot.title:
        event = repo.get_event(bot.event_id)
        data["title"] = event.title if event else bot.event_id
    return data


@router.get("/meeting-bot/status")
def get_meeting_bot_status():
    """会議ボットの設定の状態（秘密の値は返さない。足りない設定の名前だけ）。"""
    from .file_links import public_base_url
    from .meeting_bot import service as mbs
    from .meeting_bot.provider import ProviderError
    repo = get_repo()
    setting = repo.get_settings().meeting_bot
    try:
        provider = mbs.get_provider(setting.provider).config_status()
    except ProviderError as e:
        provider = {"provider": setting.provider, "missing": [str(e)]}
    missing = list(provider.get("missing") or [])
    if not public_base_url():
        missing.append("PUBLIC_BASE_URL")
    if not mbs.webhook_token():
        missing.append("meeting-bot-webhook-token")
    return {"enabled": setting.enabled, "provider": provider.get("provider"),
            "region": provider.get("region"), "missing": missing, "ready": not missing,
            "webhook_path": "/webhooks/meeting-bot/status"}


@router.get("/meeting-bot/bots")
def list_meeting_bots(limit: int = 30):
    """最近のボット（会議の予定から入れたものと、URL で入れたもの）。"""
    repo = get_repo()
    bots = sorted(repo.list_meeting_bots(), key=lambda b: b.created_at, reverse=True)
    return {"items": [_bot_summary(repo, b) for b in bots[:max(1, min(limit, 100))]]}


@router.post("/meeting-bot/bots")
def create_meeting_bot(payload: MeetingBotJoinUrl,
                       x_goog_authenticated_user_email: str | None = Header(default=None)):
    """「URL で入れる（テスト）」。会議の予定が無い会議にボットを入れる。"""
    from .meeting_bot import service as mbs
    from .meeting_bot.provider import ProviderError
    repo = get_repo()
    try:
        bot = mbs.join_url(repo, payload.meeting_url, payload.title, datetime.now())
    except ProviderError as e:
        raise HTTPException(status_code=502 if "Recall" in str(e) else 400, detail=str(e)) from e
    write_audit(repo, actor=_actor(x_goog_authenticated_user_email), action="meeting_bot.join_url",
                target=bot.event_id)
    return _bot_summary(repo, bot)


@router.get("/meeting-bot/bots/{event_id}")
def get_meeting_bot(event_id: str):
    """ボットの状態と、取り込んだ文字起こし。"""
    repo = get_repo()
    bot = repo.get_meeting_bot(event_id)
    if bot is None:
        raise HTTPException(status_code=404, detail="bot not found")
    transcript = repo.get_meeting_bot_transcript(event_id)
    return {"bot": _bot_summary(repo, bot),
            "transcript": transcript.model_dump(mode="json") if transcript else None}


@router.post("/meeting-bot/bots/{event_id}/leave")
def leave_meeting_bot(event_id: str,
                      x_goog_authenticated_user_email: str | None = Header(default=None)):
    from .meeting_bot import service as mbs
    from .meeting_bot.provider import ProviderError
    repo = get_repo()
    if repo.get_meeting_bot(event_id) is None:
        raise HTTPException(status_code=404, detail="bot not found")
    try:
        mbs.leave(repo, event_id, datetime.now())
    except ProviderError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    write_audit(repo, actor=_actor(x_goog_authenticated_user_email), action="meeting_bot.leave",
                target=event_id)
    return get_meeting_bot(event_id)


# --- 出席者と定足数（docs/meeting-bot-design.md §4・§9。「会議の進行」画面）---
def _presence_error(e: Exception) -> HTTPException:
    return HTTPException(status_code=404 if "見つかりません" in str(e) or "ありません" in str(e)
                         else 400, detail=str(e))


def _at(value: str | None, now: datetime) -> datetime:
    """画面で入れた時刻（HH:MM）。空ならいま。先の時刻はいまにする。"""
    if not value:
        return now
    try:
        hh, mm = (int(x) for x in value.split(":", 1))
        at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    except ValueError as e:
        raise HTTPException(status_code=400, detail="時刻は HH:MM で入れてください") from e
    return min(at, now)


def _live(event_id: str) -> dict:
    from .meeting_bot import presence
    repo = get_repo()
    bot = repo.get_meeting_bot(event_id)
    if bot is None:
        raise HTTPException(status_code=404, detail="bot not found")
    try:
        view = presence.live_view(repo, event_id, datetime.now())
    except presence.PresenceError as e:
        raise _presence_error(e) from e
    return {"bot": _bot_summary(repo, repo.get_meeting_bot(event_id) or bot), **view}


@router.get("/meeting-bot/bots/{event_id}/live")
def get_meeting_bot_live(event_id: str):
    """会議の進行: 出席者・定足数。開いている間、画面が数秒おきに読む（判定と知らせも進む）。"""
    return _live(event_id)


class ParticipantAssign(BaseModel):
    #: 結び付ける会員。None は「会員ではない」（来賓・LOM の公式アカウントなど）
    member_id: str | None = None


@router.put("/meeting-bot/bots/{event_id}/participants/{participant_id}")
def put_meeting_bot_participant(event_id: str, participant_id: str, payload: ParticipantAssign,
                                x_goog_authenticated_user_email: str | None = Header(default=None)):
    from .meeting_bot import presence
    repo = get_repo()
    actor = _actor(x_goog_authenticated_user_email)
    try:
        presence.assign_member(repo, event_id, participant_id, payload.member_id, actor=actor,
                               now=datetime.now())
    except presence.PresenceError as e:
        raise _presence_error(e) from e
    write_audit(repo, actor=actor, action="meeting_bot.assign", target=event_id,
                detail=f"participant={participant_id} member={payload.member_id}")
    return _live(event_id)


class RoomAttendee(BaseModel):
    member_id: str
    #: 入室の時刻（HH:MM）。空ならいま
    at: str | None = None


class RoomAttendeeLeave(BaseModel):
    at: str | None = None


@router.post("/meeting-bot/bots/{event_id}/room-attendees")
def add_meeting_bot_room_attendee(event_id: str, payload: RoomAttendee,
                                  x_goog_authenticated_user_email: str | None = Header(
                                      default=None)):
    """会館の出席者（Meet に入っていない人）を加える。"""
    from .meeting_bot import presence
    repo = get_repo()
    now = datetime.now()
    try:
        presence.add_room_attendee(repo, event_id, payload.member_id, _at(payload.at, now), now)
    except presence.PresenceError as e:
        raise _presence_error(e) from e
    write_audit(repo, actor=_actor(x_goog_authenticated_user_email), action="meeting_bot.room_add",
                target=event_id, detail=f"member={payload.member_id}")
    return _live(event_id)


@router.post("/meeting-bot/bots/{event_id}/room-attendees/{participant_id}/leave")
def leave_meeting_bot_room_attendee(event_id: str, participant_id: str,
                                    payload: RoomAttendeeLeave,
                                    x_goog_authenticated_user_email: str | None = Header(
                                        default=None)):
    from .meeting_bot import presence
    repo = get_repo()
    now = datetime.now()
    try:
        presence.room_attendee_leave(repo, event_id, participant_id, _at(payload.at, now), now)
    except presence.PresenceError as e:
        raise _presence_error(e) from e
    write_audit(repo, actor=_actor(x_goog_authenticated_user_email),
                action="meeting_bot.room_leave", target=event_id,
                detail=f"participant={participant_id}")
    return _live(event_id)


@router.delete("/meeting-bot/bots/{event_id}/room-attendees/{participant_id}")
def delete_meeting_bot_room_attendee(event_id: str, participant_id: str,
                                     x_goog_authenticated_user_email: str | None = Header(
                                         default=None)):
    """間違えて加えた会館の出席者を消す。"""
    from .meeting_bot import presence
    repo = get_repo()
    try:
        presence.remove_room_attendee(repo, event_id, participant_id, datetime.now())
    except presence.PresenceError as e:
        raise _presence_error(e) from e
    write_audit(repo, actor=_actor(x_goog_authenticated_user_email),
                action="meeting_bot.room_remove", target=event_id,
                detail=f"participant={participant_id}")
    return _live(event_id)


# --- 進行表と時間の見張り（docs/meeting-bot-design.md §5・§9。「会議の進行」画面）---
def _agenda_error(e: Exception) -> HTTPException:
    status = 409 if getattr(e, "conflict", False) else 404 if getattr(e, "not_found", False) \
        else 400
    return HTTPException(status_code=status, detail=str(e))


def _agenda(event_id: str) -> dict:
    from .meeting_bot import agenda
    try:
        return agenda.view(get_repo(), event_id, datetime.now())
    except agenda.AgendaError as e:
        raise _agenda_error(e) from e


@router.get("/meeting-bot/agendas/{event_id}")
def get_meeting_agenda(event_id: str):
    """進行表と議題の進み。保存前は議案台帳からの下書きを返す。開いている間、画面が数秒おきに読む。"""
    return _agenda(event_id)


class AgendaItemIn(BaseModel):
    item_id: str | None = None
    title: str
    minutes: int
    presenter_member_id: str | None = None
    proposal_id: str | None = None


class AgendaItemsIn(BaseModel):
    items: list[AgendaItemIn]


@router.put("/meeting-bot/agendas/{event_id}")
def put_meeting_agenda(event_id: str, payload: AgendaItemsIn,
                       x_goog_authenticated_user_email: str | None = Header(default=None)):
    from .meeting_bot import agenda
    repo = get_repo()
    actor = _actor(x_goog_authenticated_user_email)
    try:
        agenda.save_items(repo, event_id, [i.model_dump() for i in payload.items], actor=actor,
                          now=datetime.now())
    except agenda.AgendaError as e:
        raise _agenda_error(e) from e
    write_audit(repo, actor=actor, action="meeting_agenda.save", target=event_id,
                detail=f"items={len(payload.items)}")
    return _agenda(event_id)


class AgendaAdvance(BaseModel):
    #: 画面に出ていた「いまの議題」（開始前は None）。違えば 409（二度押しで2つ進めない）
    expected_item_id: str | None = None


@router.post("/meeting-bot/agendas/{event_id}/advance")
def advance_meeting_agenda(event_id: str, payload: AgendaAdvance,
                           x_goog_authenticated_user_email: str | None = Header(default=None)):
    """［次の議題へ］（最後の議題なら［進行を終える］）。"""
    from .meeting_bot import agenda
    repo = get_repo()
    actor = _actor(x_goog_authenticated_user_email)
    try:
        agenda.advance(repo, event_id, payload.expected_item_id, actor=actor, now=datetime.now())
    except agenda.AgendaError as e:
        raise _agenda_error(e) from e
    write_audit(repo, actor=actor, action="meeting_agenda.advance", target=event_id,
                detail=f"from={payload.expected_item_id}")
    return _agenda(event_id)


@router.post("/meeting-bot/agendas/{event_id}/items/{item_id}/start")
def start_meeting_agenda_item(event_id: str, item_id: str,
                              x_goog_authenticated_user_email: str | None = Header(default=None)):
    """選んだ議題を、いま始まったと確定する（推定のずれ・順番の入れ替え）。"""
    from .meeting_bot import agenda
    repo = get_repo()
    actor = _actor(x_goog_authenticated_user_email)
    try:
        agenda.jump(repo, event_id, item_id, actor=actor, now=datetime.now())
    except agenda.AgendaError as e:
        raise _agenda_error(e) from e
    write_audit(repo, actor=actor, action="meeting_agenda.jump", target=event_id,
                detail=f"item={item_id}")
    return _agenda(event_id)


@router.post("/meeting-bot/agendas/{event_id}/undo")
def undo_meeting_agenda(event_id: str,
                        x_goog_authenticated_user_email: str | None = Header(default=None)):
    """直前の確定を取り消す（押し間違い）。"""
    from .meeting_bot import agenda
    repo = get_repo()
    actor = _actor(x_goog_authenticated_user_email)
    try:
        agenda.undo(repo, event_id, actor=actor, now=datetime.now())
    except agenda.AgendaError as e:
        raise _agenda_error(e) from e
    write_audit(repo, actor=actor, action="meeting_agenda.undo", target=event_id)
    return _agenda(event_id)
