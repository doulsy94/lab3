#!/usr/bin/env bash
# Render manifests and apply them to the current kubectl context/namespace.
#   REGISTRY=docker.io/doulsy94 TAG=1 ./scripts/deploy.sh            # everything
#   REGISTRY=... TAG=1 ./scripts/deploy.sh llm-local kb-mcp           # selected parts
# Optional: NS=<namespace> (default: namespace of the current context)
set -euo pipefail
cd "$(dirname "$0")/.."
REGISTRY="${REGISTRY:?set REGISTRY, e.g. docker.io/doulsy94}"
TAG="${TAG:-1}"
NS="${NS:-$(kubectl config view --minify -o jsonpath='{..namespace}')}"
NS="${NS:-default}"
K="kubectl -n $NS"
PARTS=("$@")
[ ${#PARTS[@]} -eq 0 ] && PARTS=(llm-local kb-mcp portal cloud-mock portal-test networkpolicy httproute)

echo "namespace: $NS | registry: $REGISTRY | tag: $TAG"

# service token between portal and MCP (random, created once, never printed)
if ! $K get secret kb-mcp-token >/dev/null 2>&1; then
  printf '%s' "$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40)" \
    | $K create secret generic kb-mcp-token --from-file=MCP_TOKEN=/dev/stdin
  echo "created secret kb-mcp-token"
fi

mkdir -p build
for part in "${PARTS[@]}"; do
  sed -e "s|__REGISTRY__|$REGISTRY|g" -e "s|__TAG__|$TAG|g" "deploy/$part.yaml" > "build/$part.yaml"
  $K apply -f "build/$part.yaml"
done

for d in llm-local kb-mcp portal cloud-mock portal-test; do
  if printf '%s\n' "${PARTS[@]}" | grep -qx "$d"; then
    timeout_s=120; [ "$d" = llm-local ] && timeout_s=600
    $K rollout status "deploy/$d" --timeout="${timeout_s}s"
  fi
done
$K get pods,svc -l part-of=lab3
