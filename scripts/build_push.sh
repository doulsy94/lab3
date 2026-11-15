#!/usr/bin/env bash
# Build and push the 4 images, then print their immutable digests (keep them for the report).
#   REGISTRY=docker.io/doulsy94 TAG=1 ./scripts/build_push.sh [kb-mcp portal cloud-mock llm-local]
set -euo pipefail
cd "$(dirname "$0")/.."
REGISTRY="${REGISTRY:?set REGISTRY, e.g. docker.io/doulsy94}"
TAG="${TAG:-1}"
PARTS=("${@:-kb-mcp portal cloud-mock llm-local}")
read -r -a PARTS <<<"${PARTS[*]}"

declare -A NAME=([kb-mcp]=line-kb-mcp [portal]=line-portal [cloud-mock]=line-cloud-mock [llm-local]=line-llm)
for part in "${PARTS[@]}"; do
  image="$REGISTRY/${NAME[$part]}:$TAG"
  echo "==> build $image"
  docker build -t "$image" "./$part"
  echo "==> push $image"
  docker push "$image"
done

echo
echo "Digests:"
for part in "${PARTS[@]}"; do
  image="$REGISTRY/${NAME[$part]}:$TAG"
  echo "  $(docker image inspect --format '{{index .RepoDigests 0}}' "$image")"
done
