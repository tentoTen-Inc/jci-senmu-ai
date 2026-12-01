#!/usr/bin/env bash
# 会議ボット（Recall.ai）の秘密の値を Secret Manager に置く（docs/meeting-bot-design.md §10.1）。
#
#   GCP_PROJECT_ID=<プロジェクト ID> ./scripts/setup_meeting_bot.sh
#
# 置くもの（値は画面に表示しない・ファイルにも残さない）:
#   meeting-bot-api-key         Recall の REST API キー（入力。Recall の管理画面の API Keys で作ったもの）
#   meeting-bot-webhook-secret  Recall のワークスペースの照合用の秘密 whsec_...（入力）
#   meeting-bot-webhook-token   リアルタイムの受け口の URL のトークン（このスクリプトが作る）
#
# Cloud Run の実行用サービスアカウントにプロジェクト全体の secretAccessor があれば、
# サービスの設定を変えなくても次の要求から読まれる（既に読んだインスタンスは入れ替わるまで古い値）。
# Recall のリージョンは環境変数 RECALL_REGION（既定 ap-northeast-1）。API キーと秘密は同じリージョンのもの。
set -euo pipefail

PROJECT="${GCP_PROJECT_ID:?GCP_PROJECT_ID を設定してください}"

exists() {
  gcloud secrets describe "$1" --project "${PROJECT}" >/dev/null 2>&1
}

# 標準入力の値を、無ければ作り・あれば新しい版として置く
put() {
  local name="$1"
  if exists "${name}"; then
    gcloud secrets versions add "${name}" --project "${PROJECT}" --data-file=- >/dev/null
  else
    gcloud secrets create "${name}" --project "${PROJECT}" --replication-policy=automatic \
      --data-file=- >/dev/null
  fi
  echo "  ${name}: 置きました"
}

ask_secret() {
  local name="$1" prompt="$2" prefix="${3:-}" value=""
  if exists "${name}"; then
    read -r -p "${name} は既にあります。新しい値に入れ替えますか？ [y/N] " yn
    [[ "${yn}" =~ ^[Yy]$ ]] || { echo "  ${name}: そのまま"; return; }
  fi
  read -r -s -p "${prompt}（入力は表示されません）: " value
  echo
  if [[ -z "${value}" ]]; then
    echo "  ${name}: 空なので飛ばしました" >&2
    return
  fi
  if [[ -n "${prefix}" && "${value}" != "${prefix}"* ]]; then
    echo "  ${name}: ${prefix} で始まる値ではありません。飛ばしました" >&2
    return
  fi
  printf '%s' "${value}" | put "${name}"
  value=""
}

echo "Recall の秘密の値を ${PROJECT} の Secret Manager に置きます。"
ask_secret meeting-bot-api-key "Recall の REST API キー"
ask_secret meeting-bot-webhook-secret "Recall のワークスペースの照合用の秘密（whsec_...）" "whsec_"

if exists meeting-bot-webhook-token; then
  echo "  meeting-bot-webhook-token: 既にあります（そのまま）"
else
  openssl rand -hex 24 | tr -d '\n' | put meeting-bot-webhook-token
fi

cat <<'EOF'

次の手:
  1. Recall の管理画面（同じリージョン）の Webhooks に、公開サービスの URL + /webhooks/meeting-bot/status を登録する
     （購読: bot.*、recording.done、recording.failed、transcript.done、transcript.failed）
  2. 管理画面「設定 › 会議ボット」で「会議ボットを使う」をオンにし、「会議ボットの状態」が「準備ができています」になるか確かめる
EOF
