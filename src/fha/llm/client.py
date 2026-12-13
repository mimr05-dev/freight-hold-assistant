"""
This is the only door to the model. Every call goes through here, so every call is masked, limited, cached and traced.

1. firewall   : the data put into the prompt is checked again; if masking would change anything the call is refused
2. cache      : an identical masked prompt reuses the stored answer
3. call       : LangChain ChatOpenAI with_structured_output (strict JSON schema), timeouts, retries with backoff,
                a fallback model, a concurrency limit and a circuit breaker
4. validate   : the answer is checked again with pydantic before it is used
5. trace      : one JSON line per call with the prompt version, model, tokens, latency and the masked text
Embeddings use LangChain OpenAIEmbeddings with the same firewall and cache.

masked data -> firewall -> cache -> ChatOpenAI -> pydantic check -> trace
"""
import hashlib
import json
import threading
import time
import uuid
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from .. import db
from ..config import ROOT, get_settings
from ..privacy.gateway import get_gateway


class LLMUnavailable(Exception):
    pass


class PIIBlocked(Exception):
    pass


def load_prompt(name:str):
    """Reads prompts/<name>.md. The first line is 'version: <id>'."""
    text = (ROOT / "prompts" / f"{name}.md").read_text(encoding="utf-8")
    first, _, body = text.partition("\n")
    version = first.split(":", 1)[1].strip() if first.lower().startswith("version:") else name
    return version, body.strip()


class _Breaker:
    def __init__(self):
        self.failures = 0
        self.open_until = 0.0
        self.lock = threading.Lock()

    def allow(self):
        return time.time() >= self.open_until

    def ok(self):
        with self.lock:
            self.failures = 0

    def fail(self):
        settings = get_settings()
        with self.lock:
            self.failures += 1
            if self.failures >= settings.llm_breaker_failures:
                self.open_until = time.time() + settings.llm_breaker_cooldown_s
                self.failures = 0


_breaker = _Breaker()
_sem = None
_chat_models = {}
_embeddings = None
_trace_lock = threading.Lock()


# ---------- helpers ----------
def _semaphore():
    global _sem
    if _sem is None:
        _sem = threading.BoundedSemaphore(get_settings().llm_max_concurrency)
    return _sem


def _settings_for_openai():
    """Key, address and timeout shared by the chat model and the embeddings"""
    settings = get_settings()
    options = {"api_key": settings.openai_api_key, "timeout": settings.llm_timeout_s, "max_retries": 0}
    if settings.openai_base_url:
        options["base_url"] = settings.openai_base_url
    return options


def _chat_model(model:str, max_tokens:int):
    """One LangChain ChatOpenAI per model and token limit"""
    key = (model, max_tokens)
    if key not in _chat_models:
        from langchain_openai import ChatOpenAI
        settings = get_settings()
        options = _settings_for_openai()
        options["max_completion_tokens"] = max_tokens
        if settings.llm_reasoning_effort:
            options["reasoning_effort"] = settings.llm_reasoning_effort
        _chat_models[key] = ChatOpenAI(model=model, **options)
    return _chat_models[key]


def _embedder():
    global _embeddings
    if _embeddings is None:
        from langchain_openai import OpenAIEmbeddings
        _embeddings = OpenAIEmbeddings(model=get_settings().embed_model, check_embedding_ctx_length=False,
                                       **_settings_for_openai())
    return _embeddings


def trace(record:dict):
    settings = get_settings()
    path = Path(settings.log_dir) / "llm_trace.jsonl"
    record.setdefault("ts", db.now_iso())
    with _trace_lock, path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record, ensure_ascii=False) + "\n")


def firewall(text:str):
    """Refuses to send text that still contains personal data the gateway can recognise."""
    masked = get_gateway().mask(text)
    leaked = {key: value for key, value in masked.found.items() if key not in ("ORG",)}
    if masked.text != text and leaked:
        trace({"event": "pii_blocked", "kinds": leaked})
        raise PIIBlocked(f"prompt still contained personal data: {sorted(leaked)}")


def available():
    return get_settings().llm_enabled and _breaker.allow()


def complete_json(prompt_name:str, variables:dict, schema:type[BaseModel], trace_id:str | None = None,
                  max_tokens:int = 3000):
    """Fills a prompt template, calls the model with a JSON schema and returns the validated object and call info."""
    settings = get_settings()
    version, template = load_prompt(prompt_name)
    system, _, user_t = template.partition("---USER---")
    user = user_t
    filled = []
    for k, v in variables.items():
        value = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
        filled.append(value)
        user = user.replace("{{" + k + "}}", value)
    system = system.strip()
    user = user.strip()
    # only the filled-in data is checked; the prompt text itself is ours and holds no personal data
    firewall("\n".join(filled))
    trace_id = trace_id or uuid.uuid4().hex[:12]
    if not settings.llm_enabled:
        raise LLMUnavailable("no model configured (LLM_PROVIDER=offline or no API key)")
    if not _breaker.allow():
        raise LLMUnavailable("model temporarily disabled after repeated failures (circuit breaker open)")
    key = "llm:" + hashlib.sha256(f"{settings.llm_model}|{version}|{system}|{user}".encode()).hexdigest()
    hit = db.one("SELECT value FROM cache WHERE key=?", (key,))
    if hit:
        info = json.loads(hit["value"])
        trace({"event": "llm_cache_hit", "trace_id": trace_id, "prompt": prompt_name, "prompt_version": version})
        return schema.model_validate(info["output"]), {**info["meta"], "cached": True}

    json_schema = {"name": schema.__name__, "schema": _strict(schema.model_json_schema()), "strict": True}
    models = [settings.llm_model] + ([settings.llm_fallback_model] if settings.llm_fallback_model and settings.llm_fallback_model != settings.llm_model else [])
    last_err = None
    for model in models:
        for attempt in range(settings.llm_max_retries + 1):
            started = time.time()
            try:
                with _semaphore():
                    content, usage = _call(model, system, user, json_schema, max_tokens)
                obj = schema.model_validate_json(content)
                meta = {"trace_id": trace_id, "model": model, "prompt": prompt_name, "prompt_version": version,
                        "tokens_in": usage.get("input_tokens", 0), "tokens_out": usage.get("output_tokens", 0),
                        "latency_ms": int((time.time() - started) * 1000), "attempt": attempt + 1}
                trace({"event": "llm_call", **meta, "input": {"system": system, "user": user}, "output": json.loads(content)})
                db.get_conn().execute("INSERT OR REPLACE INTO cache(key,value,created_at) VALUES(?,?,?)",
                                      (key, json.dumps({"output": json.loads(content), "meta": meta}), db.now_iso()))
                _breaker.ok()
                return obj, meta
            except ValidationError as err:
                last_err = err
                trace({"event": "llm_invalid_output", "trace_id": trace_id, "model": model, "prompt_version": version,
                       "error": str(err)[:300]})
            except Exception as err:  # timeouts, rate limits, server errors
                last_err = err
                _breaker.fail()
                trace({"event": "llm_error", "trace_id": trace_id, "model": model, "prompt_version": version,
                       "error": type(err).__name__ + ": " + str(err)[:200]})
                time.sleep(min(8, 0.8 * (2 ** attempt)))
    raise LLMUnavailable(f"model call failed: {type(last_err).__name__}")


_json_mode_only: set = set()


def _call(model:str, system:str, user:str, json_schema:dict, max_tokens:int):
    """
    Calls the model through LangChain and returns the JSON text and the token usage.
    with_structured_output sends the strict JSON schema; a model that refuses strict schemas gets JSON mode
    with the schema written in the instructions.
    """
    chat = _chat_model(model, max_tokens)
    messages = [SystemMessage(system), HumanMessage(user)]
    if model not in _json_mode_only:
        try:
            schema = {"title": json_schema["name"], **json_schema["schema"]}
            structured = chat.with_structured_output(schema, method="json_schema", strict=True, include_raw=True)
            result = structured.invoke(messages)
            if result["parsing_error"] is not None or result["parsed"] is None:
                raise ValueError(f"structured output could not be parsed: {result['parsing_error']}")
            return json.dumps(result["parsed"], ensure_ascii=False), result["raw"].usage_metadata or {}
        except Exception as err:
            if "response_format" not in str(err) and "json_schema" not in str(err):
                raise
            _json_mode_only.add(model)
            trace({"event": "json_schema_unsupported", "model": model})
    instructions = system + "\n\nReturn only a JSON object that matches this JSON schema:\n" + json.dumps(json_schema["schema"])
    reply = chat.bind(response_format={"type": "json_object"}).invoke([SystemMessage(instructions), HumanMessage(user)])
    return reply.content or "", reply.usage_metadata or {}


def _strict(schema:dict):
    """OpenAI strict mode wants every object closed and every property required."""
    defs = schema.pop("$defs", {})

    def fix(node):
        if isinstance(node, dict):
            if "$ref" in node:
                ref = node.pop("$ref").split("/")[-1]
                node.update(fix(json.loads(json.dumps(defs[ref]))))
            if node.get("type") == "object" or "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}).keys())
            for key in ("title", "default"):
                node.pop(key, None)
            for value in list(node.values()):
                fix(value)
        elif isinstance(node, list):
            for value in node:
                fix(value)
        return node
    return fix(schema)


def embed(texts:list[str], purpose:str = "index"):
    """OpenAI embeddings for masked text, with the same firewall and a cache. Returns None when offline."""
    settings = get_settings()
    if not settings.embed_enabled:
        return None
    out: list = [None] * len(texts)
    todo = []
    for i, text in enumerate(texts):
        firewall(text)
        key = "emb:" + hashlib.sha256(f"{settings.embed_model}|{text}".encode()).hexdigest()
        hit = db.one("SELECT value FROM cache WHERE key=?", (key,))
        if hit:
            out[i] = json.loads(hit["value"])
        else:
            todo.append((i, text, key))
    for start in range(0, len(todo), 64):
        batch = todo[start:start + 64]
        started = time.time()
        for attempt in range(settings.llm_max_retries + 1):
            try:
                with _semaphore():
                    vectors = _embedder().embed_documents([text for _, text, _ in batch])
                break
            except Exception as err:
                trace({"event": "embed_error", "error": type(err).__name__})
                if attempt == settings.llm_max_retries:
                    raise LLMUnavailable("embedding call failed")
                time.sleep(1.5 * (attempt + 1))
        for (i, text, key), vector in zip(batch, vectors):
            out[i] = vector
            db.get_conn().execute("INSERT OR REPLACE INTO cache(key,value,created_at) VALUES(?,?,?)", (key, json.dumps(vector), db.now_iso()))
        # OpenAIEmbeddings does not return the token count, so it is estimated from the text length
        estimated_tokens = sum(len(text) for _, text, _ in batch) // 4
        trace({"event": "embed_call", "model": settings.embed_model, "purpose": purpose, "n": len(batch),
               "tokens_in": estimated_tokens, "latency_ms": int((time.time() - started) * 1000),
               # Index batches are the whole masked corpus; the index file itself is leak-tested, so only sizes are logged.
               "input": [t for _, t, _ in batch] if purpose != "index" else f"{len(batch)} masked chunks (see data/index)"})
    return out
