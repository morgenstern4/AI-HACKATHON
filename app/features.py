"""Facts and features (Rule Language §1.5, §1.6 and the keyword table §2).

Every fact a rule can read has a keyword. `compute_fact(name, ctx)` returns its
value for the current event, or MISSING. Unknown keywords are MISSING.
"""
from .util import MISSING, get_path, jtype

OUT4 = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")  # "outgoing payments"
MONEY_OUT = set(OUT4)
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}

# ---------------------------------------------------------------- event fields
EVENT_FIELDS = {
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band",
    "event.customer.account_age_days", "event.customer.last_active_days",
    "event.customer.avg_monthly_out", "event.customer.home_geo", "event.geo",
    "event.device_id", "event.rail", "event.memo", "event.counterparty.account_id",
    "event.counterparty.bank", "event.counterparty.name",
    "event.counterparty.first_seen", "event.agent_id", "event.card_id",
    "event.merchant.id", "event.merchant.category", "event.merchant.country",
    "event.entry_mode", "event.biller_category", "event.source",
    "event.source_country", "event.success", "event.old_device_id",
    "event.new_device_id", "event.method", "event.beneficiary.account_id",
    "event.beneficiary.bank", "event.beneficiary.name", "event.ref_seq",
    "event.verdict",
}

BUILTIN_FACTS = {
    "account.balance", "txn.hour", "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg", "counterparty.is_new",
    "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


# -------------------------------------------------------------------- features
def _feat(types, key, agg, window=None, inc=False, filt=None, field=None, empty=0):
    return dict(types=set(types), key=key, agg=agg, window=window, inc=inc,
                filt=filt, field=field, empty=empty)


def _failed(e):
    return e.get("success") is False


def _succeeded(e):
    return e.get("success") is True


FEATURES = {
    "f.agents_90m": _feat(["MFS_CASHOUT"], "account_id", "distinct", 90, True, field="agent_id"),
    "f.bills_20m": _feat(["BILL_PAY"], "account_id", "count", 20),
    "f.card_30m": _feat(["CARD_TXN"], "card_id", "count", 30),
    "f.card_cnt_5m": _feat(["CARD_TXN"], "card_id", "count", 5),
    "f.card_count_10m": _feat(["CARD_TXN"], "card_id", "count", 10),
    "f.card_max_120m": _feat(["CARD_TXN"], "card_id", "max", 120, True, empty=MISSING),
    "f.card_max_30m": _feat(["CARD_TXN"], "card_id", "max", 30, empty=MISSING),
    "f.card_txn_15m": _feat(["CARD_TXN"], "card_id", "count", 15),
    "f.cash_count_60m": _feat(["MFS_CASHOUT"], "customer.id", "count", 60),
    "f.cash_max_45m": _feat(["MFS_CASHOUT"], "account_id", "max", 45, empty=MISSING),
    "f.cashouts_10m": _feat(["MFS_CASHOUT"], "account_id", "count", 10),
    "f.cp_senders_30m": _feat(["TRANSFER"], "counterparty.account_id", "distinct", 30, True, field="account_id"),
    "f.cust_amt_60m": _feat(["TRANSFER", "LOGIN"], "customer.id", "sum", 60),
    "f.dev_big_60m": _feat(["TRANSFER", "MFS_CASHOUT"], "device_id", "count", 60,
                           filt=lambda e: jtype(e.get("amount")) == "num" and e["amount"] >= 10000),
    "f.dev_fail_30m": _feat(["LOGIN"], "device_id", "count", 30, filt=_failed),
    "f.dev_people_60m": _feat(["LOGIN", "TRANSFER"], "device_id", "distinct", 60, field="customer.id"),
    "f.devices_60m": _feat(["LOGIN"], "customer.id", "distinct", 60, field="device_id"),
    "f.failed_25m": _feat(["LOGIN"], "customer.id", "count", 25, filt=_failed),
    "f.last_memo": _feat(["TRANSFER"], "account_id", "latest", field="memo", empty=MISSING),
    "f.last_out_memo": _feat(["TRANSFER", "MFS_CASHOUT"], "account_id", "latest", field="memo", empty=MISSING),
    "f.last_reset_method": _feat(["PASSWORD_RESET"], "customer.id", "latest", field="method", empty=MISSING),
    "f.mins_since_device_change": _feat(["DEVICE_CHANGE"], "customer.id", "mins_since", empty=MISSING),
    "f.mins_since_fail": _feat(["LOGIN"], "customer.id", "mins_since", filt=_failed, empty=MISSING),
    "f.mins_since_login": _feat(["LOGIN"], "customer.id", "mins_since", filt=_succeeded, empty=MISSING),
    "f.mins_since_out": _feat(OUT4, "account_id", "mins_since", empty=MISSING),
    "f.mins_since_reset": _feat(["PASSWORD_RESET"], "customer.id", "mins_since", empty=MISSING),
    "f.mins_since_sim_swap": _feat(["SIM_SWAP"], "customer.id", "mins_since", empty=MISSING),
    "f.new_device": _feat(["DEVICE_CHANGE"], "customer.id", "latest", field="new_device_id", empty=MISSING),
    "f.out_cnt_60m": _feat(OUT4, "account_id", "count", 60),
    "f.out_new_sum_90m": _feat(["TRANSFER"], "account_id", "sum", 90,
                               filt=lambda e: get_path(e, "counterparty.first_seen") is MISSING),
    "f.out_sum_30m_inc": _feat(OUT4, "account_id", "sum", 30, True),
    "f.payers_60m": _feat(["TRANSFER"], "counterparty.account_id", "distinct", 60, field="account_id"),
    "f.senders_15m": _feat(["TRANSFER"], "counterparty.account_id", "distinct", 15, True, field="account_id"),
    "f.senders_to_cp_60m": _feat(["TRANSFER"], "counterparty.account_id", "distinct", 60, True, field="account_id"),
    "f.small_card_10m": _feat(["CARD_TXN"], "card_id", "count", 10,
                              filt=lambda e: jtype(e.get("amount")) == "num" and e["amount"] <= 100),
    "f.tr_max_60m": _feat(["TRANSFER"], "account_id", "max", 60, empty=MISSING),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = _feat(["LOGIN"], "customer.id", "count", _n, filt=_failed)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = _feat(OUT4, "account_id", "count", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = _feat(OUT4, "account_id", "sum", _n)

KNOWN_FACTS = EVENT_FIELDS | BUILTIN_FACTS | set(FEATURES)


def _key_of(value):
    return (jtype(value), value) if value is not MISSING else MISSING


def compute_feature(spec, event, ts, history):
    """history: list of (event, ts) of earlier processed events, in seq order."""
    cur_key = get_path(event, spec["key"])
    if cur_key is MISSING:
        return MISSING
    ck = _key_of(cur_key)

    def qualifies(e):
        if e.get("type") not in spec["types"]:
            return False
        k = get_path(e, spec["key"])
        if k is MISSING or _key_of(k) != ck:
            return False
        return spec["filt"] is None or spec["filt"](e)

    agg = spec["agg"]

    if agg in ("latest", "mins_since"):
        for e, t in reversed(history):
            if qualifies(e):
                if agg == "mins_since":
                    return int((ts - t).total_seconds() // 60)
                return get_path(e, spec["field"])  # MISSING when absent/null
        return spec["empty"]

    window = spec["window"]
    rows = []
    for e, t in history:
        secs = (ts - t).total_seconds()
        if 0 <= secs <= window * 60 and qualifies(e):
            rows.append(e)
    if spec["inc"] and qualifies(event):
        rows.append(event)

    if agg == "count":
        return len(rows)
    if agg == "sum":
        return sum(e["amount"] for e in rows if jtype(e.get("amount")) == "num")
    if agg == "max":
        amounts = [e["amount"] for e in rows if jtype(e.get("amount")) == "num"]
        return max(amounts) if amounts else spec["empty"]
    if agg == "distinct":
        vals = {_key_of(get_path(e, spec["field"])) for e in rows}
        vals.discard(MISSING)
        return len(vals)
    raise ValueError(agg)


def compute_builtin(name, ctx):
    event, ts, etype = ctx["event"], ctx["ts"], ctx["event"]["type"]
    money_out = etype in MONEY_OUT
    if name == "account.balance":
        return ctx["balance_before"] if money_out else MISSING
    if name == "txn.hour":
        return ts.hour if money_out else MISSING
    if name == "txn.geo_is_home":
        geo = get_path(event, "geo")
        home = get_path(event, "customer.home_geo")
        if not money_out or geo is MISSING or home is MISSING:
            return MISSING
        return geo == home
    if name == "txn.amount_pct_of_monthly_avg":
        if not money_out:
            return MISSING
        avg = get_path(event, "customer.avg_monthly_out")
        avg = avg if jtype(avg) == "num" else 0
        return (event["amount"] * 100) // max(1, avg)
    if etype != "TRANSFER":
        return MISSING
    cp = event["counterparty"]
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        first = ctx["first_seen_date"]
        return MISSING if first is None else (ts.date() - first).days
    if name == "counterparty.confirmed_fraud":
        return cp["account_id"] in ctx["confirmed_fraud"]
    if name == "counterparty.mins_since_beneficiary_add":
        cust = event["customer"]["id"]
        for e, t in reversed(ctx["history"]):
            if (e.get("type") == "BENEFICIARY_ADD"
                    and get_path(e, "customer.id") == cust
                    and get_path(e, "beneficiary.account_id") == cp["account_id"]):
                return int((ts - t).total_seconds() // 60)
        return MISSING
    return MISSING


def compute_fact(name, ctx):
    """Value of any keyword for the current event. Cached per event in ctx."""
    cache = ctx.setdefault("_cache", {})
    if name in cache:
        return cache[name]
    if name in EVENT_FIELDS:
        val = get_path(ctx["event"], name[len("event."):])
    elif name in BUILTIN_FACTS:
        val = compute_builtin(name, ctx)
    elif name in FEATURES:
        val = compute_feature(FEATURES[name], ctx["event"], ctx["ts"], ctx["history"])
    else:
        val = MISSING  # not in the keyword table -> missing (Rule Language §1.6 item 5)
    cache[name] = val
    return val
