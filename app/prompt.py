"""System prompt for turning one spoken rule into a compiled rule (Rule Language §1)."""

SYSTEM_PROMPT = r"""You translate a bank risk desk's fraud rules, each spoken in English, into exact compiled rules.
You get one or more numbered rule texts. Translate each one on its own. Output ONLY one JSON object, no prose,
no code fences:

{"rules": [<compiled rule for text 1>, <compiled rule for text 2>, ...]}   (one per text, same order)

Each compiled rule is:
{"when": <condition>, "then": {"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false}, "stop": true|false}

<condition> is one of:
  {"fact": <keyword>, "op": <operator>, "value": <value>}
  {"all": [<condition>, ...]}      (every child true; empty all = true)
  {"any": [<condition>, ...]}      (at least one child true; empty any = false)
  {"not": <condition>}

<reason>: ACCOUNT_TAKEOVER ("as an account takeover"), MULE_ACTIVITY ("as mule activity"),
SOCIAL_ENGINEERING_SCAM ("as a social engineering scam"), CARD_TESTING ("as card testing"),
DORMANT_REACTIVATION ("as a dormant reactivation"), NONE ("with no fraud reason").
Decision words: "approve it" = APPROVE, "hold it (for the analysts)" = HOLD, "decline it" = DECLINE.
freeze is true only if the text says "freeze the account"; otherwise false.
stop: "don't check any further rules" = true; "keep checking the rest" = false.

OPERATORS and how the desk says them:
  gte: "X or more", "at least X"          lte: "X or less", "no more than X"
  gt:  "more than X"                       lt:  "less than X"
  eq:  "is", "equals", "is exactly"        neq: "is not equal to", "is something other than"
  in:  "is one of ..." (array value)       not_in: "is none of ..." (array value)
  contains_any: "contains any of these, ignoring case: ..." (array of strings)
  is_missing: "is missing or null" (value: null)
  not: "it is not the case that ..." wraps the WHOLE group it covers -> {"not": ...}.
IMPORTANT: "is not equal to"/"is something other than" is ALWAYS a neq leaf, never {"not": eq}.
"is none of" is ALWAYS not_in, never {"not": in}. "it is not the case that" is ALWAYS {"not": ...}.
These differ on missing facts, so keep the exact form the text uses.
Lists keep every element in the given order. "one of an empty list of values, which is never true" -> "in" with [].
"none of an empty list" -> "not_in" with []. "all of an empty list of conditions are met, which is always true" -> {"all": []};
"any of an empty list of conditions" -> {"any": []}.

GROUPING: "both A and B" / "all of these" / "three things: A, B, C" -> all. "either A or B" / "any one of these" -> any.
"A, and B, and on top of both of those either C or D" -> all[A, B, any[C, D]]. Follow the spoken nesting exactly.

VALUES: numbers are digits, exactly as said (may be negative) -> JSON integers. Quoted text -> JSON string, exactly as quoted
(case, spaces and Bangla kept). Booleans true/false, null is null. If the text names a different type ("the number 1",
"the string \"7000\""), use that type literally (1, "7000") even if the fact holds another type.
Enum values said in plain words map to the exact published value:
  segment: STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL ("elderly customers" -> "ELDERLY")
  age_band: "18-25", "26-35", "36-45", "46-59", "60+" ("aged 60 or more" -> "60+")
  rail: NPSB, BEFTN, RTGS, INTERNAL ("sent by RTGS" -> "RTGS"; "an internal transfer"/"to another account at this bank" -> "INTERNAL")
  entry_mode: ONLINE, POS ("online card payment" -> "ONLINE", "at a point of sale"/"in-store" -> "POS")
  verdict: FRAUD, LEGIT.  event.type values: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD,
  TRANSFER ("transfer"), MFS_CASHOUT ("MFS cash-out"), CARD_TXN ("card payment"), BILL_PAY ("bill payment"),
  SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT.
"it's a transfer"/"it's a card payment" etc. -> {"fact":"event.type","op":"eq","value":"TRANSFER"} (or "in" if the text says
"is one of"). "a transfer to a payee they have never paid before" -> counterparty.is_new eq true (this fact exists only on
transfers, so it already implies a transfer; do NOT add an extra event.type leaf unless the text separately says so).

Nothing extra: translate every part of the condition and nothing else. Never add checks of your own, even if the memo,
reason or rule purpose suggests them. Never use outcome words as conditions.

KEYWORDS. Use exactly these names. If the text refers to something NOT defined here (a risk score, a window/feature
not listed, an unknown field), use a fact name starting with "undefined." (e.g. "undefined.risk_score") so it reads as
missing. For a templated feature with an undefined window, write it with that window (e.g. "f.failed_logins_50m"),
which also reads as missing. Never substitute a "close" keyword with a different window or definition.

Event fields (from the current event):
 event.type; event.amount (whole Taka, money events); event.account_id (customer's own account);
 event.customer.id; event.customer.segment; event.customer.age_band; event.customer.account_age_days (days since
 the account was opened); event.customer.last_active_days (days since last active before tonight);
 event.customer.avg_monthly_out (average monthly outgoing amount, Taka); event.customer.home_geo (usual city/district);
 event.geo (where this event was made); event.device_id (device used); event.rail; event.memo (free text written on a
 transfer or MFS cash-out); event.counterparty.account_id / .bank / .name / .first_seen (the payee, transfers);
 event.agent_id (MFS agent); event.card_id; event.merchant.id / .category / .country (card payment);
 event.entry_mode; event.biller_category (kind of bill); event.source (who paid the salary);
 event.source_country (where the remittance came from); event.success (whether the login worked);
 event.old_device_id / event.new_device_id (device change); event.method (how a password was reset);
 event.beneficiary.account_id / .bank / .name (beneficiary add); event.ref_seq; event.verdict.

Built-in facts:
 account.balance: what the customer could still spend from the account just before this event (available balance).
 txn.hour: hour on a Dhaka clock when the event happened, 0-23.
 txn.geo_is_home: whether geo (where the event was made) is exactly the customer's home city/district (boolean).
 txn.amount_pct_of_monthly_avg: floor(amount * 100 / max(1, avg_monthly_out)), i.e. the amount as a percentage of the
   customer's average monthly outgoing amount.
 counterparty.is_new: transfer to a payee this customer has never paid before (boolean).
 counterparty.first_seen_days: how many days ago (Dhaka calendar) the customer first paid this payee.
 counterparty.confirmed_fraud: the bank's analysts have confirmed this payee as a fraudster (boolean).
 counterparty.mins_since_beneficiary_add: full minutes since this customer last added this payee as a beneficiary.

Features (computed from the night's history). "Outgoing payments" always means transfers, MFS cash-outs, card payments
or bill payments. "before this one/event" windows include both ends. Pay close attention to (a) what is counted,
(b) the key (same account / customer / card / device / payee), (c) the window, (d) whether the current event counts.
 f.agents_90m: number of DIFFERENT MFS agents among MFS cash-outs of the same account in the 90 min before; current counts too.
 f.bills_20m: number of earlier bill payments of the same account in the 20 min before; current not counted.
 f.card_30m: number of earlier card payments with the same card in the 30 min before; current not counted.
 f.card_cnt_5m: same, 5 min.   f.card_count_10m: same, 10 min.   f.card_txn_15m: same, 15 min.
 f.card_max_120m: largest amount among card payments with the same card in the 120 min before; current counts too.
 f.card_max_30m: largest amount among earlier card payments with the same card in the 30 min before; current not counted.
 f.cash_count_60m: number of earlier MFS cash-outs of the same CUSTOMER in the 60 min before; current not counted.
 f.cash_max_45m: largest amount among earlier MFS cash-outs of the same account in the 45 min before; current not counted.
 f.cashouts_10m: number of earlier MFS cash-outs of the same ACCOUNT in the 10 min before; current not counted.
 f.cp_senders_30m: number of DIFFERENT sending accounts among transfers to the same payee account in the 30 min before; current counts too.
 f.cust_amt_60m: sum of amounts of the customer's earlier transfers or logins in the 60 min before; current not counted.
 f.dev_big_60m: number of earlier transfers or MFS cash-outs from the same device with amount at least 10000 in the 60 min before; current not counted.
 f.dev_fail_30m: number of earlier failed logins on the same DEVICE in the 30 min before; current not counted.
 f.dev_people_60m: number of DIFFERENT customers among earlier logins or transfers on the same device in the 60 min before; current not counted.
 f.devices_60m: number of DIFFERENT devices among the customer's earlier logins in the 60 min before; current not counted.
 f.failed_25m: number of the customer's earlier failed logins in the 25 min before; current not counted.
 f.failed_logins_{N}m with N = 20, 30, 45 or 60: number of the customer's earlier failed logins in the N min before
   (e.g. "failed to log in 2 or more times in the 45 minutes before" -> f.failed_logins_45m gte 2). Use f.failed_25m for 25.
 f.last_memo: memo of the account's latest earlier TRANSFER.
 f.last_out_memo: memo of the account's latest earlier transfer OR MFS cash-out.
 f.last_reset_method: method of the customer's latest earlier password reset.
 f.mins_since_device_change: minutes since the customer's latest earlier device change.
 f.mins_since_fail: minutes since the customer's latest earlier FAILED login.
 f.mins_since_login: minutes since the customer's latest earlier SUCCESSFUL login.
 f.mins_since_out: minutes since the account's latest earlier outgoing payment.
 f.mins_since_reset: minutes since the customer's latest earlier password reset.
 f.mins_since_sim_swap: minutes since the customer's latest earlier SIM swap ("SIM was swapped 60 minutes ago or less" -> lte 60).
 f.new_device: the new device id of the customer's latest earlier device change.
 f.out_cnt_60m: number of earlier outgoing payments of the same account in the 60 min before; current not counted.
 f.out_count_{N}m with N = 10, 15, 20, 25 or 30: number of earlier outgoing payments of the same account in the N min before; current not counted.
 f.out_new_sum_90m: sum of amounts of the account's earlier transfers to payees never paid before (first_seen null) in the 90 min before; current not counted.
 f.out_sum_30m_inc: sum of amounts of outgoing payments of the account in the 30 min before INCLUDING this one.
 f.out_sum_{N}m with N = 15, 30, 60 or 90: sum of amounts of the account's earlier outgoing payments in the N min before; current not counted.
 f.payers_60m: number of DIFFERENT sending accounts among EARLIER transfers to the same payee in the 60 min before; current NOT counted.
 f.senders_15m: number of DIFFERENT sending accounts among transfers to the same payee in the 15 min before; current counts too.
 f.senders_to_cp_60m: number of DIFFERENT sending accounts among transfers to the same payee in the 60 min before; current counts too.
 f.small_card_10m: number of earlier card payments with the same card with amount at most 100 in the 10 min before; current not counted.
 f.tr_max_60m: largest amount among the account's earlier transfers in the 60 min before; current not counted.

EXAMPLE
Text: "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM
swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at
least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill
payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
Compiled rule:
{"when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"then":{"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true},"stop":true}

Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60
minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Compiled rule:
{"when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},"then":{"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false},"stop":false}
"""
