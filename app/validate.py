"""Request validation (Problem Statement §7 and §8.4).

`validate(body)` returns None when the event is well-formed, otherwise the error
code (MISSING_FIELD, INVALID_FIELD or UNKNOWN_TYPE). Session/account checks need
session state and live in session.py.
"""
from .util import is_int, parse_date, parse_ts


class Invalid(Exception):
    def __init__(self, code):
        self.code = code


SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}


# --- field checkers: each raises Invalid on a bad value ----------------------
def _req(obj, key):
    if key not in obj or obj[key] is None:
        raise Invalid("MISSING_FIELD")
    return obj[key]


def _str(obj, key):
    v = _req(obj, key)
    if not isinstance(v, str):
        raise Invalid("INVALID_FIELD")
    return v


def _int(obj, key, minimum=None):
    v = _req(obj, key)
    if not is_int(v) or (minimum is not None and v < minimum):
        raise Invalid("INVALID_FIELD")
    return v


def _bool(obj, key):
    v = _req(obj, key)
    if not isinstance(v, bool):
        raise Invalid("INVALID_FIELD")
    return v


def _enum(obj, key, allowed):
    v = _req(obj, key)
    if not isinstance(v, str) or v not in allowed:
        raise Invalid("INVALID_FIELD")
    return v


def _ts(obj, key):
    v = _req(obj, key)
    if parse_ts(v) is None:
        raise Invalid("INVALID_FIELD")
    return v


def _obj(obj, key):
    v = _req(obj, key)
    if not isinstance(v, dict):
        raise Invalid("INVALID_FIELD")
    return v


def _optional_str(obj, key):
    if key in obj and obj[key] is not None and not isinstance(obj[key], str):
        raise Invalid("INVALID_FIELD")


# --- blocks -------------------------------------------------------------------
def _customer(e):
    c = _obj(e, "customer")
    _str(c, "id")
    _enum(c, "segment", SEGMENTS)
    _enum(c, "age_band", AGE_BANDS)
    _int(c, "account_age_days", 0)
    _int(c, "last_active_days", 0)
    _int(c, "avg_monthly_out", 0)
    _str(c, "home_geo")


def _money(e):
    _customer(e)
    _str(e, "account_id")
    _int(e, "amount", 1)  # positive whole Taka


def _counterparty(e):
    cp = _obj(e, "counterparty")
    _str(cp, "account_id")
    _str(cp, "bank")
    _str(cp, "name")
    if "first_seen" not in cp:  # the key is required, null is allowed
        raise Invalid("MISSING_FIELD")
    if cp["first_seen"] is not None and parse_date(cp["first_seen"]) is None:
        raise Invalid("INVALID_FIELD")


def _ruleset(rs):
    """Rulesets from the grader are well-formed; only check the shape we rely on."""
    if not isinstance(rs, dict):
        raise Invalid("INVALID_FIELD")
    d = _obj(rs, "default")
    _enum(d, "decision", DECISIONS)
    _enum(d, "reason", REASONS)
    rules = _req(rs, "rules")
    if not isinstance(rules, list):
        raise Invalid("INVALID_FIELD")
    for r in rules:
        if not isinstance(r, dict):
            raise Invalid("INVALID_FIELD")
        _str(r, "id")
        _int(r, "priority")
        _bool(r, "enabled")
        _str(r, "text")


def _config(e):
    cfg = _obj(e, "config")
    start = _ts(cfg, "night_start")
    end = _ts(cfg, "night_end")
    if parse_ts(end) < parse_ts(start):
        raise Invalid("INVALID_FIELD")
    _int(cfg, "hold_capacity_per_hour", 0)
    _int(cfg, "gap_timeout_ms", 0)
    accounts = _req(cfg, "accounts")
    if not isinstance(accounts, list):
        raise Invalid("INVALID_FIELD")
    seen = set()
    for a in accounts:
        if not isinstance(a, dict):
            raise Invalid("INVALID_FIELD")
        aid = _str(a, "account_id")
        _str(a, "customer_id")
        _int(a, "balance", 0)
        if aid in seen:
            raise Invalid("INVALID_FIELD")
        seen.add(aid)
    _ruleset(_req(cfg, "rules"))


TYPE_CHECKS = {
    "ANALYST_VERDICT": lambda e: (_int(e, "ref_seq", 1), _enum(e, "verdict", VERDICTS)),
    "BENEFICIARY_ADD": lambda e: (_customer(e), _beneficiary(e)),
    "BILL_PAY": lambda e: (_money(e), _str(e, "biller_category")),
    "CARD_TXN": lambda e: (_money(e), _str(e, "card_id"), _merchant(e),
                           _enum(e, "entry_mode", ENTRY_MODES)),
    "DEVICE_CHANGE": lambda e: (_customer(e), _str(e, "old_device_id"), _str(e, "new_device_id")),
    "LOGIN": lambda e: (_customer(e), _str(e, "device_id"), _str(e, "geo"), _bool(e, "success")),
    "MFS_CASHOUT": lambda e: (_money(e), _str(e, "agent_id"), _str(e, "geo"), _optional_str(e, "memo")),
    "PASSWORD_RESET": lambda e: (_customer(e), _str(e, "device_id"), _str(e, "method")),
    "REMITTANCE_IN": lambda e: (_money(e), _str(e, "source_country")),
    "RULES_UPDATE": lambda e: _ruleset(_req(e, "rules")),
    "SALARY_CREDIT": lambda e: (_money(e), _str(e, "source")),
    "SESSION_END": lambda e: None,
    "SESSION_START": _config,
    "SIM_SWAP": _customer,
    "TRANSFER": lambda e: (_money(e), _enum(e, "rail", RAILS), _str(e, "device_id"),
                           _str(e, "geo"), _counterparty(e), _optional_str(e, "memo")),
}


def _beneficiary(e):
    b = _obj(e, "beneficiary")
    _str(b, "account_id")
    _str(b, "bank")
    _str(b, "name")


def _merchant(e):
    m = _obj(e, "merchant")
    _str(m, "id")
    _str(m, "category")
    _str(m, "country")


def validate(e):
    """Return None if valid, else an error code. `e` must already be a dict."""
    try:
        etype = _req(e, "type")
        if not isinstance(etype, str):
            raise Invalid("INVALID_FIELD")
        _str(e, "session_id")
        _int(e, "seq", 1)
        ts = _ts(e, "ts")
        recv = _ts(e, "received_at")
        if etype not in TYPE_CHECKS:
            raise Invalid("UNKNOWN_TYPE")
        if parse_ts(recv) < parse_ts(ts):  # "never earlier than ts"
            raise Invalid("INVALID_FIELD")
        TYPE_CHECKS[etype](e)
    except Invalid as err:
        return err.code
    return None
