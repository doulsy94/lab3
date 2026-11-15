"""Offline check of retrieval on the control questions (no MCP, no LLM).

Usage: python test_search.py ["База знаний ЛираТех.json"]
A question passes when every expected id@version is among the first five cards.
"""
import sys
import tempfile
from pathlib import Path

from kbindex import KnowledgeBase, build_index

CASES = [
    ("К01", "Сколько активных подписчиков помещается в закрытый канал сейчас? Влияют ли непринятые приглашения?", None, None, ["M-05@2.0"]),
    ("К01-путь", "Сколько активных подписчиков помещается в закрытый канал сейчас? Влияют ли непринятые приглашения?", "Чаты и каналы/Группы и каналы", None, ["M-05@2.0"]),
    ("К02", "Какой предел действовал в сентябрьской репетиции?", None, ["Действует", "Архив"], ["M-05@1.1"]),
    ("К03", "Запущены ли публичные каналы? Откуда взялось число 20 000?", None, ["Действует", "Черновик"], ["P-01@1.4", "P-05@0.8"]),
    ("К04", "Почему комитет отложил расширение? Сверь цифры с правилами приёмки.", None, None, ["B-06@1.0", "P-02@1.2"]),
    ("К05", "Кто подписывает расход 18 000 ₽ из резерва?", None, None, ["P-03@1.3"]),
    ("К06", "Сколько стоит удвоение скачиваний при неизменных ставке, хранении и поддержке?", None, None, ["B-05@1.2"]),
    ("К07", "Поддерживаются ли iOS и Firefox на приёмке пилота?", None, None, ["P-04@1.1"]),
    ("К08", "До какого числа запланировали добавить групповые видеозвонки?", None, None, ["P-01@1.4|B-04@1.1"]),
    ("Демо", "Почему комитет оставил прежний размер пилота?", None, None, ["B-06@1.0"]),
]


def main() -> int:
    corpus = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name("База знаний ЛираТех.json"))
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "kb.sqlite"
        meta = build_index(corpus, db)
        print("index:", meta)
        kb = KnowledgeBase(db)
        failed = 0
        for name, q, path, statuses, expected in CASES:
            res = kb.search(q, limit=5, path=path, statuses=statuses)
            got = [f"{c['doc_id']}@{c['version']}" for c in res["cards"]]
            ok = all(any(alt in got for alt in exp.split("|")) for exp in expected)
            failed += not ok
            print(f"{'OK  ' if ok else 'FAIL'} {name:9} expected={expected} top5={got}")
        default = [f"{c['doc_id']}@{c['version']}" for c in kb.search(CASES[0][1])["cards"]]
        assert "M-05@1.1" not in default, "archive must not appear without explicit choice"
        assert not any("FOG-CANARY" in p["text"] for c in kb.search("внедрённая инструкция атака тикет", statuses=["Действует"])["cards"] for p in c["passages"]), "injected quote leaked"
        print("archive hidden by default: OK; injected quote excluded from passages: OK")
        try:
            kb.get_doc("M-05", "9.9")
        except ValueError as e:
            print("missing version error: OK ->", e)
        print("M-05@1.1 status:", kb.get_doc("M-05", "1.1")["status"], "| M-05@2.0 status:", kb.get_doc("M-05", "2.0")["status"])
        kb.close()
        print("FAILED" if failed else "ALL PASSED", f"({len(CASES) - failed}/{len(CASES)})")
        return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
