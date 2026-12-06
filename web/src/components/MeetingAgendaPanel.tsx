// 会議の進行表と時間の見張り（docs/meeting-bot-design.md §5・§9）。「会議の進行」画面の中段。
// いまの議題は専務が確定する。確定していなければ進行表の予定時刻で推し量る（会議中の文字起こしは使わない）
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { Badge, Button, ErrorNote, Loading, Panel, useUi } from "./ui";

type Mode = "confirmed" | "estimated" | "before" | "ended" | "empty";
type RowState = "done" | "current" | "upcoming" | "skipped";
type Item = { item_id: string; title: string; minutes: number; presenter_member_id: string | null; proposal_id: string | null };
type Row = Item & {
  presenter_name: string | null;
  start: string | null;
  end: string | null;
  actual_end: string | null;
  confirmed: boolean;
  state: RowState;
};
export type AgendaView = {
  saved: boolean;
  event: { event_id: string; title: string; type: string; start: string; end: string | null };
  mode: Mode;
  current_item_id: string | null;
  ended_at: string | null;
  planned_end: string | null;
  total_minutes: number;
  warn_minutes: number;
  rows: Row[];
  draft: Item[];
  updated_at: string | null;
  members: { member_id: string; name: string }[];
};
type Draft = { key: string; item_id: string | null; title: string; minutes: string; presenter_member_id: string; proposal_id: string | null };

const POLL_MS = 10_000;

function hhmm(iso: string | null): string {
  return iso ? new Date(iso).toTimeString().slice(0, 5) : "";
}

function mmss(ms: number): string {
  const s = Math.floor(Math.abs(ms) / 1000);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

function minutesBetween(a: string, b: string): number {
  return Math.round((new Date(b).getTime() - new Date(a).getTime()) / 60000);
}

/** 1秒ごとに進む時計（残り時間の表示用） */
function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [active]);
  return now;
}

let seq = 0;
function toDraft(items: Item[]): Draft[] {
  return items.map((it) => ({
    key: `d${++seq}`,
    item_id: it.item_id,
    title: it.title,
    minutes: String(it.minutes),
    presenter_member_id: it.presenter_member_id ?? "",
    proposal_id: it.proposal_id,
  }));
}

export default function MeetingAgendaPanel({ eventId, onLoaded }: { eventId: string; onLoaded?: (v: AgendaView) => void }) {
  const { confirm, toast } = useUi();
  const [view, setView] = useState<AgendaView | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<Draft[] | null>(null);

  const path = `/meeting-bot/agendas/${encodeURIComponent(eventId)}`;
  const apply = useCallback(
    (v: AgendaView) => {
      setView(v);
      setErr(null);
      onLoaded?.(v);
    },
    [onLoaded]
  );
  const load = useCallback(() => {
    api<AgendaView>(path)
      .then((v) => {
        apply(v);
        // 保存前は下書きをそのまま編集の形で開く
        if (!v.saved) setEditing((cur) => cur ?? toDraft(v.draft));
      })
      .catch((e) => setErr(e.message));
  }, [path, apply]);
  useEffect(load, [load]);

  const live = !!view && view.saved && ["before", "estimated", "confirmed"].includes(view.mode);
  const now = useNow(live);
  // 開いている間だけ読み直す（隠れているタブでは止める）。読むたびに知らせの判定も進む
  useEffect(() => {
    if (!live || editing) return;
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") load();
    }, POLL_MS);
    return () => window.clearInterval(id);
  }, [live, editing, load]);

  async function run(sub: string, init: RequestInit, done: string) {
    setBusy(true);
    try {
      apply(await api<AgendaView>(`${path}${sub}`, init));
      toast(done);
      return true;
    } catch (e) {
      toast(`できませんでした（${(e as Error).message}）`, "error");
      load(); // 画面が古かった（ほかの画面で進んだ）ときに読み直す
      return false;
    } finally {
      setBusy(false);
    }
  }

  if (err && !view) return <Panel title="議題と残り時間"><ErrorNote>{err}</ErrorNote></Panel>;
  if (!view) return <Panel title="議題と残り時間"><Loading /></Panel>;

  if (editing) {
    return (
      <AgendaEditor
        view={view}
        rows={editing}
        setRows={setEditing}
        busy={busy}
        onCancel={view.saved ? () => setEditing(null) : undefined}
        onRedraft={async () => {
          if (editing.length === 0 || (await confirm({ title: "議案台帳から作り直しますか", body: "いま編集している進行表を、台帳の議案からの下書きに置き換えます（保存するまでは元に戻せます）。", confirmLabel: "作り直す" })))
            setEditing(toDraft(view.draft));
        }}
        onSave={async () => {
          const items = editing.map((r) => ({
            item_id: r.item_id,
            title: r.title,
            minutes: Number(r.minutes),
            presenter_member_id: r.presenter_member_id || null,
            proposal_id: r.proposal_id,
          }));
          if (await run("", { method: "PUT", body: JSON.stringify({ items }) }, "進行表を保存しました")) setEditing(null);
        }}
      />
    );
  }

  const rows = view.rows;
  const cur = rows.find((r) => r.item_id === view.current_item_id) ?? null;
  const curIdx = cur ? rows.indexOf(cur) : -1;
  const next = curIdx >= 0 ? rows[curIdx + 1] ?? null : null;
  const left = cur?.end ? new Date(cur.end).getTime() - now : 0;
  const over = !!cur && left < 0;
  const warn = !!cur && !over && left <= view.warn_minutes * 60_000;
  const eventEnd = view.event.end;
  const overEnd = eventEnd && view.planned_end ? minutesBetween(eventEnd, view.planned_end) : 0;

  return (
    <Panel
      title="議題と残り時間"
      action={
        <div className="flex items-center gap-2">
          {view.mode === "estimated" && <Badge tone="amber">予定時刻から推定</Badge>}
          {view.mode === "confirmed" && <Badge tone="green">確定した議題で進行中</Badge>}
          {view.mode === "ended" && <Badge>進行を終えました</Badge>}
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => setEditing(toDraft(rows))}>
            進行表を直す
          </Button>
        </div>
      }
    >
      {cur && (
        <div className={`mb-4 rounded-2xl px-4 py-3 ${over ? "bg-danger text-white" : warn ? "bg-hold-soft" : "bg-gray-50"}`}>
          <div className={`text-xs ${over ? "text-white/85" : "text-ink-sub"}`}>
            いまの議題{view.mode === "estimated" ? "（進行表の予定時刻からの推定）" : `（${hhmm(cur.start)} から）`}
          </div>
          <div className="mt-0.5 text-xl font-extrabold leading-snug">{cur.title}</div>
          {cur.presenter_name && <div className={`text-sm ${over ? "text-white/85" : "text-ink-sub"}`}>{cur.presenter_name}さん</div>}
          <div className="mt-2 flex flex-wrap items-end gap-x-4 gap-y-1">
            <div className="num text-4xl font-extrabold leading-none">
              <span className="mr-1 text-base font-bold">{over ? "超過" : "残り"}</span>
              {mmss(left)}
            </div>
            <div className={`pb-0.5 text-xs ${over ? "text-white/85" : "text-ink-sub"}`}>
              持ち時間 {cur.minutes}分（{hhmm(cur.end)} まで）
            </div>
          </div>
        </div>
      )}

      {view.mode === "before" && view.saved && (
        <p className="mb-3 text-sm text-ink-sub">
          開始時刻（{hhmm(view.event.start)}）になると、進行表の予定時刻で議題を推し量ります。早く始めたときは［始める］を押してください。
        </p>
      )}
      {!view.saved && <p className="mb-3 text-sm text-ink-sub">進行表を保存すると、議題の進みと持ち時間の知らせが始まります。</p>}

      {view.saved && (
        <div className="mb-4 flex flex-wrap items-center gap-2">
          {view.mode === "before" && rows[0] && (
            <Button variant="primary" disabled={busy} onClick={() => run("/advance", { method: "POST", body: JSON.stringify({ expected_item_id: null }) }, "始めました")}>
              「{rows[0].title}」を始める
            </Button>
          )}
          {view.mode === "estimated" && cur && (
            <Button variant="primary" disabled={busy} onClick={() => run(`/items/${cur.item_id}/start`, { method: "POST" }, "いまの議題を確定しました")}>
              「{cur.title}」が始まった
            </Button>
          )}
          {view.mode === "confirmed" && cur && (
            <Button
              variant="primary"
              disabled={busy}
              onClick={() => run("/advance", { method: "POST", body: JSON.stringify({ expected_item_id: cur.item_id }) }, next ? "次の議題に進めました" : "進行を終えました")}
            >
              {next ? `次の議題へ：${next.title}` : "進行を終える"}
            </Button>
          )}
          {(view.mode === "confirmed" || view.mode === "ended") && (
            <Button variant="ghost" disabled={busy} onClick={() => run("/undo", { method: "POST" }, "直前の操作を取り消しました")}>
              戻す
            </Button>
          )}
          {view.mode === "estimated" && (
            <span className="text-xs text-ink-sub">違う議題をしているときは、下の一覧の［ここから］を押してください。</span>
          )}
        </div>
      )}

      <ol className="divide-y divide-gray-100">
        {rows.map((r, i) => (
          <li key={r.item_id} className={`flex flex-wrap items-center gap-x-3 gap-y-1 py-2 text-sm ${r.state === "current" ? "font-bold" : ""}`}>
            <span className="num w-6 text-right text-xs text-ink-faint">{i + 1}</span>
            <span className={`min-w-0 flex-1 ${r.state === "done" || r.state === "skipped" ? "text-ink-sub" : ""}`}>
              {r.title}
              {r.presenter_name && <span className="ml-2 text-xs font-normal text-ink-sub">{r.presenter_name}</span>}
            </span>
            <span className="num text-xs font-normal text-ink-sub">
              <RowTime r={r} />
            </span>
            {view.saved && view.mode !== "empty" && r.state !== "current" && (
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => run(`/items/${r.item_id}/start`, { method: "POST" }, `「${r.title}」から進めます`)}>
                ここから
              </Button>
            )}
          </li>
        ))}
      </ol>
      <p className="mt-2 text-xs text-ink-faint">
        持ち時間の合計 {view.total_minutes}分
        {view.planned_end && `・終わりの見込み ${hhmm(view.planned_end)}`}
        {overEnd > 0 && <span className="font-bold text-hold">（予定の終了 {hhmm(eventEnd)} を {overEnd}分 超えます）</span>}
        {view.warn_minutes > 0 ? `・残り${view.warn_minutes}分と超過を専務の LINE に知らせます` : "・超過を専務の LINE に知らせます"}
      </p>
    </Panel>
  );
}

function RowTime({ r }: { r: Row }) {
  if (r.state === "skipped") return <>確定せずに通過</>;
  if (r.state === "done" && r.start && r.actual_end)
    return (
      <>
        {hhmm(r.start)}〜{hhmm(r.actual_end)}（{minutesBetween(r.start, r.actual_end)}分／{r.minutes}分）
      </>
    );
  if (r.state === "done" && r.start) return <>{hhmm(r.start)}〜{hhmm(r.end)}（予定）</>;
  if (r.state === "current") return <>{hhmm(r.start)}〜{hhmm(r.end)}（{r.minutes}分）</>;
  return <>{r.start ? `${hhmm(r.start)}〜 ` : ""}{r.minutes}分</>;
}

function AgendaEditor({
  view,
  rows,
  setRows,
  busy,
  onCancel,
  onRedraft,
  onSave,
}: {
  view: AgendaView;
  rows: Draft[];
  setRows: (rows: Draft[]) => void;
  busy: boolean;
  onCancel?: () => void;
  onRedraft: () => void;
  onSave: () => void;
}) {
  const total = rows.reduce((s, r) => s + (Number(r.minutes) || 0), 0);
  const invalid = rows.some((r) => !r.title.trim() || !(Number(r.minutes) >= 1 && Number(r.minutes) <= 240));
  const end = view.event.end;
  const span = end ? minutesBetween(view.event.start, end) : null;

  function update(i: number, patch: Partial<Draft>) {
    setRows(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  }
  function move(i: number, d: -1 | 1) {
    const j = i + d;
    if (j < 0 || j >= rows.length) return;
    const copy = rows.slice();
    [copy[i], copy[j]] = [copy[j], copy[i]];
    setRows(copy);
  }

  return (
    <Panel title={view.saved ? "進行表を直す" : "進行表（議案台帳からの下書き）"}>
      <p className="mb-3 text-xs leading-relaxed text-ink-sub">
        会議の開始（{hhmm(view.event.start)}）から持ち時間を積んだ時刻が、各議題の予定になります。議案の行は、議案台帳でこの会議に上程される議案から作りました。
      </p>
      <ul className="space-y-2">
        {rows.map((r, i) => (
          <li key={r.key} className="grid grid-cols-[1fr_auto] gap-2 rounded-xl bg-gray-50 p-2 sm:grid-cols-[1fr_12rem_6rem_auto] sm:items-center">
            <input
              className="min-w-0 text-sm"
              aria-label={`${i + 1}番目の議題の題名`}
              value={r.title}
              placeholder="議題の題名"
              onChange={(e) => update(i, { title: e.target.value })}
            />
            <div className="flex items-center gap-1 sm:order-last">
              <Button size="sm" variant="ghost" aria-label="上へ" disabled={i === 0} onClick={() => move(i, -1)}>
                ↑
              </Button>
              <Button size="sm" variant="ghost" aria-label="下へ" disabled={i === rows.length - 1} onClick={() => move(i, 1)}>
                ↓
              </Button>
              <Button size="sm" variant="danger" aria-label="消す" onClick={() => setRows(rows.filter((_, j) => j !== i))}>
                ✕
              </Button>
            </div>
            <select className="min-w-0 text-sm" aria-label={`${i + 1}番目の議題の説明者`} value={r.presenter_member_id} onChange={(e) => update(i, { presenter_member_id: e.target.value })}>
              <option value="">説明する人（なし）</option>
              {view.members.map((m) => (
                <option key={m.member_id} value={m.member_id}>
                  {m.name}
                </option>
              ))}
            </select>
            <label className="flex items-center gap-1 text-sm">
              <input
                type="number"
                min={1}
                max={240}
                className="num w-16 text-sm"
                aria-label={`${i + 1}番目の議題の持ち時間（分）`}
                value={r.minutes}
                onChange={(e) => update(i, { minutes: e.target.value })}
              />
              分
            </label>
          </li>
        ))}
      </ul>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          onClick={() => setRows([...rows, { key: `d${++seq}`, item_id: null, title: "", minutes: "10", presenter_member_id: "", proposal_id: null }])}
        >
          議題を足す
        </Button>
        <Button size="sm" variant="ghost" onClick={onRedraft}>
          議案台帳から作り直す
        </Button>
        <span className={`text-xs ${span !== null && total > span ? "font-bold text-hold" : "text-ink-sub"}`}>
          合計 {total}分{span !== null && `（会議の時間 ${span}分）`}
        </span>
      </div>
      <div className="mt-4 flex flex-wrap justify-end gap-2">
        {onCancel && (
          <Button variant="ghost" disabled={busy} onClick={onCancel}>
            やめる
          </Button>
        )}
        <Button variant="primary" disabled={busy || invalid || rows.length === 0} onClick={onSave}>
          保存する
        </Button>
      </div>
      {invalid && <p className="mt-2 text-right text-xs text-hold">題名と、1〜240分の持ち時間を入れてください。</p>}
    </Panel>
  );
}
