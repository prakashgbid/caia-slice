#!/bin/bash
# Deploy caia-slice on the stolution box. Run from ~/stolution/apps/caia-slice.
# Secrets are read on-box (never travel through agent prompts):
#   GITHUB_TOKEN  <- origin remote URL of ~/stolution
#   BROWSERLESS   <- stolution-browserless container env
set -euo pipefail

cd "$(dirname "$0")"

GH_TOKEN=$(cd ~/stolution && git remote get-url origin | sed -E 's#https://[^:]+:([^@]+)@.*#\1#')
BL_TOKEN=$(docker inspect stolution-browserless --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^TOKEN=' | cut -d= -f2)

docker build -t stolution-caia-slice:latest .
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
  stolution-caia-slice:latest

sleep 3
curl -sf http://127.0.0.1:8099/healthz && echo " -- caia-slice healthy"
