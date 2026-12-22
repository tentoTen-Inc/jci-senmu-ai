"""ドメインモデルと列挙型（docs/mvp-design.md §3 準拠）。

Firestore のドキュメントは pydantic モデルの ``model_dump(mode="json")`` で
シリアライズし、``model_validate`` で復元する。
"""
from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from . import lom

# --------------------------------------------------------------------------- #
# 列挙型
# --------------------------------------------------------------------------- #

def _default_lom_id() -> str:
    return lom.lom_id()

class AttendanceStatus(StrEnum):
    出席 = "出席"
    WEB出席 = "Web出席"
    欠席 = "欠席"
    委任 = "委任"
    未回答 = "未回答"


class LateLeave(StrEnum):
    全日程参加 = "全日程参加"
    遅刻 = "遅刻"
    早退 = "早退"
    遅刻早退 = "遅刻早退"


class AbsenceReason(StrEnum):
    体調不良 = "体調不良"
    家庭の事情 = "家庭の事情"
    仕事 = "仕事"
    冠婚葬祭 = "冠婚葬祭"
    その他 = "その他"


class MemberType(StrEnum):
    regular = "regular"  # 正会員
    external_auditor = "external_auditor"  # 外部監事
    office = "office"  # 事務局
    ob = "ob"  # OB
    support = "support"  # 賛助会員
    youth_support = "youth_support"  # 青年賛助会員（委員会に所属して活動する。配信対象）


class MemberStatus(StrEnum):
    active = "active"
    inactive = "inactive"


# 配信対象に含める会員区分（OB・賛助は除外）
_DELIVERABLE_TYPES = (
    MemberType.regular, MemberType.external_auditor, MemberType.office, MemberType.youth_support,
)


class EventType(StrEnum):
    例会 = "例会"
    理事会 = "理事会"
    五役会 = "五役会"
    委員会 = "委員会"
    総会 = "総会"
    行事 = "行事"  # 旧「イベント」（カレンダーの【イベント】も行事として読む）
    対外 = "対外"  # ブロック協議会・他LOM など外部の会議
    個別 = "個別"  # 個人の打合せ等（カレンダーからは取り込まない）

    @classmethod
    def _missing_(cls, value):
        # 改名前に保存した「イベント」を行事として読む（2026-10-12 本番で一覧が 500 になった）
        return cls.行事 if value == "イベント" else None


class EventStatus(StrEnum):
    draft = "draft"
    open = "open"
    closed = "closed"
    cancelled = "cancelled"  # 中止（出欠データは保持・再開可, docs/calendar-design.md §3.2）


class EventOrigin(StrEnum):
    """イベントがどこで作られたか（docs/calendar-design.md §3.1）。"""

    system = "system"  # 管理画面・API
    gcal = "gcal"  # Googleカレンダーから取込
    line = "line"  # LINE の自然文（役員）


class GcalSyncState(StrEnum):
    """Googleカレンダーへの反映状態（docs/calendar-design.md §3.1）。"""

    synced = "synced"
    pending = "pending"  # 未反映（tick で再試行）
    error = "error"  # 反映に失敗（tick で再試行・理由は gcal_error）
    disabled = "disabled"  # 連携が無効（GCAL_CALENDAR_ID 未設定）


class TargetScopeKind(StrEnum):
    all = "all"
    committee = "committee"
    officer = "officer"
    custom = "custom"


class DeliveryStatus(StrEnum):
    queued = "queued"
    sent = "sent"
    halted = "halted"


class DeliveryResult(StrEnum):
    ok = "ok"
    blocked = "blocked"
    failed = "failed"


# --------------------------------------------------------------------------- #
# サブモデル
# --------------------------------------------------------------------------- #
class Contact(BaseModel):
    mobile: str | None = None
    email: str | None = None
    home_tel: str | None = None
    home_address: str | None = None
    postal_code: str | None = None
    work: str | None = None
    work_title: str | None = None  # 勤務先での役職（JCの役職ではない）
    work_tel: str | None = None
    fax: str | None = None


class MemberProfile(BaseModel):
    """日本JCの会員名簿（在籍会員一覧表）の項目。本部への申請などに使う。

    連絡先（携帯・メール・住所・勤務先）は `Contact` に入れ、ここには名簿にしかない項目を置く。
    取込は `app/member_profile_import.py`。年齢は生年月日から出すので持たない。
    """

    member_no: str | None = None  # LOM-会員No（例 "0647-00001"）
    joined_on: str | None = None  # 入会年月日（YYYY-MM-DD）
    gender: str | None = None  # 性別（名簿の表記: 男 | 女）
    home_fax: str | None = None
    work_postal_code: str | None = None
    work_address: str | None = None
    company_form: str | None = None  # 企業形態（例 "1:株式会社"）
    industry_code: str | None = None  # 業種コード（例 "0401"）
    industry: str | None = None  # 業種（例 "木造建築業"）
    industry_section: str | None = None  # 業種別部会
    education: str | None = None  # 最終学歴の区分（例 "大学卒業"）
    school: str | None = None  # 最終学歴の学校名
    blood_type: str | None = None  # 血液型（例 "A型"）
    mail_to: str | None = None  # 送付先（名簿の表記: 自宅 | 事務局 など）
    as_of: str | None = None  # 名簿の日付（YYYY-MM-DD）


class Secondment(BaseModel):
    org: str
    role: str


class CommitteeSeat(BaseModel):
    """委員会への所属（1人が複数の委員会に所属できる。2027年度の組織図で発生）。"""

    committee: str
    role: str | None = None  # 委員長 / 副委員長 / 委員


class TargetScope(BaseModel):
    kind: TargetScopeKind = TargetScopeKind.all
    value: list[str] = Field(default_factory=list)


class AttendanceHistory(BaseModel):
    at: datetime
    status: AttendanceStatus
    by: str = "self"


# --------------------------------------------------------------------------- #
# 主要エンティティ
# --------------------------------------------------------------------------- #
class Member(BaseModel):
    member_id: str
    lom_id: str = Field(default_factory=_default_lom_id)
    name: str
    kana: str | None = None
    #: 生年月日。日本JCの名簿からは YYYY-MM-DD。
    #: 古い名簿（xlsx）からの値は和暦の表記のまま（例 "H3.11.15"）
    birthday: str | None = None
    member_type: MemberType = MemberType.regular
    status: MemberStatus = MemberStatus.active
    committee: str | None = None  # 主たる所属（既存の画面・CSV との互換用）
    committee_role: str | None = None  # 委員長/副委員長/委員
    committees: list[CommitteeSeat] = Field(default_factory=list)  # 兼務を含む全所属
    officer_role: str | None = None  # 理事長/専務理事/...
    #: 副理事長が担当する委員会（席ではないので委員会あての出欠依頼の対象には入らない）
    supervised_committees: list[str] = Field(default_factory=list)
    secondments: list[Secondment] = Field(default_factory=list)
    contact: Contact = Field(default_factory=Contact)
    #: 日本JCの会員名簿の項目（会員番号・入会日・勤務先の住所・業種・学歴など）
    profile: MemberProfile = Field(default_factory=MemberProfile)
    line_user_id: str | None = None
    linked_at: datetime | None = None
    #: 会議で呼ばれる名前（名前の一部・あだ名）。議事録の話者の判定に使う
    #: （docs/meeting-minutes-design.md §5.1）。会員の取込・名簿の同期では上書きしない
    nicknames: list[str] = Field(default_factory=list)

    @property
    def committee_names(self) -> set[str]:
        """兼務を含む所属委員会の名前（主たる所属も含む）。"""
        names = {seat.committee for seat in self.committees}
        if self.committee:
            names.add(self.committee)
        return names

    @property
    def is_current(self) -> bool:
        """在籍していて、案内を送る会員区分（退会・OB等でない）か。LINE の連携は問わない。"""
        return self.status == MemberStatus.active and self.member_type in _DELIVERABLE_TYPES

    @property
    def is_deliverable(self) -> bool:
        """配信対象（有効・LINE紐付け済み・退会/OB等でない）か。"""
        return self.is_current and self.line_user_id is not None


class InviteCode(BaseModel):
    code: str
    member_id: str
    expires_at: datetime
    used_at: datetime | None = None


class LinkState(BaseModel):
    """LINEユーザー単位の本人確認試行状態（総当たり対策）。"""

    line_user_id: str
    failed_attempts: int = 0
    locked: bool = False


class Event(BaseModel):
    event_id: str
    type: EventType
    title: str
    datetime_start: datetime
    datetime_end: datetime | None = None
    location: str | None = None
    #: 所属する年度（JCの年度=暦年）。None は開催日の年と同じ。
    #: 前年中に開く翌年度の予定だけ入れる（カレンダーのタイトルに「27」等を前置）。
    #: docs/calendar-design.md §4.4
    fiscal_year: int | None = None
    target_scope: TargetScope = Field(default_factory=TargetScope)
    attendance_deadline: datetime | None = None
    material_deadline: datetime | None = None
    delivery_at: datetime | None = None
    reminder_policy_id: str | None = None
    quorum: int | None = None  # 定足数（人数）。理事会等で判定に使う（F4-5）
    status: EventStatus = EventStatus.draft
    origin: EventOrigin = EventOrigin.system
    updated_at: datetime | None = None  # システム側の最終更新（カレンダーとの後勝ち判定に使う）
    # --- Googleカレンダー連携（F3-2, docs/calendar-design.md §3.1）---
    gcal_event_id: str | None = None
    gcal_etag: str | None = None
    gcal_sync_state: GcalSyncState = GcalSyncState.pending
    gcal_synced_at: datetime | None = None
    gcal_error: str | None = None
    # --- Meet（すべての予定に付けて自動録画, docs/calendar-design.md §4.5）---
    meet_url: str | None = None
    meet_auto_record: bool = False  # 自動録画をオンにできたか
    #: 会議ボットを入れるか（docs/meeting-bot-design.md §3.1）。None は設定の会議の種類で決める
    meeting_bot: bool | None = None


class LineGroup(BaseModel):
    """ボットが参加しているグループ・複数人トーク（docs/datalake-design.md §3.5）。"""

    group_id: str
    source_type: str = "group"  # group | room
    group_name: str | None = None
    picture_url: str | None = None
    joined_at: datetime | None = None
    left_at: datetime | None = None
    profile_at: datetime | None = None  # 最後にグループ名を取得した時刻
    # 連携済みの会員の発言を初めて見た時刻。これがあるグループだけを LOM のグループとして扱う
    # （連携の申請画面を開ける人の判定）。知らない人がボットを招いたグループを信用しない
    member_seen_at: datetime | None = None
    #: 外部グループからの周知の転送（docs/line-relay-design.md §2.1）。取込元に指定した
    #: グループの投稿だけを取り込む。relay_label は転送する文面の見出しに使う出所名
    #: （例「〇〇ブロック協議会」）
    relay_source: bool = False
    relay_label: str | None = None


class RelayPost(BaseModel):
    """取込元グループの投稿1件（まとめる前。docs/line-relay-design.md §2.3）。"""

    message_id: str
    group_id: str
    user_id: str | None = None
    sent_at: datetime
    text: str | None = None
    attachment: NoticeAttachment | None = None


class CalendarSyncState(BaseModel):
    """カレンダー→システム差分取込の状態（シングルトン, docs/calendar-design.md §3.3）。"""

    sync_token: str | None = None  # events.list の nextSyncToken
    last_pulled_at: datetime | None = None
    last_error: str | None = None


class CalendarOpFields(BaseModel):
    """LINE で解釈した予定の中身（作成・変更する項目だけ埋まる）。"""

    type: EventType | None = None
    title: str | None = None
    datetime_start: datetime | None = None
    datetime_end: datetime | None = None
    location: str | None = None
    fiscal_year: int | None = None


class PendingCalendarOp(BaseModel):
    """LINE で確認待ちの予定操作（docs/calendar-design.md §3.4 / §5.2）。

    本人が「はい」を押したときだけ反映する。30分で失効する。
    """

    op_id: str
    member_id: str
    action: str  # create | update | cancel
    event_id: str | None = None
    fields: CalendarOpFields = Field(default_factory=CalendarOpFields)
    created_at: datetime
    expires_at: datetime
    status: str = "pending"  # pending | done | declined | expired


class DocSession(BaseModel):
    """資料の作業セッション（docs/doc-session-design.md §4）。1セッション＝1つの資料。"""

    session_id: str
    member_id: str
    doc_id: str
    doc_title: str
    committee: str
    status: str = "active"  # active | closed
    started_at: datetime
    last_active_at: datetime
    closed_at: datetime | None = None
    closed_reason: str | None = None  # user | switched | expired


class DocTurn(BaseModel):
    """作業セッションの1発言（本人／AI）。AI は直近の発言を文脈にする。"""

    at: datetime
    role: str  # user | assistant
    kind: str  # instruction | edit | ask | answer | applied | declined | reverted | conflict
    text: str
    op_id: str | None = None


class DocEdit(BaseModel):
    """作業セッションの書き換えの案と、書き込みの記録（変更前と変更後）。"""

    op_id: str
    session_id: str
    member_id: str
    doc_id: str
    doc_title: str
    committee: str
    kind: str = "edit"  # edit | revert（直前の書き込みを戻す）
    revert_of: str | None = None
    revision_id: str  # 案を作ったときに読んだ版
    after: dict[str, str] = Field(default_factory=dict)  # 項目名 → 新しい内容
    before: dict[str, str] = Field(default_factory=dict)  # 書き込んだときの元の内容
    summary: str | None = None
    status: str = "proposed"  # proposed | applied | declined | expired | reverted | conflict
    created_at: datetime
    expires_at: datetime
    applied_at: datetime | None = None


class PendingProposalCreate(BaseModel):
    """LINE で確認待ちの議案（事業計画書）の作成（docs/proposal-ledger-design.md §6）。"""

    op_id: str
    member_id: str
    committee: str
    event_id: str
    event_start: datetime
    title: str  # 「3月例会」
    folder_name: str  # 「2703_3月例会」
    doc_name: str  # 「【計画書】3月例会事業計画書」
    created_at: datetime
    expires_at: datetime
    status: str = "pending"  # pending | done | declined | expired


class ChatState(BaseModel):
    """LINE の個別トークの状態（docs/doc-session-design.md §4.2）。

    既定は質問（書き込みなし）。リッチメニューのボタンで始めた作業の間だけ
    `calendar` / `doc` になる。
    """

    member_id: str
    mode: str = "question"  # question | calendar | doc
    session_id: str | None = None  # mode=doc のときの作業セッション
    expires_at: datetime | None = None
    updated_at: datetime | None = None


class Attendance(BaseModel):
    event_id: str
    member_id: str
    status: AttendanceStatus = AttendanceStatus.未回答
    proxy_member_id: str | None = None  # 委任先の会員（委任状・代理出席, F4-5）
    late_leave: LateLeave | None = None
    absence_reasons: list[AbsenceReason] = Field(default_factory=list)
    free_text: str | None = None
    responded_at: datetime | None = None
    history: list[AttendanceHistory] = Field(default_factory=list)

    @property
    def doc_id(self) -> str:
        return f"{self.event_id}_{self.member_id}"


class ReminderStage(BaseModel):
    name: str  # 依頼/リマインド/最終 等
    # 締切からのオフセット（分）。負の値=締切前。
    offset_minutes: int
    audience: str = "unanswered"  # all | unanswered | attendees
    template: str = "remind"


class ReminderPolicy(BaseModel):
    policy_id: str
    event_type: EventType
    stages: list[ReminderStage] = Field(default_factory=list)


class QuietHours(BaseModel):
    """送らない時間帯。LOM によって夜間も送る方針もあるので、使うかどうかを選べる。"""

    #: false なら夜間も送る（時刻は残しておき、また使うときに戻せる）
    enabled: bool = True
    start: str = "21:00"
    end: str = "08:00"
    tz: str = "Asia/Tokyo"


class RateLimit(BaseModel):
    per_member_per_day: int = 3
    global_per_min: int = 30


class MeetingNoticeSetting(BaseModel):
    """会議体ごとの案内メールの設定（docs/meeting-notice-design.md §6）。"""

    audience: str = ""  # 宛名（例: 理事各位）
    sender_role: str = ""  # 差出人の役職。会員の役職から名前を引く（例: 理事長）
    sender_title: str = ""  # 文中の肩書（空なら sender_role）
    to_mode: str = "bcc"  # bcc（既定。To は LOM のアドレス）| to（To に並べる）
    cc_roles: list[str] = Field(default_factory=list)  # CC に入れる役職（例: 専務理事）


class DocNumberSetting(BaseModel):
    """文書番号（§6.3）。番号は下書きを作るときに決め、同じ会議では使い回す。"""

    enabled: bool = False
    format: str = "{prefix}第{term}-{seq}号"
    prefix: str = ""
    term: str = ""
    digits: int = 3  # 連番の桁（0 で埋める）
    #: 年度ごとの最初の番号（手で付けた番号の続きから始めるとき）。年度 → 番号
    start_seq: dict[str, int] = Field(default_factory=dict)


class EmailStyle(BaseModel):
    font_family: str = "Arial"
    font_size: int = 11  # pt


class MinutesSetting(BaseModel):
    """議事録の設定（docs/meeting-minutes-design.md §9）。"""

    #: 書き起こしの後に、わからない所を録画の画面で確かめるか。費用が書き起こしと同じくらい
    #: かかるので既定は行わない（わからない所は「不明点」に残し、人が直す）
    verify_screen: bool = False
    #: 画面で確かめる箇所の上限（1回の会議）。超えたぶんは「不明点」に残す
    verify_limit: int = 40
    #: 用語集（委員会名・行事名・地名など）。台帳の委員会・会議は自動で足す
    glossary: list[str] = Field(default_factory=list)
    #: 議事録のドキュメントの置き場所（LOM のドライブのフォルダID）。空なら録画と同じフォルダ
    folder_id: str | None = None


class AgendaPreset(BaseModel):
    """進行表の下書きに置く決まった議題（開会・閉会など）。"""

    title: str
    minutes: int = 5


class MeetingBotSetting(BaseModel):
    """会議ボットの設定（docs/meeting-bot-design.md §10.1）。"""

    #: 使うか。既定は使わない（業者の API キーと Webhook を用意してからオンにする）
    enabled: bool = False
    #: 業者（段階1は recall だけ）
    provider: str = "recall"
    #: Meet に表示される名前。AI だと分かる名前にする
    bot_name: str = "専務AI（記録）"
    #: ボットを入れる会議の種類（Event.type）。会議ごとに Event.meeting_bot で上書きできる
    event_types: list[str] = Field(default_factory=lambda: ["理事会", "五役会"])
    #: 開始の何分前に入るか
    join_lead_minutes: int = 3
    #: 1回の上限（分）。超えたら退出させる（費用の上限）
    max_minutes: int = 240
    #: 待合室で待つ上限（分）。超えたらボットは諦めて退出する
    waiting_room_minutes: int = 5
    #: 最後の人が退出してから退出するまで（分）
    leave_after_alone_minutes: int = 5
    #: 業者に渡す追加の指定（例: ログインしたボットの設定）。業者の作成 API にそのまま足す
    create_options: dict = Field(default_factory=dict)
    #: 会議の後に文字起こしを作るか（Recall.ai Transcription。1時間 0.15ドル）
    transcribe: bool = True
    #: 文字起こしの言語（Recall の language_code。auto で自動判定）
    transcript_language: str = "ja"
    #: 業者側に録音・文字起こしを残す時間（時間）。こちらに取り込んだ後は業者側に要らない
    recording_retention_hours: int = 72
    #: こちらに取り込んだ文字起こしを残す日数（M-4）。取り込んだ日と議事録の最後の更新の
    #: 遅いほうから数える。0 なら消さない
    transcript_retention_days: int = 90
    #: 定足数を見張る会議の種類（§4）。会議に定足数（Event.quorum）があれば種類を問わず見張る
    quorum_event_types: list[str] = Field(default_factory=lambda: ["理事会"])
    #: 議決に加わる「理事」として数える役職（会員の officer_role・委員会の役職のどちらかに一致）。
    #: 監事・直前理事長・オブザーバーを数えるかは LOM の定款で決める
    quorum_roles: list[str] = Field(
        default_factory=lambda: ["理事長", "副理事長", "専務理事", "委員長"])
    #: 定足数の割合（Event.quorum が無いとき「理事の人数 × 分子 / 分母」の切り上げ）
    quorum_numerator: int = 2
    quorum_denominator: int = 3
    #: 退出してからこの秒数のうちに戻れば、退出しなかったものとして数える（回線の一時切断）
    absence_grace_seconds: int = 60
    #: 時間の見張り（§5）: 議題の持ち時間の残りが何分になったら知らせるか。
    #: 0 なら残りの知らせを出さない（超過の知らせは出す）
    agenda_warn_minutes: int = 2
    #: 議案台帳から進行表を下書きするときの、議案1件の持ち時間（分）
    agenda_proposal_minutes: int = 10
    #: 下書きで議案の前・後に置く議題（題名と持ち時間）。会議ごとに画面で直せる
    agenda_opening: list[AgendaPreset] = Field(
        default_factory=lambda: [AgendaPreset(title="開会", minutes=5)])
    agenda_closing: list[AgendaPreset] = Field(
        default_factory=lambda: [AgendaPreset(title="閉会", minutes=5)])


class MeetingBotStatus(StrEnum):
    requested = "requested"  # 業者に予約を頼んだが、まだ結果が分からない（ボット ID なし）
    scheduled = "scheduled"  # 予約した（まだ入っていない）
    joining = "joining"  # 入ろうとしている
    waiting_room = "waiting_room"  # 待合室で承認待ち
    in_call = "in_call"  # 参加中
    left = "left"  # 退出した
    failed = "failed"  # 入れなかった・異常終了
    cancelled = "cancelled"  # 予約を取り消した


class TranscriptStatus(StrEnum):
    none = "none"  # まだ作っていない（会議が終わっていない・作らない設定）
    requested = "requested"  # 業者に文字起こしを頼んだ
    done = "done"  # こちらに取り込んだ
    failed = "failed"  # 作れなかった
    deleted = "deleted"  # 保存期間を過ぎて、こちらの文字起こしを消した（M-4）


class QuorumLapse(BaseModel):
    """定足数を欠いていた時間帯（§4.3）。"""

    start: datetime
    #: 戻った時刻。欠けたまま会議が終わった・いまも欠けているなら None
    end: datetime | None = None
    #: 欠けたときの出席者数と定足数
    present: int
    quorum: int
    #: 欠けるきっかけになった退出者（会員 ID）。開始の時点で足りなかったときは None
    left_member_id: str | None = None


class QuorumSnapshot(BaseModel):
    """定足数の判定の結果（その時点）。"""

    #: 議決に加わる理事の人数（設定の役職から数える）
    voting_total: int
    quorum: int
    #: いま出席している理事の人数（退出してから猶予の秒数のうちの人を含む）
    present: int
    #: 会議の開始前は None（まだ判定しない）
    met: bool | None = None
    lapses: list[QuorumLapse] = Field(default_factory=list)
    computed_at: datetime


class MeetingBot(BaseModel):
    """会議ごとの会議ボット（docs/meeting-bot-design.md §7。ID は event_id）。

    管理画面の「URL で入れる（テスト）」で入れたボットは、会議（Event）が無いので
    event_id を ``adhoc-...`` にして title と meeting_url を自分で持つ。
    """

    event_id: str
    provider: str
    #: 業者のボット ID。予約を頼んだ直後（requested）は空
    bot_id: str = ""
    #: 予約の意図の ID。業者の Idempotency-Key に使い、通信が切れても二重に作らない
    intent_id: str = ""
    #: 管理画面の「URL で入れる（テスト）」で入れたボット
    adhoc: bool = False
    #: 表示名（adhoc のとき。会議があるときは会議の題名を使う）
    title: str | None = None
    status: MeetingBotStatus = MeetingBotStatus.scheduled
    meeting_url: str
    #: 予約したときの会議の開始時刻（日時が変わったら予約し直すため）
    event_start: datetime
    join_at: datetime
    created_at: datetime
    updated_at: datetime
    joined_at: datetime | None = None
    #: 録音が始まった業者の時刻。発言の「録音の開始からの秒」を実際の時刻に直すのに使う
    recording_started_at: datetime | None = None
    left_at: datetime | None = None
    #: 業者の状態コード・理由（失敗の原因の表示用）
    status_detail: str | None = None
    #: いまの状態になった業者側の時刻。Webhook は前後して届くので、これより古い状態の知らせは捨てる
    status_at: datetime | None = None
    #: 専務に知らせた状態（同じ知らせを二重に出さない）
    notified: list[str] = Field(default_factory=list)
    #: 業者の録音（recording）の ID。会議が終わって録音ができたら入る
    recording_id: str | None = None
    #: 業者の文字起こしの ID と状態（§6）
    transcript_id: str | None = None
    transcript_status: TranscriptStatus = TranscriptStatus.none
    transcript_detail: str | None = None
    #: 取り込んだ発言の数（文字起こしの本文は meetingBotTranscripts に別に持つ）
    utterance_count: int = 0
    #: 定足数の判定の最新（§4。入退室の記録から毎回数え直した結果。画面・議事録の材料）
    quorum: QuorumSnapshot | None = None

    @property
    def active(self) -> bool:
        return self.status in (MeetingBotStatus.requested, MeetingBotStatus.scheduled,
                               MeetingBotStatus.joining, MeetingBotStatus.waiting_room,
                               MeetingBotStatus.in_call)


class Utterance(BaseModel):
    """文字起こしの1発言（業者に依存しない形）。"""

    speaker: str
    #: 業者の参加者 ID（同じ名前の別人を見分ける）
    participant_id: str | None = None
    #: 録音の開始からの秒
    start: float | None = None
    end: float | None = None
    text: str
    #: 話し始めた時刻（業者の絶対時刻を日本時間に直したもの）。Recall の会議後の文字起こしでは
    #: 必ず空なので、そのときは録音の開始時刻（MeetingBot.recording_started_at）＋ start で求める
    at: datetime | None = None


class MeetingBotTranscript(BaseModel):
    """会議ボットの文字起こし（meetingBotTranscripts/{event_id}）。"""

    event_id: str
    transcript_id: str
    language: str | None = None
    utterances: list[Utterance] = Field(default_factory=list)
    fetched_at: datetime


class PresenceEvent(BaseModel):
    """参加者の入室・退室（業者の時刻）。"""

    at: datetime
    #: join | leave
    action: str


class ParticipantMatch(StrEnum):
    alias = "alias"  # 前に手で結び付けた表示名
    email = "email"  # メールアドレスが会員の連絡先と一致
    name = "name"  # 表示名が会員の氏名・ふりがなと一致
    nickname = "nickname"  # 表示名が会員の呼び名（nicknames）と一致
    romaji = "romaji"  # ローマ字の表示名が会員のふりがなと一致
    surname = "surname"  # 表示名が会員の名字だけと一致（同じ名字の人がいないとき。確かめてもらう）
    manual = "manual"  # 専務が管理画面で選んだ
    none = "none"  # 分からない（管理画面で会員を選ぶ）


class MeetingBotParticipant(BaseModel):
    """会議の参加者（meetingBots/{event_id}/participants/{participant_id}。§4.2）。

    Meet で抜けて入り直すと業者の参加者番号が変わることがあるので、Meet の固定の ID
    （無ければ業者の番号）で同じ人を見分ける。会館の出席者（手入力）は room=True。
    """

    event_id: str
    #: このアプリでの参加者の ID（Firestore の文書 ID。業者のキーを短くしたもの）
    participant_id: str
    #: 業者側で同じ人を見分けるキー（Meet の固定 ID・業者の番号・手入力は room:<会員 ID>）
    key: str
    #: 業者の参加者番号（入り直しで変わることがある）
    platform_ids: list[str] = Field(default_factory=list)
    name: str
    email: str | None = None
    is_host: bool = False
    #: 結び付けた会員。None は会員でない・まだ分からない（match で区別）
    member_id: str | None = None
    match: ParticipantMatch = ParticipantMatch.none
    #: 会館の出席者（専務が管理画面で追加した）
    room: bool = False
    events: list[PresenceEvent] = Field(default_factory=list)
    updated_at: datetime


class MeetingBotAlias(BaseModel):
    """手で結び付けた表示名 → 会員（meetingBotAliases。次の会議から自動で結び付ける）。"""

    #: 表示名を正規化したもの（空白・括弧の中・全角半角・かなの違いを除く）
    name_key: str
    #: 最後に結び付けたときの表示名（表示用）
    display_name: str
    #: None は「会員ではない」と決めた表示名（LOM の公式アカウント・来賓など）
    member_id: str | None = None
    updated_at: datetime
    updated_by: str | None = None


class MeetingAgendaItem(BaseModel):
    """進行表の1議題（docs/meeting-bot-design.md §5.1）。"""

    item_id: str
    title: str
    #: 持ち時間（分）
    minutes: int = 10
    #: 説明する人（会員 ID）。議案なら台帳の担当者から下書きする
    presenter_member_id: str | None = None
    #: 議案台帳から作った議題なら、その議案
    proposal_id: str | None = None


class AgendaStart(BaseModel):
    """専務が［次の議題へ］などで確定した、議題の始まり（§5.2）。"""

    item_id: str
    at: datetime
    by: str | None = None


class MeetingAgenda(BaseModel):
    """会議の進行表と、議題の進み（meetingAgendas/{event_id}。§5）。

    starts は確定した始まりの記録（古い順）。最後のものが「いまの議題」。
    一度も確定していなければ、進行表の予定時刻（会議の開始から持ち時間を積んだ時刻）で推し量る。
    """

    event_id: str
    items: list[MeetingAgendaItem] = Field(default_factory=list)
    starts: list[AgendaStart] = Field(default_factory=list)
    #: 専務が［進行を終える］を押した時刻。これより後は知らせない
    ended_at: datetime | None = None
    updated_at: datetime
    updated_by: str | None = None


class MeetingBotWebhookStatus(StrEnum):
    pending = "pending"
    done = "done"
    failed = "failed"  # やり直しの上限に達した


class MeetingBotWebhook(BaseModel):
    """署名を確かめた業者の Webhook（受け取ったら先にここへ置き、後で処理する）。

    ID は業者の webhook-id（再送は同じ ID で届くので、二重に処理しない）。
    """

    webhook_id: str
    #: status（ワークスペースの Webhook）/ realtime（ボットごとのリアルタイムの受け口）
    source: str
    event: str
    body: dict
    received_at: datetime
    status: MeetingBotWebhookStatus = MeetingBotWebhookStatus.pending
    attempts: int = 0
    last_error: str | None = None
    processed_at: datetime | None = None


class Settings(BaseModel):
    kill_switch: bool = False
    quiet_hours: QuietHours = Field(default_factory=QuietHours)
    rate_limit: RateLimit = Field(default_factory=RateLimit)
    #: 運用開始日（年度の始まり）。これより前のイベントは管理画面の一覧に既定で出さず、
    #: カレンダーからも取り込まない（データは消さない）。2027年度は 2027-01-01。
    operation_start: date | None = None
    #: 立場ごとのリッチメニューの ID（member / board / officer。scripts/setup_rich_menu.py が登録）
    rich_menus: dict[str, str] = Field(default_factory=dict)
    #: 日程調整などの既定の案内先にする LINE グループの ID（goyaku=五役 / riji=理事会 /
    #: all=会員全員）。年度ごとにグループが替わるので設定に置く（管理画面で一覧から選ぶ）
    line_groups: dict[str, str] = Field(default_factory=dict)
    #: 会議体（会議の種類）ごとの案内メールの宛名・差出人・宛先の入れ方
    #: （docs/meeting-notice-design.md §6）
    meeting_notices: dict[str, MeetingNoticeSetting] = Field(default_factory=dict)
    #: 案内文の文書番号（§6.3）。使わない LOM は enabled=False のまま
    doc_number: DocNumberSetting = Field(default_factory=lambda: DocNumberSetting())
    #: 案内メールの文字（§4.3）
    email_style: EmailStyle = Field(default_factory=lambda: EmailStyle())
    #: 議事録（docs/meeting-minutes-design.md §9）
    minutes: MinutesSetting = Field(default_factory=lambda: MinutesSetting())
    #: 会議ボット（docs/meeting-bot-design.md §10.1）
    meeting_bot: MeetingBotSetting = Field(default_factory=lambda: MeetingBotSetting())


class DeliveryJob(BaseModel):
    job_id: str
    type: str  # attendance_request | reminder | summary
    event_id: str | None = None
    stage: str | None = None
    targets: list[str] = Field(default_factory=list)
    template_id: str | None = None
    scheduled_at: datetime | None = None
    status: DeliveryStatus = DeliveryStatus.queued
    idempotency_key: str | None = None


class DeliveryLog(BaseModel):
    log_id: str
    job_id: str
    member_id: str
    content: str
    result: DeliveryResult
    reason: str | None = None
    sent_at: datetime


class Escalation(BaseModel):
    """メンバーからの事務局への取次依頼（docs/mvp-design.md §4.3 F8-3）。"""

    escalation_id: str
    member_id: str
    kind: str = "contact"  # contact | question | other
    text: str | None = None
    created_at: datetime
    status: str = "open"  # open | handled


class AuditLog(BaseModel):
    """操作・自動配信・設定変更の監査証跡（docs/dashboard-design.md §4.2）。"""

    audit_id: str
    at: datetime
    actor: str  # email or "system"
    action: str
    target: str | None = None
    detail: str | None = None


# --------------------------------------------------------------------------- #
# 対外連絡（docs/external-notice-design.md §3, F5）
# --------------------------------------------------------------------------- #
class NoticeAttachment(BaseModel):
    name: str
    mime: str | None = None
    storage_uri: str | None = None
    text_excerpt: str | None = None  # PDF等から抽出した本文抜粋


class NoticeDigest(BaseModel):
    """Gemini による生成物。原文（body_text）とは切り分けて保持する（F5-6）。"""

    summary: str
    announcement: str  # メンバー向け告知文（LINE配信用）
    audience_hint: str | None = None  # 「全員」「総務委員会」「出向者」等の推定対象
    deadline: datetime | None = None
    actions: list[str] = Field(default_factory=list)
    model: str | None = None
    generated_at: datetime | None = None


class NoticeDelivery(BaseModel):
    """配信結果（P3-3 で記録）。"""

    job_id: str
    delivered_at: datetime
    target_count: int = 0


class NoticeHistory(BaseModel):
    at: datetime
    action: str
    by: str = "system"


class NoticeRelay(BaseModel):
    """外部グループからの周知の転送の状態（docs/line-relay-design.md §4.3）。"""

    group_id: str  # 取込元グループ
    message_ids: list[str] = Field(default_factory=list)  # まとめた投稿
    kind: str | None = None  # share | officer | other（AI の判定。判定前は None）
    summary: str | None = None
    deadline: datetime | None = None
    judged_at: datetime | None = None
    judge_tries: int = 0
    judge_failed_at: datetime | None = None
    card_sent_at: datetime | None = None  # share は確認カード、officer は知らせを送った時刻
    approved_by: str | None = None
    approved_at: datetime | None = None
    sent_at: datetime | None = None
    target_group_id: str | None = None
    post_id: str | None = None  # ScheduledPost
    #: 管理画面で直した転送する文面（見出しを含む。メンションは除く）。None なら見出し＋原文
    text: str | None = None
    expired_at: datetime | None = None


class ExternalNotice(BaseModel):
    """ブロック協議会等からの対外連絡（docs/external-notice-design.md §3.1）。"""

    notice_id: str
    lom_id: str = Field(default_factory=_default_lom_id)
    source: str = "manual"  # gmail | manual | line_group
    #: 冪等キー。Gmail message id / 本文ハッシュ / <group_id>:<最初の message_id>
    source_ref: str | None = None
    received_at: datetime
    from_addr: str | None = None
    from_name: str | None = None
    subject: str
    body_text: str  # 原文（不変）
    attachments: list[NoticeAttachment] = Field(default_factory=list)
    digest: NoticeDigest | None = None
    status: str = "new"  # new | reviewed | delivered | archived
    delivery: NoticeDelivery | None = None
    history: list[NoticeHistory] = Field(default_factory=list)
    relay: NoticeRelay | None = None  # LINE グループからの取込（source=line_group）だけ


RelayPost.model_rebuild()


# --------------------------------------------------------------------------- #
# 例会アンケート（docs/survey-design.md §3, F7）
# --------------------------------------------------------------------------- #
class SurveyQuestion(BaseModel):
    question_id: str
    title: str
    type: str  # scale | text | choice
    section: str | None = None  # 直前のセクション見出し
    scale_low: int | None = None
    scale_high: int | None = None
    options: list[str] = Field(default_factory=list)


class SurveyResponse(BaseModel):
    response_id: str
    submitted_at: datetime | None = None
    respondent_email: str | None = None
    respondent_name: str | None = None  # 氏名設問の値
    member_id: str | None = None  # 会員照合の結果（P4-2）
    answers: dict[str, str] = Field(default_factory=dict)  # question_id -> 値


class SurveyTheme(BaseModel):
    label: str
    count: int = 0
    examples: list[str] = Field(default_factory=list)


class SurveyDigest(BaseModel):
    """自由記述の Gemini 生成物（集計値とは分けて保持する）。"""

    summary: str
    themes: list[SurveyTheme] = Field(default_factory=list)
    sentiment: dict[str, int] = Field(default_factory=dict)  # positive/neutral/negative の件数
    improvements: list[str] = Field(default_factory=list)
    model: str | None = None
    generated_at: datetime | None = None


class Survey(BaseModel):
    """Googleフォームのアンケート1回分（docs/survey-design.md §3.1）。"""

    survey_id: str
    lom_id: str = Field(default_factory=_default_lom_id)
    form_id: str
    title: str
    kind: str = "internal"  # internal(対内) | external(対外)
    event_id: str | None = None
    questions: list[SurveyQuestion] = Field(default_factory=list)
    responses: list[SurveyResponse] = Field(default_factory=list)
    digest: SurveyDigest | None = None
    synced_at: datetime | None = None
    reminder_count: int = 0
    reminded_at: datetime | None = None


class ConversationTurn(BaseModel):
    at: datetime
    role: str  # user | assistant
    text: str


class Conversation(BaseModel):
    """会員との直近のやり取り（docs/nl-assistant-design.md §4, F8-5）。

    直近数往復のみ保持する（長期記憶は持たない）。
    """

    member_id: str
    turns: list[ConversationTurn] = Field(default_factory=list)
    updated_at: datetime | None = None


class NoticeAction(BaseModel):
    """対外連絡から起票した「対象者がやること」（F5-3/F5-5）。

    対応状況は会員単位で追跡する（`done_by`）。未対応者だけに催促を送る。
    """

    action_id: str
    notice_id: str
    title: str
    due: datetime | None = None
    assignees: list[str] = Field(default_factory=list)  # member_id
    done_by: list[str] = Field(default_factory=list)  # 対応済みの member_id
    created_at: datetime
    status: str = "open"  # open | closed
    reminder_count: int = 0
    reminded_at: datetime | None = None

    @property
    def pending(self) -> list[str]:
        return [m for m in self.assignees if m not in self.done_by]


class InferenceUsage(BaseModel):
    """LLM 1回の呼び出しで消費したトークン（プロバイダ応答から取得）。"""

    model: str
    input_tokens: int = 0
    output_tokens: int = 0


class InferenceLog(BaseModel):
    """LLM推論ログ。月間コストKPIの元データ（docs/dashboard-design.md §6）。"""

    log_id: str
    at: datetime
    kind: str  # proposal_review | ...（用途）
    model: str
    target: str | None = None  # proposal_id 等
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    ok: bool = True
    error: str | None = None


# --------------------------------------------------------------------------- #
# 議案ライフサイクル（docs/dashboard-design.md §4.1, F6）
# --------------------------------------------------------------------------- #
class ProposalStage(StrEnum):
    entry = "entry"  # エントリー
    submitted = "submitted"  # 資料提出（専務の確認待ちを兼ねる）
    goyaku = "goyaku"  # 五役会
    board = "board"  # 理事会上程
    decided = "decided"  # 審議結果
    executing = "executing"  # 事業実施
    reported = "reported"  # 報告
    verified = "verified"  # 検証

    @classmethod
    def _missing_(cls, value: object) -> ProposalStage | None:
        # 旧「専務レビュー」（2026-10-31 廃止）は資料提出として読む
        return cls.submitted if value == "sed_review" else None


# カンバンの表示順
PROPOSAL_STAGE_ORDER = [
    ProposalStage.entry,
    ProposalStage.submitted,
    ProposalStage.goyaku,
    ProposalStage.board,
    ProposalStage.decided,
    ProposalStage.executing,
    ProposalStage.reported,
    ProposalStage.verified,
]


class ProposalDeadlines(BaseModel):
    entry: datetime | None = None
    submit: datetime | None = None
    deliver: datetime | None = None


class FormatCheckResult(BaseModel):
    passed: bool
    issues: list[str] = Field(default_factory=list)  # 委員会で直す点
    checked_at: datetime | None = None
    #: 専務AI が文書を直したこと（フォント・半角など体裁だけ。docs/proposal-ledger-design.md §11）
    fixed: list[str] = Field(default_factory=list)
    fixed_at: datetime | None = None
    #: 直したことを委員長に知らせた時刻と相手（静音時間なら、明けてから tick で送る）
    notified_at: datetime | None = None
    notified_to: list[str] = Field(default_factory=list)


class LlmReview(BaseModel):
    summary: str
    points: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    reviewed_at: datetime | None = None
    model: str | None = None


class SedApproval(BaseModel):
    status: str = "pending"  # pending | approved | returned
    by: str | None = None
    at: datetime | None = None
    comment: str | None = None


class ProposalHistory(BaseModel):
    at: datetime
    stage: ProposalStage
    by: str = "system"


class SubmitPlan(BaseModel):
    """提出締切を過ぎた議案の提出予定日（担当副理事長などが LINE のボタンで答えた）。"""

    date: date
    member_id: str
    by: str  # 答えた人の氏名
    at: datetime
    notified_at: datetime | None = None  # 専務に「【提出予定】」を知らせた時刻


class ProposalAlert(BaseModel):
    """未提出の議案について担当副理事長に送った知らせ（届かなければ ok=False）。"""

    key: str  # "overdue:<締切>" / "plan:<予定日>"
    at: datetime
    member_id: str | None = None
    name: str | None = None
    ok: bool = True


class ProposalFeedback(BaseModel):
    """事業計画書の「審議の記録」の1件（docs/proposal-ledger-design.md §2）。"""

    meeting: str  # 五役会議① / 理事会① など
    kind: str  # 意見 / 対応
    no: int
    person: str | None = None  # 質問者/回答者
    text: str


class ProposalSource(BaseModel):
    """資料フォルダから読んだファイル（docs/folder-proposal-check-design.md）。"""

    name: str
    url: str


class Proposal(BaseModel):
    proposal_id: str
    lom_id: str = Field(default_factory=_default_lom_id)
    title: str
    number: str | None = None  # 第N号議案
    committee: str | None = None
    owner_member_id: str | None = None
    event_id: str | None = None  # 上程先の会議体
    #: 上程先の会議が日程調整中のとき、その日程調整（決まれば poll.event_id の会議になる）
    meeting_poll_id: str | None = None
    stage: ProposalStage = ProposalStage.entry
    doc_type: str = "事業計画書"
    content: str | None = None  # 議案本文（Drive取込/手入力）
    storage_uri: str | None = None
    deadlines: ProposalDeadlines = Field(default_factory=ProposalDeadlines)
    format_check: FormatCheckResult | None = None
    llm_review: LlmReview | None = None
    sed_approval: SedApproval = Field(default_factory=SedApproval)
    history: list[ProposalHistory] = Field(default_factory=list)
    status: str = "open"  # open | closed
    # --- 作業文書（Google ドキュメント）から同期した内容（docs/proposal-ledger-design.md §4） ---
    fiscal_year: int | None = None
    doc_id: str | None = None
    doc_modified_at: str | None = None  # 最後に読み取ったときの文書の更新日時（ドライブの値）
    synced_at: datetime | None = None
    basics: dict[str, str] = Field(default_factory=dict)  # 基本情報（委員会名・委員長など）
    sections: dict[str, str] = Field(default_factory=dict)  # 事業要項の各項目
    feedback: list[ProposalFeedback] = Field(default_factory=list)  # 審議の記録
    event_date: str | None = None  # 実施日（YYYY-MM-DD）
    venue: str | None = None
    participants: str | None = None
    #: 専務に送った知らせ（キー → 送った時刻）。同じ知らせを二度送らない
    #: （"submitted:<提出の時刻>"・"deadline:<提出締切>"。docs/proposal-ledger-design.md §10）
    notices: dict[str, datetime] = Field(default_factory=dict)
    #: 提出締切を設定・変更した時刻。これより前に過ぎていた締切では未提出の知らせを送らない
    submit_deadline_set_at: datetime | None = None
    submit_plans: list[SubmitPlan] = Field(default_factory=list)  # 提出予定日（新しいものが最後）
    #: 担当副理事長への未提出の知らせと、差し戻しの知らせ（key が "returned:" で始まる）
    alerts: list[ProposalAlert] = Field(default_factory=list)
    # --- 資料フォルダ（storage_uri）から読んだ内容（作業文書を持たない予算書など） ---
    sources: list[ProposalSource] = Field(default_factory=list)
    source_error: str | None = None  # 読めなかった理由
    sources_read_at: datetime | None = None


# --------------------------------------------------------------------------- #
# 日程調整（docs/schedule-poll-design.md）
# --------------------------------------------------------------------------- #
class PollAnswer(StrEnum):
    ok = "ok"  # ○
    maybe = "maybe"  # △
    ng = "ng"  # ×


class PollStatus(StrEnum):
    open = "open"
    closed = "closed"  # 締切（決定はしていない）
    decided = "decided"


class PollCandidate(BaseModel):
    candidate_id: str
    start: datetime  # 日付だけ（all_day）のときは、その日の 0:00
    end: datetime | None = None
    #: 時刻を決めず日付だけで聞く候補（京都会議のような終日・複数日の行事の出欠など）
    all_day: bool = False


class SchedulePoll(BaseModel):
    poll_id: str
    title: str
    event_type: EventType
    fiscal_year: int | None = None  # 決定時に作るイベントの年度（カレンダーの「27」前置）
    location: str | None = None
    candidates: list[PollCandidate] = Field(default_factory=list)
    target_scope: TargetScope = Field(default_factory=TargetScope)  # 回答してほしい人
    audience: str | None = None  # 案内文の宛名（「五役の皆さま」等）
    #: 案内・催促・決定を送る LINE グループ。None なら連携済みの対象者に個別に送る
    #: （委員会あてで委員会のグループが無いとき。docs/schedule-poll-design.md §9）
    group_id: str | None = None
    deadline: datetime | None = None
    status: PollStatus = PollStatus.open
    decided_candidate_id: str | None = None
    event_id: str | None = None
    announced_at: datetime | None = None
    reminded_at: datetime | None = None
    created_at: datetime | None = None
    created_by: str | None = None

    def candidate(self, candidate_id: str) -> PollCandidate | None:
        return next((c for c in self.candidates if c.candidate_id == candidate_id), None)


class PollResponse(BaseModel):
    poll_id: str
    line_user_id: str
    display_name: str | None = None  # LINE の表示名
    member_id: str | None = None  # 連携済みなら自動、未連携なら本人が選ぶ（自己申告）
    answers: dict[str, PollAnswer] = Field(default_factory=dict)  # candidate_id → ○△×
    comment: str | None = None
    updated_at: datetime | None = None

    @property
    def doc_id(self) -> str:
        return f"{self.poll_id}_{self.line_user_id}"


# --------------------------------------------------------------------------- #
# LINE 連携の申請（LIFF）と予約投稿（docs/line-link-design.md）
# --------------------------------------------------------------------------- #
class LinkRequestStatus(StrEnum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"


class LinkRequest(BaseModel):
    """LIFF で「私はこの会員です」と申請したもの。専務が承認すると Member.line_user_id に入る。"""

    line_user_id: str
    display_name: str | None = None  # LINE の表示名（承認時の確認用）
    member_id: str
    status: LinkRequestStatus = LinkRequestStatus.pending
    requested_at: datetime | None = None
    decided_at: datetime | None = None
    decided_by: str | None = None


class ScheduledPostStatus(StrEnum):
    pending = "pending"
    sent = "sent"
    failed = "failed"
    cancelled = "cancelled"


class ScheduledPost(BaseModel):
    """指定時刻にグループへ送る投稿（tick が送る。早朝・深夜に送らないため）。"""

    post_id: str
    group_id: str
    #: link_invite（LINE 連携のお願い） | poll_announce（日程調整の案内）
    #: | poll_remind（日程調整の催促） | poll_decide（日程調整の確定と決定の連絡）
    #: | relay（外部グループからの周知の転送）
    kind: str
    poll_id: str | None = None  # kind=poll_* のとき
    candidate_id: str | None = None  # kind=poll_decide のとき、確定する候補日
    notice_id: str | None = None  # kind=relay（外部グループからの周知の転送）のとき
    send_at: datetime
    status: ScheduledPostStatus = ScheduledPostStatus.pending
    sent_at: datetime | None = None
    error: str | None = None
    created_at: datetime | None = None
    created_by: str | None = None


# --------------------------------------------------------------------------- #
# 意見箱（docs/feedback-box-design.md）
# --------------------------------------------------------------------------- #
class FeedbackKind(StrEnum):
    bug = "bug"  # 不具合
    feature = "feature"  # ほしい機能
    usability = "usability"  # 使いにくい点
    other = "other"  # その他
    unanswered = "unanswered"  # AI が答えられなかった質問（［意見箱に送る］）


class FeedbackStatus(StrEnum):
    new = "new"  # 新規
    in_progress = "in_progress"  # 対応中
    done = "done"  # 完了
    declined = "declined"  # 見送り


class FeedbackTriage(BaseModel):
    """AI による分類（送った人の選んだ種類は kind に残し、補正はここに持つ）。"""

    kind: FeedbackKind | None = None
    feature: str | None = None  # 対象の機能（出欠・日程調整・AIの回答 など）
    urgency: str | None = None  # 高 | 中 | 低
    summary: str | None = None  # 一行要約
    model: str | None = None
    classified_at: datetime | None = None


class Feedback(BaseModel):
    """意見箱に届いた1件。匿名なら member_id を保存しない。"""

    feedback_id: str
    kind: FeedbackKind
    text: str
    anonymous: bool = False
    member_id: str | None = None  # 匿名なら None（LINE の userId も保存しない）
    source: str = "liff"  # liff | chat（AI が答えられなかった質問）
    status: FeedbackStatus = FeedbackStatus.new
    triage: FeedbackTriage | None = None
    triage_failed_at: datetime | None = None  # 分類に失敗した時刻（次の tick で再試行）
    notified_at: datetime | None = None  # 専務理事に LINE で知らせた時刻
    created_at: datetime
    updated_at: datetime | None = None
    updated_by: str | None = None


class FeedbackTheme(BaseModel):
    label: str
    count: int = 0
    feedback_ids: list[str] = Field(default_factory=list)


class FeedbackDigest(BaseModel):
    """意見箱の傾向のまとめ（似た意見をまとめた論点と件数）。"""

    summary: str
    themes: list[FeedbackTheme] = Field(default_factory=list)
    count: int = 0  # まとめた意見の件数
    model: str | None = None
    generated_at: datetime | None = None


# --------------------------------------------------------------------------- #
# 通知テンプレートと会議の配信物（docs/meeting-notice-design.md）
# --------------------------------------------------------------------------- #
class NoticeTemplate(BaseModel):
    """LINE・メールの送信文のテンプレート（差し込み項目つき。§4）。"""

    template_id: str
    name: str
    channel: str = "line"  # line | email
    #: agenda（アジェンダ配信）| meeting_notice（開催案内）| correction（修正の再案内）
    purpose: str = "agenda"
    event_types: list[str] = Field(default_factory=list)  # 空なら全部の会議で使える
    subject: str = ""  # email のみ
    body: str = ""
    mention: str = "none"  # line のみ。none | all（全員へのメンション）
    is_default: bool = False  # その purpose・channel で最初に選ばれる
    builtin: bool = False  # リポジトリの既定のテンプレート（直すと台帳に保存される）
    archived: bool = False  # 使わなくなったもの（消さずに隠す）
    updated_at: datetime | None = None
    updated_by: str | None = None


class LineDispatch(BaseModel):
    """会議の LINE 投稿（準備した文面と送った記録）。"""

    template_id: str | None = None
    text: str | None = None  # 送った本文（差し込み後）
    group_id: str | None = None
    group_name: str | None = None
    recipients: int = 0  # 個別に送ったときの人数
    sent_at: datetime | None = None
    sent_by: str | None = None


class EmailDispatch(BaseModel):
    """会議の案内メール（段階 B は LOM の Gmail の下書きに作る）。"""

    template_id: str | None = None
    subject: str | None = None
    text: str | None = None  # 差し込み後の本文（レイアウト記法のまま）
    to: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    fiscal_year: int | None = None
    doc_seq: int | None = None  # 使った文書番号の連番（同じ会議で作り直すときは使い回す）
    doc_number: str | None = None
    draft_id: str | None = None  # Gmail の下書き
    drafted_at: datetime | None = None
    drafted_by: str | None = None


class MeetingDispatch(BaseModel):
    """会議ごとの配信物（§8）。アジェンダ・意見書の URL（手で入れる）、LINE、案内メール。"""

    event_id: str
    agenda_url: str | None = None
    opinion_url: str | None = None
    line: LineDispatch = Field(default_factory=LineDispatch)
    email: EmailDispatch = Field(default_factory=EmailDispatch)
    history: list[LineDispatch] = Field(default_factory=list)  # 送った LINE（新しいものが最後）
    updated_at: datetime | None = None
    updated_by: str | None = None


# --------------------------------------------------------------------------- #
# 会議の議事録（docs/meeting-minutes-design.md）
# --------------------------------------------------------------------------- #
class MinutesStatus(StrEnum):
    queued = "queued"  # 作業を受け付けた
    copying = "copying"  # 録画を一時置き場に写している
    transcribing = "transcribing"  # 一次の読み取り（30分ずつ）
    verifying = "verifying"  # 画面での確認
    drafting = "drafting"  # まとめ
    ready = "ready"  # 案あり（人の確認待ち）
    failed = "failed"  # 3回失敗して止めた


class MinutesSegment(BaseModel):
    """書き起こしの一区切り（§5.3）。時刻は録画の頭からの "HH:MM:SS"。"""

    start: str
    end: str | None = None
    speaker: str | None = None  # 会員ID。わからなければ None（名前を推測で書かない）
    speaker_by: str | None = None  # voice | called | screen | human | bot（会議ボットの参加者）
    #: 会議ボットの文字起こしの Meet の表示名（会員に結び付かなかった人。会館の端末など）
    speaker_name: str | None = None
    text: str = ""
    proposal: str | None = None  # 議案ID
    screen: str | None = None  # 画面に映っていたもの（資料名・行など）
    evidence: str | None = None  # 画面で確かめて直したときの根拠


class MinutesUnclear(BaseModel):
    """音声だけではわからなかった所（§5.3〜5.4）。"""

    unclear_id: str
    at: str
    kind: str = "speaker"  # speaker | screen | word | gap（区切りを書き起こせなかった）
    question: str = ""
    context: str = ""
    status: str = "open"  # open | verified（画面で確かめた）| resolved（人が直した）| skipped
    answer: str | None = None
    evidence: str | None = None


class MinutesOpinion(BaseModel):
    by: str | None = None  # 会員ID
    target: str | None = None  # 意見の箇所
    point: str = ""
    response: str | None = None
    response_by: str | None = None


class MinutesActionItem(BaseModel):
    owner: str | None = None  # 会員ID
    what: str = ""
    due: str | None = None  # 「次の理事会まで」など


class MinutesSection(BaseModel):
    """議案（または議題）ごとのまとめ（§5.5）。"""

    proposal: str | None = None
    title: str = ""
    explained: list[str] = Field(default_factory=list)
    opinions: list[MinutesOpinion] = Field(default_factory=list)
    decided: list[str] = Field(default_factory=list)
    action_items: list[MinutesActionItem] = Field(default_factory=list)
    for_absent: str | None = None


class MinutesSensitive(BaseModel):
    """内々の話（人事・入会候補・個人の事情など）。既定でグループ向けに入れない。"""

    sensitive_id: str
    at: str | None = None
    kind: str = "private"  # personnel | candidate | private | money
    summary: str = ""
    include: bool = False


class MinutesSend(BaseModel):
    """議事録を送った記録。"""

    kind: str = "group"  # group（会議体の要点）| committee（委員会向け）
    channel: str = "group"  # group（LINE グループ）| user（個別の LINE）
    to_id: str | None = None
    to_name: str | None = None
    committee: str | None = None
    text: str = ""
    sent_at: datetime | None = None
    sent_by: str | None = None


class CommitteeMinutes(BaseModel):
    """委員会向けの議事録（その委員会に関わる所だけ）。"""

    committee: str
    text: str = ""
    created_at: datetime | None = None


class MeetingMinutes(BaseModel):
    """会議の議事録の作業と案（§8）。"""

    event_id: str
    status: MinutesStatus = MinutesStatus.queued
    #: 作業の版。やり直すと新しくなり、古い版の作業の知らせは捨てる
    run_id: str = ""
    #: 作業の段の通し番号。同じ段を二重に進めない
    seq: int = 0
    recording_file_id: str | None = None
    recording_name: str | None = None
    recording_folder_id: str | None = None
    #: meet_recording | meet_transcript | upload | meeting_bot（会議ボットの文字起こし。M-4）
    source: str = "meet_recording"
    gcs_uri: str | None = None
    duration_sec: int | None = None
    chunk: int = 0  # 一次の読み取りで次に読む区切り（0 始まり）
    segments: list[MinutesSegment] = Field(default_factory=list)
    unclear: list[MinutesUnclear] = Field(default_factory=list)
    sections: list[MinutesSection] = Field(default_factory=list)
    confirmations: list[str] = Field(default_factory=list)
    sensitive: list[MinutesSensitive] = Field(default_factory=list)
    committees: list[CommitteeMinutes] = Field(default_factory=list)
    doc_id: str | None = None
    sends: list[MinutesSend] = Field(default_factory=list)
    attempts: int = 0
    error: str | None = None
    requested_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    edited_by: str | None = None
