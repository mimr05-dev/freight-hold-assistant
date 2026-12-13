"""
This is where the search index is built over the current procedures and the closed cases.
Only masked text is indexed or embedded, and superseded versions are left out.

chunks -> keyword index (BM25) + vectors (OpenAI embeddings, or local vectors offline) -> saved to data/index
"""
import csv
import json
import pickle
import re
import threading
import time

import numpy as np
from rank_bm25 import BM25Okapi

from .. import db
from ..config import get_settings
from ..llm import client as llm
from ..privacy.gateway import get_gateway
from .chunker import case_chunk, procedure_chunks, register

_lock = threading.Lock()
_index = None
#CONSTANT CONFIG
TOKEN_RE = re.compile(r"[a-z0-9]+")
STOP = set("the a an of to and or for in on is are be by with this that it at as from what how do does i we you my our "
           "your can will was were which who when why there their they them any all not no".split())


def stem(t:str):
    # A light stemmer, so different endings of the same word still match
    for suf in ("ments", "ment", "ings", "ing", "ies", "ed", "es", "s"):
        if len(t) > len(suf) + 3 and t.endswith(suf):
            return t[: -len(suf)] + ("y" if suf == "ies" else "")
    return {"paid": "pay"}.get(t, t)


def tokens(text:str):
    return [stem(t) for t in TOKEN_RE.findall(text.lower()) if t not in STOP]


def index_dir():
    d = get_settings().data_dir / "index"
    d.mkdir(parents=True, exist_ok=True)
    return d


def all_chunks():
    settings = get_settings()
    gateway = get_gateway()
    current, superseded = [], []
    uploaded = {row["file"]: row for row in db.rows("SELECT * FROM procedure_files")}
    reg = register(settings.company_dir)
    for r in uploaded.values():
        # Procedure versions uploaded by an admin replace the register entry for that code.
        for x in reg:
            if x["doc_code"] == r["doc_code"] and x["status"] == "Current" and r["status"] == "Current":
                x["status"] = "Superseded"
        reg.append({"doc_code": r["doc_code"], "version": r["version"], "title": r["title"], "effective_date": r["effective_date"],
                    "status": r["status"], "file": r["file"], "uploaded": True})
    for meta in reg:
        path = (settings.data_dir / "procedures" / meta["file"]) if meta.get("uploaded") else (settings.company_dir / "procedures" / meta["file"])
        if not path.exists():
            continue
        for c in procedure_chunks(path, meta):
            c["text"] = gateway.mask_text(c["text"], "procedure")
            for clause in c["clauses"]:
                clause["text"] = gateway.mask_text(clause["text"], "procedure")
            c["uploaded"] = bool(meta.get("uploaded"))
            (current if meta["status"] == "Current" else superseded).append(c)
    with (settings.company_dir / "closed_cases" / "CASE_INDEX.csv").open(encoding="utf-8") as file:
        for row in csv.DictReader(file):
            p = settings.company_dir / "closed_cases" / row["file"]
            if p.exists():
                current.append(case_chunk(p, row, gateway))
    return current, superseded


class LocalVectors:
    """Offline fallback for embeddings: TF-IDF reduced with SVD (latent semantic analysis). No data leaves the PC."""
    def __init__(self, texts:list[str]):
        from sklearn.decomposition import TruncatedSVD
        from sklearn.feature_extraction.text import TfidfVectorizer
        self.vec = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1, stop_words="english")
        x = self.vec.fit_transform(texts)
        self.svd = TruncatedSVD(n_components=min(160, x.shape[1] - 1, x.shape[0] - 1), random_state=7)
        self.svd.fit(x)

    def encode(self, texts:list[str]):
        return self.svd.transform(self.vec.transform(texts))


# ---------- helpers ----------
def _norm(m:np.ndarray):
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1
    return m / n


def build_index():
    t0 = time.time()
    chunks, superseded = all_chunks()
    texts = [chunk["text"] for chunk in chunks]
    emb = None
    method = "local-lsa"
    try:
        emb = llm.embed(texts, purpose="index")
        if emb is not None:
            method = "openai:" + get_settings().embed_model
    except llm.LLMUnavailable:
        emb = None
    d = index_dir()
    local = LocalVectors(texts)
    with open(d / "local.pkl", "wb") as file:
        pickle.dump(local, file)
    vectors = np.array(emb, dtype=np.float32) if emb is not None else local.encode(texts).astype(np.float32)
    np.save(d / "vectors.npy", _norm(vectors))
    (d / "chunks.json").write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    (d / "superseded.json").write_text(json.dumps([{k: c[k] for k in ("id", "doc_code", "version", "file", "title")} for c in superseded]), encoding="utf-8")
    (d / "meta.json").write_text(json.dumps({"method": method, "built_at": db.now_iso(), "chunks": len(chunks)}), encoding="utf-8")
    reset_index()
    return {"chunks": len(chunks), "procedure_sections": sum(1 for chunk in chunks if chunk["kind"] == "procedure"),
            "cases": sum(1 for chunk in chunks if chunk["kind"] == "case"), "superseded_sections_excluded": len(superseded),
            "vectors": method, "seconds": round(time.time() - t0, 1)}


class Index:
    def __init__(self):
        d = index_dir()
        if not (d / "chunks.json").exists():
            raise RuntimeError("Search index not built. Run: python -m fha.cli index")
        self.chunks = json.loads((d / "chunks.json").read_text(encoding="utf-8"))
        self.vectors = np.load(d / "vectors.npy")
        self.meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        self.superseded = json.loads((d / "superseded.json").read_text(encoding="utf-8"))
        with open(d / "local.pkl", "rb") as file:
            self.local = pickle.load(file)
        self.bm25 = BM25Okapi([tokens(chunk["text"]) for chunk in self.chunks])
        self.by_id = {chunk["id"]: chunk for chunk in self.chunks}

    def query_vector(self, q:str):
        if self.meta["method"].startswith("openai"):
            try:
                v = llm.embed([q], purpose="query")
                if v is not None:
                    return _norm(np.array(v, dtype=np.float32))[0]
            except llm.LLMUnavailable:
                pass
            # The stored vectors are OpenAI vectors; without the API fall back to local vectors for all chunks.
            return None
        return _norm(self.local.encode([q]))[0]


def get_index():
    global _index
    with _lock:
        if _index is None:
            _index = Index()
        return _index


def reset_index():
    global _index
    with _lock:
        _index = None
