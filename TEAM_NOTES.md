# Team notes: Night Watch (Mission 01)

Status as of ~7:15 PM, 10 Dec. Read this first, then `README.md`.

## 1. The problem in one paragraph
We run a bank's real-time fraud rule engine. The grader streams simulated "nights" of events to
`POST /decide`, one JSON event per call, and compares our JSON answer field by field. Every night is
its own `session_id`. Events can arrive **out of order, duplicated, late or never**, so we must re-order
them by `seq`. We keep **balances, holds and freezes**, and evaluate **fraud rules written in plain English**
that can be replaced mid-night. We answer within **8 s**. Marks: Facts & features 18, Rule engine 14,
Concurrency 12, Out-of-order 12, Consequences/Taka 12, Ledger 10, Idempotency 9, Validation 7, Isolation 6.

## 2. Status
| Part | Status |
|---|---|
| `/health`, `/decide`, all 400/409 errors | Done, tested |
| Re-ordering, gap timeout (1.5 s), duplicates, STALE_SEQ, PAYLOAD_MISMATCH | Done, tested |
| Ledger: debits, holds, analyst verdicts, INTERNAL credit, freeze, hold capacity per hour | Done, tested |
| All ~50 facts/features of the keyword table | Done (Night 0 values match) |
| Rule evaluation (strict types, missing-fact rules, not/any/all) | Done, tested |
| **English → rule translation** | **Done (free APIs):** chain gemini-3.5-flash → gemini-3.5-flash-lite → Groq, one request per ruleset. 12/12 on `compile_check`, Night 0 7/7 live (1.9 s) |
| Deployment (Railway) | **Not done yet** |
| Submission form, video | Not done |

Tests: Night 0 practice file **7/7 correct**; our edge-case suite **38/38**.

## 3. (Decided: free provider chain, see README → Rule compilation) How rules get translated
Rule texts arrive as free English *during the 48 h evaluation*, so the **server itself** must translate
them. Chat subscriptions (Claude free, Puku) do not give a server API. Puku documents no public API.
Options:
1. **Add $5 credit to the Anthropic account** (console.anthropic.com → Plans & Billing). It works at once:
   the key is already in the local `.env`. Each rule text is translated once and cached; with Haiku/Sonnet
   the whole evaluation costs well under $5. **Recommended, and no code change needed.**
2. **Free Google Gemini API key** (aistudio.google.com). We add a Gemini call (about 30 min of work).
   Free-tier rate limits could slow bursts of new rules.
3. **Hand-written English parser** (no model). Free, but less accurate and about 2 h of work.

Whichever we pick, ~44 marks depend on translation quality, so test it with `python -m tests.compile_check`.

## 4. Code map (`app/`)
| File | Read this to explain... |
|---|---|
| `main.py` | HTTP layer: parse body → `MALFORMED_JSON`; `validate()`; `UNKNOWN_SESSION` / `UNKNOWN_ACCOUNT`; hand to session |
| `validate.py` | Every field of every event type: `MISSING_FIELD` (absent or null) vs `INVALID_FIELD` (wrong type/value) vs `UNKNOWN_TYPE` |
| `session.py` | **The heart.** `submit()` = duplicate / stale / park-and-wait. `_drain()` processes in seq order. `_give_up()` = gap timeout. `_money_out()` = pipeline steps 2-7. `_verdict()` = analyst verdicts |
| `features.py` | Keyword table: event fields, built-in facts (`account.balance`, `txn.hour`, ...), and `FEATURES` (one line per feature: types counted, key, window, includes-current?, aggregation) |
| `rules.py` | `eval_leaf` (operators, strict types, missing → false), `eval_cond` (all/any/not), `run_rules` (priority order, stop, combine, facts) |
| `compiler.py` + `prompt.py` | English → JSON rule via Claude, validation, literal-value sanity check, cache |
| `util.py` | Timestamp parsing, strict JSON types, dotted paths |

Key design points to be able to explain:
- **One asyncio process, one worker per night**, so each night's events are applied strictly one at a time in seq order.
  That's how "30 requests at once on the same account" stays correct (no locks needed).
- **Out-of-order:** a request for seq 7 waits (up to the gap timeout) until 1..6 are done; its HTTP response is
  sent only when it's actually processed.
- **Duplicates:** we store each answer under its seq and replay it exactly (`received_at` is ignored when comparing).
- **We never answer 422.** The expected answer to a rules event is always ACK. Translation starts in the background
  the moment the rules arrive, and only money events wait for it.

## 5. Assumptions (organizers did not answer these questions on Discord)
- Several matched rules without stop: **most severe decision wins** (DECLINE > HOLD > APPROVE).
  `reason_codes` = reasons of all matched rules in order, de-duplicated, `NONE` dropped.
  To change this, edit the end of `run_rules()` in `app/rules.py`.
- Gap timeout with several missing seqs: when the timer fires, all missing seqs below the lowest waiting event are given up.
- Full list in README → Assumptions.

## 6. How to run / test
```powershell
cd night-watch
python -m venv .venv; .venv\Scripts\activate; pip install -r requirements.txt
uvicorn app.main:app --port 8000 --workers 1          # local server
$env:COMPILE_CACHE="tests/night0_cache.json"; python -m tests.replay tests/night0.json   # Night 0
python -m tests.test_edge                              # edge cases
python -m tests.replay tests/night0.json https://OUR-URL   # against the live deployment
python -m tests.compile_check                          # translation accuracy (needs a working key in .env)
```
`.env` (git-ignored, never commit it) holds `GEMINI_API_KEY`, `GEMINI_API_KEY_2`, `GEMINI_API_KEY_3` (each project = its own free quota) and `GROQ_API_KEY`. The app reads it automatically.
**Don't burn Gemini quota testing**: the free daily quota resets at 2 PM BST, so tonight's tests count against the grader's first day.

## 7. Deploy (Railway)
1. railway.app → New Project → Deploy from GitHub repo → `morgenstern4/AI-HACKATHON` (it finds the `Dockerfile`).
2. Variables: `GEMINI_API_KEY`, `GEMINI_API_KEY_2`, `GEMINI_API_KEY_3`, `GROQ_API_KEY`.
3. Settings → Networking → Generate Domain. Keep **1 replica**, because state lives in memory.
4. Check `https://<domain>/health`, then run the Night 0 replay against it.

## 8. Guidelines checklist (from Discord + context)
- [ ] Public **HTTPS** URL that doesn't sleep (no localhost / ngrok). `GET /health` → 200 `{"status":"ok"}`.
- [ ] README has setup, stack, libraries, **AI tools used**, assumptions, **deployed commit hash** and URL.
  Note: a commit can't contain its own hash. Deploy commit X, **turn off auto-deploy**, then push a README-only commit saying "deployed: X".
- [ ] Repo **private until 10:00 PM**, then **public by 10:05 PM**.
- [ ] Submission form before 10:00 PM: https://forms.gle/BvwozQyVdn9UKAJm9 (team name exactly as registered,
  reference ID, base URL **without a trailing slash**, repo link, video link).
- [ ] Video 1-2 min (tie-break only): live URL, a few requests incl. an error, short code tour. **AI voice is NOT allowed.**
- [ ] After 10 PM: **no commits, no redeploys** until 14 Dec 10 PM. If it goes down we lose tests; if it changes, score = 0.
- [ ] Every member must be able to explain the code (section 4 above).
- [ ] Don't share the problem/solution with other teams during the round.
- [ ] After the event: delete and regenerate the API key (it was shared in chat).

## 9. Suggested timeline
| Time | What |
|---|---|
| now | Decide section 3; deploy skeleton to Railway |
| +30 min | Translation working + `compile_check` passing; replay Night 0 on live URL |
| 9:15 PM | Freeze code. Final deploy, turn off auto-deploy, README hash/URL commit |
| 9:30 PM | Record video, fill the form |
| 10:00 PM | Submissions close → make repo public by 10:05 |
