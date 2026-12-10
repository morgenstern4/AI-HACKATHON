"""Edge-case tests that need no API key: rule texts are pre-seeded in the compile cache.

Run:  python -m tests.test_edge
"""
import asyncio
import json
import random
import time
import uuid
from datetime import datetime, timedelta

import httpx

from app import compiler
from app.main import app
from app.util import DHAKA

# --- seeded "compiled" rules (texts are just labels here) ---------------------
RULES = {
    "HOLD_BIG": {"when": {"fact": "event.amount", "op": "gte", "value": 10000},
                 "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False}, "stop": False},
    "FREEZE_HUGE": {"when": {"fact": "event.amount", "op": "gte", "value": 50000},
                    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True},
    "FRAUD_PAYEE": {"when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                    "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": True},
    "NOT_MISSING": {"when": {"not": {"fact": "f.card_30m", "op": "gte", "value": 1}},
                    "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": False},
}
compiler._cache.update(RULES)

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
        "home_geo": "Rajshahi", "account_age_days": 100, "last_active_days": 1}
CUST2 = dict(CUST, id="C-2")


def ts(minute):
    t = datetime(2026, 12, 10, 22, 0, tzinfo=DHAKA) + timedelta(minutes=minute)
    return t.isoformat()


class Night:
    def __init__(self, client, rules, balances=(("A-1", "C-1", 100000), ("A-2", "C-2", 5000)), cap=5):
        self.c, self.sid, self.seq = client, f"S-{uuid.uuid4().hex[:6]}", 0
        self.rules, self.balances, self.cap = rules, balances, cap

    def ev(self, type_, minute, **kw):
        self.seq += 1
        return {"session_id": self.sid, "seq": self.seq, "type": type_, "ts": ts(minute),
                "received_at": ts(minute), **kw}

    def start(self):
        return self.ev("SESSION_START", 0, config={
            "night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": self.cap,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": a, "customer_id": c, "balance": b} for a, c, b in self.balances],
            "rules": {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"},
                      "rules": [{"id": f"R{i}", "priority": i, "enabled": True, "text": t}
                                for i, t in enumerate(self.rules)]}})

    def transfer(self, minute, amount, to="X-9", rail="NPSB", acct="A-1", cust=CUST, first_seen=None):
        return self.ev("TRANSFER", minute, customer=cust, account_id=acct, amount=amount, rail=rail,
                       device_id="D-1", geo="Dhaka",
                       counterparty={"account_id": to, "bank": "B", "name": "N", "first_seen": first_seen})

    async def send(self, e, raw=None):
        r = await self.c.post("/decide", content=raw if raw is not None else json.dumps(e))
        return r.status_code, r.json()


async def main():
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=20)
    ok = 0

    def check(cond, msg):
        nonlocal ok
        assert cond, msg
        ok += 1

    # ---------------------------------------------------------------- validation
    n = Night(client, [])
    s, b = await n.send(None, raw="{not json")
    check((s, b) == (400, {"error": "MALFORMED_JSON"}), "malformed")
    s, b = await n.send(None, raw="[1,2]")
    check((s, b) == (400, {"error": "MALFORMED_JSON"}), "array body")
    e = n.transfer(5, 100); n.seq -= 1
    s, b = await n.send(e)
    check((s, b) == (400, {"error": "UNKNOWN_SESSION"}), f"unknown session {b}")
    s, b = await n.send(n.start())
    check((s, b["decision"]) == (200, "ACK"), "start")
    cases = [
        ({"amount": None}, "MISSING_FIELD"), ({"amount": 0}, "INVALID_FIELD"),
        ({"amount": -5}, "INVALID_FIELD"), ({"amount": 10.5}, "INVALID_FIELD"),
        ({"amount": True}, "INVALID_FIELD"), ({"amount": "100"}, "INVALID_FIELD"),
        ({"rail": "SWIFT"}, "INVALID_FIELD"), ({"ts": "2026-12-10 22:00:00"}, "INVALID_FIELD"),
        ({"type": "WITHDRAW"}, "UNKNOWN_TYPE"), ({"account_id": "A-404"}, "UNKNOWN_ACCOUNT"),
        ({"seq": "2"}, "INVALID_FIELD"), ({"seq": 0}, "INVALID_FIELD"),
    ]
    for patch, code in cases:
        e = n.transfer(5, 100); n.seq -= 1
        e.update(patch)
        s, b = await n.send(e)
        check((s, b) == (400, {"error": code}), f"{patch} -> {b}")
    e = n.transfer(5, 100, rail="INTERNAL", to="A-999"); n.seq -= 1
    s, b = await n.send(e)
    check(b == {"error": "UNKNOWN_ACCOUNT"}, "internal unknown")
    e = n.transfer(5, 100); n.seq -= 1
    del e["customer"]
    s, b = await n.send(e)
    check(b == {"error": "MISSING_FIELD"}, "missing customer")
    e = n.transfer(5, 100); n.seq -= 1
    del e["counterparty"]["first_seen"]
    s, b = await n.send(e)
    check(b == {"error": "MISSING_FIELD"}, "first_seen key required")

    # ----------------------------------------------- ledger, holds, verdicts, freeze
    n = Night(client, ["FREEZE_HUGE", "HOLD_BIG", "FRAUD_PAYEE"], cap=1)
    await n.send(n.start())
    s, b = await n.send(n.transfer(1, 20000, to="X-bad"))       # seq 2: HOLD
    check(b["decision"] == "HOLD" and b["balance_after"] == 80000, f"hold {b}")
    s, b = await n.send(n.transfer(2, 15000))                   # seq 3: capacity used -> APPROVE
    check(b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
          and b["matched_rules"] == ["R1"] and b["balance_after"] == 65000, f"cap {b}")
    s, b = await n.send(n.ev("ANALYST_VERDICT", 3, ref_seq=2, verdict="FRAUD"))  # release
    check(b["decision"] == "ACK", "verdict ack")
    s, b = await n.send(n.transfer(4, 100, to="X-bad"))         # confirmed fraud payee
    check(b["decision"] == "DECLINE" and b["matched_rules"] == ["R2"] and b["balance_after"] == 85000
          and b["facts"]["counterparty.confirmed_fraud"] is True, f"fraud payee {b}")
    s, b = await n.send(n.transfer(5, 90000))                   # insufficient
    check(b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["matched_rules"] == [], f"funds {b}")
    s, b = await n.send(n.transfer(6, 60000))                   # freeze
    check(b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["balance_after"] == 85000, f"freeze {b}")
    s, b = await n.send(n.transfer(7, 10))
    check(b["reason_codes"] == ["ACCOUNT_FROZEN"], f"frozen {b}")
    s, b = await n.send(n.ev("SALARY_CREDIT", 8, customer=CUST, account_id="A-1", amount=1000, source="ACME"))
    check(b["decision"] == "APPROVE" and b["balance_after"] == 86000, f"credit frozen {b}")

    # LEGIT on a held INTERNAL transfer credits the receiver
    n = Night(client, ["HOLD_BIG"])
    await n.send(n.start())
    s, b = await n.send(n.transfer(1, 20000, rail="INTERNAL", to="A-2"))
    check(b["decision"] == "HOLD", "internal hold")
    await n.send(n.ev("ANALYST_VERDICT", 2, ref_seq=2, verdict="LEGIT"))
    s, b = await n.send(n.transfer(3, 100, acct="A-2", cust=CUST2, rail="INTERNAL", to="A-1"))
    check(b["balance_after"] == 5000 + 20000 - 100, f"legit credit {b}")
    s, b = await n.send(n.ev("ANALYST_VERDICT", 4, ref_seq=2, verdict="FRAUD"))  # already resolved
    s, b = await n.send(n.transfer(5, 1))
    check(b["balance_after"] == 100000 - 20000 + 100 - 1, f"no double effect {b}")

    # not() over a missing fact is true; facts carry null
    n = Night(client, ["NOT_MISSING"])
    await n.send(n.start())
    s, b = await n.send(n.transfer(1, 10))
    check(b["matched_rules"] == ["R0"] and b["facts"] == {"f.card_30m": None}, f"not missing {b}")

    # ---------------------------------------------------------------- ordering
    n = Night(client, ["HOLD_BIG"])
    await n.send(n.start())
    e2, e3, e4 = n.transfer(1, 100), n.transfer(2, 200), n.transfer(3, 300)
    r = await asyncio.gather(n.send(e4), n.send(e3), n.send(e2))
    check([x[1]["balance_after"] for x in r] == [99400, 99700, 99900], f"ooo {r}")
    # duplicates
    s, b = await n.send(e3)
    check(b["balance_after"] == 99700, "dup same answer")
    bad = dict(e3, amount=999)
    s, b = await n.send(bad)
    check((s, b) == (409, {"error": "PAYLOAD_MISMATCH"}), f"mismatch {b}")
    # drop seq 5, send 6: answered after the gap timeout; late 5 -> STALE_SEQ
    e5, e6 = n.transfer(4, 1), n.transfer(5, 2)
    t = time.monotonic()
    s, b = await n.send(e6)
    waited = time.monotonic() - t
    check(1.4 < waited < 2.5 and b["balance_after"] == 99398, f"gap {waited:.2f}s {b}")
    s, b = await n.send(e5)
    check((s, b) == (409, {"error": "STALE_SEQ"}), f"stale {b}")

    # ---------------------------------------------------------------- rush hour
    n = Night(client, [], balances=(("A-1", "C-1", 1000),))
    await n.send(n.start())
    burst = [n.transfer(1 + i // 10, 100) for i in range(30)]
    order = burst[:]
    random.shuffle(order)
    res = await asyncio.gather(*(n.send(e) for e in order))
    by_seq = {e["seq"]: r[1] for e, r in zip(order, res)}
    approved = [s for s in sorted(by_seq) if by_seq[s]["decision"] == "APPROVE"]
    check(approved == sorted(by_seq)[:10], "first 10 in seq order approved")
    check(all(by_seq[s]["reason_codes"] == ["INSUFFICIENT_FUNDS"] for s in sorted(by_seq)[10:]), "rest declined")

    await client.aclose()
    print(f"all {ok} checks passed")


if __name__ == "__main__":
    asyncio.run(main())
