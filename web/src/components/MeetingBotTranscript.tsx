// 会議ボットの文字起こし（docs/meeting-bot-design.md §6）。会議の後に業者が作り、こちらに取り込んだもの
import { useEffect, useState } from "react";
import { api } from "../api/client";
import { ErrorNote, Loading } from "./ui";

export type Utterance = { speaker: string; participant_id: string | null; start: number | null; end: number | null; text: string };
type Transcript = { transcript_id: string; language: string | null; utterances: Utterance[]; fetched_at: string };

function clock(sec: number | null): string {
  if (sec == null) return "";
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return `${h > 0 ? `${h}:` : ""}${String(m).padStart(h > 0 ? 2 : 1, "0")}:${String(r).padStart(2, "0")}`;
}

export default function MeetingBotTranscript({ eventId }: { eventId: string }) {
  const [data, setData] = useState<Transcript | null | undefined>(undefined);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api<{ transcript: Transcript | null }>(`/meeting-bot/bots/${encodeURIComponent(eventId)}`)
      .then((r) => setData(r.transcript))
      .catch((e) => setErr(e.message));
  }, [eventId]);

  if (err) return <ErrorNote>{err}</ErrorNote>;
  if (data === undefined) return <Loading />;
  if (data === null || data.utterances.length === 0) return <p className="text-sm text-ink-sub">発言はありませんでした。</p>;
  return (
    <ol className="max-h-96 space-y-2 overflow-y-auto rounded-md border border-gray-100 bg-gray-50 p-3 text-sm">
      {data.utterances.map((u, i) => (
        <li key={i} className="grid grid-cols-[auto_1fr] gap-x-3">
          <span className="whitespace-nowrap text-xs text-ink-sub tabular-nums">{clock(u.start)}</span>
          <div className="min-w-0">
            <span className="mr-2 font-medium">{u.speaker}</span>
            <span className="break-words">{u.text}</span>
          </div>
        </li>
      ))}
    </ol>
  );
}
