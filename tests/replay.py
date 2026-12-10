"""Replay a Night file (e.g. Night_Watch_Night_0.json) against the API and diff every answer.

Usage:
  python -m tests.replay path/to/night.json                 # in-process (no server needed)
  python -m tests.replay path/to/night.json https://host    # against a live deployment
Out-of-order waves are sent concurrently with a small stagger, like the grader does.
Each run uses a fresh session_id so it can be re-run against the same server.
"""
import asyncio
import json
import sys
import time
import uuid

import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts")


def diff(expected_status, expected, status, got):
    problems = []
    if status != expected_status:
        problems.append(f"status {status} != {expected_status}")
    if expected_status != 200:
        if got != expected:
            problems.append(f"body {got} != {expected}")
        return problems
    for k in GRADED:
        if k == "facts":
            for fk, fv in (expected.get("facts") or {}).items():
                gv = (got.get("facts") or {}).get(fk, "<absent>")
                if gv != fv or type(gv) is not type(fv):
                    problems.append(f"facts.{fk}: {gv!r} != {fv!r}")
        elif k in expected and got.get(k) != expected[k]:
            problems.append(f"{k}: {got.get(k)!r} != {expected[k]!r}")
    return problems


async def replay(path, base_url=None):
    night = json.load(open(path, encoding="utf-8"))
    sid = f"T-{uuid.uuid4().hex[:8]}"
    if base_url:
        client = httpx.AsyncClient(base_url=base_url, timeout=10)
    else:
        from app.main import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=10)

    async def send(d, delay=0.0):
        await asyncio.sleep(delay)
        ev = dict(d["event"])
        if "session_id" in ev:
            ev["session_id"] = sid
        t = time.monotonic()
        r = await client.post("/decide", content=json.dumps(ev))
        try:
            body = r.json()
        except ValueError:
            body = r.text
        return d, r.status_code, body, time.monotonic() - t

    # group deliveries: consecutive same (wave, block) entries of an ooo wave go together
    groups, i, ds = [], 0, night["deliveries"]
    while i < len(ds):
        d = ds[i]
        if d.get("wave") == "seq":
            groups.append([d]); i += 1
            continue
        key = (d.get("wave"), d.get("block"))
        g = []
        while i < len(ds) and (ds[i].get("wave"), ds[i].get("block")) == key:
            g.append(ds[i]); i += 1
        groups.append(g)

    failures = 0
    for g in groups:
        results = await asyncio.gather(*(send(d, 0.02 * j) for j, d in enumerate(g)))
        for d, status, body, dt in results:
            probs = diff(d["status"], d["body"], status, body)
            tag = "OK  " if not probs else "FAIL"
            failures += bool(probs)
            print(f"{tag} seq={d['event'].get('seq')} {d['event'].get('type')} [{d.get('wave')}] {dt*1000:.0f}ms")
            for p in probs:
                print("      ", p)
    await client.aclose()
    print(f"\n{len(ds) - failures}/{len(ds)} deliveries correct")
    return failures


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(replay(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)) else 0)
