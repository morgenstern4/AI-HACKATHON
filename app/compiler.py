"""Turns a ruleset's English texts into compiled rules using Claude.

- Each rule text is compiled independently and in parallel.
- Results are cached by exact text (in memory + a JSON file), so a text is
  only ever sent to the model once per deployment.
- Two models race: the primary (Opus) is preferred; if it is not back within
  PRIMARY_DEADLINE seconds the faster hedge model's answer is used.
"""
import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

from .prompt import SYSTEM_PROMPT
from .validate import (AGE_BANDS, DECISIONS, ENTRY_MODES, RAILS, REASONS, SEGMENTS,
                       TYPE_CHECKS, VERDICTS)

# enum values the desk may say in plain words (so they need not appear in the text)
ENUM_WORDS = SEGMENTS | AGE_BANDS | RAILS | ENTRY_MODES | VERDICTS | set(TYPE_CHECKS)

log = logging.getLogger("compiler")

PRIMARY_MODEL = os.environ.get("PRIMARY_MODEL", "claude-opus-5-5")
HEDGE_MODEL = os.environ.get("HEDGE_MODEL", "claude-haiku-5-5")
PRIMARY_EFFORT = os.environ.get("PRIMARY_EFFORT", "low")
PRIMARY_DEADLINE = float(os.environ.get("PRIMARY_DEADLINE", "5.5"))
TOTAL_DEADLINE = float(os.environ.get("TOTAL_DEADLINE", "7.0"))
CACHE_FILE = Path(os.environ.get("COMPILE_CACHE", Path(__file__).resolve().parent.parent / "compile_cache.json"))

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}

_cache = {}        # text -> compiled {"when","then","stop"}
_inflight = {}     # text -> asyncio.Task
_client = None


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


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.AsyncAnthropic(max_retries=1, timeout=TOTAL_DEADLINE)
    return _client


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


# ------------------------------------------------------------------ calling the model
async def _ask(model, text, effort):
    client = _get_client()
    kwargs = dict(
        model=model,
        max_tokens=4000,
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": f"Rule text:\n{text}"}],
        output_config={"effort": effort},
    )
    if model.startswith(("claude-opus-5", "claude-fable", "claude-sonnet-5-5")):
        resp = await client.beta.messages.create(
            betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
    else:
        resp = await client.messages.create(**kwargs)
    if resp.stop_reason == "refusal":
        raise ValueError("refused")
    reply = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    rule = check_rule(_extract_json(reply))
    sanity_check(rule, text)
    return rule


async def _ask_with_retry(model, text, effort, attempts=2):
    last = None
    for _ in range(attempts):
        try:
            return await _ask(model, text, effort)
        except Exception as e:  # noqa: BLE001 - any failure -> retry / give up
            last = e
            log.warning("compile via %s failed: %r", model, e)
    raise last


async def _compile_text(text):
    t0 = time.monotonic()
    primary = asyncio.create_task(_ask_with_retry(PRIMARY_MODEL, text, PRIMARY_EFFORT))
    hedge = asyncio.create_task(_ask_with_retry(HEDGE_MODEL, text, "low"))
    done, _ = await asyncio.wait({primary}, timeout=PRIMARY_DEADLINE)
    if primary in done and primary.exception() is None:
        result, used = primary.result(), PRIMARY_MODEL
    else:
        remaining = max(0.1, TOTAL_DEADLINE - (time.monotonic() - t0))
        done, _ = await asyncio.wait({primary, hedge}, timeout=remaining,
                                     return_when=asyncio.FIRST_COMPLETED)
        result = used = None
        for task, name in ((primary, PRIMARY_MODEL), (hedge, HEDGE_MODEL)):
            if task in done and task.exception() is None:
                result, used = task.result(), name
                break
        if result is None:  # one may have failed; give the other the rest of the time
            pending = [t for t in (primary, hedge) if not t.done()]
            if pending:
                remaining = max(0.1, TOTAL_DEADLINE - (time.monotonic() - t0))
                done, _ = await asyncio.wait(pending, timeout=remaining)
                for t in done:
                    if t.exception() is None:
                        result, used = t.result(), "late"
                        break
    if result is None:
        raise RuntimeError("no model produced a valid rule")
    log.info("compiled in %.2fs via %s", time.monotonic() - t0, used)
    if used == PRIMARY_MODEL:
        hedge.cancel()
    else:
        # keep listening to the primary in the background: if it lands, cache its (better) answer
        primary.add_done_callback(lambda t: _upgrade(text, t))
    return result


def _upgrade(text, task):
    if not task.cancelled() and task.exception() is None:
        _cache[text] = task.result()
        _save_cache()


async def compile_text(text):
    """Compiled rule for one text, or None if it could not be compiled."""
    if text in _cache:
        return _cache[text]
    task = _inflight.get(text)
    if task is None:
        task = asyncio.create_task(_compile_text(text))
        _inflight[text] = task
    try:
        result = await task
    except Exception as e:  # noqa: BLE001
        log.error("rule could not be compiled: %r :: %s", e, text[:120])
        _inflight.pop(text, None)
        return None
    _cache[text] = result
    _inflight.pop(text, None)
    _save_cache()
    return result


async def compile_ruleset(rs):
    """Return {"default", "rules", "failed"}: enabled rules compiled, sorted by (priority, id)."""
    enabled = [r for r in rs["rules"] if r["enabled"]]
    compiled = await asyncio.gather(*(compile_text(r["text"]) for r in enabled))
    rules, failed = [], []
    for r, c in zip(enabled, compiled):
        if c is None:
            failed.append(r["id"])
            continue
        rules.append({"id": r["id"], "priority": r["priority"], **c})
    rules.sort(key=lambda r: (r["priority"], r["id"]))
    return {"default": rs["default"], "rules": rules, "failed": failed}
