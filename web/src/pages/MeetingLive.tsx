// 会議の進行（docs/meeting-bot-design.md §9）: 定足数・議題と残り時間・理事の出席・参加者と会員の結び付け・
// 会館の出席者。会議中に専務が PC の別ウィンドウで開いておく。開いている間は数秒おきに読み直す（判定と知らせも進む）
// 進行表は会議ボットが無くても使える（会館だけの会議・ボットの予約前の準備）
import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import MeetingAgendaPanel, { type AgendaView } from "../components/MeetingAgendaPanel";
import { ACTIVE, BOT_STATUS, type Bot } from "../components/MeetingBotConsole";
import { Badge, Button, EmptyState, ErrorNote, Field, Loading, PageHeader, Panel, fmtDateTime, useUi } from "../components/ui";

type Lapse = { start: string; end: string | null; present: number; quorum: number; left_member_id: string | null };
type Quorum = { voting_total: number; quorum: number; present: number; met: boolean | null; lapses: Lapse[]; computed_at: string };
type State = "present" | "left" | "absent";
type VotingRow = { member_id: string; name: string; role: string | null; state: State; since: string | null; room: boolean };
type Match = "alias" | "email" | "name" | "nickname" | "romaji" | "surname" | "manual" | "none";
type Participant = {
  participant_id: string;
  name: string;
  room: boolean;
  is_host: boolean;
  member_id: string | null;
  member_name: string | null;
  member_role: string | null;
  voting: boolean;
  match: Match;
  state: State;
  since: string | null;
  first_joined: string | null;
};
type MemberOption = { member_id: string; name: string; kana: string | null; role: string | null; voting: boolean };
type Live = {
  bot: Bot;
  event: { event_id: string; title: string; type: string; start: string; end: string | null } | null;
  quorum: Quorum | null;
  quorum_since: string | null;
  watches_quorum: boolean;
  grace_seconds: number;
  voting: VotingRow[];
  participants: Participant[];
  members: MemberOption[];
};

/** 結び付けの理由（自動の推定のうち、確かめてほしいものは amber） */
const MATCH: Record<Match, { label: string; tone: "green" | "gray" | "amber" | "blue" }> = {
  email: { label: "メールで一致", tone: "green" },
  name: { label: "氏名で一致", tone: "green" },
  nickname: { label: "呼び名で一致", tone: "green" },
  alias: { label: "前に選んだ名前", tone: "green" },
  manual: { label: "選びました", tone: "blue" },
  romaji: { label: "ローマ字で推定", tone: "amber" },
  surname: { label: "名字で推定", tone: "amber" },
  none: { label: "分かりません", tone: "amber" },
};

const NOT_MEMBER = "__not_member__";
const POLL_MS = 10_000;

function hhmm(iso: string | null): string {
  return iso ? new Date(iso).toTimeString().slice(0, 5) : "";
}

function StateBadge({ state, since, room }: { state: State; since: string | null; room?: boolean }) {
  if (state === "present") return <Badge tone="green">{room ? "会館で出席" : "出席"}</Badge>;
  if (state === "left") return <Badge tone="gray">{hhmm(since)} 退出</Badge>;
  return <Badge tone="amber">未着</Badge>;
}

export default function MeetingLive() {
  const [params] = useSearchParams();
  const eventId = params.get("id") ?? "";
  const { confirm, toast } = useUi();
  const [live, setLive] = useState<Live | null>(null);
  const [noBot, setNoBot] = useState(false);
  const [agenda, setAgenda] = useState<AgendaView | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [roomMember, setRoomMember] = useState("");
  const [roomAt, setRoomAt] = useState("");

  const path = `/meeting-bot/bots/${encodeURIComponent(eventId)}`;
  const load = useCallback(() => {
    if (!eventId) return;
    api<Live>(`${path}/live`)
      .then((v) => {
        setLive(v);
        setNoBot(false);
        setErr(null);
      })
      .catch((e) => {
        if (e.message === "bot not found") setNoBot(true);
        else setErr(e.message);
      });
  }, [eventId, path]);
  useEffect(load, [load]);

  // 会議中は開いている間だけ読み直す（隠れているタブでは止める）
  const running = live ? ACTIVE.includes(live.bot.status) : false;
  useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") load();
    }, POLL_MS);
    return () => window.clearInterval(id);
  }, [running, load]);

  async function run(sub: string, init: RequestInit, done: string) {
    setBusy(true);
    try {
      setLive(await api<Live>(`${path}${sub}`, init));
      toast(done);
    } catch (e) {
      toast(`できませんでした（${(e as Error).message}）`, "error");
    } finally {
      setBusy(false);
    }
  }

  if (!eventId) return <EmptyState title="会議が選ばれていません">会議の画面の「会議ボット」から開いてください。</EmptyState>;
  if (err && !live && !noBot) return <ErrorNote>{err}</ErrorNote>;
  if (!live && !noBot) return <Loading />;

  const event = live?.event ?? agenda?.event ?? null;
  const title = event?.title ?? live?.bot.title ?? "会議の進行";
  // URL で入れたボット（会議が無い）には進行表が無い
  const showAgenda = !live?.bot.adhoc;

  return (
    <>
      <PageHeader
        title={title}
        description={
          <>
            会議の進行（議題・出席と定足数）
            {event && ` ・ ${fmtDateTime(event.start)} 開始`}
            {(running || (agenda?.saved && ["before", "estimated", "confirmed"].includes(agenda.mode))) && " ・ 開いている間、10秒ごとに更新します"}
          </>
        }
        actions={
          <>
            {live && <Badge tone={BOT_STATUS[live.bot.status].tone}>{BOT_STATUS[live.bot.status].label}</Badge>}
            {live && (
              <Button size="sm" variant="ghost" onClick={load}>
                更新
              </Button>
            )}
          </>
        }
      />
      {err && <ErrorNote>読み直せませんでした（{err}）。表示は少し前のものです。</ErrorNote>}

      {live && <QuorumPanel live={live} names={Object.fromEntries(live.members.map((m) => [m.member_id, m.name]))} />}
      {showAgenda && <MeetingAgendaPanel eventId={eventId} onLoaded={setAgenda} />}
      {live ? (
        <Attendance live={live} busy={busy} running={running} run={run} roomMember={roomMember} setRoomMember={setRoomMember} roomAt={roomAt} setRoomAt={setRoomAt} confirm={confirm} />
      ) : (
        <Panel title="出席と定足数">
          <p className="text-sm text-ink-sub">この会議には会議ボットがまだいません。ボットが予約されて会議に入ると、出席と定足数がここに出ます。</p>
        </Panel>
      )}

      <p className="text-xs text-ink-faint">
        {event ? (
          <Link to={`/events?id=${encodeURIComponent(event.event_id)}`} className="underline">
            会議の画面へ戻る
          </Link>
        ) : (
          <Link to="/settings" className="underline">
            設定へ戻る
          </Link>
        )}
      </p>
    </>
  );
}

function Attendance({
  live,
  busy,
  running,
  run,
  roomMember,
  setRoomMember,
  roomAt,
  setRoomAt,
  confirm,
}: {
  live: Live;
  busy: boolean;
  running: boolean;
  run: (sub: string, init: RequestInit, done: string) => Promise<void>;
  roomMember: string;
  setRoomMember: (v: string) => void;
  roomAt: string;
  setRoomAt: (v: string) => void;
  confirm: ReturnType<typeof useUi>["confirm"];
}) {
  const { quorum } = live;
  const unknown = live.participants.filter((p) => !p.room && p.match === "none" && !p.member_id);
  const roomIds = new Set(live.participants.filter((p) => p.room && p.state === "present").map((p) => p.member_id));

  return (
    <>

      <div className="grid gap-4 lg:grid-cols-2">
        {live.watches_quorum && (
          <Panel title={`理事の出席（${quorum?.present ?? 0}／${quorum?.voting_total ?? live.voting.length}名）`}>
            <ul className="divide-y divide-gray-100">
              {live.voting.map((r) => (
                <li key={r.member_id} className="flex items-center gap-3 py-2 text-sm">
                  <span className="min-w-0 flex-1 truncate font-medium">{r.name}</span>
                  <span className="text-xs text-ink-sub">{r.role}</span>
                  <StateBadge state={r.state} since={r.since} room={r.room && r.state === "present"} />
                </li>
              ))}
            </ul>
            <p className="mt-2 text-xs text-ink-faint">退出してから{live.grace_seconds}秒は、回線の切断かもしれないので出席として数えます。</p>
          </Panel>
        )}

        <Panel
          title={`Meet の参加者（${live.participants.filter((p) => !p.room && p.state === "present").length}名）`}
          action={unknown.length > 0 && <Badge tone="amber">会員を選んでください {unknown.length}名</Badge>}
        >
          {live.participants.filter((p) => !p.room).length === 0 ? (
            <p className="text-sm text-ink-sub">ボットが会議に入ると、参加者がここに出ます。</p>
          ) : (
            <ul className="divide-y divide-gray-100">
              {live.participants
                .filter((p) => !p.room)
                .map((p) => (
                  <li key={p.participant_id} className="py-2 text-sm">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="min-w-0 flex-1 truncate font-medium">
                        {p.name || "（名前なし）"}
                        {p.is_host && <span className="ml-1 text-xs font-normal text-ink-sub">（主催）</span>}
                      </span>
                      <StateBadge state={p.state} since={p.since} />
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-2">
                      <select
                        className="min-w-0 flex-1 text-sm"
                        disabled={busy}
                        aria-label={`${p.name} の会員`}
                        value={p.member_id ?? (p.match === "none" ? "" : NOT_MEMBER)}
                        onChange={(e) => {
                          const v = e.target.value;
                          if (v === "") return;
                          run(
                            `/participants/${p.participant_id}`,
                            { method: "PUT", body: JSON.stringify({ member_id: v === NOT_MEMBER ? null : v }) },
                            "結び付けました。次の会議からこの名前は自動で結び付きます"
                          );
                        }}
                      >
                        {p.match === "none" && !p.member_id && <option value="">会員を選ぶ…</option>}
                        <option value={NOT_MEMBER}>会員ではない（来賓・公式アカウントなど）</option>
                        {live.members.map((m) => (
                          <option key={m.member_id} value={m.member_id}>
                            {m.name}
                            {m.role ? `（${m.role}）` : ""}
                          </option>
                        ))}
                      </select>
                      <Badge tone={MATCH[p.match].tone}>{MATCH[p.match].label}</Badge>
                      {p.voting && <Badge tone="blue">理事</Badge>}
                    </div>
                  </li>
                ))}
            </ul>
          )}
        </Panel>
      </div>

      <Panel title="会館の出席者">
        <p className="mb-3 text-xs leading-relaxed text-ink-sub">
          Meet に入っていない人（会館の1台の端末で一緒に参加している人など）を手で加えます。できれば、会館の人にも各自の端末で Meet
          に入ってもらうのがいちばん正確です（マイクはミュート）。
        </p>
        {live.participants.filter((p) => p.room).length > 0 && (
          <ul className="mb-3 divide-y divide-gray-100">
            {live.participants
              .filter((p) => p.room)
              .map((p) => (
                <li key={p.participant_id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
                  <span className="min-w-0 flex-1 truncate font-medium">{p.member_name ?? p.name}</span>
                  <span className="text-xs text-ink-sub">{hhmm(p.first_joined)} から</span>
                  <StateBadge state={p.state} since={p.since} room />
                  {p.state === "present" && (
                    <Button size="sm" variant="ghost" disabled={busy} onClick={() => run(`/room-attendees/${p.participant_id}/leave`, { method: "POST", body: "{}" }, "退出を記録しました")}>
                      退出した
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={async () => {
                      if (await confirm({ title: "会館の出席者から消しますか", body: `${p.member_name ?? p.name}さんを、間違えて加えた出席者として消します。`, confirmLabel: "消す", danger: true }))
                        run(`/room-attendees/${p.participant_id}`, { method: "DELETE" }, "消しました");
                    }}
                  >
                    消す
                  </Button>
                </li>
              ))}
          </ul>
        )}
        <div className="grid gap-3 sm:grid-cols-[2fr_1fr_auto] sm:items-end">
          <Field label="会員">
            <select className="w-full" value={roomMember} onChange={(e) => setRoomMember(e.target.value)}>
              <option value="">選んでください</option>
              {live.members
                .filter((m) => !roomIds.has(m.member_id))
                .map((m) => (
                  <option key={m.member_id} value={m.member_id}>
                    {m.name}
                    {m.role ? `（${m.role}）` : ""}
                  </option>
                ))}
            </select>
          </Field>
          <Field label="来た時刻（空ならいま）">
            <input type="time" className="num w-full" value={roomAt} onChange={(e) => setRoomAt(e.target.value)} />
          </Field>
          <Button
            variant="primary"
            disabled={busy || !roomMember || !running}
            onClick={async () => {
              await run("/room-attendees", { method: "POST", body: JSON.stringify({ member_id: roomMember, at: roomAt || null }) }, "会館の出席者に加えました");
              setRoomMember("");
              setRoomAt("");
            }}
          >
            会館の出席者に加える
          </Button>
        </div>
        {!running && <p className="mt-2 text-xs text-ink-faint">ボットが会議にいる間だけ加えられます。</p>}
      </Panel>
    </>
  );
}

function QuorumPanel({ live, names }: { live: Live; names: Record<string, string> }) {
  const q = live.quorum;
  if (!live.watches_quorum || !q) {
    return (
      <Panel>
        <p className="text-sm text-ink-sub">
          この会議は定足数を見張りません（URL で入れた会議や、設定の「定足数を見張る会議」に入っていない種類の会議）。出席者の記録だけを出します。
        </p>
      </Panel>
    );
  }
  const judged = live.quorum_since !== null;
  const short = judged && q.met === false;
  return (
    <section className={`mb-4 rounded-card px-5 py-4 ${short ? "bg-danger text-white" : "bg-white"}`}>
      <div className="flex flex-wrap items-end gap-x-6 gap-y-2">
        <div>
          <div className={`text-xs ${short ? "text-white/85" : "text-ink-sub"}`}>出席している理事 ／ 定足数</div>
          <div className="num text-5xl font-extrabold leading-tight">
            {q.present}
            <span className="mx-1 text-2xl font-bold">／</span>
            {q.quorum}
            <span className="ml-1 text-base font-bold">名</span>
          </div>
        </div>
        <div className="pb-1">
          {!judged ? (
            <Badge>開始の時刻から判定します</Badge>
          ) : short ? (
            <span className="rounded-full bg-white px-3 py-1 text-sm font-extrabold text-danger">定足数を欠いています</span>
          ) : (
            <Badge tone="green">定足数を満たしています</Badge>
          )}
        </div>
        <div className={`pb-1 text-xs ${short ? "text-white/85" : "text-ink-sub"}`}>理事 {q.voting_total}名（定足数は会議に入れた人数、無ければ設定の割合で計算）</div>
      </div>
      {q.lapses.length > 0 && (
        <ul className={`mt-3 space-y-1 border-t pt-3 text-sm ${short ? "border-white/30" : "border-gray-100"}`}>
          {q.lapses.map((l) => (
            <li key={l.start}>
              {hhmm(l.start)}〜{l.end ? hhmm(l.end) : live.bot.left_at ? "終了" : "いま"}　定足数を
              {l.end || live.bot.left_at ? "欠いていました" : "欠いています"}（出席 {l.present}名）
              {l.left_member_id && names[l.left_member_id] && `　${names[l.left_member_id]}さんの退出`}
              {!l.left_member_id && l.start === live.quorum_since && "　開始の時点"}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
