"""Small helpers shared by every module: timestamps, strict JSON types, dotted paths."""
import re
from datetime import date, datetime, timedelta, timezone

DHAKA = timezone(timedelta(hours=6))

# The spec says timestamps are ALWAYS "YYYY-MM-DDTHH:MM:SS+06:00".
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class _Missing:
    """Sentinel for a fact that is absent or null. Never equal to anything."""

    def __repr__(self):
        return "MISSING"


MISSING = _Missing()


def parse_ts(value):
    """Return an aware datetime, or None if the value is not a valid timestamp."""
    if not isinstance(value, str) or not _TS_RE.match(value):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def parse_date(value):
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def is_int(x):
    """A JSON integer. Booleans are NOT numbers (Python's bool is a subclass of int)."""
    return type(x) is int


def jtype(x):
    """The JSON type of a value, used for strict comparisons."""
    if x is None:
        return "null"
    if isinstance(x, bool):
        return "bool"
    if isinstance(x, (int, float)):
        return "num"
    if isinstance(x, str):
        return "str"
    if isinstance(x, list):
        return "array"
    if isinstance(x, dict):
        return "object"
    return "other"


def strict_equal(a, b):
    return jtype(a) == jtype(b) and a == b


def get_path(obj, path):
    """Read a dotted path from a dict. Absent or null -> MISSING."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    if cur is None:
        return MISSING
    return cur
