#!/bin/bash
# Deploy caia-slice on the stolution box. Run from the caia-slice app dir.
# Secrets are resolved ON-BOX at deploy time (never baked into the image,
# never pasted into agent prompts — [[all-credentials-in-vault]]):
#   GITHUB_TOKEN        <- origin remote URL of ~/caia-platform
#   BROWSERLESS token   <- stolution-browserless container env
#   LiteLLM master key  <- k8s secret litellm-provider-keys (ESO <- Vault
#                          secret/stolution/prod/litellm), namespace stolution-ai
#   Atlassian creds     <- ~/.config/caia/atlassian.env (Vault-sourced)
#
# CAIA-XXXX (2026-08-21): PORT-parameterized so the same script deploys any
# of the N caia-slice replicas (single-instance default preserved for
# backward compat). NAME/PORT/DATA_DIR default to the original single
# instance; deploy-replicas.sh drives this in a loop for the 5-replica set.
set -euo pipefail

cd "$(dirname "$0")"

VERSION="${CAIA_SLICE_VERSION:-0.7.0-replicas}"
NAME="${CAIA_SLICE_NAME:-stolution-caia-slice}"
PORT="${CAIA_SLICE_PORT:-8099}"
DATA_DIR="${CAIA_SLICE_DATA_DIR:-$HOME/caia-slice-data}"

GH_TOKEN="${CAIA_SLICE_GH_TOKEN:-$(cd ~/caia-platform && git remote get-url origin | sed -E 's#https://[^:]+:([^@]+)@.*#\1#')}"
BL_TOKEN="${CAIA_SLICE_BL_TOKEN:-$(docker inspect stolution-browserless --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^TOKEN=' | cut -d= -f2)}"
LITELLM_KEY="${CAIA_SLICE_LITELLM_KEY:-$(kubectl get secret litellm-provider-keys -n stolution-ai -o jsonpath='{.data.master_key}' | base64 -d)}"
LITELLM_IP="${CAIA_SLICE_LITELLM_IP:-$(kubectl get svc litellm -n stolution-ai -o jsonpath='{.spec.clusterIP}')}"

if [ "${CAIA_SLICE_SKIP_BUILD:-0}" != "1" ]; then
  docker build -t "stolution-caia-slice:${VERSION}" -t stolution-caia-slice:latest .
fi
docker rm -f "$NAME" 2>/dev/null || true
mkdir -p "$DATA_DIR"
docker run -d --name "$NAME" \
  --restart unless-stopped \
  --network host \
  -v "$DATA_DIR:/data" \
  --env-file ~/.config/caia/atlassian.env \
  -e PORT="$PORT" \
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
curl -sf "http://127.0.0.1:${PORT}/healthz" && echo " -- ${NAME} (${VERSION}) healthy on :${PORT}"
