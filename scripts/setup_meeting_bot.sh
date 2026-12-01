#!/usr/bin/env bash
# 会議ボット（Recall.ai）の秘密の値を Secret Manager に置く（docs/meeting-bot-design.md §10.1）。
#
#   GCP_PROJECT_ID=<プロジェクト ID> ./scripts/setup_meeting_bot.sh
#
# 置くもの（値は画面に表示しない・ファイルにも残さない）:
#   meeting-bot-api-key         Recall の REST API キー（入力。Recall の管理画面の API Keys で作ったもの）
#   meeting-bot-webhook-secret  Recall のワークスペースの照合用の秘密 whsec_...（入力）
#   meeting-bot-webhook-token   リアルタイムの受け口の URL のトークン（このスクリプトが作る）
# あわせて、管理サービス（jci-sed-admin）に公開サービスと同じ PUBLIC_BASE_URL を入れる。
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

# 管理サービスからもボットを入れる（いますぐ入れる・URL で入れる）ので、ボットに渡す
# リアルタイムの受け口の URL を作れるよう、公開サービスの PUBLIC_BASE_URL を管理サービスにも入れる
REGION="${GCP_REGION:-asia-northeast1}"
AGENT_SERVICE="${AGENT_SERVICE:-jci-sed-agent}"
ADMIN_SERVICE="${ADMIN_SERVICE:-jci-sed-admin}"
env_of() {
  gcloud run services describe "$1" --region "${REGION}" --project "${PROJECT}" \
    --format=json 2>/dev/null | python3 -c "
import json, sys
d = json.load(sys.stdin)
for e in d['spec']['template']['spec']['containers'][0].get('env', []):
    if e.get('name') == sys.argv[1]:
        print(e.get('value', ''))
" "$2"
}
AGENT_BASE="$(env_of "${AGENT_SERVICE}" PUBLIC_BASE_URL || true)"
ADMIN_BASE="$(env_of "${ADMIN_SERVICE}" PUBLIC_BASE_URL || true)"
if [[ -z "${AGENT_BASE}" ]]; then
  echo "  ${AGENT_SERVICE} に PUBLIC_BASE_URL がありません。公開サービスの URL を設定してから、もう一度実行してください" >&2
elif [[ "${ADMIN_BASE}" != "${AGENT_BASE}" ]]; then
  gcloud run services update "${ADMIN_SERVICE}" --region "${REGION}" --project "${PROJECT}" \
    --update-env-vars "PUBLIC_BASE_URL=${AGENT_BASE}" --quiet >/dev/null
  echo "  ${ADMIN_SERVICE}: PUBLIC_BASE_URL を公開サービスと同じにしました"
else
  echo "  ${ADMIN_SERVICE}: PUBLIC_BASE_URL は設定済み"
fi

cat <<'EOF'

次の手:
  1. Recall の管理画面（同じリージョン）の Webhooks に、公開サービスの URL + /webhooks/meeting-bot/status を登録する
     （購読: bot.*、recording.done、recording.failed、transcript.done、transcript.failed）
  2. 管理画面「設定 › 会議ボット」で「会議ボットを使う」をオンにし、「会議ボットの状態」が「準備ができています」になるか確かめる
EOF
