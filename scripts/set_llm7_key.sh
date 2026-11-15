#!/usr/bin/env bash
# Store the llm7.io key in a Secret without echoing it, then restart the portal.
set -euo pipefail
NS="${NS:-$(kubectl config view --minify -o jsonpath='{..namespace}')}"
NS="${NS:-default}"
printf 'LLM7 token: '; IFS= read -rs LLM7_API_KEY; printf '\n'
[ -n "$LLM7_API_KEY" ] || { echo "empty token"; exit 1; }
printf '%s' "$LLM7_API_KEY" | kubectl -n "$NS" create secret generic llm7 \
  --from-file=LLM7_API_KEY=/dev/stdin --dry-run=client -o yaml | kubectl -n "$NS" apply --server-side -f -
unset LLM7_API_KEY
kubectl -n "$NS" rollout restart deploy/portal
kubectl -n "$NS" rollout status deploy/portal --timeout=120s
