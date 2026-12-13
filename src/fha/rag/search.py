"""
This is where staff questions are answered from the procedures and closed cases, with document, section and page.

1. retrieve       : a LangChain retriever (HybridRetriever) over keyword, meaning or both (hybrid),
                    then a relevance check for "no match"
2. route sections : questions about documents, charges or what to tell the customer go to those sections first
3. answer         : the model answers from the retrieved text only (or an extract without the model)
4. validate       : every citation must be one of the retrieved chunks, or the statement is dropped
"""
import re

import numpy as np
from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever

from ..llm import client as llm
from ..llm.schemas import RagAnswer
from ..privacy.gateway import get_gateway
from .index import get_index, tokens

#CONSTANT CONFIG
PROC_THRESHOLD_OPENAI = 0.30
PROC_THRESHOLD_LOCAL = 0.10
NO_MATCH = "No matching procedure or case."
# Malay and shorthand terms customers and staff use, added to the query so English procedures are found.
GLOSSARY = {"kastam": "customs", "periksa": "examination inspect", "pemeriksaan": "examination", "bayar": "pay paid",
            "kontena": "container", "tahan": "held hold", "caj": "charges", "cukai": "duty tax", "lesen": "licence permit",
            "gudang": "warehouse consignee", "lori": "haulier trailer", "kapal": "vessel", "lewat": "late delay",
            "dokumen": "documents", "kenapa": "why", "siapa": "who", "tertinggal": "missed cut-off", "kosong": "empty",
            "pelepasan": "release", "duti": "duty", "perlu": "need", "buat": "do action", "pinda": "amend amendment",
            "salah": "wrong mismatch", "berat": "weight", "tinggi": "high", "ds": "demurrage", "dnd": "demurrage detention", "d&d": "demurrage detention",
            "d/o": "delivery order", "k1": "import declaration", "k2": "export declaration", "vgm": "verified gross mass"}


def expand(q:str):
    extra = [GLOSSARY[t] for t in re.findall(r"[a-z0-9&/]+", q.lower()) if t in GLOSSARY]
    return q + (" " + " ".join(extra) if extra else "")


# ---------- helpers ----------
def _url(chunk:dict, page:int):
    base = "/api/files/procedures/" if chunk["kind"] == "procedure" else "/api/files/cases/"
    return f"{base}{chunk['file']}#page={page}"


def citation(chunk:dict, clause:dict | None = None, case_section:str | None = None):
    if chunk["kind"] == "procedure":
        page = clause["page"] if clause else chunk["page"]
        sec = clause["no"].replace(".t", " (table)") if clause else chunk["section"]
        return {"id": f"{chunk['id']}:{clause['no']}" if clause else chunk["id"], "doc": f"{chunk['doc_code']} v{chunk['version']}",
                "title": chunk["title"], "section": sec, "section_title": chunk["section_title"], "page": page, "url": _url(chunk, page),
                "kind": "procedure"}
    section = chunk["sections"].get(case_section or "4") or {"page": 1, "title": "Case"}
    return {"id": f"{chunk['id']}:{case_section or '4'}", "doc": chunk["id"], "title": chunk["title"], "section": f"{case_section or '4'}. {section['title']}",
            "section_title": section["title"], "page": section["page"], "url": _url(chunk, section["page"]), "kind": "case", "flags": chunk.get("flags", [])}


def search(query:str, k:int = 5, kind:str | None = None, mode:str = "semantic"):
    """mode: semantic (vectors), keyword (BM25 only, the baseline) or hybrid."""
    idx = get_index()
    q = expand(get_gateway().mask_text(query, "search query"))
    n = len(idx.chunks)
    sem = np.zeros(n)
    openai_vectors = False
    if mode in ("semantic", "hybrid"):
        query_vec = idx.query_vector(q)
        openai_vectors = query_vec is not None and idx.meta["method"].startswith("openai")
        if query_vec is None:
            loc = idx.local.encode([chunk["text"] for chunk in idx.chunks])
            loc = loc / np.maximum(np.linalg.norm(loc, axis=1, keepdims=True), 1e-9)
            query_vec = idx.local.encode([q])[0]
            query_vec = query_vec / max(np.linalg.norm(query_vec), 1e-9)
            sem = loc @ query_vec
        else:
            sem = idx.vectors @ query_vec
    keyword_scores = np.array(idx.bm25.get_scores(tokens(q))) if mode in ("keyword", "hybrid") else np.zeros(n)
    if mode == "keyword":
        score = keyword_scores
    elif mode == "hybrid":
        # Reciprocal rank fusion of the two rankings.
        rs = np.argsort(-sem).argsort()
        rk = np.argsort(-keyword_scores).argsort()
        score = 1 / (60 + rs) + 1 / (60 + rk)
    else:
        score = sem
    order = np.argsort(-score)
    out = []
    for i in order:
        chunk = idx.chunks[i]
        if kind and chunk["kind"] != kind:
            continue
        overlap = len(set(tokens(q)) & set(tokens(chunk["text"])))
        out.append({"chunk": chunk, "score": float(score[i]), "semantic": float(sem[i]), "keyword": float(keyword_scores[i]),
                    "overlap": overlap, "openai_vectors": openai_vectors})
        if len(out) >= k:
            break
    return out


def threshold(openai_vectors:bool):
    """The similarity a hit needs; OpenAI and local vectors score on different scales"""
    return PROC_THRESHOLD_OPENAI if openai_vectors else PROC_THRESHOLD_LOCAL


def best_clauses(chunk:dict, q:str, n:int = 3):
    query_words = set(tokens(q))
    scored = sorted(chunk["clauses"], key=lambda clause: -len(query_words & set(tokens(clause["text"]))))
    return [clause for clause in scored[:n] if query_words & set(tokens(clause["text"]))] or chunk["clauses"][:n]


# Every procedure uses the same section titles, so the question's intent picks the section inside the best document.
SECTION_INTENTS = [  # most specific first; earlier rules rank their sections higher
    (r"disput|acknowledg", ("disputes",)),
    (r"escalat|supervisor|no reply", ("escalation",)),
    (r"waive|waiver|refund|promise", ("waivers", "what staff must not say")),
    (r"document|dokumen|paper|send us|need from|what do you need|checklist", ("documents required",)),
    (r"tell|say|inform|maklum|reply|explain to|communicat", ("what to tell",)),
    (r"free time|free days|rate|tier|tariff", ("free time", "daily rates", "port storage")),
    (r"who pays|pay|bayar|charge|cost|account|caj|responsib|storage", ("charges and responsibility", "who pays")),
    (r"what (should|do|must|happens)|what now|how (do|to|should)|handle|action|perlu buat|apa perlu|steps", ("actions",)),
]
RETRIEVAL_MODE = "hybrid"  # semantic vectors fused with BM25 (see docs/evaluation_results.md for the comparison)


class HybridRetriever(BaseRetriever):
    """
    LangChain retriever over the procedure and case index.
    Each Document carries the chunk text; its metadata keeps the chunk and the scores the relevance check needs.
    """
    k: int = 5
    kind: str | None = None
    mode: str = RETRIEVAL_MODE

    def _get_relevant_documents(self, query:str, *, run_manager:CallbackManagerForRetrieverRun):
        return [Document(page_content=hit["chunk"]["text"], metadata=hit) for hit in search(query, self.k, self.kind, self.mode)]


def retrieve(question:str, k_proc:int = 8, k_case:int = 3):
    proc_retriever = HybridRetriever(k=k_proc, kind="procedure")
    case_retriever = HybridRetriever(k=k_case, kind="case")
    procs = [document.metadata for document in proc_retriever.invoke(question)]
    cases = [document.metadata for document in case_retriever.invoke(question)]
    # the scale depends on the vectors actually used: local ones when the embedding API is not reachable
    openai_vectors = any(hit["openai_vectors"] for hit in procs + cases)
    thr = threshold(openai_vectors)
    strong = 0.5 if openai_vectors else 9.9

    def relevant(h):
        # Meaning must match, and either several words match or the model's similarity is very high.
        return h["semantic"] >= thr and (h["overlap"] >= 2 or h["semantic"] >= strong)
    procs = [h for h in procs if relevant(h)]
    cases = [h for h in cases if relevant(h)]
    return {"procedures": route_sections(question, procs), "cases": cases}


def _section_matches(chunk:dict, wanted:list):
    """True when the chunk is a procedure section whose title starts with one of the wanted titles"""
    if chunk["kind"] != "procedure":
        return False
    title = chunk["section_title"].lower()
    for start in wanted:
        if title.startswith(start):
            return True
    return False


def route_sections(question:str, procs:list[dict]):
    """Keeps the best one or two documents and adds the sections whose titles match what is asked."""
    if not procs:
        return procs
    index = get_index()
    expanded = expand(question.lower())

    # step 1 : which section titles the question asks for
    wanted = []
    for pattern, titles in SECTION_INTENTS:
        if re.search(pattern, expanded):
            wanted += titles
    question_words = set(tokens(expanded))

    # step 2 : score each document by meaning, words, and how well its own title matches the question
    doc_score = {}
    for hit in procs:
        chunk = hit["chunk"]
        title_words = set(tokens(chunk["title"]))
        title_match = len(title_words & question_words) / max(len(title_words), 1)
        score = hit["semantic"] + 0.03 * min(hit["keyword"], 10) + 0.6 * title_match
        doc_score[chunk["doc_code"]] = max(doc_score.get(chunk["doc_code"], 0), score)

    # step 3 : a document that has the kind of section asked for comes before one that does not
    def has_section(doc_code):
        for chunk in index.chunks:
            if chunk["doc_code"] == doc_code and _section_matches(chunk, wanted):
                return True
        return False
    docs = sorted(doc_score, key=lambda doc_code: (not has_section(doc_code), -doc_score[doc_code]))[:2]

    # step 4 : the matching sections first, in the order they were asked for, then the best other hit
    rank = {title: position for position, title in enumerate(wanted)}

    def section_rank(chunk):
        return min(rank[title] for title in wanted if chunk["section_title"].lower().startswith(title))
    out = []
    for doc_code in docs:
        routed = [chunk for chunk in index.chunks if chunk["doc_code"] == doc_code and _section_matches(chunk, wanted)]
        routed.sort(key=section_rank)
        for chunk in routed:
            out.append({"chunk": chunk, "score": 1.0, "semantic": 1.0, "keyword": 0.0, "overlap": 99, "routed": True})
        routed_ids = {chunk["id"] for chunk in routed}
        others = [hit for hit in procs if hit["chunk"]["doc_code"] == doc_code and hit["chunk"]["id"] not in routed_ids]
        out += others[:1]
    return out[:5]


def _excerpts(hits:dict):
    """Builds the numbered excerpts the model may cite, and a map from citation id to citation."""
    lines, cmap = [], {}
    for h in hits["procedures"]:
        chunk = h["chunk"]
        lines.append(f"[{chunk['doc_code']} v{chunk['version']} \"{chunk['title']}\", section {chunk['section']}. {chunk['section_title']}]")
        for clause in chunk["clauses"]:
            cid = f"{chunk['id']}:{clause['no']}"
            cmap[cid] = citation(chunk, clause)
            lines.append(f"  ({cid}) {clause['text']}")
    for h in hits["cases"]:
        chunk = h["chunk"]
        flag = f" FLAGS: {', '.join(chunk['flags'])}" if chunk.get("flags") else ""
        lines.append(f"[CLOSED CASE {chunk['id']} - history only, not a rule{flag}]")
        for no, section in sorted(chunk["sections"].items()):
            cid = f"{chunk['id']}:{no}"
            cmap[cid] = citation(chunk, case_section=no)
            lines.append(f"  ({cid}) {section['title']}: {section['text']}")
    return "\n".join(lines), cmap


def answer_question(question:str, trace_id:str | None = None):
    hits = retrieve(question)
    if not hits["procedures"] and not hits["cases"]:
        return {"no_match": True, "answer": NO_MATCH, "statements": [], "cases": [], "mode": "retrieval"}
    text, cmap = _excerpts(hits)
    masked_q = get_gateway().mask_text(question)
    try:
        ans, meta = llm.complete_json("rag_answer", {"question": masked_q, "excerpts": text}, RagAnswer, trace_id)
        result = validate_answer(ans, cmap)
        result["meta"] = meta
        if result["statements"] or result["no_match"]:
            return result
    except (llm.LLMUnavailable, llm.PIIBlocked) as err:
        fallback_reason = str(err)
    else:
        fallback_reason = "model answer had no valid citations"
    out = extractive_answer(question, hits)
    out["fallback_reason"] = fallback_reason
    return out


def validate_answer(ans:RagAnswer, cmap:dict):
    """Keeps only statements whose citations exist in what was retrieved; flags cases as history."""
    statements, dropped = [], 0
    for section in ans.statements:
        cites = [cmap[chunk] for chunk in section.citations if chunk in cmap]
        if not cites:
            dropped += 1
            continue
        statements.append({"text": section.text, "citations": cites})
    cases = []
    for cn in ans.similar_cases:
        key = next((k for k in cmap if k.startswith(cn.case_id + ":")), None)
        if not key:
            continue
        cit = cmap.get(f"{cn.case_id}:4") or cmap[key]
        flags = cit.get("flags", [])
        caution = cn.caution or ("Do not copy: this case records bad practice." if "bad_practice" in flags else
                                 "Incomplete record." if "incomplete" in flags else "")
        cases.append({"case_id": cn.case_id, "how_handled": cn.how_handled, "caution": caution, "citation": cit})
    no_match = ans.no_match or (not statements and not cases)
    return {"no_match": no_match, "answer": NO_MATCH if no_match else ans.summary, "statements": statements,
            "cases": cases, "dropped_statements": dropped, "mode": "model"}


def extractive_answer(question:str, hits:dict):
    """Used when the model is unavailable: quotes the best matching clauses with their citations."""
    statements = []
    for h in hits["procedures"][:2]:
        chunk = h["chunk"]
        for clause in (chunk["clauses"][:3] if h.get("routed") else best_clauses(chunk, question, 3)):
            statements.append({"text": clause["text"], "citations": [citation(chunk, clause)]})
    cases = []
    for h in hits["cases"][:3]:
        chunk = h["chunk"]
        s4 = chunk["sections"].get("4", {}).get("text", "")
        flags = chunk.get("flags", [])
        cases.append({"case_id": chunk["id"], "how_handled": s4[:240],
                      "caution": "Do not copy: this case records bad practice." if "bad_practice" in flags else
                                 ("Incomplete record." if "incomplete" in flags else ""),
                      "citation": citation(chunk, case_section="4")})
    first = hits["procedures"][0]["chunk"] if hits["procedures"] else None
    summary = (f"From {first['doc_code']} v{first['version']} ({first['title']}), section {first['section']}."
               if first else "Only closed cases matched; they show past handling, not rules.")
    return {"no_match": not statements and not cases, "answer": summary, "statements": statements, "cases": cases,
            "mode": "extractive (model unavailable)"}


def procedure_for(code:str, sections=("3", "4", "5", "6")):
    """All clauses of the given sections of one current procedure, with citations (used for draft replies)."""
    idx = get_index()
    out = []
    for chunk in idx.chunks:
        if chunk["kind"] == "procedure" and chunk["doc_code"] == code and chunk["section"] in sections:
            for clause in chunk["clauses"]:
                out.append({"text": clause["text"], "citation": citation(chunk, clause), "section_title": chunk["section_title"]})
    return out


def superseded_note(question:str):
    idx = get_index()
    for section in idx.superseded:
        if re.search(re.escape(section["doc_code"]), question, re.I):
            return f"{section['doc_code']} v{section['version']} is superseded; the current version is used."
    return None
