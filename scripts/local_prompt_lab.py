"""Compare prompt variants for the small CPU model on real control questions.

Usage (VM):
  kubectl port-forward svc/llm-local 28081:8080 &
  python3 scripts/local_prompt_lab.py http://portal.itmo-student-08.mlops.goctf.online http://127.0.0.1:28081
Standard library only. Passages come from the portal's /api/search (same index as RAG).
"""
import json
import sys
import time
import urllib.parse
import urllib.request

PORTAL, OLLAMA = (sys.argv[1].rstrip("/"), sys.argv[2].rstrip("/")) if len(sys.argv) > 2 else (
    "http://portal.itmo-student-08.mlops.goctf.online", "http://127.0.0.1:28081")
QUESTIONS = [
    ("К01", "Сколько активных подписчиков помещается в закрытый канал сейчас? Влияют ли непринятые приглашения?"),
    ("К04", "Почему комитет отложил расширение? Сверь цифры с правилами приёмки."),
    ("К06", "Сколько стоит удвоение скачиваний при неизменных ставке, хранении и поддержке?"),
    ("К07", "Поддерживаются ли iOS и Firefox на приёмке пилота?"),
]
NO_THINK = "<think>\n\n</think>\n\n"


def http(url, body=None, timeout=120):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def passages(q, n):
    res = http(f"{PORTAL}/api/search?" + urllib.parse.urlencode({"q": q, "limit": 5}))
    out = []
    for c in res["cards"]:
        for p in c["passages"][:1]:
            out.append(p["text"])
        if len(out) >= n:
            break
    return out


def current(q, ps):  # what the portal sends today
    blocks = "\n\n".join(f"[{i}] {t}" for i, t in enumerate(ps, 1))
    return [{"role": "system", "content": "Отвечай по-русски, коротко, только по материалам, ставь [номер] источника."},
            {"role": "user", "content": f"Материалы:\n\n{blocks}\n\nВопрос: {q}\nКороткий ответ со ссылками:"},
            {"role": "assistant", "content": NO_THINK}]


def compact(q, ps, prefix=""):
    src = "\n".join(f"[{i}] {t[:450]}" for i, t in enumerate(ps, 1))
    user = (f"Вопрос: {q}\n\nИсточники:\n{src}\n\n"
            "Ответь на вопрос одним-двумя предложениями по-русски, используя только факты из источников. "
            "После факта поставь номер источника, например [1]. Не переписывай источники целиком.\n\n"
            f"Вопрос: {q}")
    return [{"role": "system", "content": "Ты кратко отвечаешь по-русски."},
            {"role": "user", "content": user},
            {"role": "assistant", "content": NO_THINK + prefix}]


VARIANTS = {
    "A actuel (4 extraits)": lambda q: current(q, passages(q, 4)),
    "B compact (2 extraits)": lambda q: compact(q, passages(q, 2)),
    "C compact + «Ответ:»": lambda q: compact(q, passages(q, 2), "Ответ:"),
}

for qid, q in QUESTIONS:
    print(f"\n######## {qid}: {q}")
    for name, build in VARIANTS.items():
        msgs = build(q)
        t = time.time()
        d = http(f"{OLLAMA}/api/chat", {"model": "line-local", "stream": False, "messages": msgs,
                                         "options": {"num_ctx": 2048, "num_predict": 120, "num_thread": 2,
                                                     "temperature": 0.1, "repeat_penalty": 1.15}})
        ans = " ".join(d["message"]["content"].split())
        print(f"  [{name}] {time.time() - t:4.1f}s | {ans[:260]}")
