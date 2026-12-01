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
  quorum_event_types: string[];
  quorum_roles: string[];
  quorum_numerator: number;
  quorum_denominator: number;
  absence_grace_seconds: number;
};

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
  useEffect(() => setV(value), [value]);
  const dirty = JSON.stringify(v) !== JSON.stringify(value);
  const valid =
    v.bot_name.trim() !== "" && v.max_minutes >= 30 && v.join_lead_minutes >= 0 && v.waiting_room_minutes >= 1 && v.recording_retention_hours >= 1 &&
    v.quorum_roles.length > 0 && v.quorum_denominator >= 1 && v.quorum_numerator >= 1 && v.quorum_numerator <= v.quorum_denominator && v.absence_grace_seconds >= 0;
  const toggle = (list: string[], x: string, on: boolean) => (on ? [...list, x] : list.filter((y) => y !== x));

  return (
    <Panel title="会議ボット（AI の記録・定足数の見張り）">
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
      <div className="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-gray-100 pt-4">
        {!valid && <span className="text-xs text-danger">名前を入れ、上限は30分以上、業者に残す時間は1時間以上、理事の役職は1つ以上、割合は1以下にしてください</span>}
        {dirty && <Button variant="ghost" onClick={() => setV(value)}>元に戻す</Button>}
        <Button disabled={saving || !dirty || !valid} onClick={() => onSave(v)}>保存</Button>
      </div>
    </Panel>
  );
}
