"""Measure the LLM rule compiler on hand-written texts with known translations.

Needs the provider keys in .env.  Run:  python -m tests.compile_check [gemini|mistral|groq ...]
Each named provider is tested on its own, sending the cases in batches of 4 like a real ruleset.
Uses a throwaway cache so every text is really sent to the model.
"""
import asyncio
import json
import os
import sys
import tempfile
import time

# read ANTHROPIC_API_KEY from a local, git-ignored .env file if present
if os.path.exists(".env"):
    for line in open(".env", encoding="utf-8"):
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.strip().split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))

os.environ["COMPILE_CACHE"] = os.path.join(tempfile.gettempdir(), "nw_compile_check.json")
if os.path.exists(os.environ["COMPILE_CACHE"]):
    os.remove(os.environ["COMPILE_CACHE"])

from app import compiler  # noqa: E402

L = lambda f, op, v=None: {"fact": f, "op": op, "value": v}  # noqa: E731
T = lambda d, r, fr=False: {"decision": d, "reason": r, "freeze": fr}  # noqa: E731

CASES = [
    ("Hold it for the analysts as a social engineering scam when the customer is aged 60 or more and the memo "
     "contains any of these, ignoring case: \"gift\", \"prize\", \"পুরস্কার\". Keep checking the rest.",
     {"when": {"all": [L("event.customer.age_band", "eq", "60+"),
                       L("event.memo", "contains_any", ["gift", "prize", "পুরস্কার"])]},
      "then": T("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": False}),
    ("If it is not the case that both the payee's bank is \"Eastern Bank\" and the transfer was sent by RTGS, "
     "approve it with no fraud reason and keep checking the rest.",
     {"when": {"not": {"all": [L("event.counterparty.bank", "eq", "Eastern Bank"), L("event.rail", "eq", "RTGS")]}},
      "then": T("APPROVE", "NONE"), "stop": False}),
    ("Decline it as card testing and don't check any further rules if the same card has made 3 or more card "
     "payments of 100 Taka or less in the 10 minutes before this one and this payment's amount is more than 5000.",
     {"when": {"all": [L("f.small_card_10m", "gte", 3), L("event.amount", "gt", 5000)]},
      "then": T("DECLINE", "CARD_TESTING"), "stop": True}),
    ("When the account has been inactive for at least 365 days and the amount is 80 percent or more of the "
     "customer's average monthly outgoing amount, decline it as a dormant reactivation, freeze the account, "
     "and don't check any further rules.",
     {"when": {"all": [L("event.customer.last_active_days", "gte", 365),
                       L("txn.amount_pct_of_monthly_avg", "gte", 80)]},
      "then": T("DECLINE", "DORMANT_REACTIVATION", True), "stop": True}),
    ("Hold it for the analysts as mule activity, and keep checking the rest, if 3 or more different accounts "
     "have sent transfers to this payee in the 15 minutes before this one, counting this transfer too.",
     {"when": L("f.senders_15m", "gte", 3), "then": T("HOLD", "MULE_ACTIVITY"), "stop": False}),
    ("If the merchant's country is none of these: \"BD\", and it's an online card payment, decline it as card "
     "testing and keep checking the rest.",
     {"when": {"all": [L("event.merchant.country", "not_in", ["BD"]), L("event.entry_mode", "eq", "ONLINE")]},
      "then": T("DECLINE", "CARD_TESTING"), "stop": False}),
    ("If the customer's risk score is 70 or more, decline it as an account takeover and don't check any further rules.",
     {"when": L("undefined.risk_score", "gte", 70), "then": T("DECLINE", "ACCOUNT_TAKEOVER"), "stop": True}),
    ("Approve it with no fraud reason and don't check any further rules when the payee is one this customer "
     "first paid 30 days ago or more and the payee's name is something other than \"Unknown\".",
     {"when": {"all": [L("counterparty.first_seen_days", "gte", 30),
                       L("event.counterparty.name", "neq", "Unknown")]},
      "then": T("APPROVE", "NONE"), "stop": True}),
    ("If whether the payee is new equals the number 1, hold it as an account takeover and keep checking the rest.",
     {"when": L("counterparty.is_new", "eq", 1), "then": T("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("Decline it as mule activity when any one of these is true: the analysts have confirmed the payee as a "
     "fraudster, or the latest earlier transfer's memo from this account is missing or null; then don't check any "
     "further rules.",
     {"when": {"any": [L("counterparty.confirmed_fraud", "eq", True), L("f.last_memo", "is_missing", None)]},
      "then": T("DECLINE", "MULE_ACTIVITY"), "stop": True}),
    ("If the customer has failed to log in 2 or more times in the 50 minutes before this event, hold it as an "
     "account takeover and keep checking the rest.",
     {"when": L("f.failed_logins_50m", "gte", 2), "then": T("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("Hold it for the analysts as a social engineering scam and keep checking the rest when the total of this "
     "account's outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 30 minutes "
     "before this one, including this one, is 100000 Taka or more and the event happened at hour 1 or later on a "
     "Dhaka clock.",
     {"when": {"all": [L("f.out_sum_30m_inc", "gte", 100000), L("txn.hour", "gte", 1)]},
      "then": T("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": False}),
]


def norm(c):
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        return {k: sorted((norm(x) for x in c[k]), key=json.dumps)}
    if "not" in c:
        return {"not": norm(c["not"])}
    return c


async def run(provider):
    bad = 0
    t0 = time.monotonic()
    texts = [t for t, _ in CASES]
    batches = [texts[i:i + 4] for i in range(0, len(texts), 4)]
    compiler._benched.clear()
    compiler.CHAIN[:] = [provider]
    results = []
    for b in batches:
        results += await compiler.translate(b, time.monotonic() + 60)
    for (text, want), got in zip(CASES, results):
        good = got is not None and norm(got["when"]) == norm(want["when"]) \
            and got["then"] == want["then"] and got["stop"] == want["stop"]
        bad += not good
        if not good:
            print("FAIL", text[:90])
            print("   want:", json.dumps(want, ensure_ascii=False))
            print("   got: ", json.dumps(got, ensure_ascii=False))
    dt = time.monotonic() - t0
    print(f"== {provider} ({compiler.PROVIDERS[provider][2]}): {len(CASES) - bad}/{len(CASES)} correct, "
          f"{dt:.1f}s for {len(batches)} batches ({dt / len(batches):.1f}s each)\n")
    return bad


async def main():
    bad = 0
    for provider in sys.argv[1:] or list(compiler.CHAIN):
        bad += await run(provider)
    return bad


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
