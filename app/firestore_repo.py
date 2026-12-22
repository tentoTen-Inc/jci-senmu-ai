"""Firestore 実装の Repository。

Repository プロトコルを満たす。ライブ接続を伴うため CI ではテストせず、
インターフェースの整合とシリアライズ往復のみを担保する設計。
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from .models import (
    Attendance,
    AuditLog,
    CalendarSyncState,
    ChatState,
    Conversation,
    DeliveryJob,
    DeliveryLog,
    DocEdit,
    DocSession,
    DocTurn,
    Escalation,
    Event,
    EventStatus,
    ExternalNotice,
    Feedback,
    FeedbackDigest,
    InferenceLog,
    InviteCode,
    LineGroup,
    LinkRequest,
    LinkState,
    MeetingAgenda,
    MeetingBot,
    MeetingBotAlias,
    MeetingBotParticipant,
    MeetingBotTranscript,
    MeetingBotWebhook,
    MeetingBotWebhookStatus,
    MeetingDispatch,
    MeetingMinutes,
    Member,
    MemberStatus,
    NoticeAction,
    NoticeTemplate,
    PendingCalendarOp,
    PendingProposalCreate,
    PollResponse,
    Proposal,
    QuorumSnapshot,
    RelayPost,
    ReminderPolicy,
    ScheduledPost,
    SchedulePoll,
    Settings,
    Survey,
)

# コレクション名
COL_MEMBERS = "members"
COL_INVITE_CODES = "inviteCodes"
COL_LINK_STATES = "linkStates"
COL_EVENTS = "events"
COL_ATTENDANCES = "attendances"
COL_POLICIES = "reminderPolicies"
COL_SETTINGS = "settings"
COL_CALENDAR_OPS = "calendarOps"
COL_CHAT_STATES = "chatStates"
COL_DOC_SESSIONS = "docSessions"
COL_PROPOSAL_CREATES = "pendingProposalCreates"
COL_LINE_GROUPS = "lineGroups"
COL_RELAY_POSTS = "relayPosts"  # 取込元グループの投稿（まとめる前。docs/line-relay-design.md）
COL_JOBS = "deliveryJobs"
COL_LOGS = "deliveryLogs"
COL_ESCALATIONS = "escalations"
COL_AUDIT = "auditLogs"
COL_PROPOSALS = "proposals"
COL_INFERENCE_LOGS = "inferenceLogs"
COL_NOTICES = "externalNotices"
COL_NOTICE_ACTIONS = "noticeActions"
COL_CONVERSATIONS = "conversations"
COL_SURVEYS = "surveys"
COL_POLLS = "schedulePolls"
COL_POLL_RESPONSES = "pollResponses"
COL_LINK_REQUESTS = "lineLinkRequests"
COL_SCHEDULED_POSTS = "scheduledPosts"
COL_FEEDBACK = "feedbackBox"  # 意見箱（docs/feedback-box-design.md）
FEEDBACK_DIGEST_DOC = "feedbackDigest"  # settings コレクション内の傾向のまとめ
COL_NOTICE_TEMPLATES = "noticeTemplates"  # 通知テンプレート（docs/meeting-notice-design.md）
COL_DISPATCHES = "meetingDispatches"  # 会議の配信物
COL_MINUTES = "meetingMinutes"  # 会議の議事録（docs/meeting-minutes-design.md §8）
COL_MEETING_BOTS = "meetingBots"  # 会議ボット（docs/meeting-bot-design.md §7）
COL_MEETING_BOT_TRANSCRIPTS = "meetingBotTranscripts"  # 会議ボットの文字起こし（§6）
COL_MEETING_BOT_WEBHOOKS = "meetingBotWebhooks"  # 業者の Webhook の受信箱（§8.1）
COL_MEETING_BOT_ALIASES = "meetingBotAliases"  # 手で結び付けた表示名 → 会員（§4.2）
COL_MEETING_AGENDAS = "meetingAgendas"  # 会議の進行表と議題の進み（meeting-bot-design §5）
SUB_PARTICIPANTS = "participants"  # meetingBots/{event_id}/participants（§4.2）
SUB_NOTICES = "notices"  # meetingBots/{event_id}/notices（知らせの印。二重に出さない）
COL_LINE_EVENT_CLAIMS = "lineEventClaims"  # TTL（expire_at）で自動削除
LINE_EVENT_CLAIM_TTL = timedelta(days=7)  # LINE の再送・Pub/Sub の保持（7日）より長く
SETTINGS_DOC = "global"
GCAL_SYNC_DOC = "gcal_sync"


class FirestoreRepository:
    def __init__(self, client=None, project: str | None = None) -> None:
        if client is None:
            from google.cloud import firestore  # 遅延 import（テスト時の依存回避）

            client = firestore.Client(project=project)
        self._db = client

    # --- members ---
    def upsert_member(self, member: Member) -> None:
        self._db.collection(COL_MEMBERS).document(member.member_id).set(
            member.model_dump(mode="json")
        )

    def get_member(self, member_id: str) -> Member | None:
        snap = self._db.collection(COL_MEMBERS).document(member_id).get()
        return Member.model_validate(snap.to_dict()) if snap.exists else None

    def get_member_by_line_user_id(self, line_user_id: str) -> Member | None:
        query = self._db.collection(COL_MEMBERS).where("line_user_id", "==", line_user_id).limit(1)
        for snap in query.stream():
            return Member.model_validate(snap.to_dict())
        return None

    def list_members(self, *, active_only: bool = False) -> list[Member]:
        col = self._db.collection(COL_MEMBERS)
        if active_only:
            col = col.where("status", "==", MemberStatus.active.value)
        return [Member.model_validate(s.to_dict()) for s in col.stream()]

    # --- invite codes ---
    def save_invite_code(self, code: InviteCode) -> None:
        self._db.collection(COL_INVITE_CODES).document(code.code).set(code.model_dump(mode="json"))

    def get_invite_code(self, code: str) -> InviteCode | None:
        snap = self._db.collection(COL_INVITE_CODES).document(code).get()
        return InviteCode.model_validate(snap.to_dict()) if snap.exists else None

    def list_invite_codes(self) -> list[InviteCode]:
        return [
            InviteCode.model_validate(s.to_dict())
            for s in self._db.collection(COL_INVITE_CODES).stream()
        ]

    # --- link state ---
    def get_link_state(self, line_user_id: str) -> LinkState | None:
        snap = self._db.collection(COL_LINK_STATES).document(line_user_id).get()
        return LinkState.model_validate(snap.to_dict()) if snap.exists else None

    def save_link_state(self, state: LinkState) -> None:
        self._db.collection(COL_LINK_STATES).document(state.line_user_id).set(
            state.model_dump(mode="json")
        )

    # --- events ---
    def upsert_event(self, event: Event) -> None:
        self._db.collection(COL_EVENTS).document(event.event_id).set(event.model_dump(mode="json"))

    def get_event(self, event_id: str) -> Event | None:
        snap = self._db.collection(COL_EVENTS).document(event_id).get()
        return Event.model_validate(snap.to_dict()) if snap.exists else None

    def list_events(self, *, status: EventStatus | None = None) -> list[Event]:
        col = self._db.collection(COL_EVENTS)
        if status is not None:
            col = col.where("status", "==", status.value)
        return [Event.model_validate(s.to_dict()) for s in col.stream()]

    # --- attendances ---
    def upsert_attendance(self, attendance: Attendance) -> None:
        self._db.collection(COL_ATTENDANCES).document(attendance.doc_id).set(
            attendance.model_dump(mode="json")
        )

    def get_attendance(self, event_id: str, member_id: str) -> Attendance | None:
        snap = self._db.collection(COL_ATTENDANCES).document(f"{event_id}_{member_id}").get()
        return Attendance.model_validate(snap.to_dict()) if snap.exists else None

    def list_attendances(self, event_id: str) -> list[Attendance]:
        query = self._db.collection(COL_ATTENDANCES).where("event_id", "==", event_id)
        return [Attendance.model_validate(s.to_dict()) for s in query.stream()]

    # --- policies / settings ---
    def upsert_policy(self, policy: ReminderPolicy) -> None:
        self._db.collection(COL_POLICIES).document(policy.policy_id).set(
            policy.model_dump(mode="json")
        )

    def get_policy(self, policy_id: str) -> ReminderPolicy | None:
        snap = self._db.collection(COL_POLICIES).document(policy_id).get()
        return ReminderPolicy.model_validate(snap.to_dict()) if snap.exists else None

    def get_settings(self) -> Settings:
        snap = self._db.collection(COL_SETTINGS).document(SETTINGS_DOC).get()
        return Settings.model_validate(snap.to_dict()) if snap.exists else Settings()

    def save_settings(self, settings: Settings) -> None:
        self._db.collection(COL_SETTINGS).document(SETTINGS_DOC).set(settings.model_dump(mode="json"))

    def get_gcal_sync_state(self) -> CalendarSyncState:
        snap = self._db.collection(COL_SETTINGS).document(GCAL_SYNC_DOC).get()
        return (
            CalendarSyncState.model_validate(snap.to_dict())
            if snap.exists else CalendarSyncState()
        )

    def save_gcal_sync_state(self, state: CalendarSyncState) -> None:
        self._db.collection(COL_SETTINGS).document(GCAL_SYNC_DOC).set(
            state.model_dump(mode="json")
        )

    def save_calendar_op(self, op: PendingCalendarOp) -> None:
        self._db.collection(COL_CALENDAR_OPS).document(op.op_id).set(op.model_dump(mode="json"))

    def get_chat_state(self, member_id: str) -> ChatState | None:
        snap = self._db.collection(COL_CHAT_STATES).document(member_id).get()
        return ChatState.model_validate(snap.to_dict()) if snap.exists else None

    def save_chat_state(self, state: ChatState) -> None:
        self._db.collection(COL_CHAT_STATES).document(state.member_id).set(
            state.model_dump(mode="json"))

    def get_calendar_op(self, op_id: str) -> PendingCalendarOp | None:
        snap = self._db.collection(COL_CALENDAR_OPS).document(op_id).get()
        return PendingCalendarOp.model_validate(snap.to_dict()) if snap.exists else None

    def save_doc_session(self, session: DocSession) -> None:
        self._db.collection(COL_DOC_SESSIONS).document(session.session_id).set(
            session.model_dump(mode="json"))

    def get_doc_session(self, session_id: str) -> DocSession | None:
        snap = self._db.collection(COL_DOC_SESSIONS).document(session_id).get()
        return DocSession.model_validate(snap.to_dict()) if snap.exists else None

    def add_doc_turn(self, session_id: str, turn: DocTurn) -> None:
        self._db.collection(COL_DOC_SESSIONS).document(session_id).collection("turns").add(
            turn.model_dump(mode="json"))

    def list_doc_turns(self, session_id: str, *, limit: int = 20) -> list[DocTurn]:
        col = self._db.collection(COL_DOC_SESSIONS).document(session_id).collection("turns")
        turns = [DocTurn.model_validate(s.to_dict()) for s in col.stream()]
        return sorted(turns, key=lambda t: t.at)[-limit:]

    def save_doc_edit(self, edit: DocEdit) -> None:
        (self._db.collection(COL_DOC_SESSIONS).document(edit.session_id)
         .collection("edits").document(edit.op_id).set(edit.model_dump(mode="json")))

    def get_doc_edit(self, session_id: str, op_id: str) -> DocEdit | None:
        snap = (self._db.collection(COL_DOC_SESSIONS).document(session_id)
                .collection("edits").document(op_id).get())
        return DocEdit.model_validate(snap.to_dict()) if snap.exists else None

    def list_doc_edits(self, session_id: str) -> list[DocEdit]:
        col = self._db.collection(COL_DOC_SESSIONS).document(session_id).collection("edits")
        edits = [DocEdit.model_validate(s.to_dict()) for s in col.stream()]
        return sorted(edits, key=lambda e: e.created_at)

    def save_proposal_create(self, op: PendingProposalCreate) -> None:
        self._db.collection(COL_PROPOSAL_CREATES).document(op.op_id).set(
            op.model_dump(mode="json"))

    def get_proposal_create(self, op_id: str) -> PendingProposalCreate | None:
        snap = self._db.collection(COL_PROPOSAL_CREATES).document(op_id).get()
        return PendingProposalCreate.model_validate(snap.to_dict()) if snap.exists else None

    def save_line_group(self, group: LineGroup) -> None:
        self._db.collection(COL_LINE_GROUPS).document(group.group_id).set(
            group.model_dump(mode="json")
        )

    def get_line_group(self, group_id: str) -> LineGroup | None:
        snap = self._db.collection(COL_LINE_GROUPS).document(group_id).get()
        return LineGroup.model_validate(snap.to_dict()) if snap.exists else None

    def claim_line_event(self, event_id: str) -> bool:
        from google.api_core.exceptions import Conflict  # AlreadyExists の親

        now = datetime.now(UTC)
        try:
            # create は「無ければ作る」を原子的に行う（同時に2つ届いても片方だけ成功）
            self._db.collection(COL_LINE_EVENT_CLAIMS).document(event_id).create(
                {"claimed_at": now, "expire_at": now + LINE_EVENT_CLAIM_TTL}
            )
        except Conflict:
            return False
        return True

    def claim_once(self, key: str) -> bool:
        # LINE イベントと同じ TTL 付きのコレクションに、接頭辞を変えて置く
        return self.claim_line_event(f"once:{key}")

    def list_line_groups(self) -> list[LineGroup]:
        return [
            LineGroup.model_validate(d.to_dict())
            for d in self._db.collection(COL_LINE_GROUPS).stream()
        ]

    def save_relay_post(self, post: RelayPost) -> None:
        self._db.collection(COL_RELAY_POSTS).document(post.message_id).set(
            post.model_dump(mode="json")
        )

    def list_relay_posts(self) -> list[RelayPost]:
        return [RelayPost.model_validate(d.to_dict())
                for d in self._db.collection(COL_RELAY_POSTS).stream()]

    def delete_relay_posts(self, message_ids: list[str]) -> None:
        for message_id in message_ids:
            self._db.collection(COL_RELAY_POSTS).document(message_id).delete()

    # --- delivery ---
    def save_delivery_job(self, job: DeliveryJob) -> None:
        self._db.collection(COL_JOBS).document(job.job_id).set(job.model_dump(mode="json"))

    def get_delivery_job(self, job_id: str) -> DeliveryJob | None:
        snap = self._db.collection(COL_JOBS).document(job_id).get()
        return DeliveryJob.model_validate(snap.to_dict()) if snap.exists else None

    def save_delivery_log(self, log: DeliveryLog) -> None:
        self._db.collection(COL_LOGS).document(log.log_id).set(log.model_dump(mode="json"))

    def list_delivery_logs(self, *, job_id: str | None = None) -> list[DeliveryLog]:
        col = self._db.collection(COL_LOGS)
        if job_id is not None:
            col = col.where("job_id", "==", job_id)
        return [DeliveryLog.model_validate(s.to_dict()) for s in col.stream()]

    # --- escalations ---
    def save_escalation(self, escalation: Escalation) -> None:
        self._db.collection(COL_ESCALATIONS).document(escalation.escalation_id).set(
            escalation.model_dump(mode="json")
        )

    def get_escalation(self, escalation_id: str) -> Escalation | None:
        snap = self._db.collection(COL_ESCALATIONS).document(escalation_id).get()
        return Escalation.model_validate(snap.to_dict()) if snap.exists else None

    def list_escalations(self, *, status: str | None = None) -> list[Escalation]:
        col = self._db.collection(COL_ESCALATIONS)
        if status is not None:
            col = col.where("status", "==", status)
        return sorted(
            (Escalation.model_validate(s.to_dict()) for s in col.stream()),
            key=lambda e: e.created_at,
            reverse=True,
        )

    # --- audit ---
    def save_audit(self, entry: AuditLog) -> None:
        self._db.collection(COL_AUDIT).document(entry.audit_id).set(entry.model_dump(mode="json"))

    def list_audit(self, *, limit: int = 100) -> list[AuditLog]:
        from google.cloud.firestore import Query

        col = (
            self._db.collection(COL_AUDIT)
            .order_by("at", direction=Query.DESCENDING)
            .limit(limit)
        )
        return [AuditLog.model_validate(s.to_dict()) for s in col.stream()]

    # --- proposals ---
    def upsert_proposal(self, proposal: Proposal) -> None:
        self._db.collection(COL_PROPOSALS).document(proposal.proposal_id).set(
            proposal.model_dump(mode="json")
        )

    def get_proposal(self, proposal_id: str) -> Proposal | None:
        snap = self._db.collection(COL_PROPOSALS).document(proposal_id).get()
        return Proposal.model_validate(snap.to_dict()) if snap.exists else None

    def list_proposals(self, *, status: str | None = None) -> list[Proposal]:
        col = self._db.collection(COL_PROPOSALS)
        if status is not None:
            col = col.where("status", "==", status)
        return [Proposal.model_validate(s.to_dict()) for s in col.stream()]

    # --- inference (LLMコスト) ---
    def save_inference_log(self, log: InferenceLog) -> None:
        self._db.collection(COL_INFERENCE_LOGS).document(log.log_id).set(
            log.model_dump(mode="json")
        )

    def list_inference_logs(self, *, since: datetime | None = None) -> list[InferenceLog]:
        col = self._db.collection(COL_INFERENCE_LOGS)
        if since is not None:
            col = col.where("at", ">=", since.isoformat())
        return [InferenceLog.model_validate(s.to_dict()) for s in col.stream()]

    # --- 対外連絡 ---
    def upsert_notice(self, notice: ExternalNotice) -> None:
        self._db.collection(COL_NOTICES).document(notice.notice_id).set(
            notice.model_dump(mode="json")
        )

    def get_notice(self, notice_id: str) -> ExternalNotice | None:
        snap = self._db.collection(COL_NOTICES).document(notice_id).get()
        return ExternalNotice.model_validate(snap.to_dict()) if snap.exists else None

    def get_notice_by_source_ref(self, source_ref: str) -> ExternalNotice | None:
        query = self._db.collection(COL_NOTICES).where("source_ref", "==", source_ref).limit(1)
        for snap in query.stream():
            return ExternalNotice.model_validate(snap.to_dict())
        return None

    def list_notices(self, *, status: str | None = None) -> list[ExternalNotice]:
        # 「status で絞り込み＋received_at で並べ替え」を Firestore に任せると複合インデックスが
        # 必要になり、無いと FailedPrecondition で落ちる。件数は少ないのでアプリ側で並べ替える。
        col = self._db.collection(COL_NOTICES)
        if status is not None:
            col = col.where("status", "==", status)
        notices = [ExternalNotice.model_validate(s.to_dict()) for s in col.stream()]
        return sorted(notices, key=lambda n: n.received_at, reverse=True)

    def upsert_notice_action(self, action: NoticeAction) -> None:
        self._db.collection(COL_NOTICE_ACTIONS).document(action.action_id).set(
            action.model_dump(mode="json")
        )

    def get_notice_action(self, action_id: str) -> NoticeAction | None:
        snap = self._db.collection(COL_NOTICE_ACTIONS).document(action_id).get()
        return NoticeAction.model_validate(snap.to_dict()) if snap.exists else None

    def list_notice_actions(
        self, *, notice_id: str | None = None, status: str | None = None
    ) -> list[NoticeAction]:
        col = self._db.collection(COL_NOTICE_ACTIONS)
        if notice_id is not None:
            col = col.where("notice_id", "==", notice_id)
        if status is not None:
            col = col.where("status", "==", status)
        return sorted(
            (NoticeAction.model_validate(s.to_dict()) for s in col.stream()),
            key=lambda a: a.created_at,
        )

    # --- 会話履歴 ---
    def get_conversation(self, member_id: str) -> Conversation | None:
        snap = self._db.collection(COL_CONVERSATIONS).document(member_id).get()
        return Conversation.model_validate(snap.to_dict()) if snap.exists else None

    def save_conversation(self, conversation: Conversation) -> None:
        self._db.collection(COL_CONVERSATIONS).document(conversation.member_id).set(
            conversation.model_dump(mode="json")
        )

    # --- アンケート ---
    def upsert_survey(self, survey: Survey) -> None:
        self._db.collection(COL_SURVEYS).document(survey.survey_id).set(
            survey.model_dump(mode="json")
        )

    def get_survey(self, survey_id: str) -> Survey | None:
        snap = self._db.collection(COL_SURVEYS).document(survey_id).get()
        return Survey.model_validate(snap.to_dict()) if snap.exists else None

    def get_survey_by_form_id(self, form_id: str) -> Survey | None:
        query = self._db.collection(COL_SURVEYS).where("form_id", "==", form_id).limit(1)
        for snap in query.stream():
            return Survey.model_validate(snap.to_dict())
        return None

    def list_surveys(self, *, kind: str | None = None) -> list[Survey]:
        col = self._db.collection(COL_SURVEYS)
        if kind is not None:
            col = col.where("kind", "==", kind)
        return sorted(
            (Survey.model_validate(s.to_dict()) for s in col.stream()),
            key=lambda s: (s.synced_at or datetime.min),
            reverse=True,
        )

    # --- 日程調整 ---
    def save_poll(self, poll: SchedulePoll) -> None:
        self._db.collection(COL_POLLS).document(poll.poll_id).set(poll.model_dump(mode="json"))

    def get_poll(self, poll_id: str) -> SchedulePoll | None:
        snap = self._db.collection(COL_POLLS).document(poll_id).get()
        return SchedulePoll.model_validate(snap.to_dict()) if snap.exists else None

    def list_polls(self) -> list[SchedulePoll]:
        return sorted(
            (SchedulePoll.model_validate(d.to_dict())
             for d in self._db.collection(COL_POLLS).stream()),
            key=lambda p: p.created_at or datetime.min,
            reverse=True,
        )

    def save_poll_response(self, response: PollResponse) -> None:
        self._db.collection(COL_POLL_RESPONSES).document(response.doc_id).set(
            response.model_dump(mode="json")
        )

    def list_poll_responses(self, poll_id: str) -> list[PollResponse]:
        query = self._db.collection(COL_POLL_RESPONSES).where("poll_id", "==", poll_id)
        return [PollResponse.model_validate(d.to_dict()) for d in query.stream()]

    # --- LINE 連携の申請・予約投稿 ---
    def save_link_request(self, request: LinkRequest) -> None:
        self._db.collection(COL_LINK_REQUESTS).document(request.line_user_id).set(
            request.model_dump(mode="json")
        )

    def get_link_request(self, line_user_id: str) -> LinkRequest | None:
        snap = self._db.collection(COL_LINK_REQUESTS).document(line_user_id).get()
        return LinkRequest.model_validate(snap.to_dict()) if snap.exists else None

    def list_link_requests(self) -> list[LinkRequest]:
        return [LinkRequest.model_validate(d.to_dict())
                for d in self._db.collection(COL_LINK_REQUESTS).stream()]

    def save_scheduled_post(self, post: ScheduledPost) -> None:
        self._db.collection(COL_SCHEDULED_POSTS).document(post.post_id).set(
            post.model_dump(mode="json")
        )

    def list_scheduled_posts(self) -> list[ScheduledPost]:
        return sorted((ScheduledPost.model_validate(d.to_dict())
                       for d in self._db.collection(COL_SCHEDULED_POSTS).stream()),
                      key=lambda p: p.send_at)

    # --- 意見箱 ---
    def save_feedback(self, feedback: Feedback) -> None:
        self._db.collection(COL_FEEDBACK).document(feedback.feedback_id).set(
            feedback.model_dump(mode="json")
        )

    def get_feedback(self, feedback_id: str) -> Feedback | None:
        snap = self._db.collection(COL_FEEDBACK).document(feedback_id).get()
        return Feedback.model_validate(snap.to_dict()) if snap.exists else None

    def list_feedback(self) -> list[Feedback]:
        """新しい順。"""
        return sorted((Feedback.model_validate(d.to_dict())
                       for d in self._db.collection(COL_FEEDBACK).stream()),
                      key=lambda f: f.created_at, reverse=True)

    def save_feedback_digest(self, digest: FeedbackDigest) -> None:
        self._db.collection(COL_SETTINGS).document(FEEDBACK_DIGEST_DOC).set(
            digest.model_dump(mode="json")
        )

    def get_feedback_digest(self) -> FeedbackDigest | None:
        snap = self._db.collection(COL_SETTINGS).document(FEEDBACK_DIGEST_DOC).get()
        return FeedbackDigest.model_validate(snap.to_dict()) if snap.exists else None

    # --- 通知テンプレート・会議の配信物 ---
    def save_notice_template(self, template: NoticeTemplate) -> None:
        self._db.collection(COL_NOTICE_TEMPLATES).document(template.template_id).set(
            template.model_dump(mode="json")
        )

    def list_notice_templates(self) -> list[NoticeTemplate]:
        return [NoticeTemplate.model_validate(d.to_dict())
                for d in self._db.collection(COL_NOTICE_TEMPLATES).stream()]

    def save_meeting_dispatch(self, dispatch: MeetingDispatch) -> None:
        self._db.collection(COL_DISPATCHES).document(dispatch.event_id).set(
            dispatch.model_dump(mode="json")
        )

    def get_meeting_dispatch(self, event_id: str) -> MeetingDispatch | None:
        snap = self._db.collection(COL_DISPATCHES).document(event_id).get()
        return MeetingDispatch.model_validate(snap.to_dict()) if snap.exists else None

    def list_meeting_dispatches(self) -> list[MeetingDispatch]:
        return [MeetingDispatch.model_validate(d.to_dict())
                for d in self._db.collection(COL_DISPATCHES).stream()]

    # --- 議事録 ---
    def save_meeting_bot(self, bot: MeetingBot) -> None:
        self._db.collection(COL_MEETING_BOTS).document(bot.event_id).set(bot.model_dump(mode="json"))

    def update_meeting_bot(self, event_id: str,
                           change: Callable[[MeetingBot], bool]) -> MeetingBot | None:
        from google.cloud import firestore

        ref = self._db.collection(COL_MEETING_BOTS).document(event_id)

        @firestore.transactional
        def run(tx):
            snap = ref.get(transaction=tx)
            if not snap.exists:
                return None
            bot = MeetingBot.model_validate(snap.to_dict())
            if change(bot):
                tx.set(ref, bot.model_dump(mode="json"))
            return bot

        # 会議の始まりには数件の Webhook が同時に届くので、取り合いのやり直しを多めにする
        return run(self._db.transaction(max_attempts=10))

    def get_meeting_bot(self, event_id: str) -> MeetingBot | None:
        snap = self._db.collection(COL_MEETING_BOTS).document(event_id).get()
        return MeetingBot.model_validate(snap.to_dict()) if snap.exists else None

    def get_meeting_bot_by_bot_id(self, bot_id: str) -> MeetingBot | None:
        query = self._db.collection(COL_MEETING_BOTS).where("bot_id", "==", bot_id).limit(1)
        for snap in query.stream():
            return MeetingBot.model_validate(snap.to_dict())
        return None

    def list_meeting_bots(self) -> list[MeetingBot]:
        return [MeetingBot.model_validate(d.to_dict())
                for d in self._db.collection(COL_MEETING_BOTS).stream()]

    def list_meeting_bots_by_status(self, status: str) -> list[MeetingBot]:
        # 1分おきの見張りから呼ぶので、参加中のボットだけを読む
        query = self._db.collection(COL_MEETING_BOTS).where("status", "==", str(status))
        return [MeetingBot.model_validate(d.to_dict()) for d in query.stream()]

    def save_meeting_bot_transcript(self, transcript: MeetingBotTranscript) -> None:
        self._db.collection(COL_MEETING_BOT_TRANSCRIPTS).document(transcript.event_id).set(
            transcript.model_dump(mode="json"))

    def get_meeting_bot_transcript(self, event_id: str) -> MeetingBotTranscript | None:
        snap = self._db.collection(COL_MEETING_BOT_TRANSCRIPTS).document(event_id).get()
        return MeetingBotTranscript.model_validate(snap.to_dict()) if snap.exists else None

    def list_meeting_bot_transcript_heads(self) -> list[tuple[str, datetime]]:
        # 本文（1件で最大 1MB）は読まず、題目の2項目だけを取り出す
        out = []
        for snap in self._db.collection(COL_MEETING_BOT_TRANSCRIPTS).select(
                ["event_id", "fetched_at"]).stream():
            data = snap.to_dict() or {}
            fetched = data.get("fetched_at")
            if isinstance(fetched, str):
                fetched = datetime.fromisoformat(fetched)
            if isinstance(fetched, datetime):
                out.append((data.get("event_id") or snap.id, fetched.replace(tzinfo=None)))
        return out

    def delete_meeting_bot_transcript(self, event_id: str) -> None:
        self._db.collection(COL_MEETING_BOT_TRANSCRIPTS).document(event_id).delete()

    def add_meeting_bot_webhook(self, hook: MeetingBotWebhook) -> bool:
        from google.api_core.exceptions import Conflict  # AlreadyExists の親

        try:
            # create は「無ければ作る」を原子的に行う（再送が同時に届いても片方だけ）
            self._db.collection(COL_MEETING_BOT_WEBHOOKS).document(hook.webhook_id).create(
                hook.model_dump(mode="json"))
        except Conflict:
            return False
        return True

    def save_meeting_bot_webhook(self, hook: MeetingBotWebhook) -> None:
        self._db.collection(COL_MEETING_BOT_WEBHOOKS).document(hook.webhook_id).set(
            hook.model_dump(mode="json"))

    def list_pending_meeting_bot_webhooks(self, limit: int = 50) -> list[MeetingBotWebhook]:
        query = (self._db.collection(COL_MEETING_BOT_WEBHOOKS)
                 .where("status", "==", MeetingBotWebhookStatus.pending.value).limit(limit))
        items = [MeetingBotWebhook.model_validate(d.to_dict()) for d in query.stream()]
        return sorted(items, key=lambda h: h.received_at)

    def _participants(self, event_id: str):
        return self._db.collection(COL_MEETING_BOTS).document(event_id).collection(
            SUB_PARTICIPANTS)

    def save_meeting_bot_participant(self, participant: MeetingBotParticipant) -> None:
        self._participants(participant.event_id).document(participant.participant_id).set(
            participant.model_dump(mode="json"))

    def get_meeting_bot_participant(self, event_id: str,
                                    participant_id: str) -> MeetingBotParticipant | None:
        snap = self._participants(event_id).document(participant_id).get()
        return MeetingBotParticipant.model_validate(snap.to_dict()) if snap.exists else None

    def list_meeting_bot_participants(self, event_id: str) -> list[MeetingBotParticipant]:
        return [MeetingBotParticipant.model_validate(d.to_dict())
                for d in self._participants(event_id).stream()]

    def delete_meeting_bot_participant(self, event_id: str, participant_id: str) -> None:
        self._participants(event_id).document(participant_id).delete()

    @staticmethod
    def _alias_doc_id(name_key: str) -> str:
        # 表示名には「/」などが入りうるので、文書 ID はハッシュにする
        return hashlib.sha256(name_key.encode()).hexdigest()[:32]

    def get_meeting_bot_alias(self, name_key: str) -> MeetingBotAlias | None:
        snap = self._db.collection(COL_MEETING_BOT_ALIASES).document(
            self._alias_doc_id(name_key)).get()
        return MeetingBotAlias.model_validate(snap.to_dict()) if snap.exists else None

    def save_meeting_bot_alias(self, alias: MeetingBotAlias) -> None:
        self._db.collection(COL_MEETING_BOT_ALIASES).document(
            self._alias_doc_id(alias.name_key)).set(alias.model_dump(mode="json"))

    def claim_meeting_bot_notice(self, event_id: str, key: str) -> bool:
        from google.api_core.exceptions import Conflict

        try:
            # create は原子的。同時に判定が走っても、知らせは片方だけが出す
            self._db.collection(COL_MEETING_BOTS).document(event_id).collection(
                SUB_NOTICES).document(key).create({"at": datetime.now(UTC).isoformat()})
        except Conflict:
            return False
        return True

    def release_meeting_bot_notice(self, event_id: str, key: str) -> None:
        self._db.collection(COL_MEETING_BOTS).document(event_id).collection(
            SUB_NOTICES).document(key).delete()

    def list_meeting_bot_notices(self, event_id: str) -> set[str]:
        return {d.id for d in self._db.collection(COL_MEETING_BOTS).document(event_id)
                .collection(SUB_NOTICES).stream()}

    def save_meeting_bot_quorum(self, event_id: str, snapshot: QuorumSnapshot) -> None:
        # 定足数の欄だけを書く（同時に届いた状態の更新を古い値で上書きしない）
        self._db.collection(COL_MEETING_BOTS).document(event_id).update(
            {"quorum": snapshot.model_dump(mode="json")})

    def get_meeting_agenda(self, event_id: str) -> MeetingAgenda | None:
        snap = self._db.collection(COL_MEETING_AGENDAS).document(event_id).get()
        return MeetingAgenda.model_validate(snap.to_dict()) if snap.exists else None

    def save_meeting_agenda(self, agenda: MeetingAgenda) -> None:
        self._db.collection(COL_MEETING_AGENDAS).document(agenda.event_id).set(
            agenda.model_dump(mode="json"))

    def save_minutes(self, minutes: MeetingMinutes) -> None:
        self._db.collection(COL_MINUTES).document(minutes.event_id).set(
            minutes.model_dump(mode="json")
        )

    def get_minutes(self, event_id: str) -> MeetingMinutes | None:
        snap = self._db.collection(COL_MINUTES).document(event_id).get()
        return MeetingMinutes.model_validate(snap.to_dict()) if snap.exists else None
