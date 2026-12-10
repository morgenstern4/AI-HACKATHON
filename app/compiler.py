"""Turns a ruleset's English texts into compiled rules using free LLM APIs.

- All not-yet-known texts of a ruleset go to the model in ONE request (free tiers
  limit requests, so batching matters more than anything else).
- Providers form a chain (gemini-3.5-flash on keys 1, 2, 3, then gemini-3.5-flash-lite
  on keys 1, 2, 3, then Groq). A provider that
  errors, rate-limits (429) or returns an invalid rule hands the leftover texts to
  the next one, all within TOTAL_DEADLINE seconds. A 429 benches that provider
  for a while so later rulesets skip it straight away.
- Results are cached by exact text (in memory + a JSON file), so a text is only
  translated once per deployment. Texts still missing after the deadline are
  retried in the background so later nights with the same text get them.
"""
import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

import httpx

from .prompt import SYSTEM_PROMPT
from .validate import (AGE_BANDS, DECISIONS, ENTRY_MODES, RAILS, REASONS, SEGMENTS,
                       TYPE_CHECKS, VERDICTS)

# enum values the desk may say in plain words (so they need not appear in the text)
ENUM_WORDS = SEGMENTS | AGE_BANDS | RAILS | ENTRY_MODES | VERDICTS | set(TYPE_CHECKS)

log = logging.getLogger("compiler")

# local runs: read API keys from a git-ignored .env file (on the host they are real env vars)
_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
if _ENV_FILE.exists():
    for _line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"'))

TOTAL_DEADLINE = float(os.environ.get("TOTAL_DEADLINE", "6.5"))
CACHE_FILE = Path(os.environ.get("COMPILE_CACHE", Path(__file__).resolve().parent.parent / "compile_cache.json"))

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}

_cache = {}        # text -> compiled {"when","then","stop"}
_inflight = {}     # text -> asyncio.Future shared by every ruleset waiting on that text
_retrying = set()  # texts with a background retry running


def _load_cache():
    try:
        _cache.update(json.loads(CACHE_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass


def _save_cache():
    try:
        CACHE_FILE.write_text(json.dumps(_cache, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


_load_cache()


# ------------------------------------------------------------------ checking
def _fix_numbers(v):
    """Whole floats -> int (every number in a ruleset is a whole number)."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, list):
        return [_fix_numbers(x) for x in v]
    return v


def check_condition(c, depth=0):
    if not isinstance(c, dict) or depth > 12:
        raise ValueError("bad condition")
    if "all" in c or "any" in c:
        key = "all" if "all" in c else "any"
        if not isinstance(c[key], list):
            raise ValueError("all/any must be a list")
        return {key: [check_condition(x, depth + 1) for x in c[key]]}
    if "not" in c:
        return {"not": check_condition(c["not"], depth + 1)}
    fact, op = c.get("fact"), c.get("op")
    if not isinstance(fact, str) or op not in OPS:
        raise ValueError(f"bad leaf {c}")
    value = _fix_numbers(c.get("value"))
    if op in ("in", "not_in", "contains_any") and not isinstance(value, list):
        raise ValueError(f"{op} needs a list")
    return {"fact": fact, "op": op, "value": value}


def check_rule(obj):
    then = obj.get("then") or {}
    decision, reason = then.get("decision"), then.get("reason")
    if decision not in DECISIONS or reason not in REASONS:
        raise ValueError("bad outcome")
    if not isinstance(obj.get("stop"), bool):
        raise ValueError("stop must be boolean")
    freeze = then.get("freeze") is True and decision == "DECLINE"
    return {"when": check_condition(obj.get("when")),
            "then": {"decision": decision, "reason": reason, "freeze": freeze},
            "stop": obj["stop"]}


_NUM_RE = re.compile(r"-?\d+")
_QUOTE_RE = re.compile(r'"([^"]*)"')


def _leaf_values(c, out):
    if "all" in c or "any" in c:
        for x in c.get("all", c.get("any", [])):
            _leaf_values(x, out)
    elif "not" in c:
        _leaf_values(c["not"], out)
    elif c["op"] != "is_missing":
        v = c["value"]
        out.extend(v if isinstance(v, list) else [v])
    return out


def sanity_check(rule, text):
    """Every number/quoted string used as a value must literally appear in the text."""
    numbers = set(int(n) for n in _NUM_RE.findall(text))
    quoted = set(_QUOTE_RE.findall(text.replace("\u201c", '"').replace("\u201d", '"')))
    for v in _leaf_values(rule["when"], []):
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, int) and v not in numbers:
            raise ValueError(f"number {v} not in text")
        if isinstance(v, str) and v not in ENUM_WORDS and v not in quoted and v not in text:
            raise ValueError(f"string {v!r} not in text")


def _extract_json(text):
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON in reply")
    return json.loads(text[start:end + 1])


# ------------------------------------------------------------------ providers
# name -> (chat-completions URL, env var with the key, default model, extra body fields)
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
GEMINI_MODEL2 = os.environ.get("GEMINI_MODEL2", "gemini-3.5-flash-lite")
LOW = {"reasoning_effort": "low"}
# Gemini free-tier quotas are per project and per model: each (key, model) pair is its own budget.
PROVIDERS = {
    "gemini": (GEMINI_URL, "GEMINI_API_KEY", GEMINI_MODEL, LOW),
    "gemini_b": (GEMINI_URL, "GEMINI_API_KEY_2", GEMINI_MODEL, LOW),
    "gemini_c": (GEMINI_URL, "GEMINI_API_KEY_3", GEMINI_MODEL, LOW),
    "gemini_d": (GEMINI_URL, "GEMINI_API_KEY_4", GEMINI_MODEL, LOW),
    "gemini_e": (GEMINI_URL, "GEMINI_API_KEY_5", GEMINI_MODEL, LOW),
    "gemini_f": (GEMINI_URL, "GEMINI_API_KEY_6", GEMINI_MODEL, LOW),
    "gemini2": (GEMINI_URL, "GEMINI_API_KEY", GEMINI_MODEL2, LOW),
    "gemini2_b": (GEMINI_URL, "GEMINI_API_KEY_2", GEMINI_MODEL2, LOW),
    "gemini2_c": (GEMINI_URL, "GEMINI_API_KEY_3", GEMINI_MODEL2, LOW),
    "gemini2_d": (GEMINI_URL, "GEMINI_API_KEY_4", GEMINI_MODEL2, LOW),
    "gemini2_e": (GEMINI_URL, "GEMINI_API_KEY_5", GEMINI_MODEL2, LOW),
    "gemini2_f": (GEMINI_URL, "GEMINI_API_KEY_6", GEMINI_MODEL2, LOW),
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY",
             os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"), LOW),
}
CHAIN = [p.strip() for p in os.environ.get("PROVIDERS", "gemini,gemini_b,gemini_c,gemini_d,gemini_e,gemini_f,gemini2,gemini2_b,gemini2_c,gemini2_d,gemini2_e,gemini2_f,groq").split(",") if p.strip()]
COOLDOWN = 30.0     # seconds a provider is skipped after a 429 (unless it says otherwise)
PER_CALL = float(os.environ.get("PER_CALL_TIMEOUT", "5.5"))  # leave time for the next provider
_benched = {}       # provider -> monotonic time it may be used again
_http = None


def _client():
    global _http
    if _http is None:
        _http = httpx.AsyncClient(limits=httpx.Limits(max_connections=50))
    return _http


class RateLimited(Exception):
    pass


class Overloaded(Exception):
    """The MODEL is overloaded (503 / hung): same for every key, so skip it on all keys."""


MODEL_COOLDOWN = 30.0


def _bench_model(provider):
    model = PROVIDERS[provider][2]
    until = time.monotonic() + MODEL_COOLDOWN
    for name, spec in PROVIDERS.items():
        if spec[2] == model:
            _benched[name] = max(_benched.get(name, 0), until)


async def _call(provider, user_msg, timeout):
    url, key_var, model, extra = PROVIDERS[provider]
    body = {"model": model, "temperature": 0, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": user_msg}], **extra}
    r = await _client().post(url, json=body, timeout=timeout,
                             headers={"Authorization": f"Bearer {os.environ[key_var]}"})
    if r.status_code == 429:
        try:
            wait = float(r.headers.get("retry-after", COOLDOWN))
        except ValueError:
            wait = COOLDOWN
        _benched[provider] = time.monotonic() + min(max(wait, 5.0), 120.0)
        raise RateLimited(f"{provider} 429")
    if r.status_code in (500, 502, 503, 504):
        raise Overloaded(f"{provider} HTTP {r.status_code}")
    if r.status_code in (401, 403):  # bad key / no free tier on that project: stop trying it for an hour
        _benched[provider] = time.monotonic() + 3600
        raise RuntimeError(f"{provider} HTTP {r.status_code}: {r.text[:200]}")
    if r.status_code != 200:
        raise RuntimeError(f"{provider} HTTP {r.status_code}: {r.text[:200]}")
    return r.json()["choices"][0]["message"]["content"] or ""


def _available():
    now = time.monotonic()
    return [p for p in CHAIN if p in PROVIDERS and os.environ.get(PROVIDERS[p][1])
            and _benched.get(p, 0) <= now]


def _batch_message(texts):
    parts = [f"Translate these {len(texts)} rule texts. Reply with one JSON object "
             f'{{"rules": [...]}} holding exactly {len(texts)} compiled rules, in the same order.']
    for i, t in enumerate(texts, 1):
        parts.append(f"Rule {i}:\n{t}")
    return "\n\n".join(parts)


def _parse_batch(reply, n):
    obj = _extract_json(reply)
    if isinstance(obj, dict) and isinstance(obj.get("rules"), list):
        items = obj["rules"]
    elif isinstance(obj, dict) and "when" in obj and n == 1:
        items = [obj]
    else:
        raise ValueError("reply has no rules list")
    if len(items) != n:
        raise ValueError(f"expected {n} rules, got {len(items)}")
    return items


async def translate(texts, deadline):
    """Compiled rule (or None) for each text, trying providers in order until `deadline`."""
    results = [None] * len(texts)
    chain = _available()
    tried = set()
    while True:
        rest = [p for p in chain if p not in tried]
        if not rest:
            break
        provider = rest[0]
        tried.add(provider)
        n = chain.index(provider)
        todo = [i for i, r in enumerate(results) if r is None]
        remaining = deadline - time.monotonic()
        if not todo or remaining < 0.3:
            break
        timeout = remaining if n == len(chain) - 1 else min(remaining, PER_CALL)
        t0 = time.monotonic()
        try:
            reply = await _call(provider, _batch_message([texts[i] for i in todo]), timeout)
            items = _parse_batch(reply, len(todo))
        except (Overloaded, httpx.TimeoutException) as e:
            # an overloaded or hung model is overloaded for every key: go straight to the next model
            if isinstance(e, Overloaded) or timeout >= PER_CALL:
                _bench_model(provider)
                chain = _available()
            log.warning("translate via %s failed after %.1fs: %r", provider, time.monotonic() - t0, e)
            continue
        except Exception as e:  # noqa: BLE001 - any failure -> next provider
            log.warning("translate via %s failed after %.1fs: %r", provider, time.monotonic() - t0, e)
            continue
        for i, item in zip(todo, items):
            try:
                rule = check_rule(item)
                sanity_check(rule, texts[i])
                results[i] = rule
            except Exception as e:  # noqa: BLE001
                log.warning("%s gave an invalid rule (%r) for: %s", provider, e, texts[i][:100])
        log.info("%s translated %d/%d texts in %.1fs", provider,
                 sum(results[i] is not None for i in todo), len(todo), time.monotonic() - t0)
    return results


async def _translate_and_store(texts):
    results = await translate(texts, time.monotonic() + TOTAL_DEADLINE)
    missing = []
    for t, r in zip(texts, results):
        if r is not None:
            _cache[t] = r
        else:
            missing.append(t)
    _save_cache()
    if missing:  # too late for this ruleset, but later nights may reuse these texts
        asyncio.ensure_future(_background_retry(missing))


async def _background_retry(texts):
    texts = [t for t in texts if t not in _retrying]
    _retrying.update(texts)
    try:
        for attempt in range(3):
            todo = [t for t in texts if t not in _cache]
            if not todo:
                return
            await asyncio.sleep(5 + 15 * attempt)
            results = await translate(todo, time.monotonic() + 60)
            for t, r in zip(todo, results):
                if r is not None:
                    _cache[t] = r
            _save_cache()
    finally:
        _retrying.difference_update(texts)


async def compile_texts(texts):
    """Make sure every text has been tried; return {text: compiled rule or None}."""
    texts = list(dict.fromkeys(texts))
    need = [t for t in texts if t not in _cache and t not in _inflight]
    if need:
        fut = asyncio.ensure_future(_translate_and_store(need))
        for t in need:
            _inflight[t] = fut
        fut.add_done_callback(lambda _f, ts=need: [_inflight.pop(t, None) for t in ts])
    waits = {_inflight[t] for t in texts if t not in _cache and t in _inflight}
    if waits:
        await asyncio.gather(*waits, return_exceptions=True)
    return {t: _cache.get(t) for t in texts}


async def compile_text(text):
    """Compiled rule for one text, or None if it could not be compiled."""
    return (await compile_texts([text]))[text]


async def compile_ruleset(rs):
    """Return {"default", "rules", "failed"}: enabled rules compiled, sorted by (priority, id)."""
    enabled = [r for r in rs["rules"] if r["enabled"]]
    compiled = await compile_texts([r["text"] for r in enabled])
    rules, failed = [], []
    for r in enabled:
        c = compiled.get(r["text"])
        if c is None:
            failed.append(r["id"])
            continue
        rules.append({"id": r["id"], "priority": r["priority"], **c})
    rules.sort(key=lambda r: (r["priority"], r["id"]))
    return {"default": rs["default"], "rules": rules, "failed": failed}
