// 設定「会議ボット」（docs/meeting-bot-design.md §10.1）
import { useEffect, useState } from "react";
import { Button, Field, Panel } from "./ui";

export type MeetingBotSetting = {
  enabled: boolean;
  provider: string;
  bot_name: string;
  event_types: string[];
  join_lead_minutes: number;
  max_minutes: number;
  waiting_room_minutes: number;
  leave_after_alone_minutes: number;
  create_options: Record<string, unknown>;
  transcribe: boolean;
  transcript_language: string;
  recording_retention_hours: number;
  transcript_retention_days: number;
  quorum_event_types: string[];
  quorum_roles: string[];
  quorum_numerator: number;
  quorum_denominator: number;
  absence_grace_seconds: number;
  agenda_warn_minutes: number;
  agenda_proposal_minutes: number;
  agenda_opening: AgendaPreset[];
  agenda_closing: AgendaPreset[];
};
type AgendaPreset = { title: string; minutes: number };

/** 「題名 分」を1行に1つ（例「開会 5」）。分が無ければ5分 */
const fmtPresets = (list: AgendaPreset[]) => list.map((p) => `${p.title} ${p.minutes}`).join("\n");
function parsePresets(text: string): AgendaPreset[] {
  return text
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean)
    .map((line) => {
      const m = line.match(/^(.*?)[\s\u3000]+(\d+)\s*分?$/);
      return m ? { title: m[1].trim(), minutes: Number(m[2]) } : { title: line, minutes: 5 };
    });
}

const TYPES = ["理事会", "五役会", "委員会", "例会", "総会"];
/** 「理事」として数えるかを選ぶ役職（会員の役職・委員会の役職） */
const ROLES = ["理事長", "副理事長", "専務理事", "常務理事", "委員長", "室長", "副委員長", "監事", "直前理事長"];

export default function MeetingBotSettings({
  value,
  saving,
  onSave,
}: {
  value: MeetingBotSetting;
  saving: boolean;
  onSave: (v: MeetingBotSetting) => void;
}) {
  const [v, setV] = useState(value);
  const [openText, setOpenText] = useState(fmtPresets(value.agenda_opening));
  const [closeText, setCloseText] = useState(fmtPresets(value.agenda_closing));
  useEffect(() => {
    setV(value);
    setOpenText(fmtPresets(value.agenda_opening));
    setCloseText(fmtPresets(value.agenda_closing));
  }, [value]);
  const merged = { ...v, agenda_opening: parsePresets(openText), agenda_closing: parsePresets(closeText) };
  const dirty = JSON.stringify(merged) !== JSON.stringify(value);
  const presetsOk = [...merged.agenda_opening, ...merged.agenda_closing].every((p) => p.minutes >= 1 && p.minutes <= 240);
  const valid =
    v.bot_name.trim() !== "" && v.max_minutes >= 30 && v.join_lead_minutes >= 0 && v.waiting_room_minutes >= 1 && v.recording_retention_hours >= 1 && v.transcript_retention_days >= 0 &&
    v.quorum_roles.length > 0 && v.quorum_denominator >= 1 && v.quorum_numerator >= 1 && v.quorum_numerator <= v.quorum_denominator && v.absence_grace_seconds >= 0 &&
    v.agenda_warn_minutes >= 0 && v.agenda_proposal_minutes >= 1 && v.agenda_proposal_minutes <= 240 && presetsOk;
  const toggle = (list: string[], x: string, on: boolean) => (on ? [...list, x] : list.filter((y) => y !== x));

  return (
    <Panel title="会議ボット（AI の記録・定足数と時間の見張り）">
      <p className="mb-3 text-xs leading-relaxed text-ink-sub">
        Meet の会議に AI の記録ボットを入れ、出席を見張り、会議の後に発言者付きの文字起こしを作ります。会議には何も話しません。知らせは専務の LINE
        に届きます。使うには、業者の API キーと Webhook の準備が必要です（下の「会議ボットの状態」で確かめられます）。
      </p>
      <label className="mb-3 flex items-center gap-2 text-sm">
        <input type="checkbox" checked={v.enabled} onChange={(e) => setV({ ...v, enabled: e.target.checked })} />
        会議ボットを使う
      </label>
      <div className={`grid gap-4 md:grid-cols-2 ${v.enabled ? "" : "opacity-40"}`}>
        <Field label="Meet に表示される名前" hint="AI だと分かる名前にしてください">
          <input className="w-full" value={v.bot_name} onChange={(e) => setV({ ...v, bot_name: e.target.value })} />
        </Field>
        <Field label="ボットを入れる会議" hint="会議ごとに、会議の画面で入れる・入れないを変えられます">
          <div className="flex flex-wrap gap-3 pt-1">
            {TYPES.map((t) => (
              <label key={t} className="flex items-center gap-1 text-sm">
                <input
                  type="checkbox"
                  checked={v.event_types.includes(t)}
                  onChange={(e) =>
                    setV({ ...v, event_types: e.target.checked ? [...v.event_types, t] : v.event_types.filter((x) => x !== t) })
                  }
                />
                {t}
              </label>
            ))}
          </div>
        </Field>
        <div className="flex flex-wrap gap-4">
          <Field label="開始の何分前に入るか">
            <input type="number" min={0} className="num w-20" value={v.join_lead_minutes} onChange={(e) => setV({ ...v, join_lead_minutes: Number(e.target.value) })} />
          </Field>
          <Field label="待合室で待つ上限（分）">
            <input type="number" min={1} className="num w-20" value={v.waiting_room_minutes} onChange={(e) => setV({ ...v, waiting_room_minutes: Number(e.target.value) })} />
          </Field>
        </div>
        <div className="flex flex-wrap gap-4">
          <Field label="1回の上限（分）" hint="費用の上限。超えたら退出します">
            <input type="number" min={30} className="num w-24" value={v.max_minutes} onChange={(e) => setV({ ...v, max_minutes: Number(e.target.value) })} />
          </Field>
          <Field label="全員が抜けてから退出（分）">
            <input type="number" min={1} className="num w-20" value={v.leave_after_alone_minutes} onChange={(e) => setV({ ...v, leave_after_alone_minutes: Number(e.target.value) })} />
          </Field>
        </div>
        <Field label="文字起こし" hint="会議の後に業者（Recall.ai）が作ります。1時間 0.15ドル">
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <label className="flex items-center gap-1 text-sm">
              <input type="checkbox" checked={v.transcribe} onChange={(e) => setV({ ...v, transcribe: e.target.checked })} />
              会議の後に文字起こしを作る
            </label>
            <select value={v.transcript_language} disabled={!v.transcribe} onChange={(e) => setV({ ...v, transcript_language: e.target.value })}>
              <option value="ja">日本語</option>
              <option value="auto">自動判定</option>
              <option value="en">英語</option>
            </select>
          </div>
        </Field>
        <Field label="業者に残す時間（時間）" hint="録音と文字起こしは、こちらに取り込んだ後この時間で業者から消えます">
          <input
            type="number"
            min={1}
            className="num w-24"
            value={v.recording_retention_hours}
            onChange={(e) => setV({ ...v, recording_retention_hours: Number(e.target.value) })}
          />
        </Field>
        <Field label="こちらに残す日数" hint="取り込んだ文字起こしを、取り込んだ日か議事録を最後に直した日の遅いほうから数えて消します。0 なら消しません">
          <input
            type="number"
            min={0}
            className="num w-24"
            value={v.transcript_retention_days}
            onChange={(e) => setV({ ...v, transcript_retention_days: Number(e.target.value) })}
          />
        </Field>
      </div>
      <h3 className={`mb-2 mt-5 border-t border-gray-100 pt-4 text-sm font-extrabold ${v.enabled ? "" : "opacity-40"}`}>定足数の見張り</h3>
      <div className={`grid gap-4 md:grid-cols-2 ${v.enabled ? "" : "opacity-40"}`}>
        <Field label="定足数を見張る会議" hint="会議に定足数の人数を入れてあれば、種類にかかわらず見張ります">
          <div className="flex flex-wrap gap-3 pt-1">
            {TYPES.map((t) => (
              <label key={t} className="flex items-center gap-1 text-sm">
                <input type="checkbox" checked={v.quorum_event_types.includes(t)} onChange={(e) => setV({ ...v, quorum_event_types: toggle(v.quorum_event_types, t, e.target.checked) })} />
                {t}
              </label>
            ))}
          </div>
        </Field>
        <Field label="議決に加わる理事として数える役職" hint="定款に合わせてください。監事・直前理事長は多くの LOM で数えません">
          <div className="flex flex-wrap gap-3 pt-1">
            {[...ROLES, ...v.quorum_roles.filter((r) => !ROLES.includes(r))].map((r) => (
              <label key={r} className="flex items-center gap-1 text-sm">
                <input type="checkbox" checked={v.quorum_roles.includes(r)} onChange={(e) => setV({ ...v, quorum_roles: toggle(v.quorum_roles, r, e.target.checked) })} />
                {r}
              </label>
            ))}
          </div>
        </Field>
        <Field label="定足数の割合" hint="会議に定足数の人数が無いとき、理事の人数にこの割合をかけて切り上げます">
          <div className="flex items-center gap-2 pt-1 text-sm">
            理事の
            <input type="number" min={1} className="num w-16" value={v.quorum_denominator} onChange={(e) => setV({ ...v, quorum_denominator: Number(e.target.value) })} />
            分の
            <input type="number" min={1} className="num w-16" value={v.quorum_numerator} onChange={(e) => setV({ ...v, quorum_numerator: Number(e.target.value) })} />
            以上
          </div>
        </Field>
        <Field label="退出とみなすまで（秒）" hint="回線の切断ですぐ戻る人を、この間は出席として数えます">
          <input type="number" min={0} className="num w-24" value={v.absence_grace_seconds} onChange={(e) => setV({ ...v, absence_grace_seconds: Number(e.target.value) })} />
        </Field>
      </div>
      <h3 className="mb-2 mt-5 border-t border-gray-100 pt-4 text-sm font-extrabold">時間の見張り（進行表）</h3>
      <p className="mb-3 text-xs leading-relaxed text-ink-sub">
        会議の「会議の進行」画面で進行表を保存すると、議題の持ち時間の残りと超過を専務の LINE に知らせます。会議ボットを使わない会議（会館だけ）でも使えます。
      </p>
      <div className="grid gap-4 md:grid-cols-2">
        <Field label="残り何分で知らせるか" hint="0 にすると、超過だけを知らせます">
          <input type="number" min={0} className="num w-24" value={v.agenda_warn_minutes} onChange={(e) => setV({ ...v, agenda_warn_minutes: Number(e.target.value) })} />
        </Field>
        <Field label="議案1件の持ち時間（分）" hint="議案台帳から進行表を下書きするときに使います">
          <input type="number" min={1} max={240} className="num w-24" value={v.agenda_proposal_minutes} onChange={(e) => setV({ ...v, agenda_proposal_minutes: Number(e.target.value) })} />
        </Field>
        <Field label="議案の前に置く議題" hint="1行に1つ「題名 分」（例「開会・理事長挨拶 5」）">
          <textarea rows={3} className="w-full text-sm" value={openText} onChange={(e) => setOpenText(e.target.value)} />
        </Field>
        <Field label="議案の後に置く議題" hint="1行に1つ「題名 分」（例「報告事項 10」「閉会 5」）">
          <textarea rows={3} className="w-full text-sm" value={closeText} onChange={(e) => setCloseText(e.target.value)} />
        </Field>
      </div>
      <div className="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-gray-100 pt-4">
        {!valid && (
          <span className="text-xs text-danger">
            名前を入れ、上限は30分以上、業者に残す時間は1時間以上、理事の役職は1つ以上、割合は1以下、持ち時間は1〜240分にしてください
          </span>
        )}
        {dirty && (
          <Button
            variant="ghost"
            onClick={() => {
              setV(value);
              setOpenText(fmtPresets(value.agenda_opening));
              setCloseText(fmtPresets(value.agenda_closing));
            }}
          >
            元に戻す
          </Button>
        )}
        <Button disabled={saving || !dirty || !valid} onClick={() => onSave(merged)}>保存</Button>
      </div>
    </Panel>
  );
}
