"""Compiled-rule evaluation (Rule Language §1.1-§1.4) and the decision it produces."""
import unicodedata

from .features import compute_fact
from .util import MISSING, jtype, strict_equal

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact_value, op, value):
    if op == "is_missing":
        return fact_value is MISSING
    if fact_value is MISSING:
        return False  # every other operator is false on a missing fact, neq/not_in included
    if op in ("eq", "neq"):
        if jtype(fact_value) != jtype(value):
            return False
        return (fact_value == value) if op == "eq" else (fact_value != value)
    if op in ("gt", "gte", "lt", "lte"):
        if jtype(fact_value) != "num" or jtype(value) != "num":
            return False
        return {"gt": fact_value > value, "gte": fact_value >= value,
                "lt": fact_value < value, "lte": fact_value <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        found = any(strict_equal(fact_value, v) for v in value)
        return found if op == "in" else not found
    if op == "contains_any":
        if not isinstance(fact_value, str) or not isinstance(value, list):
            return False
        hay = _norm(fact_value)
        return any(isinstance(v, str) and _norm(v) in hay for v in value)
    return False


def eval_cond(cond, ctx):
    if "all" in cond:
        return all(eval_cond(c, ctx) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, ctx) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], ctx)
    return eval_leaf(compute_fact(cond["fact"], ctx), cond["op"], cond.get("value"))


def facts_read(cond, out):
    """Collect every fact keyword a condition reads, in order of appearance."""
    if "all" in cond or "any" in cond:
        for c in cond.get("all", cond.get("any", [])):
            facts_read(c, out)
    elif "not" in cond:
        facts_read(cond["not"], out)
    elif "fact" in cond and cond["fact"] not in out:
        out.append(cond["fact"])
    return out


def run_rules(ruleset, ctx):
    """Evaluate a compiled ruleset. Returns (decision, reason_codes, matched_ids, freeze, facts).

    ruleset = {"default": {...}, "rules": [compiled rule, ...]} with rules already
    filtered to enabled ones and sorted by (priority, id).
    """
    # facts: every non-event.* fact read by any enabled rule, computed for this event
    names = []
    for rule in ruleset["rules"]:
        facts_read(rule["when"], names)
    facts = {}
    for n in names:
        if n.startswith("event."):
            continue
        v = compute_fact(n, ctx)
        facts[n] = None if v is MISSING else v

    matched = []
    for rule in ruleset["rules"]:
        if eval_cond(rule["when"], ctx):
            matched.append(rule)
            if rule["stop"]:
                break

    if not matched:
        d = ruleset["default"]
        return d["decision"], [d["reason"]], [], False, facts

    decision = max((r["then"]["decision"] for r in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for r in matched:
        rc = r["then"]["reason"]
        if rc != "NONE" and rc not in reasons:
            reasons.append(rc)
    if not reasons:
        reasons = ["NONE"]
    freeze = decision == "DECLINE" and any(
        r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched)
    return decision, reasons, [r["id"] for r in matched], freeze, facts
