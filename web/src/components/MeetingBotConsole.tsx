// 設定「会議ボットの状態」: 業者の設定の確認、URL で入れる（テスト）、最近のボットと文字起こし
// 本番の入れ方は会議の予定からの予約（docs/meeting-bot-design.md §3.1）。ここは確かめ・臨時の会議用
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import MeetingBotTranscript from "./MeetingBotTranscript";
import { Badge, Button, ErrorNote, Field, Panel, fmtDateTime, useUi } from "./ui";

export type BotStatus = "requested" | "scheduled" | "joining" | "waiting_room" | "in_call" | "left" | "failed" | "cancelled";
export type TranscriptStatus = "none" | "requested" | "done" | "failed" | "deleted";
export type Bot = {
  event_id: string;
  bot_id: string;
  title: string;
  adhoc: boolean;
  status: BotStatus;
  join_at: string;
  joined_at: string | null;
  left_at: string | null;
  created_at: string;
  status_detail: string | null;
  transcript_status: TranscriptStatus;
  transcript_detail: string | null;
  utterance_count: number;
};
type Status = { enabled: boolean; provider: string; region: string | null; missing: string[]; ready: boolean; webhook_path: string };

export const BOT_STATUS: Record<BotStatus, { label: string; tone: "green" | "gray" | "red" | "amber" | "blue" }> = {
  requested: { label: "予約を確認中", tone: "amber" },
  scheduled: { label: "予約済み", tone: "blue" },
  joining: { label: "入室中", tone: "blue" },
  waiting_room: { label: "待合室で承認待ち", tone: "amber" },
  in_call: { label: "会議に参加中", tone: "green" },
  left: { label: "退出しました", tone: "gray" },
  failed: { label: "入れませんでした", tone: "red" },
  cancelled: { label: "取り消しました", tone: "gray" },
};

export const TRANSCRIPT_STATUS: Record<TranscriptStatus, string> = {
  none: "",
  requested: "文字起こしを作成中",
  done: "文字起こしあり",
  failed: "文字起こしを作れませんでした",
  deleted: "文字起こしは保存期間を過ぎて消しました",
};

export const ACTIVE: BotStatus[] = ["requested", "scheduled", "joining", "waiting_room", "in_call"];

export default function MeetingBotConsole() {
  const { confirm, toast } = useUi();
  const [status, setStatus] = useState<Status | null>(null);
  const [bots, setBots] = useState<Bot[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [url, setUrl] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Status>("/meeting-bot/status").then(setStatus).catch((e) => setErr(e.message));
    api<{ items: Bot[] }>("/meeting-bot/bots").then((r) => setBots(r.items)).catch((e) => setErr(e.message));
  }, []);
  useEffect(load, [load]);

  async function joinByUrl() {
    const ok = await confirm({
      title: "この会議にボットを入れますか",
      body: "AI の記録ボットが参加者として会議に入り、録音と文字起こしを始めます。参加者に記録することを伝えてから入れてください。",
      confirmLabel: "ボットを入れる",
    });
    if (!ok) return;
    setBusy(true);
    try {
      await api<Bot>("/meeting-bot/bots", { method: "POST", body: JSON.stringify({ meeting_url: url, title }) });
      toast("ボットを会議に向かわせました。1分ほどで入ります");
      setUrl("");
      setTitle("");
      load();
    } catch (e) {
      toast(`できませんでした（${(e as Error).message}）`, "error");
    } finally {
      setBusy(false);
    }
  }

  async function leave(bot: Bot) {
    if (!(await confirm({ title: "ボットを退出させますか", body: "予約中なら取り消します。会議の途中でも、すぐに退出します。", confirmLabel: "退出させる", danger: true })))
      return;
    try {
      await api(`/meeting-bot/bots/${encodeURIComponent(bot.event_id)}/leave`, { method: "POST" });
      toast("ボットを退出させました");
      load();
    } catch (e) {
      toast(`できませんでした（${(e as Error).message}）`, "error");
    }
  }

  return (
    <Panel title="会議ボットの状態" action={<Button size="sm" variant="ghost" onClick={load}>更新</Button>}>
      {err && <ErrorNote>{err}</ErrorNote>}
      {status && (
        <div className="mb-4 text-sm">
          {status.ready ? (
            <p>
              <Badge tone="green">準備ができています</Badge>
              <span className="ml-2 text-ink-sub">業者: {status.provider}（{status.region}）</span>
            </p>
          ) : (
            <div>
              <Badge tone="amber">設定が足りません</Badge>
              <p className="mt-1 text-xs text-ink-sub">
                次の値をサーバーに設定してください（docs/configuration.md）: <span className="font-mono">{status.missing.join(", ")}</span>
              </p>
            </div>
          )}
        </div>
      )}

      <div className="rounded-md border border-dashed border-gray-200 p-3">
        <p className="mb-2 text-xs font-medium text-ink-sub">
          テスト用：URL でボットを入れる（ふだんは会議の予定から自動で予約されます。確かめや、予定に無い臨時の会議に使います）
        </p>
        <div className="grid gap-3 md:grid-cols-[2fr_1fr_auto] md:items-end">
          <Field label="会議の URL">
            <input
              className="w-full"
              inputMode="url"
              placeholder="https://meet.google.com/xxx-xxxx-xxx"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </Field>
          <Field label="会議の名前（任意）">
            <input className="w-full" value={title} maxLength={80} onChange={(e) => setTitle(e.target.value)} />
          </Field>
          <Button disabled={busy || !status?.ready || !url.trim().startsWith("https://")} onClick={joinByUrl}>
            ボットを入れる
          </Button>
        </div>
      </div>

      <h3 className="mb-2 mt-4 text-sm font-medium">最近のボット</h3>
      {bots && bots.length === 0 && <p className="text-sm text-ink-sub">まだありません。</p>}
      <ul className="divide-y divide-gray-100">
        {bots?.map((b) => (
          <li key={b.event_id} className="py-2">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="min-w-0 flex-1 truncate font-medium">
                {b.title}
                {b.adhoc && <span className="ml-1 text-xs font-normal text-ink-sub">（URL）</span>}
              </span>
              <span className="text-xs text-ink-sub">{fmtDateTime(b.joined_at ?? b.join_at)}</span>
              <Badge tone={BOT_STATUS[b.status].tone}>{BOT_STATUS[b.status].label}</Badge>
              {b.transcript_status !== "none" && (
                <Badge tone={b.transcript_status === "failed" ? "red" : b.transcript_status === "done" ? "green" : "blue"}>
                  {TRANSCRIPT_STATUS[b.transcript_status]}
                </Badge>
              )}
              {b.transcript_status === "done" && (
                <Button size="sm" variant="ghost" onClick={() => setOpen(open === b.event_id ? null : b.event_id)}>
                  {open === b.event_id ? "閉じる" : `文字起こし（${b.utterance_count}）`}
                </Button>
              )}
              {(b.status === "in_call" || b.status === "waiting_room" || b.status === "joining" || b.status === "left") && (
                <Link to={`/meeting-live?id=${encodeURIComponent(b.event_id)}`} className="rounded-full px-3 py-1 text-xs font-bold text-line-ink hover:bg-line-soft">
                  出席を見る
                </Link>
              )}
              {ACTIVE.includes(b.status) && (
                <Button size="sm" variant="danger" onClick={() => leave(b)}>
                  退出させる
                </Button>
              )}
            </div>
            {(b.status === "failed" || b.status === "requested") && b.status_detail && <p className="mt-1 text-xs text-danger">{b.status_detail}</p>}
            {b.transcript_status === "failed" && b.transcript_detail && <p className="mt-1 text-xs text-danger">{b.transcript_detail}</p>}
            {open === b.event_id && (
              <div className="mt-2">
                <MeetingBotTranscript eventId={b.event_id} />
              </div>
            )}
          </li>
        ))}
      </ul>
    </Panel>
  );
}
