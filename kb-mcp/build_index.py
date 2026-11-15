"""Validate the corpus and build the SQLite FTS5 index (atomic swap).

Usage: python build_index.py --corpus "База знаний ЛираТех.json" --db data/kb.sqlite
"""
import argparse
import json
from pathlib import Path

from kbindex import build_index


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", type=Path, default=Path("База знаний ЛираТех.json"))
    parser.add_argument("--db", type=Path, default=Path("data/kb.sqlite"))
    args = parser.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    meta = build_index(args.corpus, args.db)
    (args.db.parent / "corpus-digest.txt").write_text(meta["corpus_sha256"] + "\n")
    print(json.dumps(meta, ensure_ascii=False))


if __name__ == "__main__":
    main()
