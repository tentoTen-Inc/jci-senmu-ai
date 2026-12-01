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
};

const TYPES = ["理事会", "五役会", "委員会", "例会", "総会"];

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
  const valid = v.bot_name.trim() !== "" && v.max_minutes >= 30 && v.join_lead_minutes >= 0 && v.waiting_room_minutes >= 1;

  return (
    <Panel title="会議ボット（AI の記録・定足数の見張り）">
      <p className="mb-3 text-xs leading-relaxed text-ink-sub">
        Meet の会議に AI の記録ボットを入れ、出席と定足数を見張ります。会議には何も話しません。知らせは専務の LINE に届きます。
        使うには、業者の API キーと Webhook の準備が必要です。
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
      </div>
      <div className="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-gray-100 pt-4">
        {!valid && <span className="text-xs text-danger">名前を入れ、上限は30分以上にしてください</span>}
        {dirty && <Button variant="ghost" onClick={() => setV(value)}>元に戻す</Button>}
        <Button disabled={saving || !dirty || !valid} onClick={() => onSave(v)}>保存</Button>
      </div>
    </Panel>
  );
}
