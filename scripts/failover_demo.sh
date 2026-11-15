#!/usr/bin/env bash
# Synthetic failure test on portal-test (its "cloud" is cloud-mock, with a fake key):
#   ok -> cloud | 429 -> local + pause | during pause -> local | after pause: one probe -> cloud
#   quota -> local | 503 -> local | timeout -> local | both models down -> search_only
# Output for the report: results/failover-<time>.log
set -uo pipefail
cd "$(dirname "$0")/.."
NS="${NS:-$(kubectl config view --minify -o jsonpath='{..namespace}')}"
NS="${NS:-default}"
K="kubectl -n $NS"
P=http://127.0.0.1:18080
M=http://127.0.0.1:18001
CLI="python3 scripts/portal_cli.py"
Q="Сколько активных подписчиков помещается в закрытый канал сейчас?"
mkdir -p results
LOG="results/failover-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee "$LOG") 2>&1

forward() {
  kill ${PF1:-} ${PF2:-} 2>/dev/null
  $K port-forward svc/portal-test 18080:8000 >/dev/null 2>&1 & PF1=$!
  $K port-forward svc/cloud-mock 18001:8000 >/dev/null 2>&1 & PF2=$!
  sleep 4
}
trap 'kill ${PF1:-} ${PF2:-} 2>/dev/null' EXIT
mode() { curl -fsS -X POST $M/admin/mode -H 'content-type: application/json' -d "$1" >/dev/null && echo "--- simulator mode: $1"; }
ask() { $CLI ask $P "$1" "$Q"; $CLI status $P; }

forward
echo "=== 1. normal: the cloud answers";                 mode '{"mode":"ok"}';                   ask t1-ok
echo "=== 2. 429 with Retry-After: 15";                  mode '{"mode":"429","retry_after":15}'; ask t2-429
echo "=== 3. during the pause: straight to CPU";         ask t3-paused
echo "=== 4. cloud restored; wait for the pause to end"; mode '{"mode":"ok"}'; sleep 16; $CLI status $P
echo "    one probe request goes to the cloud";          ask t4-probe
echo "    next request: normal cloud route";             ask t5-normal
echo "=== 5. quota exhausted (429 + insufficient_quota body)"; mode '{"mode":"quota","retry_after":15}'; ask t6-quota
sleep 16
echo "=== 6. provider 503";                              mode '{"mode":"503"}';                  ask t7-503
sleep 21
echo "=== 7. network timeout (simulator answers after 12 s, budget 8 s)"; mode '{"mode":"timeout","delay":12}'; ask t8-timeout
echo "=== 8. both models unavailable -> search_only"
$K set env deploy/portal-test LOCAL_BASE_URL=http://llm-local-missing:8080 >/dev/null
$K rollout status deploy/portal-test --timeout=90s >/dev/null; forward
mode '{"mode":"503"}'; ask t9-both-down
echo "=== restore"
$K set env deploy/portal-test LOCAL_BASE_URL=http://llm-local:8080 >/dev/null
$K rollout status deploy/portal-test --timeout=90s >/dev/null; forward
mode '{"mode":"ok"}'
echo "--- last request received by the simulator (synthetic data):"
curl -fsS $M/admin/last | python3 -c 'import json,sys; d=json.load(sys.stdin); b=d.get("body",{}); print("  auth header:", d.get("authorization_present"), "| model:", b.get("model"), "| stream:", b.get("stream"), "| messages:", len(b.get("messages",[])))'
echo "--- structured log lines of portal-test (no question texts, no tokens):"
$K logs deploy/portal-test --tail=200 | grep '"event": "ask"' | tail -5
echo "saved: $LOG"
