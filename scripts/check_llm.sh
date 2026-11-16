#!/usr/bin/env bash
# Check the CPU model inside the cluster: version, weights digest, a real timed generation.
# DeepSeek-R1 reasons even with think=false (all tokens go to "thinking"), so the portal
# and this check pre-fill an empty reasoning block: <think>\n\n</think>\n\n
set -euo pipefail
NS="${NS:-$(kubectl config view --minify -o jsonpath='{..namespace}')}"
NS="${NS:-default}"
kubectl -n "$NS" port-forward svc/llm-local 8081:8080 >/dev/null 2>&1 &
PF=$!; trap 'kill $PF 2>/dev/null' EXIT; sleep 3

echo "== version / models"
curl -fsS http://127.0.0.1:8081/api/version; echo
curl -fsS http://127.0.0.1:8081/api/tags | python3 -c 'import json,sys; [print(" ", m["name"], m["details"]["parameter_size"], m["details"]["quantization_level"], m["digest"][:16]) for m in json.load(sys.stdin)["models"]]'

echo "== generation on CPU (/api/chat + empty reasoning block, as in the portal)"
time curl -fsS http://127.0.0.1:8081/api/chat -H 'Content-Type: application/json' -d '{
  "model":"line-local","stream":false,
  "options":{"num_predict":64,"num_ctx":2048,"num_thread":2,"temperature":0.2},
  "messages":[{"role":"user","content":"Ответь одним предложением: что такое Kubernetes?"},
              {"role":"assistant","content":"<think>\n\n</think>\n\n"}]}' \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("answer:", d["message"]["content"].strip()); print("tokens:", d.get("eval_count"), "| generation s:", round(d.get("eval_duration",0)/1e9,1), "| tokens/s:", round(d.get("eval_count",0)/max(d.get("eval_duration",1)/1e9,1e-9),1))'
