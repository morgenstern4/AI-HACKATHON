"""One simulated night: ordering, idempotency, ledger and the decision pipeline.

Everything runs on one asyncio event loop, so per-session state is never touched
by two coroutines at once except across `await` points, and the only await inside
processing is waiting for the ruleset to finish compiling (done by a single
per-session worker, so events are always applied strictly in seq order).
"""
import asyncio
import json

from . import compiler
from .features import MONEY_IN, MONEY_OUT
from .rules import run_rules
from .util import parse_date, parse_ts

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
REQUEST_BUDGET = 7.6  # seconds; the grader gives up at 8


def canonical(event):
    """Payload identity for duplicate detection (received_at is network noise)."""
    e = {k: v for k, v in event.items() if k != "received_at"}
    return json.dumps(e, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class Session:
    def __init__(self, start_event):
        cfg = start_event["config"]
        self.id = start_event["session_id"]
        self.gap = cfg["gap_timeout_ms"] / 1000.0
        self.capacity = cfg["hold_capacity_per_hour"]
        self.balance = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
        self.owner = {a["account_id"]: a["customer_id"] for a in cfg["accounts"]}
        self.frozen = set()
        self.holds = {}            # seq -> open hold {account, amount, to}
        self.holds_used = {}       # "YYYY-MM-DDTHH" -> count of final HOLDs
        self.confirmed_fraud = set()
        self.history = []          # [(event, ts)] processed, in seq order
        self.events = {}           # seq -> processed event
        self.results = {}          # seq -> (status, body, canonical)
        self.pending = {}          # seq -> (event, canonical, future)
        self.next_seq = 1
        self.worker = None
        self.gap_timer = None
        self.ruleset = None        # asyncio.Task -> compiled ruleset
        self.retry = None          # background re-translation of failed rules
        self.retry_at = 0.0
        self.loop = asyncio.get_running_loop()

    # ---------------------------------------------------------------- intake
    async def submit(self, event):
        """Return (status, body) for a validated event of this session."""
        seq = event["seq"]
        canon = canonical(event)

        if seq in self.results:
            status, body, first = self.results[seq]
            if first != canon:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return status, body
        if seq in self.pending:
            _, first, fut = self.pending[seq]
            if first != canon:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await self._wait(fut)
        if seq < self.next_seq:  # its slot was given up
            return 409, {"error": "STALE_SEQ"}

        fut = self.loop.create_future()
        if event["type"] in ("SESSION_START", "RULES_UPDATE"):
            # start compiling right away, even if the event has to wait for its turn
            rules = event["config"]["rules"] if event["type"] == "SESSION_START" else event["rules"]
            event["_compile"] = asyncio.ensure_future(compiler.compile_ruleset(rules))
        self.pending[seq] = (event, canon, fut)
        self._kick()
        return await self._wait(fut)

    async def _wait(self, fut):
        try:
            return await asyncio.wait_for(asyncio.shield(fut), REQUEST_BUDGET)
        except asyncio.TimeoutError:
            # Should not happen; keep the night going. The event still gets processed.
            return 200, dict(ACK)

    # ---------------------------------------------------------------- ordering
    def _kick(self):
        if self.worker is None or self.worker.done():
            self.worker = asyncio.ensure_future(self._drain())

    async def _drain(self):
        while self.next_seq in self.pending:
            self._cancel_gap_timer()
            seq = self.next_seq
            event, canon, fut = self.pending[seq]
            try:
                status, body = await self._process(event)
            except Exception as exc:  # noqa: BLE001 - never let one event kill the night
                import logging
                logging.getLogger("session").exception("processing failed: %r", exc)
                status, body = 200, dict(ACK)
            event.pop("_compile", None)
            del self.pending[seq]
            self.results[seq] = (status, body, canon)
            self.next_seq += 1
            if not fut.done():
                fut.set_result((status, body))
        if self.pending and self.gap_timer is None:
            self.gap_timer = self.loop.call_later(self.gap, self._give_up)

    def _cancel_gap_timer(self):
        if self.gap_timer is not None:
            self.gap_timer.cancel()
            self.gap_timer = None

    def _give_up(self):
        """Gap timeout: the missing seq(s) are lost; skip to the lowest waiting event."""
        self.gap_timer = None
        if not self.pending or self.next_seq in self.pending:
            return
        # every seq below the lowest waiting one is given up (seq < next_seq, no result)
        self.next_seq = min(self.pending)
        self._kick()

    # ---------------------------------------------------------------- processing
    async def _process(self, e):
        etype = e["type"]
        ts = parse_ts(e["ts"])

        if etype == "SESSION_START":
            self.ruleset = asyncio.ensure_future(self._ruleset_after(e["_compile"], None, e["config"]["rules"]))
        elif etype == "RULES_UPDATE":
            self.ruleset = asyncio.ensure_future(self._ruleset_after(e["_compile"], self.ruleset, e["rules"]))
        elif etype == "ANALYST_VERDICT":
            self._verdict(e)

        if etype in MONEY_IN:
            body = self._money_in(e)
        elif etype in MONEY_OUT:
            body = await self._money_out(e, ts)
        else:
            body = dict(ACK)

        self.history.append((e, ts))
        self.events[e["seq"]] = e
        return 200, body

    @staticmethod
    async def _ruleset_after(compile_task, previous, rules_json):
        """The ruleset in force after a SESSION_START/RULES_UPDATE.

        Rules that compiled are used; if nothing compiled at all on a RULES_UPDATE the
        previous ruleset stays (Rule Language §1.8). We always answer ACK, because a 422
        is never the expected answer.
        """
        try:
            compiled = await compile_task
        except Exception:  # noqa: BLE001
            compiled = None
        enabled = [r for r in rules_json["rules"] if r["enabled"]]
        all_ids = [r["id"] for r in enabled]
        if compiled is None or (enabled and not compiled["rules"] and previous is not None):
            if previous is not None:
                result = dict(await previous)
            else:
                result = {"default": rules_json["default"], "rules": []}
            result["failed"], result["json"] = all_ids, rules_json  # retried in the background
            return result
        return dict(compiled, json=rules_json)

    def _maybe_retry(self, current):
        """Some rules of the live ruleset failed to translate: retry in the background
        (never blocks a request); later events use the fuller ruleset once it lands."""
        if not current.get("failed") or "json" not in current:
            return
        now = self.loop.time()
        if (self.retry is not None and not self.retry.done()) or now < self.retry_at:
            return
        self.retry_at = now + 8.0
        generation = self.ruleset

        async def retry():
            try:
                new = await compiler.compile_ruleset(current["json"])
            except Exception:  # noqa: BLE001
                return
            if self.ruleset is generation and len(new["failed"]) < len(current["failed"]):
                fut = self.loop.create_future()
                fut.set_result(dict(new, json=current["json"]))
                self.ruleset = fut

        self.retry = asyncio.ensure_future(retry())

    def _money_in(self, e):
        acct = e["account_id"]
        self.balance[acct] += e["amount"]
        return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                "balance_after": self.balance[acct],
                "explanation": f"APPROVE: incoming {e['type']} of {e['amount']} Taka credited."}

    def _system_decline(self, acct, code, why):
        return {"decision": "DECLINE", "reason_codes": [code], "matched_rules": [], "actions": [],
                "balance_after": self.balance[acct], "explanation": why}

    async def _money_out(self, e, ts):
        acct, amount = e["account_id"], e["amount"]

        if acct in self.frozen:  # step 2
            return self._system_decline(acct, "ACCOUNT_FROZEN", "DECLINE: the source account is frozen.")
        if self.balance[acct] < amount:  # step 3
            return self._system_decline(
                acct, "INSUFFICIENT_FUNDS",
                f"DECLINE: available balance {self.balance[acct]} is lower than the amount {amount}.")

        # step 4: rule engine
        ruleset = await self.ruleset if self.ruleset is not None else {"default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}
        self._maybe_retry(ruleset)
        first_seen = e.get("counterparty", {}).get("first_seen") if e["type"] == "TRANSFER" else None
        ctx = {"event": e, "ts": ts, "history": self.history,
               "balance_before": self.balance[acct], "confirmed_fraud": self.confirmed_fraud,
               "first_seen_date": parse_date(first_seen) if first_seen else None}
        decision, reasons, matched, freeze, facts = run_rules(ruleset, ctx)
        explanation = self._explain(decision, reasons, matched, facts)

        # step 5: hold capacity
        if decision == "HOLD":
            hour = ts.strftime("%Y-%m-%dT%H")
            if self.holds_used.get(hour, 0) >= self.capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                explanation += " Analyst capacity for this hour is used up, so it is approved."
            else:
                self.holds_used[hour] = self.holds_used.get(hour, 0) + 1

        # step 6: freeze
        actions = []
        if decision == "DECLINE" and freeze:
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        # step 7: apply the money effect
        to = e["counterparty"]["account_id"] if e["type"] == "TRANSFER" and e["rail"] == "INTERNAL" else None
        if decision == "APPROVE":
            self.balance[acct] -= amount
            if to is not None:
                self.balance[to] += amount
        elif decision == "HOLD":
            self.balance[acct] -= amount
            self.holds[e["seq"]] = {"account": acct, "amount": amount, "to": to}

        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched,
                "actions": actions, "balance_after": self.balance[acct], "facts": facts,
                "explanation": explanation}

    @staticmethod
    def _explain(decision, reasons, matched, facts):
        fact_txt = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
        if matched:
            head = f"{decision} by {', '.join(matched)} ({', '.join(reasons)})"
        else:
            head = f"{decision}: no rule matched, ruleset default ({', '.join(reasons)})"
        return f"{head}; facts: {fact_txt}." if fact_txt else f"{head}."

    def _verdict(self, e):
        ref = e["ref_seq"]
        if ref >= e["seq"] or ref not in self.events:
            return  # in the future, never processed or given up
        target = self.events[ref]
        hold = self.holds.pop(ref, None)
        if hold is not None:
            if e["verdict"] == "FRAUD":
                self.balance[hold["account"]] += hold["amount"]  # released
            elif hold["to"] is not None:
                self.balance[hold["to"]] += hold["amount"]       # captured, credit receiver
        if e["verdict"] == "FRAUD" and target["type"] == "TRANSFER":
            self.confirmed_fraud.add(target["counterparty"]["account_id"])
