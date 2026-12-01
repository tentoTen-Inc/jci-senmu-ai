// 会議の「会議ボット」（docs/meeting-bot-design.md §3・§8.2）。段階1は聞くだけ。会議には何も出さない
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { Badge, Button, ErrorNote, Panel, fmtDateTime, useUi } from "./ui";

type Bot = {
  bot_id: string;
  status: "scheduled" | "joining" | "waiting_room" | "in_call" | "left" | "failed" | "cancelled";
  join_at: string;
  joined_at: string | null;
  left_at: string | null;
  status_detail: string | null;
};
type View = {
  setting_enabled: boolean;
  override: boolean | null;
  wanted: boolean;
  has_meet: boolean;
  bot: Bot | null;
};

const STATUS: Record<Bot["status"], { label: string; tone: "green" | "gray" | "red" | "amber" | "blue" }> = {
  scheduled: { label: "予約済み", tone: "blue" },
  joining: { label: "参加中（入室中）", tone: "blue" },
  waiting_room: { label: "待合室で承認待ち", tone: "amber" },
  in_call: { label: "会議に参加中", tone: "green" },
  left: { label: "退出しました", tone: "gray" },
  failed: { label: "入れませんでした", tone: "red" },
  cancelled: { label: "取り消しました", tone: "gray" },
};

export default function MeetingBotPanel({ eventId }: { eventId: string }) {
  const { confirm, toast } = useUi();
  const [view, setView] = useState<View | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api<View>(`/events/${eventId}/bot`).then(setView).catch((e) => setErr(e.message));
  }, [eventId]);
  useEffect(load, [load]);

  async function run(path: string, init: RequestInit, done: string) {
    setBusy(true);
    try {
      setView(await api<View>(`/events/${eventId}/bot${path}`, init));
      toast(done);
    } catch (e) {
      toast(`できませんでした（${(e as Error).message}）`, "error");
    } finally {
      setBusy(false);
    }
  }

  if (err) return <Panel title="会議ボット"><ErrorNote>{err}</ErrorNote></Panel>;
  if (!view || !view.setting_enabled || !view.has_meet) return null;
  const bot = view.bot;
  const active = bot && ["scheduled", "joining", "waiting_room", "in_call"].includes(bot.status);
  const choice = view.override === null ? "auto" : view.override ? "on" : "off";

  return (
    <Panel
      title="会議ボット"
      action={bot ? <Badge tone={STATUS[bot.status].tone}>{STATUS[bot.status].label}</Badge> : <Badge>{view.wanted ? "開始の2時間前に予約します" : "入れません"}</Badge>}
    >
      <p className="mb-3 text-xs leading-relaxed text-ink-sub">
        AI の記録ボットが Meet に入り、出席と定足数を見張ります。会議には何も話さず、知らせは専務の LINE に届きます。
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-sm">
          <span className="text-ink-sub">この会議に</span>
          <select
            value={choice}
            disabled={busy}
            onChange={(e) => {
              const v = e.target.value;
              run("", { method: "PUT", body: JSON.stringify({ enabled: v === "auto" ? null : v === "on" }) }, "保存しました");
            }}
          >
            <option value="auto">会議の種類に従う</option>
            <option value="on">入れる</option>
            <option value="off">入れない</option>
          </select>
        </label>
        <div className="ml-auto flex gap-2">
          {!active || bot?.status === "scheduled" ? (
            <Button size="sm" disabled={busy} onClick={() => run("/join", { method: "POST" }, "ボットを会議に向かわせました")}>
              いますぐ入れる
            </Button>
          ) : null}
          {active && (
            <Button
              size="sm"
              variant="danger"
              disabled={busy}
              onClick={async () => {
                if (await confirm({ title: "ボットを退出させますか", body: "予約中なら取り消します。会議の途中でも、すぐに退出します。", confirmLabel: "退出させる", danger: true }))
                  run("/leave", { method: "POST" }, "ボットを退出させました");
              }}
            >
              退出させる
            </Button>
          )}
        </div>
      </div>
      {bot && (
        <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-ink-sub">入る予定</dt>
          <dd>{fmtDateTime(bot.join_at)}</dd>
          {bot.joined_at && (<><dt className="text-ink-sub">参加</dt><dd>{fmtDateTime(bot.joined_at)}</dd></>)}
          {bot.left_at && (<><dt className="text-ink-sub">退出</dt><dd>{fmtDateTime(bot.left_at)}</dd></>)}
          {bot.status === "failed" && bot.status_detail && (<><dt className="text-ink-sub">理由</dt><dd className="text-danger">{bot.status_detail}</dd></>)}
        </dl>
      )}
    </Panel>
  );
}
