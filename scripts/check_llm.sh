#!/usr/bin/env bash
# Check the CPU model inside the cluster: readiness + a real generation (timed).
set -euo pipefail
NS="${NS:-$(kubectl config view --minify -o jsonpath='{..namespace}')}"
NS="${NS:-default}"
kubectl -n "$NS" port-forward svc/llm-local 8081:8080 >/dev/null 2>&1 &
PF=$!; trap 'kill $PF 2>/dev/null' EXIT; sleep 3

echo "== version / models"
curl -fsS http://127.0.0.1:8081/api/version; echo
curl -fsS http://127.0.0.1:8081/api/tags | python3 -c 'import json,sys; [print(" ", m["name"], m["details"]["parameter_size"], m["details"]["quantization_level"], m["digest"][:16]) for m in json.load(sys.stdin)["models"]]'

echo "== generation (Ollama /api/chat, think=false)"
time curl -fsS http://127.0.0.1:8081/api/chat -H 'Content-Type: application/json' -d '{
  "model":"line-local","stream":false,"think":false,
  "options":{"num_predict":32,"num_ctx":2048,"num_thread":2},
  "messages":[{"role":"user","content":"Ответь одним словом. Какого цвета снег?"}]}' \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("answer:", d["message"]["content"].strip()); print("eval tokens:", d.get("eval_count"), "| eval s:", round(d.get("eval_duration",0)/1e9,1))'

echo "== same through the OpenAI-compatible endpoint"
curl -fsS http://127.0.0.1:8081/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model":"line-local","stream":false,"max_tokens":32,
  "messages":[{"role":"user","content":"Ответь одним словом. Какого цвета снег?"}]}' \
  | python3 -c 'import json,sys; print("answer:", json.load(sys.stdin)["choices"][0]["message"]["content"].strip()[:200])'
