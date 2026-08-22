#!/bin/bash
# Deploy all 5 caia-slice replicas (CAIA-XXXX). Resolves secrets ONCE
# on-box, then drives deploy.sh per replica. Primary (port 8099) keeps its
# original container name for backward compat with existing /status probes.
#
# Port plan: 8099 (primary) + 8399,8400,8401,8402 (replicas 1-4).
# NOTE: 8100-8103 are already owned by agent-worker-0..3
# (127.0.0.1:8100-8103->8000/tcp) — do not reuse that range.
set -euo pipefail
cd "$(dirname "$0")"

VERSION="${CAIA_SLICE_VERSION:-0.7.0-replicas}"
PORTS=(8099 8399 8400 8401 8402)
NAMES=(stolution-caia-slice stolution-caia-slice-1 stolution-caia-slice-2 stolution-caia-slice-3 stolution-caia-slice-4)

if [ "${CAIA_SLICE_SKIP_BUILD:-0}" != "1" ]; then
  docker build -t "stolution-caia-slice:${VERSION}" -t stolution-caia-slice:latest .
fi

GH_TOKEN=$(cd ~/caia-platform && git remote get-url origin | sed -E 's#https://[^:]+:([^@]+)@.*#\1#')
BL_TOKEN=$(docker inspect stolution-browserless --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^TOKEN=' | cut -d= -f2)
LITELLM_KEY=$(kubectl get secret litellm-provider-keys -n stolution-ai -o jsonpath='{.data.master_key}' | base64 -d)
LITELLM_IP=$(kubectl get svc litellm -n stolution-ai -o jsonpath='{.spec.clusterIP}')

for idx in 0 1 2 3 4; do
  CAIA_SLICE_VERSION="$VERSION" \
  CAIA_SLICE_SKIP_BUILD=1 \
  CAIA_SLICE_NAME="${NAMES[$idx]}" \
  CAIA_SLICE_PORT="${PORTS[$idx]}" \
  CAIA_SLICE_DATA_DIR="$HOME/caia-slice-data$([ "$idx" != "0" ] && echo "-$idx")" \
  CAIA_SLICE_GH_TOKEN="$GH_TOKEN" \
  CAIA_SLICE_BL_TOKEN="$BL_TOKEN" \
  CAIA_SLICE_LITELLM_KEY="$LITELLM_KEY" \
  CAIA_SLICE_LITELLM_IP="$LITELLM_IP" \
  ./deploy.sh
done
