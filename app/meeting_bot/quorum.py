"""参加者と会員の結び付け・定足数の計算（docs/meeting-bot-design.md §4）。

ここは保存先に触れない純粋な計算だけ。保存と知らせは presence.py。

定足数は、届いた入退室の記録から毎回数え直す。業者の Webhook は前後して届くので、
状態を少しずつ書き換えるより、記録全体から計算し直すほうが順番に左右されない。
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..models import (
    Event,
    MeetingBotParticipant,
    MeetingBotSetting,
    Member,
    ParticipantMatch,
    QuorumLapse,
    QuorumSnapshot,
)

# --------------------------------------------------------------------------- #
# 表示名の正規化と会員への結び付け（§4.2）
# --------------------------------------------------------------------------- #
#: 表示名に付けられがちな括弧書き（所属・会社名など）
_BRACKETS = re.compile(r"[（(\[【［〔<＜].*?[）)\]】］〕>＞]")
_SEPARATORS = re.compile(r"[\s・･.,、。_]+")


def name_key(value: str | None) -> str:
    """表示名を比べるための形にする（全角半角・空白・括弧書き・カタカナとひらがなの違いを除く）。"""
    s = unicodedata.normalize("NFKC", value or "")
    s = _BRACKETS.sub("", s)
    s = _SEPARATORS.sub("", s).casefold()
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


_KANA = dict(zip(
    "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわゐゑをん"
    "がぎぐげござじずぜぞだぢづでどばびぶべぼぱぴぷぺぽゔぁぃぅぇぉ",
    ("a i u e o ka ki ku ke ko sa shi su se so ta chi tsu te to na ni nu ne no "
     "ha hi fu he ho ma mi mu me mo ya yu yo ra ri ru re ro wa i e o n "
     "ga gi gu ge go za ji zu ze zo da ji zu de do ba bi bu be bo pa pi pu pe po vu "
     "a i u e o").split(), strict=True))
_SMALL_Y = {"ゃ": "a", "ゅ": "u", "ょ": "o"}
#: ローマ字の書き方の揺れ（ヘボン式・訓令式・長音）をそろえる置き換え（順番に当てる）
_ROMAJI_FOLD = [
    ("tch", "tt"), ("sh", "sy"), ("syi", "si"), ("ch", "ty"), ("tyi", "ti"), ("tsu", "tu"),
    ("fu", "hu"), ("j", "zy"), ("zyi", "zi"), ("mb", "nb"), ("mp", "np"), ("mm", "nm"),
    ("ou", "o"), ("oo", "o"), ("uu", "u"), ("aa", "a"), ("ee", "e"),
]


def kana_to_romaji(kana: str) -> str:
    """ふりがなをヘボン式のローマ字にする（Meet の表示名がローマ字の会員を見つけるため）。"""
    s = "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c
                for c in unicodedata.normalize("NFKC", kana or ""))
    out: list[str] = []
    double = False
    for i, c in enumerate(s):
        if c == "っ":
            double = True
            continue
        if c in _SMALL_Y:
            continue
        roman = _KANA.get(c)
        if roman is None:
            out.append(" " if c.isspace() else "")
            double = False
            continue
        nxt = s[i + 1] if i + 1 < len(s) else ""
        if nxt in _SMALL_Y and roman.endswith("i") and len(roman) > 1:
            stem = roman[:-1]
            roman = stem + _SMALL_Y[nxt] if stem in ("sh", "ch", "j") else \
                stem + "y" + _SMALL_Y[nxt]
        if double:
            roman = ("t" if roman.startswith("ch") else roman[0]) + roman
            double = False
        out.append(roman)
    return "".join(out)


def _romaji_fold(token: str) -> str:
    t = re.sub(r"[^a-z]", "", token.casefold())
    t = re.sub(r"oh(?=[^aeiouy]|$)", "o", t)
    for a, b in _ROMAJI_FOLD:
        t = t.replace(a, b)
    return t


def _romaji_forms(tokens: list[str]) -> set[str]:
    """名字と名前の順のどちらでも比べられる形（2語のときだけ。1語は取り違えやすいので使わない）。"""
    folded = [_romaji_fold(t) for t in tokens if _romaji_fold(t)]
    if len(folded) != 2:
        return set()
    return {folded[0] + folded[1], folded[1] + folded[0]}


def _surname(member: Member) -> str:
    parts = unicodedata.normalize("NFKC", member.name or "").split()
    return name_key(parts[0]) if len(parts) >= 2 else ""


def _unique(members: list[Member]) -> Member | None:
    ids = {m.member_id for m in members}
    return members[0] if len(ids) == 1 else None


def match_member(members: list[Member], name: str, email: str | None
                 ) -> tuple[str | None, ParticipantMatch]:
    """表示名・メールアドレスから会員を推定する。

    同じ条件に複数の会員が当てはまるときは推定しない（取り違えて定足数を数えるより、
    専務に選んでもらうほうがよい）。手で結び付けた表示名（別名）は呼び側で先に見る。
    """
    if email:
        mail = email.strip().casefold()
        hit = _unique([m for m in members if m.contact.email
                       and m.contact.email.strip().casefold() == mail])
        if hit:
            return hit.member_id, ParticipantMatch.email
    key = name_key(name)
    if not key:
        return None, ParticipantMatch.none
    # 氏名・ふりがなと一致
    hit = _unique([m for m in members if key in (name_key(m.name), name_key(m.kana))])
    if hit:
        return hit.member_id, ParticipantMatch.name
    # 表示名の中に氏名が入っている（「青木太郎@会社名」など。短い名前は取り違えるので3文字以上）
    hit = _unique([m for m in members if len(name_key(m.name)) >= 3
                   and name_key(m.name) in key])
    if hit:
        return hit.member_id, ParticipantMatch.name
    # 会議で呼ばれる名前（議事録の話者の判定と共用）
    hit = _unique([m for m in members if any(name_key(n) == key for n in m.nicknames)])
    if hit:
        return hit.member_id, ParticipantMatch.nickname
    # ローマ字の表示名（Google アカウントの英語の名前）。ふりがなをローマ字にして比べる
    raw = unicodedata.normalize("NFKC", name or "")
    if raw.isascii():
        forms = _romaji_forms(_BRACKETS.sub("", raw).split())
        hit = _unique([m for m in members if m.kana and forms
                       & _romaji_forms(kana_to_romaji(m.kana).split())])
        if hit:
            return hit.member_id, ParticipantMatch.romaji
    # 名字だけ（Meet で名字だけにしている人）。同じ名字が2人いれば推定しない
    if len(key) >= 2:
        hit = _unique([m for m in members if _surname(m) == key])
        if hit:
            return hit.member_id, ParticipantMatch.surname
    return None, ParticipantMatch.none


# --------------------------------------------------------------------------- #
# 議決に加わる理事と定足数（§4.1）
# --------------------------------------------------------------------------- #
def member_roles(member: Member) -> list[str]:
    roles = [member.officer_role, member.committee_role] + [s.role for s in member.committees]
    return [r for r in dict.fromkeys(roles) if r]


def is_voting(member: Member, setting: MeetingBotSetting) -> bool:
    return member.is_current and any(r in setting.quorum_roles for r in member_roles(member))


def voting_members(members: list[Member], setting: MeetingBotSetting) -> list[Member]:
    return [m for m in members if is_voting(m, setting)]


def watches_quorum(event: Event | None, setting: MeetingBotSetting) -> bool:
    """定足数を見張る会議か（設定の会議の種類、または会議に定足数が入っている）。"""
    if event is None:
        return False
    return event.quorum is not None or str(event.type) in setting.quorum_event_types


def quorum_for(event: Event, voting_total: int, setting: MeetingBotSetting) -> int:
    if event.quorum is not None:
        return event.quorum
    den = max(1, setting.quorum_denominator)
    return math.ceil(voting_total * setting.quorum_numerator / den)


# --------------------------------------------------------------------------- #
# 出席している時間帯と定足数の推移（§4.3）
# --------------------------------------------------------------------------- #
Interval = tuple[datetime, datetime | None]


def participant_spans(participant: MeetingBotParticipant) -> list[Interval]:
    """入室・退室の記録から、いた時間帯を作る（届いた順ではなく業者の時刻の順に並べる）。"""
    spans: list[Interval] = []
    opened: datetime | None = None
    order = {"join": 0, "leave": 1}
    for ev in sorted(participant.events, key=lambda e: (e.at, order.get(e.action, 2))):
        if ev.action == "join" and opened is None:
            opened = ev.at
        elif ev.action == "leave" and opened is not None:
            spans.append((opened, ev.at))
            opened = None
    if opened is not None:
        spans.append((opened, None))
    return spans


def merge_spans(spans: list[Interval], grace: timedelta, now: datetime) -> list[Interval]:
    """同じ会員の時間帯をまとめる。猶予より短い切断はつなげ、退出して猶予のうちならまだいる。

    1人が2台で入っている・入り直した場合も1人として数える。
    """
    merged: list[list] = []
    for start, end in sorted(spans, key=lambda s: s[0]):
        if merged:
            last_end = merged[-1][1]
            if last_end is None or start - last_end < grace:
                if last_end is not None and (end is None or end > last_end):
                    merged[-1][1] = end
                continue
        merged.append([start, end])
    if merged and merged[-1][1] is not None and now - merged[-1][1] < grace:
        merged[-1][1] = None
    return [(s, e) for s, e in merged]


@dataclass
class QuorumResult:
    snapshot: QuorumSnapshot
    #: 判定を始めた時刻（会議の開始。ボットが遅れて入ったらボットが見始めた時刻）
    since: datetime | None
    #: 会員 ID → いた時間帯（猶予を入れてまとめたもの）
    intervals: dict[str, list[Interval]]


def member_intervals(participants: list[MeetingBotParticipant], grace: timedelta,
                     now: datetime) -> dict[str, list[Interval]]:
    by_member: dict[str, list[Interval]] = {}
    for p in participants:
        if p.member_id:
            by_member.setdefault(p.member_id, []).extend(participant_spans(p))
    return {mid: merge_spans(spans, grace, now) for mid, spans in by_member.items()}


def _present_at(intervals: list[Interval], t: datetime) -> bool:
    return any(s <= t and (e is None or t < e) for s, e in intervals)


def compute(*, event: Event, members: list[Member], participants: list[MeetingBotParticipant],
            setting: MeetingBotSetting, observed_from: datetime | None,
            until: datetime | None, now: datetime) -> QuorumResult:
    """定足数の推移を計算する。

    observed_from: ボットが会議を見始めた時刻（入室した時刻）。それより前は分からないので数えない。
    until: ボットが退出した時刻（会議が終わった）。いま参加中なら None。
    """
    voting = voting_members(members, setting)
    voting_ids = {m.member_id for m in voting}
    quorum = quorum_for(event, len(voting), setting)
    grace = timedelta(seconds=max(0, setting.absence_grace_seconds))
    horizon = min(until, now) if until else now
    intervals = {mid: iv for mid, iv in member_intervals(participants, grace, horizon).items()
                 if mid in voting_ids}

    def count(t: datetime) -> int:
        return sum(1 for iv in intervals.values() if _present_at(iv, t))

    present_now = count(horizon) if until is None else count(horizon - timedelta(microseconds=1))
    snapshot = QuorumSnapshot(voting_total=len(voting), quorum=quorum, present=present_now,
                              computed_at=now)
    if observed_from is None or not voting:
        return QuorumResult(snapshot, None, intervals)
    since = max(event.datetime_start, observed_from)
    if horizon < since:
        return QuorumResult(snapshot, None, intervals)

    # 人数が変わる時刻ごとに数え、定足数を下回っている時間帯を拾う
    points = {since}
    for iv in intervals.values():
        for s, e in iv:
            for t in (s, e):
                # 会議中は「いま」ちょうどの入退室も数える（終わった会議は退出の時刻の手前まで）
                if t is not None and since < t and (t < horizon or (until is None
                                                                    and t == horizon)):
                    points.add(t)
    lapses: list[QuorumLapse] = []
    for t in sorted(points):
        n = count(t)
        if n < quorum:
            if not lapses or lapses[-1].end is not None:
                left = None
                if t > since:
                    # この時刻に退出した理事（欠けるきっかけ）
                    left = next((mid for mid, iv in intervals.items()
                                 if any(e == t for _, e in iv)), None)
                lapses.append(QuorumLapse(start=t, present=n, quorum=quorum,
                                          left_member_id=left))
        elif lapses and lapses[-1].end is None:
            lapses[-1].end = t
    snapshot.lapses = lapses
    snapshot.met = present_now >= quorum
    return QuorumResult(snapshot, since, intervals)
