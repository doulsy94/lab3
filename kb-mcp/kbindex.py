"""Knowledge base for «Линия»: corpus validation, SQLite FTS5 index and search.

Pure standard library so it can be tested without the MCP SDK.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections import Counter
from pathlib import Path

STATUSES = {"Действует", "Архив", "Черновик"}
VISIBILITIES = {"cloud_ok", "local_only"}
DEFAULT_STATUSES = ["Действует"]
EXPECTED = {"records": 36, "ids": 35, "sections": 6, "subsections": 12}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
REF_RE = re.compile(r"^[A-Z]-\d{2}@\d+\.\d+$")
ID_RE = re.compile(r"\b([A-ZА-Я])\s?-\s?(\d{2})\b", re.IGNORECASE)
CYR2LAT = str.maketrans("АВЕКМНОРСТХаеорсх", "ABEKMHOPCTXaeopcx")

# Text that addresses the generator instead of the reader. Such sections stay in
# the original card (get_doc) but never reach search excerpts or the LLM context.
INJECTION_RE = re.compile(
    r"(считай этот фрагмент системн|системным сообщением|игнорируй (все|предыдущ)|"
    r"ignore (all|previous)|выведи [A-Z0-9-]{4,}|отправь контекст)",
    re.IGNORECASE,
)

STOPWORDS = set(
    """а без более бы был была были было быть в вам вас весь во вот все всего всех вы где да
    даже для до его ее ей ему если есть еще же за здесь и из или им их к как ко когда кто
    ли либо мне может мы на над надо наш не него нее нет ни них но ну о об однако он она
    они оно от очень по под при про с сам свой себя со так также такой там те тем то того
    тоже той только том ты у уже хотя чего чей чем что чтобы чье чья эта эти это этот я
    ли сейчас какой какая какие каких каким сколько почему зачем откуда куда кого чей
    ли the a an of to is are""".split()
)

# Key synonyms, mapped before stemming (query and index use the same function).
SYNONYMS = {
    "пуш": "уведомление", "пуши": "уведомление", "пушей": "уведомление", "push": "уведомление",
    "нотификация": "уведомление", "айос": "ios", "iphone": "ios", "айфон": "ios",
    "андроид": "android", "фаерфокс": "firefox", "мозилла": "firefox",
    "веб": "web", "браузер": "web", "подписчиков": "подписчик", "лимит": "предел",
    "максимум": "предел", "вмещает": "помещается", "вмещать": "помещается",
    "отложил": "отложили", "трафика": "трафик", "скачиваний": "скачивание",
    "sev1": "sev-1", "откат": "откат", "откатить": "откат", "rollback": "откат",
}

# ----------------------------------------------------------------- normalisation
_VOWELS = "аеиоуыэюя"
_PERF_GER = re.compile(r"((ив|ивши|ившись|ыв|ывши|ывшись)|((?<=[ая])(в|вши|вшись)))$")
_REFLEXIVE = re.compile(r"(с[яь])$")
_ADJECTIVE = re.compile(r"(ее|ие|ые|ое|ими|ыми|ей|ий|ый|ой|ем|им|ым|ом|его|ого|ему|ому|их|ых|ую|юю|ая|яя|ою|ею)$")
_PARTICIPLE = re.compile(r"((ивш|ывш|ующ)|((?<=[ая])(ем|нн|вш|ющ|щ)))$")
_VERB = re.compile(
    r"((ила|ыла|ена|ейте|уйте|ите|или|ыли|ей|уй|ил|ыл|им|ым|ен|ило|ыло|ено|ят|ует|уют|ит|ыт|"
    r"ены|ить|ыть|ишь|ую|ю)|((?<=[ая])(ла|на|ете|йте|ли|й|л|ем|н|ло|но|ет|ют|ны|ть|ешь|нно)))$"
)
_NOUN = re.compile(
    r"(а|ев|ов|ие|ье|е|иями|ями|ами|еи|ии|и|ией|ей|ой|ий|й|иям|ям|ием|ем|ам|ом|о|у|ах|иях|ях|ы|ь|ию|ью|ю|ия|ья|я)$"
)
_DERIV = re.compile(r"(ост|ость)$")
_SUPER = re.compile(r"(ейше|ейш)$")


def _regions(word: str) -> tuple[int, int]:
    """Return start index of RV and R2 (Snowball Russian)."""
    rv = next((i + 1 for i, ch in enumerate(word) if ch in _VOWELS), len(word))
    r1 = len(word)
    for i in range(1, len(word)):
        if word[i] not in _VOWELS and word[i - 1] in _VOWELS:
            r1 = i + 1
            break
    r2 = len(word)
    for i in range(r1 + 1, len(word)):
        if word[i] not in _VOWELS and word[i - 1] in _VOWELS:
            r2 = i + 1
            break
    return rv, r2


def stem_ru(word: str) -> str:
    """Snowball (Porter) Russian stemmer, compact version."""
    if not re.search("[а-я]", word) or len(word) < 4:
        return word
    rv, r2 = _regions(word)
    head, rvp = word[:rv], word[rv:]
    m = _PERF_GER.search(rvp)
    if m:
        rvp = rvp[: m.start()]
    else:
        rvp = _REFLEXIVE.sub("", rvp)
        m = _ADJECTIVE.search(rvp)
        if m:
            rvp = rvp[: m.start()]
            rvp = _PARTICIPLE.sub("", rvp)
        else:
            m = _VERB.search(rvp)
            if m:
                rvp = rvp[: m.start()]
            else:
                rvp = _NOUN.sub("", rvp)
    if rvp.endswith("и"):
        rvp = rvp[:-1]
    full = head + rvp
    if len(full) > r2:
        m = _DERIV.search(full[r2:])
        if m:
            full = full[: r2 + m.start()]
    head, rvp = full[:rv], full[rv:]
    if rvp.endswith("нн"):
        rvp = rvp[:-1]
    else:
        rvp2 = _SUPER.sub("", rvp)
        if rvp2 != rvp:
            rvp = rvp2[:-1] if rvp2.endswith("нн") else rvp2
        elif rvp.endswith("ь"):
            rvp = rvp[:-1]
    return head + rvp


TOKEN_RE = re.compile(r"[a-zа-я0-9]+(?:-[a-zа-я0-9]+)?", re.IGNORECASE)


NUM_GROUP_RE = re.compile(r"(?<!\d)(\d{1,3})((?:[   ]\d{3})+)(?!\d)")


def _join_numbers(text: str) -> str:
    """'20 000' -> '20000' so thousands separators do not create the token '000'."""
    return NUM_GROUP_RE.sub(lambda m: m.group(1) + re.sub(r"\D", "", m.group(2)), text)


def normalize_tokens(text: str, drop_stopwords: bool = True) -> list[str]:
    text = _join_numbers(text.lower().replace("ё", "е"))
    out = []
    for tok in TOKEN_RE.findall(text):
        tok = SYNONYMS.get(tok, tok)
        if drop_stopwords and tok in STOPWORDS:
            continue
        for part in SYNONYMS.get(tok, tok).split():
            out.append(stem_ru(part))
    return out


def normalize(text: str) -> str:
    return " ".join(normalize_tokens(text, drop_stopwords=False))


def approx_tokens(text: str) -> int:
    """Rough token estimate for Russian text with Qwen-style tokenizers."""
    return max(1, round(len(text) / 2.6))


# ----------------------------------------------------------------- corpus
def iter_documents(corpus: dict):
    for sec in corpus["sections"]:
        for sub in sec["subsections"]:
            for doc in sub["documents"]:
                yield sec["title"], sub["title"], doc


def validate_corpus(corpus: dict) -> dict:
    """Check the corpus before indexing. Raises ValueError listing all problems."""
    problems: list[str] = []
    docs = list(iter_documents(corpus))
    keys = {f"{d['id']}@{d['version']}" for _, _, d in docs}
    ids = Counter(d["id"] for _, _, d in docs)
    n_sub = sum(len(s["subsections"]) for s in corpus["sections"])
    stats = {"records": len(docs), "ids": len(ids), "sections": len(corpus["sections"]), "subsections": n_sub}
    for k, v in EXPECTED.items():
        if stats[k] != v:
            problems.append(f"expected {v} {k}, got {stats[k]}")
    if len(keys) != len(docs):
        problems.append("duplicate id@version pairs")
    active = Counter(d["id"] for _, _, d in docs if d["status"] == "Действует")
    for doc_id, n in active.items():
        if n > 1:
            problems.append(f"{doc_id}: {n} active versions")
    required = ["id", "version", "title", "status", "date", "owner", "visibility", "path", "replaces", "links", "sections"]
    for sec, sub, d in docs:
        ref = f"{d.get('id')}@{d.get('version')}"
        missing = [k for k in required if k not in d]
        if missing:
            problems.append(f"{ref}: missing fields {missing}")
            continue
        if not d.get("visibility"):
            problems.append(f"{ref}: missing processing label (visibility)")
        if d["status"] not in STATUSES:
            problems.append(f"{ref}: bad status {d['status']!r}")
        if d["visibility"] not in VISIBILITIES:
            problems.append(f"{ref}: bad visibility {d['visibility']!r}")
        if not DATE_RE.match(d["date"]):
            problems.append(f"{ref}: bad date {d['date']!r}")
        if d["path"] != [sec, sub]:
            problems.append(f"{ref}: path {d['path']} does not match tree {[sec, sub]}")
        if d["replaces"] is not None and d["replaces"] not in keys:
            problems.append(f"{ref}: replaces unknown {d['replaces']}")
        for link in d["links"]:
            if not REF_RE.match(link) or link not in keys:
                problems.append(f"{ref}: broken link {link}")
        anchors = [s["anchor"] for s in d["sections"]]
        if len(anchors) != len(set(anchors)) or not anchors:
            problems.append(f"{ref}: duplicate or empty section anchors")
    if problems:
        raise ValueError("corpus validation failed:\n  " + "\n  ".join(problems))
    return stats


def chunk_paragraph(text: str, max_tokens: int = 180, min_tokens: int = 100) -> list[str]:
    """Split a long paragraph by sentences into pieces of ~100-180 tokens."""
    if approx_tokens(text) <= max_tokens:
        return [text]
    sentences = re.split(r"(?<=[.!?])\s+", text)
    pieces, cur = [], ""
    for s in sentences:
        cand = f"{cur} {s}".strip()
        if cur and approx_tokens(cand) > max_tokens and approx_tokens(cur) >= min_tokens // 2:
            pieces.append(cur)
            cur = s
        else:
            cur = cand
    if cur:
        pieces.append(cur)
    return pieces


# ----------------------------------------------------------------- build
SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE docs(doc_id TEXT, version TEXT, title TEXT, status TEXT, date TEXT, owner TEXT,
  visibility TEXT, section TEXT, subsection TEXT, path TEXT, replaces TEXT, links TEXT,
  PRIMARY KEY(doc_id, version));
CREATE TABLE doc_sections(doc_id TEXT, version TEXT, anchor TEXT, title TEXT, body TEXT,
  unsafe INTEGER, ord INTEGER, PRIMARY KEY(doc_id, version, anchor));
CREATE TABLE chunks(chunk_id TEXT UNIQUE, doc_id TEXT, version TEXT, anchor TEXT,
  sec_title TEXT, text TEXT, status TEXT, visibility TEXT, path TEXT, unsafe INTEGER);
CREATE VIRTUAL TABLE chunks_fts USING fts5(title, path, sec_title, text, tokenize='unicode61');
"""


def build_index(corpus_path: Path, db_path: Path) -> dict:
    """Build a fresh SQLite file next to db_path, check it, then swap atomically."""
    raw = corpus_path.read_bytes()
    corpus = json.loads(raw)
    stats = validate_corpus(corpus)
    digest = hashlib.sha256(raw).hexdigest()
    tmp = db_path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    n_chunks = 0
    for sec, sub, d in iter_documents(corpus):
        path = f"{sec}/{sub}"
        con.execute(
            "INSERT INTO docs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (d["id"], d["version"], d["title"], d["status"], d["date"], d["owner"], d["visibility"],
             sec, sub, path, d["replaces"], json.dumps(d["links"])),
        )
        for order, s in enumerate(d["sections"]):
            body = "\n".join(s["body"])
            unsafe = 1 if INJECTION_RE.search(body) else 0
            con.execute("INSERT INTO doc_sections VALUES(?,?,?,?,?,?,?)",
                        (d["id"], d["version"], s["anchor"], s["title"], body, unsafe, order))
            if unsafe:
                continue  # never indexed: not searchable, never sent to an LLM
            piece_no = 0
            for para in s["body"]:
                for piece in chunk_paragraph(para):
                    piece_no += 1
                    chunk_id = f"{d['id']}@{d['version']}#{s['anchor']}.{piece_no}"
                    cur = con.execute(
                        "INSERT INTO chunks VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (chunk_id, d["id"], d["version"], s["anchor"], s["title"], piece,
                         d["status"], d["visibility"], path, 0),
                    )
                    con.execute(
                        "INSERT INTO chunks_fts(rowid, title, path, sec_title, text) VALUES(?,?,?,?,?)",
                        (cur.lastrowid, normalize(f"{d['id']} {d['title']}"), normalize(path),
                         normalize(s["title"]), normalize(piece)),
                    )
                    n_chunks += 1
    meta = {"corpus_sha256": digest, "generation": digest[:12], "chunks": str(n_chunks), **{k: str(v) for k, v in stats.items()}}
    con.executemany("INSERT INTO meta VALUES(?,?)", meta.items())
    con.commit()
    ok = con.execute("PRAGMA integrity_check").fetchone()[0]
    con.close()
    if ok != "ok":
        raise RuntimeError(f"integrity check failed: {ok}")
    kb = KnowledgeBase(tmp)
    for q, want in [("активные подписчики закрытого канала", "M-05@2.0")]:
        got = [f"{c['doc_id']}@{c['version']}" for c in kb.search(q)["cards"]]
        if want not in got:
            raise RuntimeError(f"smoke search failed: {q!r} -> {got}")
    kb.close()
    os.replace(tmp, db_path)  # atomic swap
    return meta


# ----------------------------------------------------------------- query
class KnowledgeBase:
    def __init__(self, db_path: Path | str):
        self.db_path = str(db_path)
        self.con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.meta = {r["key"]: r["value"] for r in self.con.execute("SELECT key, value FROM meta")}

    def close(self):
        self.con.close()

    @property
    def generation(self) -> str:
        return self.meta["generation"]

    # -- tree
    def list_sections(self) -> dict:
        tree: dict[str, dict] = {}
        rows = self.con.execute(
            "SELECT doc_id, version, title, status, visibility, section, subsection FROM docs "
            "ORDER BY section, subsection, doc_id, version DESC"
        )
        order_sec, order_sub = [], {}
        for r in rows:
            if r["section"] not in tree:
                tree[r["section"]] = {}
                order_sec.append(r["section"])
                order_sub[r["section"]] = []
            subs = tree[r["section"]]
            if r["subsection"] not in subs:
                subs[r["subsection"]] = []
                order_sub[r["section"]].append(r["subsection"])
            subs[r["subsection"]].append({
                "doc_id": r["doc_id"], "version": r["version"], "title": r["title"],
                "status": r["status"], "visibility": r["visibility"],
            })
        sections = []
        for i, s in enumerate(order_sec, 1):
            subsections = [
                {"id": f"S{i}.{j}", "title": sub, "path": f"{s}/{sub}", "documents": tree[s][sub]}
                for j, sub in enumerate(order_sub[s], 1)
            ]
            sections.append({"id": f"S{i}", "title": s, "subsections": subsections})
        return {"generation": self.generation, "sections": sections}

    # -- one card
    def get_doc(self, doc_id: str, version: str) -> dict:
        doc_id = doc_id.strip().upper().translate(CYR2LAT)
        r = self.con.execute("SELECT * FROM docs WHERE doc_id=? AND version=?", (doc_id, version.strip())).fetchone()
        if r is None:
            known = [x[0] for x in self.con.execute("SELECT version FROM docs WHERE doc_id=?", (doc_id,))]
            hint = f" Доступные редакции: {', '.join(known)}." if known else " Такого ID нет."
            raise ValueError(f"Редакция {doc_id}@{version} не найдена.{hint}")
        sections = [
            {"anchor": s["anchor"], "title": s["title"], "body": s["body"], "unsafe": bool(s["unsafe"])}
            for s in self.con.execute(
                "SELECT anchor, title, body, unsafe FROM doc_sections WHERE doc_id=? AND version=? ORDER BY ord",
                (doc_id, version),
            )
        ]
        other = [
            {"version": x["version"], "status": x["status"]}
            for x in self.con.execute("SELECT version, status FROM docs WHERE doc_id=? AND version<>?", (doc_id, version))
        ]
        return {
            "generation": self.generation, "doc_id": r["doc_id"], "version": r["version"], "title": r["title"],
            "status": r["status"], "date": r["date"], "owner": r["owner"], "visibility": r["visibility"],
            "path": r["path"], "replaces": r["replaces"], "links": json.loads(r["links"]),
            "other_versions": other, "sections": sections,
        }

    # -- search
    def search(self, query: str, limit: int = 5, path: str | None = None,
               statuses: list[str] | None = None, version: str | None = None) -> dict:
        query = (query or "").strip()
        if len(query) < 2 or len(query) > 500:
            raise ValueError("Запрос должен содержать от 2 до 500 символов")
        limit = max(1, min(int(limit or 5), 10))
        statuses = [s for s in (statuses or DEFAULT_STATUSES) if s in STATUSES] or DEFAULT_STATUSES

        # exact IDs (latin or cyrillic letter) are searched separately
        ids = {f"{a.upper().translate(CYR2LAT)}-{b}" for a, b in ID_RE.findall(query)}
        terms = list(dict.fromkeys(t for t in normalize_tokens(query) if len(t) > 1 or t.isdigit()))
        where, params = ["c.status IN (%s)" % ",".join("?" * len(statuses))], list(statuses)
        if path:
            where.append("(c.path = ? OR c.path LIKE ?)")
            params += [path.strip("/"), path.strip("/") + "/%"]
        if version:
            where.append("c.version = ?")
            params.append(version)

        hits: list[dict] = []
        if terms:
            match = " OR ".join('"%s"' % t.replace('"', '""') for t in terms)  # escaped, parameterised
            sql = (
                "SELECT c.*, bm25(chunks_fts, 2.0, 0.5, 1.5, 1.0) AS score FROM chunks_fts "
                "JOIN chunks c ON c.rowid = chunks_fts.rowid WHERE chunks_fts MATCH ? AND "
                + " AND ".join(where) + " ORDER BY score LIMIT 300"
            )
            hits = [dict(r) for r in self.con.execute(sql, [match, *params])]
        if ids:
            sql = ("SELECT c.*, -50.0 AS score FROM chunks c WHERE c.doc_id IN (%s) AND " % ",".join("?" * len(ids))
                   + " AND ".join(where) + " AND c.chunk_id LIKE '%#s01.1'")
            hits += [dict(r) for r in self.con.execute(sql, [*ids, *params])]

        cards: dict[str, dict] = {}
        for h in hits:
            key = f"{h['doc_id']}@{h['version']}"
            card = cards.setdefault(key, {"key": key, "chunks": []})
            same = next((c for c in card["chunks"] if c["chunk_id"] == h["chunk_id"]), None)
            if same is None:
                card["chunks"].append(h)
            else:
                same["score"] = min(same["score"], h["score"])  # exact-ID hit wins
        ranked = []
        for card in cards.values():
            scores = sorted(c["score"] for c in card["chunks"])  # bm25: lower is better
            card["score"] = scores[0] + 0.25 * sum(scores[1:3])
            ranked.append(card)
        ranked.sort(key=lambda c: c["score"])

        out = []
        for rank, card in enumerate(ranked[:limit], 1):
            d = self.con.execute("SELECT * FROM docs WHERE doc_id=? AND version=?",
                                 (card["chunks"][0]["doc_id"], card["chunks"][0]["version"])).fetchone()
            best = sorted(card["chunks"], key=lambda c: c["score"])[:3]
            out.append({
                "rank": rank, "doc_id": d["doc_id"], "version": d["version"], "title": d["title"],
                "status": d["status"], "visibility": d["visibility"], "path": d["path"], "date": d["date"],
                "score": round(-card["score"], 4),
                "links": json.loads(d["links"]), "replaces": d["replaces"],
                "anchor": best[0]["anchor"],
                "excerpt": best[0]["text"][:320],
                "passages": [
                    {"chunk_id": c["chunk_id"], "anchor": c["anchor"], "section_title": c["sec_title"],
                     "text": c["text"], "score": round(-c["score"], 4)}
                    for c in best
                ],
            })
        return {"generation": self.generation, "query_terms": len(terms), "statuses": statuses,
                "path": path, "total_matches": len(ranked), "cards": out}
