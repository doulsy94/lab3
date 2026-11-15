"""Tiny CLI for the failover test (standard library only).

  python3 portal_cli.py ask    BASE_URL REQUEST_ID "question"
  python3 portal_cli.py status BASE_URL
"""
import json
import sys
import urllib.request


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.load(r)


def ask(base: str, rid: str, question: str) -> None:
    req = urllib.request.Request(f"{base}/api/ask", data=json.dumps({"question": question}).encode(),
                                 headers={"content-type": "application/json", "x-request-id": rid})
    with urllib.request.urlopen(req, timeout=120) as resp:
        r = json.load(resp)
    t = r["timings"]
    print(f"  [{r['request_id']}] route={r['route']:11} reason={r['route_reason']}")
    print(f"      trace={' -> '.join(r['trace'])}")
    print(f"      cloud {t['cloud_ms']} ms | cpu {t['local_ms']} ms | total {t['total_ms']} ms | calls {r['calls']}")
    print(f"      sources={[s['doc_id'] + '@' + s['version'] for s in r['sources']]}")
    print(f"      answer={r['answer'][:160]!r}")


def status(base: str) -> None:
    c = get(f"{base}/api/status")["cloud"]
    print(f"  cloud state={c['state']} reason={c['reason']} left={c['seconds_left']}s counters={c['counters']}")


if __name__ == "__main__":
    cmd, base = sys.argv[1], sys.argv[2].rstrip("/")
    if cmd == "ask":
        ask(base, sys.argv[3], sys.argv[4])
    else:
        status(base)
