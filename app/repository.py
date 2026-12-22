"""リポジトリ抽象とインメモリ実装。

本番は FirestoreRepository（app/firestore_repo.py）を使用し、
テストは InMemoryRepository を使う。両者は Repository プロトコルを満たす。
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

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


class Repository(Protocol):
    # --- members ---
    def upsert_member(self, member: Member) -> None: ...
    def get_member(self, member_id: str) -> Member | None: ...
    def get_member_by_line_user_id(self, line_user_id: str) -> Member | None: ...
    def list_members(self, *, active_only: bool = False) -> list[Member]: ...

    # --- invite codes ---
    def save_invite_code(self, code: InviteCode) -> None: ...
    def get_invite_code(self, code: str) -> InviteCode | None: ...
    def list_invite_codes(self) -> list[InviteCode]: ...

    # --- link state ---
    def get_link_state(self, line_user_id: str) -> LinkState | None: ...
    def save_link_state(self, state: LinkState) -> None: ...

    # --- events ---
    def upsert_event(self, event: Event) -> None: ...
    def get_event(self, event_id: str) -> Event | None: ...
    def list_events(self, *, status: EventStatus | None = None) -> list[Event]: ...

    # --- attendances ---
    def upsert_attendance(self, attendance: Attendance) -> None: ...
    def get_attendance(self, event_id: str, member_id: str) -> Attendance | None: ...
    def list_attendances(self, event_id: str) -> list[Attendance]: ...

    # --- policies / settings ---
    def upsert_policy(self, policy: ReminderPolicy) -> None: ...
    def get_policy(self, policy_id: str) -> ReminderPolicy | None: ...
    def get_settings(self) -> Settings: ...
    def save_settings(self, settings: Settings) -> None: ...
    def get_gcal_sync_state(self) -> CalendarSyncState: ...
    def save_gcal_sync_state(self, state: CalendarSyncState) -> None: ...
    def save_calendar_op(self, op: PendingCalendarOp) -> None: ...
    def get_chat_state(self, member_id: str) -> ChatState | None: ...
    def save_chat_state(self, state: ChatState) -> None: ...
    def get_calendar_op(self, op_id: str) -> PendingCalendarOp | None: ...
    def save_doc_session(self, session: DocSession) -> None: ...
    def get_doc_session(self, session_id: str) -> DocSession | None: ...
    def add_doc_turn(self, session_id: str, turn: DocTurn) -> None: ...
    def list_doc_turns(self, session_id: str, *, limit: int = 20) -> list[DocTurn]: ...
    def save_doc_edit(self, edit: DocEdit) -> None: ...
    def get_doc_edit(self, session_id: str, op_id: str) -> DocEdit | None: ...
    def list_doc_edits(self, session_id: str) -> list[DocEdit]: ...
    def save_proposal_create(self, op: PendingProposalCreate) -> None: ...
    def get_proposal_create(self, op_id: str) -> PendingProposalCreate | None: ...
    def save_line_group(self, group: LineGroup) -> None: ...
    def get_line_group(self, group_id: str) -> LineGroup | None: ...
    def list_line_groups(self) -> list[LineGroup]: ...
    def save_relay_post(self, post: RelayPost) -> None: ...
    def list_relay_posts(self) -> list[RelayPost]: ...
    def delete_relay_posts(self, message_ids: list[str]) -> None: ...
    def claim_line_event(self, event_id: str) -> bool:
        """LINE イベントの処理権を取る。初回だけ True（再送・重複配信は False）。"""
        ...

    def claim_once(self, key: str) -> bool:
        """一度きりの処理（毎時の tick・予約投稿の送信など）の実行権を取る。初回だけ True。"""
        ...

    # --- delivery ---
    def save_delivery_job(self, job: DeliveryJob) -> None: ...
    def get_delivery_job(self, job_id: str) -> DeliveryJob | None: ...
    def save_delivery_log(self, log: DeliveryLog) -> None: ...
    def list_delivery_logs(self, *, job_id: str | None = None) -> list[DeliveryLog]: ...

    # --- escalations ---
    def save_escalation(self, escalation: Escalation) -> None: ...
    def get_escalation(self, escalation_id: str) -> Escalation | None: ...
    def list_escalations(self, *, status: str | None = None) -> list[Escalation]: ...

    # --- audit ---
    def save_audit(self, entry: AuditLog) -> None: ...
    def list_audit(self, *, limit: int = 100) -> list[AuditLog]: ...

    # --- proposals ---
    def upsert_proposal(self, proposal: Proposal) -> None: ...
    def get_proposal(self, proposal_id: str) -> Proposal | None: ...
    def list_proposals(self, *, status: str | None = None) -> list[Proposal]: ...

    # --- inference (LLMコスト) ---
    def save_inference_log(self, log: InferenceLog) -> None: ...
    def list_inference_logs(self, *, since: datetime | None = None) -> list[InferenceLog]: ...

    # --- 対外連絡 ---
    def upsert_notice(self, notice: ExternalNotice) -> None: ...
    def get_notice(self, notice_id: str) -> ExternalNotice | None: ...
    def get_notice_by_source_ref(self, source_ref: str) -> ExternalNotice | None: ...
    def list_notices(self, *, status: str | None = None) -> list[ExternalNotice]: ...
    def upsert_notice_action(self, action: NoticeAction) -> None: ...
    def get_notice_action(self, action_id: str) -> NoticeAction | None: ...
    def list_notice_actions(
        self, *, notice_id: str | None = None, status: str | None = None
    ) -> list[NoticeAction]: ...

    # --- 会話履歴 ---
    def get_conversation(self, member_id: str) -> Conversation | None: ...
    def save_conversation(self, conversation: Conversation) -> None: ...

    # --- アンケート ---
    def upsert_survey(self, survey: Survey) -> None: ...
    def get_survey(self, survey_id: str) -> Survey | None: ...
    def get_survey_by_form_id(self, form_id: str) -> Survey | None: ...
    def list_surveys(self, *, kind: str | None = None) -> list[Survey]: ...

    # --- 日程調整 ---
    def save_poll(self, poll: SchedulePoll) -> None: ...
    def get_poll(self, poll_id: str) -> SchedulePoll | None: ...
    def list_polls(self) -> list[SchedulePoll]: ...
    def save_poll_response(self, response: PollResponse) -> None: ...
    def list_poll_responses(self, poll_id: str) -> list[PollResponse]: ...

    # --- LINE 連携の申請・予約投稿 ---
    def save_link_request(self, request: LinkRequest) -> None: ...
    def get_link_request(self, line_user_id: str) -> LinkRequest | None: ...
    def list_link_requests(self) -> list[LinkRequest]: ...
    def save_scheduled_post(self, post: ScheduledPost) -> None: ...
    def list_scheduled_posts(self) -> list[ScheduledPost]: ...

    # --- 意見箱 ---
    def save_feedback(self, feedback: Feedback) -> None: ...
    def get_feedback(self, feedback_id: str) -> Feedback | None: ...
    def list_feedback(self) -> list[Feedback]: ...
    def save_feedback_digest(self, digest: FeedbackDigest) -> None: ...
    def get_feedback_digest(self) -> FeedbackDigest | None: ...

    # --- 通知テンプレート・会議の配信物 ---
    def save_notice_template(self, template: NoticeTemplate) -> None: ...
    def list_notice_templates(self) -> list[NoticeTemplate]: ...
    def save_meeting_dispatch(self, dispatch: MeetingDispatch) -> None: ...
    def get_meeting_dispatch(self, event_id: str) -> MeetingDispatch | None: ...
    def list_meeting_dispatches(self) -> list[MeetingDispatch]: ...

    # --- 議事録 ---
    def save_minutes(self, minutes: MeetingMinutes) -> None: ...
    def save_meeting_bot(self, bot: MeetingBot) -> None: ...
    def update_meeting_bot(self, event_id: str,
                           change: Callable[[MeetingBot], bool]) -> MeetingBot | None:
        """最新の記録を読んで change で直し、ほかの更新と取り合わずに書く（無ければ None）。

        change は記録をその場で直し、書くなら True を返す。取り合いでやり直すことがあるので、
        通信・送信など外に影響することを change の中でしない。
        """
        ...
    def get_meeting_bot(self, event_id: str) -> MeetingBot | None: ...
    def get_meeting_bot_by_bot_id(self, bot_id: str) -> MeetingBot | None: ...
    def list_meeting_bots(self) -> list[MeetingBot]: ...
    def list_meeting_bots_by_status(self, status: str) -> list[MeetingBot]: ...
    def save_meeting_bot_transcript(self, transcript: MeetingBotTranscript) -> None: ...
    def get_meeting_bot_transcript(self, event_id: str) -> MeetingBotTranscript | None: ...
    def list_meeting_bot_transcript_heads(self) -> list[tuple[str, datetime]]:
        """取り込んだ文字起こしの (event_id, 取り込んだ時刻)。本文は読まない（保存期間の判定）。"""
        ...
    def delete_meeting_bot_transcript(self, event_id: str) -> None: ...
    def add_meeting_bot_webhook(self, hook: MeetingBotWebhook) -> bool:
        """署名を確かめた Webhook を置く。同じ webhook-id が既にあれば置かずに False。"""
        ...

    def save_meeting_bot_webhook(self, hook: MeetingBotWebhook) -> None: ...
    def list_pending_meeting_bot_webhooks(self, limit: int = 50) -> list[MeetingBotWebhook]: ...
    def save_meeting_bot_participant(self, participant: MeetingBotParticipant) -> None: ...
    def get_meeting_bot_participant(self, event_id: str,
                                    participant_id: str) -> MeetingBotParticipant | None: ...
    def list_meeting_bot_participants(self, event_id: str) -> list[MeetingBotParticipant]: ...
    def delete_meeting_bot_participant(self, event_id: str, participant_id: str) -> None: ...
    def get_meeting_bot_alias(self, name_key: str) -> MeetingBotAlias | None: ...
    def save_meeting_bot_alias(self, alias: MeetingBotAlias) -> None: ...
    def claim_meeting_bot_notice(self, event_id: str, key: str) -> bool:
        """会議ごとの知らせの印を付ける。既に付いていれば False（同じ知らせを二重に出さない）。"""
        ...

    def release_meeting_bot_notice(self, event_id: str, key: str) -> None:
        """送れなかった知らせの印を外す（次の判定で送り直す）。"""
        ...

    def list_meeting_bot_notices(self, event_id: str) -> set[str]: ...
    def save_meeting_bot_quorum(self, event_id: str, snapshot: QuorumSnapshot) -> None:
        """定足数の判定の結果だけを書く（ボットの状態の更新と取り合わない）。"""
        ...

    def get_meeting_agenda(self, event_id: str) -> MeetingAgenda | None: ...
    def save_meeting_agenda(self, agenda: MeetingAgenda) -> None: ...
    def get_minutes(self, event_id: str) -> MeetingMinutes | None: ...


class InMemoryRepository:
    """テスト・ローカル用のインメモリ実装。"""

    def __init__(self) -> None:
        self._members: dict[str, Member] = {}
        self._invite_codes: dict[str, InviteCode] = {}
        self._link_states: dict[str, LinkState] = {}
        self._events: dict[str, Event] = {}
        self._attendances: dict[str, Attendance] = {}
        self._policies: dict[str, ReminderPolicy] = {}
        self._settings: Settings = Settings()
        self._gcal_sync: CalendarSyncState = CalendarSyncState()
        self._calendar_ops: dict[str, PendingCalendarOp] = {}
        self._chat_states: dict[str, ChatState] = {}
        self._doc_sessions: dict[str, DocSession] = {}
        self._feedback: dict[str, Feedback] = {}
        self._feedback_digest: FeedbackDigest | None = None
        self._notice_templates: dict[str, NoticeTemplate] = {}
        self._dispatches: dict[str, MeetingDispatch] = {}
        self._minutes: dict[str, MeetingMinutes] = {}
        self._meeting_bots: dict[str, MeetingBot] = {}
        self._meeting_bot_lock = threading.RLock()
        self._meeting_bot_transcripts: dict[str, MeetingBotTranscript] = {}
        self._meeting_bot_webhooks: dict[str, MeetingBotWebhook] = {}
        self._meeting_bot_participants: dict[tuple[str, str], MeetingBotParticipant] = {}
        self._meeting_bot_aliases: dict[str, MeetingBotAlias] = {}
        self._meeting_bot_notices: set[tuple[str, str]] = set()
        self._meeting_agendas: dict[str, MeetingAgenda] = {}
        self._doc_turns: dict[str, list[DocTurn]] = {}
        self._doc_edits: dict[tuple[str, str], DocEdit] = {}
        self._proposal_creates: dict[str, PendingProposalCreate] = {}
        self._line_groups: dict[str, LineGroup] = {}
        self._relay_posts: dict[str, RelayPost] = {}
        self._jobs: dict[str, DeliveryJob] = {}
        self._logs: list[DeliveryLog] = []
        self._escalations: dict[str, Escalation] = {}
        self._audit: list[AuditLog] = []
        self._proposals: dict[str, Proposal] = {}
        self._inference_logs: list[InferenceLog] = []
        self._notices: dict[str, ExternalNotice] = {}
        self._notice_actions: dict[str, NoticeAction] = {}
        self._conversations: dict[str, Conversation] = {}
        self._surveys: dict[str, Survey] = {}
        self._claimed_line_events: set[str] = set()
        self._polls: dict[str, SchedulePoll] = {}
        self._poll_responses: dict[str, PollResponse] = {}
        self._link_requests: dict[str, LinkRequest] = {}
        self._scheduled_posts: dict[str, ScheduledPost] = {}

    # --- members ---
    def upsert_member(self, member: Member) -> None:
        self._members[member.member_id] = member.model_copy(deep=True)

    def get_member(self, member_id: str) -> Member | None:
        m = self._members.get(member_id)
        return m.model_copy(deep=True) if m else None

    def get_member_by_line_user_id(self, line_user_id: str) -> Member | None:
        for m in self._members.values():
            if m.line_user_id == line_user_id:
                return m.model_copy(deep=True)
        return None

    def list_members(self, *, active_only: bool = False) -> list[Member]:
        members = list(self._members.values())
        if active_only:
            members = [m for m in members if m.status == MemberStatus.active]
        return [m.model_copy(deep=True) for m in members]

    # --- invite codes ---
    def save_invite_code(self, code: InviteCode) -> None:
        self._invite_codes[code.code] = code.model_copy(deep=True)

    def get_invite_code(self, code: str) -> InviteCode | None:
        c = self._invite_codes.get(code)
        return c.model_copy(deep=True) if c else None

    def list_invite_codes(self) -> list[InviteCode]:
        return [c.model_copy(deep=True) for c in self._invite_codes.values()]

    # --- link state ---
    def get_link_state(self, line_user_id: str) -> LinkState | None:
        s = self._link_states.get(line_user_id)
        return s.model_copy(deep=True) if s else None

    def save_link_state(self, state: LinkState) -> None:
        self._link_states[state.line_user_id] = state.model_copy(deep=True)

    # --- events ---
    def upsert_event(self, event: Event) -> None:
        self._events[event.event_id] = event.model_copy(deep=True)

    def get_event(self, event_id: str) -> Event | None:
        e = self._events.get(event_id)
        return e.model_copy(deep=True) if e else None

    def list_events(self, *, status: EventStatus | None = None) -> list[Event]:
        events = list(self._events.values())
        if status is not None:
            events = [e for e in events if e.status == status]
        return [e.model_copy(deep=True) for e in events]

    # --- attendances ---
    def upsert_attendance(self, attendance: Attendance) -> None:
        self._attendances[attendance.doc_id] = attendance.model_copy(deep=True)

    def get_attendance(self, event_id: str, member_id: str) -> Attendance | None:
        a = self._attendances.get(f"{event_id}_{member_id}")
        return a.model_copy(deep=True) if a else None

    def list_attendances(self, event_id: str) -> list[Attendance]:
        return [
            a.model_copy(deep=True)
            for a in self._attendances.values()
            if a.event_id == event_id
        ]

    # --- policies / settings ---
    def upsert_policy(self, policy: ReminderPolicy) -> None:
        self._policies[policy.policy_id] = policy.model_copy(deep=True)

    def get_policy(self, policy_id: str) -> ReminderPolicy | None:
        p = self._policies.get(policy_id)
        return p.model_copy(deep=True) if p else None

    def get_settings(self) -> Settings:
        return self._settings.model_copy(deep=True)

    def save_settings(self, settings: Settings) -> None:
        self._settings = settings.model_copy(deep=True)

    def get_gcal_sync_state(self) -> CalendarSyncState:
        return self._gcal_sync.model_copy(deep=True)

    def save_gcal_sync_state(self, state: CalendarSyncState) -> None:
        self._gcal_sync = state.model_copy(deep=True)

    def save_calendar_op(self, op: PendingCalendarOp) -> None:
        self._calendar_ops[op.op_id] = op.model_copy(deep=True)

    def get_chat_state(self, member_id: str) -> ChatState | None:
        state = self._chat_states.get(member_id)
        return state.model_copy(deep=True) if state else None

    def save_chat_state(self, state: ChatState) -> None:
        self._chat_states[state.member_id] = state.model_copy(deep=True)

    def get_calendar_op(self, op_id: str) -> PendingCalendarOp | None:
        op = self._calendar_ops.get(op_id)
        return op.model_copy(deep=True) if op else None

    def save_doc_session(self, session: DocSession) -> None:
        self._doc_sessions[session.session_id] = session.model_copy(deep=True)

    def get_doc_session(self, session_id: str) -> DocSession | None:
        session = self._doc_sessions.get(session_id)
        return session.model_copy(deep=True) if session else None

    def add_doc_turn(self, session_id: str, turn: DocTurn) -> None:
        self._doc_turns.setdefault(session_id, []).append(turn.model_copy(deep=True))

    def list_doc_turns(self, session_id: str, *, limit: int = 20) -> list[DocTurn]:
        return [t.model_copy(deep=True) for t in self._doc_turns.get(session_id, [])[-limit:]]

    def save_doc_edit(self, edit: DocEdit) -> None:
        self._doc_edits[(edit.session_id, edit.op_id)] = edit.model_copy(deep=True)

    def get_doc_edit(self, session_id: str, op_id: str) -> DocEdit | None:
        edit = self._doc_edits.get((session_id, op_id))
        return edit.model_copy(deep=True) if edit else None

    def list_doc_edits(self, session_id: str) -> list[DocEdit]:
        edits = [e for (sid, _), e in self._doc_edits.items() if sid == session_id]
        return [e.model_copy(deep=True) for e in sorted(edits, key=lambda e: e.created_at)]

    def save_proposal_create(self, op: PendingProposalCreate) -> None:
        self._proposal_creates[op.op_id] = op.model_copy(deep=True)

    def get_proposal_create(self, op_id: str) -> PendingProposalCreate | None:
        op = self._proposal_creates.get(op_id)
        return op.model_copy(deep=True) if op else None

    def save_line_group(self, group: LineGroup) -> None:
        self._line_groups[group.group_id] = group.model_copy(deep=True)

    def get_line_group(self, group_id: str) -> LineGroup | None:
        group = self._line_groups.get(group_id)
        return group.model_copy(deep=True) if group else None

    def claim_line_event(self, event_id: str) -> bool:
        if event_id in self._claimed_line_events:
            return False
        self._claimed_line_events.add(event_id)
        return True

    def claim_once(self, key: str) -> bool:
        return self.claim_line_event(f"once:{key}")

    def list_line_groups(self) -> list[LineGroup]:
        return [g.model_copy(deep=True) for g in self._line_groups.values()]

    def save_relay_post(self, post: RelayPost) -> None:
        self._relay_posts[post.message_id] = post.model_copy(deep=True)

    def list_relay_posts(self) -> list[RelayPost]:
        return [p.model_copy(deep=True) for p in self._relay_posts.values()]

    def delete_relay_posts(self, message_ids: list[str]) -> None:
        for message_id in message_ids:
            self._relay_posts.pop(message_id, None)

    # --- delivery ---
    def save_delivery_job(self, job: DeliveryJob) -> None:
        self._jobs[job.job_id] = job.model_copy(deep=True)

    def get_delivery_job(self, job_id: str) -> DeliveryJob | None:
        j = self._jobs.get(job_id)
        return j.model_copy(deep=True) if j else None

    def save_delivery_log(self, log: DeliveryLog) -> None:
        self._logs.append(log.model_copy(deep=True))

    def list_delivery_logs(self, *, job_id: str | None = None) -> list[DeliveryLog]:
        logs = self._logs
        if job_id is not None:
            logs = [log for log in logs if log.job_id == job_id]
        return [log.model_copy(deep=True) for log in logs]

    # --- escalations ---
    def save_escalation(self, escalation: Escalation) -> None:
        self._escalations[escalation.escalation_id] = escalation.model_copy(deep=True)

    def get_escalation(self, escalation_id: str) -> Escalation | None:
        e = self._escalations.get(escalation_id)
        return e.model_copy(deep=True) if e else None

    def list_escalations(self, *, status: str | None = None) -> list[Escalation]:
        items = list(self._escalations.values())
        if status is not None:
            items = [e for e in items if e.status == status]
        items.sort(key=lambda e: e.created_at, reverse=True)
        return [e.model_copy(deep=True) for e in items]

    # --- audit ---
    def save_audit(self, entry: AuditLog) -> None:
        self._audit.append(entry.model_copy(deep=True))

    def list_audit(self, *, limit: int = 100) -> list[AuditLog]:
        items = sorted(self._audit, key=lambda a: a.at, reverse=True)[:limit]
        return [a.model_copy(deep=True) for a in items]

    # --- proposals ---
    def upsert_proposal(self, proposal: Proposal) -> None:
        self._proposals[proposal.proposal_id] = proposal.model_copy(deep=True)

    def get_proposal(self, proposal_id: str) -> Proposal | None:
        p = self._proposals.get(proposal_id)
        return p.model_copy(deep=True) if p else None

    def list_proposals(self, *, status: str | None = None) -> list[Proposal]:
        items = list(self._proposals.values())
        if status is not None:
            items = [p for p in items if p.status == status]
        return [p.model_copy(deep=True) for p in items]

    # --- inference (LLMコスト) ---
    def save_inference_log(self, log: InferenceLog) -> None:
        self._inference_logs.append(log.model_copy(deep=True))

    def list_inference_logs(self, *, since: datetime | None = None) -> list[InferenceLog]:
        items = self._inference_logs
        if since is not None:
            items = [x for x in items if x.at >= since]
        return [x.model_copy(deep=True) for x in items]

    # --- 対外連絡 ---
    def upsert_notice(self, notice: ExternalNotice) -> None:
        self._notices[notice.notice_id] = notice.model_copy(deep=True)

    def get_notice(self, notice_id: str) -> ExternalNotice | None:
        n = self._notices.get(notice_id)
        return n.model_copy(deep=True) if n else None

    def get_notice_by_source_ref(self, source_ref: str) -> ExternalNotice | None:
        for n in self._notices.values():
            if n.source_ref == source_ref:
                return n.model_copy(deep=True)
        return None

    def list_notices(self, *, status: str | None = None) -> list[ExternalNotice]:
        items = list(self._notices.values())
        if status is not None:
            items = [n for n in items if n.status == status]
        items.sort(key=lambda n: n.received_at, reverse=True)
        return [n.model_copy(deep=True) for n in items]

    def upsert_notice_action(self, action: NoticeAction) -> None:
        self._notice_actions[action.action_id] = action.model_copy(deep=True)

    def get_notice_action(self, action_id: str) -> NoticeAction | None:
        a = self._notice_actions.get(action_id)
        return a.model_copy(deep=True) if a else None

    def list_notice_actions(
        self, *, notice_id: str | None = None, status: str | None = None
    ) -> list[NoticeAction]:
        items = list(self._notice_actions.values())
        if notice_id is not None:
            items = [a for a in items if a.notice_id == notice_id]
        if status is not None:
            items = [a for a in items if a.status == status]
        items.sort(key=lambda a: a.created_at)
        return [a.model_copy(deep=True) for a in items]

    # --- 会話履歴 ---
    def get_conversation(self, member_id: str) -> Conversation | None:
        c = self._conversations.get(member_id)
        return c.model_copy(deep=True) if c else None

    def save_conversation(self, conversation: Conversation) -> None:
        self._conversations[conversation.member_id] = conversation.model_copy(deep=True)

    # --- アンケート ---
    def upsert_survey(self, survey: Survey) -> None:
        self._surveys[survey.survey_id] = survey.model_copy(deep=True)

    def get_survey(self, survey_id: str) -> Survey | None:
        s = self._surveys.get(survey_id)
        return s.model_copy(deep=True) if s else None

    def get_survey_by_form_id(self, form_id: str) -> Survey | None:
        for s in self._surveys.values():
            if s.form_id == form_id:
                return s.model_copy(deep=True)
        return None

    def list_surveys(self, *, kind: str | None = None) -> list[Survey]:
        items = list(self._surveys.values())
        if kind is not None:
            items = [s for s in items if s.kind == kind]
        items.sort(key=lambda s: (s.synced_at or datetime.min), reverse=True)
        return [s.model_copy(deep=True) for s in items]

    # --- 日程調整 ---
    def save_poll(self, poll: SchedulePoll) -> None:
        self._polls[poll.poll_id] = poll.model_copy(deep=True)

    def get_poll(self, poll_id: str) -> SchedulePoll | None:
        poll = self._polls.get(poll_id)
        return poll.model_copy(deep=True) if poll else None

    def list_polls(self) -> list[SchedulePoll]:
        items = sorted(self._polls.values(), key=lambda p: p.created_at or datetime.min,
                       reverse=True)
        return [p.model_copy(deep=True) for p in items]

    def save_poll_response(self, response: PollResponse) -> None:
        self._poll_responses[response.doc_id] = response.model_copy(deep=True)

    def list_poll_responses(self, poll_id: str) -> list[PollResponse]:
        return [r.model_copy(deep=True) for r in self._poll_responses.values()
                if r.poll_id == poll_id]

    # --- LINE 連携の申請・予約投稿 ---
    def save_link_request(self, request: LinkRequest) -> None:
        self._link_requests[request.line_user_id] = request.model_copy(deep=True)

    def get_link_request(self, line_user_id: str) -> LinkRequest | None:
        request = self._link_requests.get(line_user_id)
        return request.model_copy(deep=True) if request else None

    def list_link_requests(self) -> list[LinkRequest]:
        return [r.model_copy(deep=True) for r in self._link_requests.values()]

    def save_scheduled_post(self, post: ScheduledPost) -> None:
        self._scheduled_posts[post.post_id] = post.model_copy(deep=True)

    def list_scheduled_posts(self) -> list[ScheduledPost]:
        return sorted((p.model_copy(deep=True) for p in self._scheduled_posts.values()),
                      key=lambda p: p.send_at)

    # --- 意見箱 ---
    def save_feedback(self, feedback: Feedback) -> None:
        self._feedback[feedback.feedback_id] = feedback.model_copy(deep=True)

    def get_feedback(self, feedback_id: str) -> Feedback | None:
        item = self._feedback.get(feedback_id)
        return item.model_copy(deep=True) if item else None

    def list_feedback(self) -> list[Feedback]:
        """新しい順。"""
        return sorted((f.model_copy(deep=True) for f in self._feedback.values()),
                      key=lambda f: f.created_at, reverse=True)

    def save_feedback_digest(self, digest: FeedbackDigest) -> None:
        self._feedback_digest = digest.model_copy(deep=True)

    def get_feedback_digest(self) -> FeedbackDigest | None:
        return self._feedback_digest.model_copy(deep=True) if self._feedback_digest else None

    # --- 通知テンプレート・会議の配信物 ---
    def save_notice_template(self, template: NoticeTemplate) -> None:
        self._notice_templates[template.template_id] = template.model_copy(deep=True)

    def list_notice_templates(self) -> list[NoticeTemplate]:
        return [t.model_copy(deep=True) for t in self._notice_templates.values()]

    def save_meeting_dispatch(self, dispatch: MeetingDispatch) -> None:
        self._dispatches[dispatch.event_id] = dispatch.model_copy(deep=True)

    def get_meeting_dispatch(self, event_id: str) -> MeetingDispatch | None:
        item = self._dispatches.get(event_id)
        return item.model_copy(deep=True) if item else None

    def list_meeting_dispatches(self) -> list[MeetingDispatch]:
        return [d.model_copy(deep=True) for d in self._dispatches.values()]

    # --- 議事録 ---
    def save_minutes(self, minutes: MeetingMinutes) -> None:
        self._minutes[minutes.event_id] = minutes.model_copy(deep=True)

    def save_meeting_bot(self, bot: MeetingBot) -> None:
        self._meeting_bots[bot.event_id] = bot.model_copy(deep=True)

    def update_meeting_bot(self, event_id: str,
                           change: Callable[[MeetingBot], bool]) -> MeetingBot | None:
        with self._meeting_bot_lock:
            bot = self.get_meeting_bot(event_id)
            if bot is not None and change(bot):
                self.save_meeting_bot(bot)
            return bot

    def get_meeting_bot(self, event_id: str) -> MeetingBot | None:
        bot = self._meeting_bots.get(event_id)
        return bot.model_copy(deep=True) if bot else None

    def get_meeting_bot_by_bot_id(self, bot_id: str) -> MeetingBot | None:
        for bot in self._meeting_bots.values():
            if bot.bot_id == bot_id:
                return bot.model_copy(deep=True)
        return None

    def list_meeting_bots(self) -> list[MeetingBot]:
        return [b.model_copy(deep=True) for b in self._meeting_bots.values()]

    def list_meeting_bots_by_status(self, status: str) -> list[MeetingBot]:
        return [b.model_copy(deep=True) for b in self._meeting_bots.values()
                if b.status == status]

    def save_meeting_bot_transcript(self, transcript: MeetingBotTranscript) -> None:
        self._meeting_bot_transcripts[transcript.event_id] = transcript.model_copy(deep=True)

    def get_meeting_bot_transcript(self, event_id: str) -> MeetingBotTranscript | None:
        item = self._meeting_bot_transcripts.get(event_id)
        return item.model_copy(deep=True) if item else None

    def list_meeting_bot_transcript_heads(self) -> list[tuple[str, datetime]]:
        return [(t.event_id, t.fetched_at) for t in self._meeting_bot_transcripts.values()]

    def delete_meeting_bot_transcript(self, event_id: str) -> None:
        self._meeting_bot_transcripts.pop(event_id, None)

    def add_meeting_bot_webhook(self, hook: MeetingBotWebhook) -> bool:
        if hook.webhook_id in self._meeting_bot_webhooks:
            return False
        self._meeting_bot_webhooks[hook.webhook_id] = hook.model_copy(deep=True)
        return True

    def save_meeting_bot_webhook(self, hook: MeetingBotWebhook) -> None:
        self._meeting_bot_webhooks[hook.webhook_id] = hook.model_copy(deep=True)

    def list_pending_meeting_bot_webhooks(self, limit: int = 50) -> list[MeetingBotWebhook]:
        items = sorted((h for h in self._meeting_bot_webhooks.values()
                        if h.status == MeetingBotWebhookStatus.pending),
                       key=lambda h: h.received_at)
        return [h.model_copy(deep=True) for h in items[:limit]]

    def save_meeting_bot_participant(self, participant: MeetingBotParticipant) -> None:
        self._meeting_bot_participants[(participant.event_id, participant.participant_id)] = \
            participant.model_copy(deep=True)

    def get_meeting_bot_participant(self, event_id: str,
                                    participant_id: str) -> MeetingBotParticipant | None:
        item = self._meeting_bot_participants.get((event_id, participant_id))
        return item.model_copy(deep=True) if item else None

    def list_meeting_bot_participants(self, event_id: str) -> list[MeetingBotParticipant]:
        return [p.model_copy(deep=True) for (eid, _), p in self._meeting_bot_participants.items()
                if eid == event_id]

    def delete_meeting_bot_participant(self, event_id: str, participant_id: str) -> None:
        self._meeting_bot_participants.pop((event_id, participant_id), None)

    def get_meeting_bot_alias(self, name_key: str) -> MeetingBotAlias | None:
        item = self._meeting_bot_aliases.get(name_key)
        return item.model_copy(deep=True) if item else None

    def save_meeting_bot_alias(self, alias: MeetingBotAlias) -> None:
        self._meeting_bot_aliases[alias.name_key] = alias.model_copy(deep=True)

    def claim_meeting_bot_notice(self, event_id: str, key: str) -> bool:
        if (event_id, key) in self._meeting_bot_notices:
            return False
        self._meeting_bot_notices.add((event_id, key))
        return True

    def release_meeting_bot_notice(self, event_id: str, key: str) -> None:
        self._meeting_bot_notices.discard((event_id, key))

    def list_meeting_bot_notices(self, event_id: str) -> set[str]:
        return {k for eid, k in self._meeting_bot_notices if eid == event_id}

    def save_meeting_bot_quorum(self, event_id: str, snapshot: QuorumSnapshot) -> None:
        bot = self._meeting_bots.get(event_id)
        if bot is not None:
            bot.quorum = snapshot.model_copy(deep=True)

    def get_meeting_agenda(self, event_id: str) -> MeetingAgenda | None:
        item = self._meeting_agendas.get(event_id)
        return item.model_copy(deep=True) if item else None

    def save_meeting_agenda(self, agenda: MeetingAgenda) -> None:
        self._meeting_agendas[agenda.event_id] = agenda.model_copy(deep=True)

    def get_minutes(self, event_id: str) -> MeetingMinutes | None:
        item = self._minutes.get(event_id)
        return item.model_copy(deep=True) if item else None


def utcnow() -> datetime:
    """テストで monkeypatch しやすいよう集約した現在時刻取得。"""
    return datetime.now()
