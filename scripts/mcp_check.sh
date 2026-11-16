#!/usr/bin/env bash
# Independent MCP client run inside the cluster (tools/list + tools/call against http://kb-mcp:8000/mcp).
# The service token is read from the Secret by the pod itself, it never appears on the command line.
set -euo pipefail
REGISTRY="${REGISTRY:?set REGISTRY}"; TAG="${TAG:-1}"
NS="${NS:-$(kubectl config view --minify -o jsonpath='{..namespace}')}"
NS="${NS:-default}"
IMAGE="$REGISTRY/line-kb-mcp:$TAG"
OVERRIDES=$(cat <<EOF
{"spec":{"automountServiceAccountToken":false,"containers":[{
  "name":"mcp-check","image":"$IMAGE","command":["python","check_mcp.py"],"resources":{"requests":{"cpu":"10m","memory":"32Mi"},"limits":{"cpu":"50m","memory":"128Mi"}},
  "env":[{"name":"MCP_URL","value":"http://kb-mcp:8000/mcp"},
         {"name":"MCP_TOKEN","valueFrom":{"secretKeyRef":{"name":"kb-mcp-token","key":"MCP_TOKEN"}}}]}]}}
EOF
)
kubectl -n "$NS" delete pod mcp-check --ignore-not-found >/dev/null
kubectl -n "$NS" run mcp-check --rm -i --restart=Never --quiet --image="$IMAGE" \
  --labels="role=portal,part-of=lab3" --overrides="$OVERRIDES"
