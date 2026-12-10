"""Live smoke test: health, every error code, a 30-request burst, duplicates, gap timeout, isolation.

Uses empty rulesets, so it never calls an LLM (no API quota used).
Usage:
  python -m tests.smoke                      # in-process
  python -m tests.smoke https://host         # against a deployment
"""
import asyncio
import json
import random
import sys
import time
import uuid

import httpx

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}
NO_RULES = {"version": "smoke", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}


def ts(minute):
    h, m = divmod(minute, 60)
    return f"2026-12-10T{22 + h:02d}:{m:02d}:00+06:00"


def start(sid, balance=100000):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
            "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00",
                       "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                       "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": balance}],
                       "rules": NO_RULES}}


def transfer(sid, seq, amount=5000, acct="A-1"):
    return {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(seq), "received_at": ts(seq),
            "customer": CUST, "account_id": acct, "amount": amount, "rail": "NPSB", "device_id": "D-1",
            "geo": "Dhaka", "counterparty": {"account_id": "X-9", "bank": "Other Bank", "name": "Payee",
                                             "first_seen": "2026-01-01"}}


async def main(base_url=None):
    if base_url:
        client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=10)
    else:
        from app.main import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=10)
    fails, slowest = [], 0.0

    def check(ok, msg):
        print(("OK   " if ok else "FAIL ") + msg)
        if not ok:
            fails.append(msg)

    async def post(event=None, raw=None):
        nonlocal slowest
        t = time.monotonic()
        r = await client.post("/decide", content=raw if raw is not None else json.dumps(event),
                              headers={"content-type": "application/json"})
        slowest = max(slowest, time.monotonic() - t)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, r.text

    r = await client.get("/health")
    check(r.status_code == 200 and r.json() == {"status": "ok"}, f"GET /health -> {r.status_code} {r.text}")

    sid = f"SMOKE-{uuid.uuid4().hex[:8]}"
    check(await post(raw="{not json") == (400, {"error": "MALFORMED_JSON"}), "malformed JSON -> 400 MALFORMED_JSON")
    check(await post(transfer(sid, 2)) == (400, {"error": "UNKNOWN_SESSION"}), "no SESSION_START -> 400 UNKNOWN_SESSION")
    s, b = await post(start(sid))
    check((s, b.get("decision")) == (200, "ACK"), f"SESSION_START -> {s} {b}")

    bad = transfer(sid, 2); bad["type"] = "TELEPORT"
    check(await post(bad) == (400, {"error": "UNKNOWN_TYPE"}), "unknown type -> 400 UNKNOWN_TYPE")
    bad = transfer(sid, 2); del bad["rail"]
    check(await post(bad) == (400, {"error": "MISSING_FIELD"}), "missing rail -> 400 MISSING_FIELD")
    bad = transfer(sid, 2); bad["amount"] = 0
    check(await post(bad) == (400, {"error": "INVALID_FIELD"}), "amount 0 -> 400 INVALID_FIELD")
    check(await post(transfer(sid, 2, acct="A-404")) == (400, {"error": "UNKNOWN_ACCOUNT"}),
          "unknown account -> 400 UNKNOWN_ACCOUNT")

    # burst: 30 transfers of 5000 from a 100000 balance, all at once, shuffled
    seqs = list(range(2, 32))
    random.shuffle(seqs)
    t0 = time.monotonic()
    got = dict(zip(seqs, await asyncio.gather(*(post(transfer(sid, q)) for q in seqs))))
    burst = time.monotonic() - t0
    ok = True
    for q in range(2, 32):
        s, b = got[q]
        if q <= 21:
            want = ("APPROVE", ["NONE"], 100000 - 5000 * (q - 1))
        else:
            want = ("DECLINE", ["INSUFFICIENT_FUNDS"], 0)
        if s != 200 or (b.get("decision"), b.get("reason_codes"), b.get("balance_after")) != want:
            ok = False
            print(f"      seq {q}: {s} {b}")
    check(ok, f"30-request burst on one account: 20 approved down to 0, 10 INSUFFICIENT_FUNDS ({burst:.2f}s)")

    s, b = await post(transfer(sid, 2))
    check((s, b) == (200, got[2][1]), "duplicate seq 2 -> same answer as the first time")
    check(await post(transfer(sid, 2, amount=7)) == (409, {"error": "PAYLOAD_MISMATCH"}),
          "seq 2 with a different payload -> 409 PAYLOAD_MISMATCH")

    # gap: seq 32 is lost; seq 33 must be answered after the 1.5 s gap timeout, then late 32 is stale
    t = time.monotonic()
    credit = {"session_id": sid, "seq": 33, "type": "SALARY_CREDIT", "ts": ts(33), "received_at": ts(33),
              "customer": CUST, "account_id": "A-1", "amount": 1000, "source": "Employer"}
    s, b = await post(credit)
    waited = time.monotonic() - t
    check(s == 200 and b.get("balance_after") == 1000 and 1.2 < waited < 4,
          f"missing seq 32 given up after gap timeout; seq 33 answered in {waited:.2f}s -> {s} {b.get('balance_after')}")
    check(await post(transfer(sid, 32)) == (409, {"error": "STALE_SEQ"}), "late copy of given-up seq 32 -> 409 STALE_SEQ")

    # isolation: another night with the same account ids has its own balances
    sid2 = f"SMOKE-{uuid.uuid4().hex[:8]}"
    await post(start(sid2, balance=7000))
    s, b = await post(transfer(sid2, 2))
    check((s, b.get("decision"), b.get("balance_after")) == (200, "APPROVE", 2000), f"second night isolated -> {s} {b}")

    end = {"session_id": sid, "seq": 34, "type": "SESSION_END", "ts": ts(34), "received_at": ts(34)}
    s, b = await post(end)
    check((s, b) == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}),
          "SESSION_END -> plain ACK")

    await client.aclose()
    check(slowest < 8, f"slowest single request {slowest:.2f}s (limit 8 s)")
    print(f"\n{'ALL PASSED' if not fails else f'{len(fails)} FAILED'}")
    return len(fails)


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)) else 0)
