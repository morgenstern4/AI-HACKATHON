# Night Watch — real-time fraud rule engine

BYTE CITY AI Hackathon · RUET CSE Fest 2K27 · Mission 01 (online preliminary).

An HTTP service that receives a simulated banking night event by event, puts the
events back in order, keeps every balance / hold / freeze right, turns the risk
desk's **spoken English rules** into exact rules, and returns the one correct
decision for every event.

| Endpoint | |
|---|---|
| `GET /health` | `{"status":"ok"}` |
| `POST /decide` | one event in, one decision out (spec §7, §8) |

**Deployed URL:** `https://web-production-eeb1e8a1.up.railway.app`
**Deployed commit:** `805befc` (the last code commit). Any later commit only changes documentation.

Verified against the live URL: Night 0 practice night **7/7**, live smoke test (all error codes, 30-request
burst, duplicates, gap timeout, stale seq, isolation) **all passed**, slowest request < 4 s.

## How it works

```
POST /decide ─► parse JSON ─► validate (400s) ─► session lookup / accounts (400s)
             ─► Session.submit: duplicate? (same answer / 409 PAYLOAD_MISMATCH)
                                late after gap give-up? (409 STALE_SEQ)
                                else park in reorder buffer and wait for its turn
Session worker (one per night, strictly in seq order):
   SESSION_START / RULES_UPDATE ─► ruleset = compiled rules (compiling started on arrival)
   money in  ─► credit, APPROVE
   money out ─► frozen? ─► funds? ─► rule engine (facts + features) ─► hold capacity
               ─► freeze ─► apply money effect ─► store response under seq
   ANALYST_VERDICT ─► release / capture holds, mark confirmed-fraud payees
Gap timer: if the next seq is missing for gap_timeout_ms, the slot is given up.
```

| File | What it does |
|---|---|
| `app/main.py` | FastAPI app, JSON parsing, error responses |
| `app/validate.py` | Field-level validation of every event type (MISSING_FIELD / INVALID_FIELD / UNKNOWN_TYPE) |
| `app/session.py` | Per-night state: reorder buffer, gap timeout, idempotency, ledger, decision pipeline, analyst verdicts |
| `app/features.py` | Every fact and feature in the keyword table, computed from the night's history |
| `app/rules.py` | Evaluates compiled conditions (strict types, missing-fact semantics) and combines matched rules |
| `app/compiler.py` | English rule → compiled rule through free LLM APIs (Gemini → Groq chain), cached by text, validated |
| `app/prompt.py` | The compiler's system prompt: rule language, desk conventions, keyword table |

### Rule compilation
Rule texts are translated by **free LLM APIs**, through a chain of providers (all OpenAI-compatible
chat-completions endpoints, called with `httpx`):
`gemini-3.5-flash-lite` (Google AI Studio) -> Groq (`openai/gpt-oss-120b`) -> `gemini-3.5-flash-lite` on the other keys
-> `gemini-3.5-flash` on every key. Flash-lite goes first because `gemini-3.5-flash` was overloaded (503 / timeouts)
on the contest night. Extra Gemini keys (`GEMINI_API_KEY_2` ... `GEMINI_API_KEY_6`, each from a different Google
project) each add their own free-tier budget.
A key that answers 401/403 is skipped for an hour.

- All not-yet-known texts of a ruleset are sent in **one request** (free tiers limit requests per minute/day).
- A provider that errors, times out (5.5 s per call), returns 429 or returns an invalid rule hands the leftover
  texts to the next provider, within a 6.5 s total budget. A 429 benches that provider for a while.
- Every answer is checked for structure (valid operators, decisions, reasons, stop flag), and every number and
  quoted string used as a value must appear literally in the text.
- Results are cached by exact text; identical texts arriving at once share one request. Texts that could not be
  translated in time are retried in the background so later nights with the same text have them.
- **Self-healing nights:** if some rules of the live ruleset could not be translated (every provider busy),
  the night keeps going on the rules that did compile (or the default) and retries the missing ones in the
  background, at most every 8 s. As soon as a retry succeeds, the following events use the full ruleset.
  No request ever waits for a retry.
- Compiling starts the moment a `SESSION_START` or `RULES_UPDATE` arrives and the ACK is returned right away;
  only money events that need the rules wait for it.

Measured on our 12-case accuracy set (`tests/compile_check.py`): gemini-3.5-flash 12/12 at ~2.2 s per batch.

## Run locally

```bash
python -m venv .venv && . .venv/Scripts/activate      # Windows; use .venv/bin/activate elsewhere
pip install -r requirements.txt
# put GEMINI_API_KEY / GROQ_API_KEY in a git-ignored .env file
uvicorn app.main:app --port 8000 --workers 1
```

Tests (no API key needed; rule translations are pre-seeded):
```bash
COMPILE_CACHE=tests/night0_cache.json python -m tests.replay tests/night0.json   # Night 0: 7/7
python -m tests.test_edge                                                        # 38 edge checks
python -m tests.replay tests/night0.json https://web-production-eeb1e8a1.up.railway.app                  # against the live URL
python -m tests.smoke https://web-production-eeb1e8a1.up.railway.app                                    # 16 live checks: errors, burst, duplicates, gap, isolation (no LLM)
python -m tests.compile_check gemini                                             # translation accuracy (uses real quota)
```

## Deploy (Railway)
Deploy from this repo with the `Dockerfile`, set `GEMINI_API_KEY` and `GROQ_API_KEY` (optionally `GEMINI_API_KEY_2`, `GEMINI_API_KEY_3`)
(any missing key just removes that provider from the chain), keep **1 replica** (night state lives in memory),
and generate a public domain. Turn off auto-deploy after the final deploy.

Optional env vars: `PROVIDERS` (chain order, default `gemini,gemini_b,gemini_c,gemini2,gemini2_b,gemini2_c,groq`), `GEMINI_MODEL`,
`GEMINI_MODEL2`, `GROQ_MODEL`, `TOTAL_DEADLINE` (6.5 s), `PER_CALL_TIMEOUT` (5.5 s).

## Tech stack & libraries
Python 3.13 · FastAPI · Uvicorn · httpx (LLM API calls and tests). No database:
each night is short-lived and kept in process memory.

## AI tools used
- **Claude Code** (Anthropic): coding assistant during the build.
- **Google Gemini API** (gemini-3.5-flash, free tier), with the **Groq** free tier as the last fallback: at runtime,
  to translate the desk's English rules into compiled rules.

## Assumptions
1. **Combining matched rules.** The spec doesn't say how several matched (non-stop) rules combine. We take the most
   severe decision (DECLINE > HOLD > APPROVE). `reason_codes` holds the reasons of all matched rules in evaluation
   order, de-duplicated, with `NONE` dropped; it is `["NONE"]` if nothing is left. `matched_rules` lists every matched
   rule in evaluation order. If no rule matches, the ruleset default applies.
2. **Never 422.** A 422 is "never the expected answer", so `SESSION_START`/`RULES_UPDATE` always get the ACK. If
   compilation fails, we follow Rule Language §1.8 internally: a failed SESSION_START leaves only the default, and a
   failed RULES_UPDATE keeps the previous ruleset. If only some rules fail, the ones that compiled are used.
3. **Duplicates** are compared on the whole payload except `received_at`, which is network-dependent.
4. **Gap timeout.** The timer starts when an event is waiting on a missing earlier seq. When it fires, every missing seq
   below the lowest waiting event is given up at once, so several drops in a row don't stack waits. A later copy of a
   given-up seq gets `409 STALE_SEQ`.
5. **Validation:** a `received_at` earlier than `ts`, negative day counts or a negative `avg_monthly_out`,
   `seq < 1`, `ref_seq < 1` and duplicate account ids in the config are treated as `INVALID_FIELD`. Timestamps must
   match `YYYY-MM-DDTHH:MM:SS+06:00` exactly.
6. Hold capacity is counted per Dhaka clock hour of the held event's `ts`.
7. Money-in, frozen-account and insufficient-funds responses carry no `facts` (they never reach the rule engine).
