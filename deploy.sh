#!/bin/bash
# Deploy caia-slice on the stolution box. Run from the caia-slice app dir.
# Secrets are resolved ON-BOX at deploy time (never baked into the image,
# never pasted into agent prompts — [[all-credentials-in-vault]]):
#   GITHUB_TOKEN        <- origin remote URL of ~/stolution
#   BROWSERLESS token   <- stolution-browserless container env
#   LiteLLM master key  <- k8s secret litellm-provider-keys (ESO <- Vault
#                          secret/stolution/prod/litellm), namespace stolution-ai
#   Atlassian creds     <- ~/.config/caia/atlassian.env (Vault-sourced)
set -euo pipefail

cd "$(dirname "$0")"

VERSION="${CAIA_SLICE_VERSION:-0.5.0-stol-6989}"

GH_TOKEN=$(cd ~/stolution && git remote get-url origin | sed -E 's#https://[^:]+:([^@]+)@.*#\1#')
BL_TOKEN=$(docker inspect stolution-browserless --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^TOKEN=' | cut -d= -f2)
LITELLM_KEY=$(kubectl get secret litellm-provider-keys -n stolution-ai -o jsonpath='{.data.master_key}' | base64 -d)
LITELLM_IP=$(kubectl get svc litellm -n stolution-ai -o jsonpath='{.spec.clusterIP}')

docker build -t "stolution-caia-slice:${VERSION}" -t stolution-caia-slice:latest .
docker rm -f stolution-caia-slice 2>/dev/null || true
mkdir -p ~/caia-slice-data
docker run -d --name stolution-caia-slice \
  --restart unless-stopped \
  --network host \
  -v ~/caia-slice-data:/data \
  --env-file ~/.config/caia/atlassian.env \
  -e GITHUB_TOKEN="$GH_TOKEN" \
  -e CAIA_BROWSERLESS_TOKEN="$BL_TOKEN" \
  -e CAIA_DEDUP_URL=http://127.0.0.1:8091 \
  -e CAIA_BROWSERLESS_URL=http://127.0.0.1:13000 \
  -e CAIA_DOD_GATE_URL=http://127.0.0.1:9108 \
  -e CAIA_EVIDENCE_STORE_URL=http://127.0.0.1:8085 \
  -e CAIA_DOD_GATE_ENABLE=true \
  -e CAIA_LITELLM_BASE_URL="http://${LITELLM_IP}:4000" \
  -e CAIA_LITELLM_API_KEY="$LITELLM_KEY" \
  -e CAIA_KAFKA_BOOTSTRAP=localhost:9094 \
  -e CAIA_REDIS_URL=redis://127.0.0.1:6379/3 \
  -e CAIA_TOKEN_TRACKER_URL=http://127.0.0.1:9109 \
  "stolution-caia-slice:${VERSION}"

sleep 3
curl -sf http://127.0.0.1:8099/healthz && echo " -- caia-slice ${VERSION} healthy"
