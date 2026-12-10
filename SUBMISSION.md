# Submission package: Night Watch (Mission 01)

Deadline **10:00 PM BST, 10 Dec 2026**. Form: https://forms.gle/BvwozQyVdn9UKAJm9

## 1. Form answers
| Field | Value |
|---|---|
| Email | (team lead's registered email) |
| Team name | (exactly as registered) |
| Reference ID | (from the registration email) |
| Deployed URL | `https://<railway-domain>`: **no trailing slash** |
| GitHub repo | https://github.com/morgenstern4/AI-HACKATHON |
| Video link | YouTube unlisted or Drive "anyone with the link" |

## 2. Final checks against the live URL (run in this order)
```bash
python -m tests.smoke https://<railway-domain>                  # 16 checks, no LLM quota used
python -m tests.replay tests/night0.json https://<railway-domain>  # Night 0, expect 7/7 (2 Gemini calls the first time)
curl https://<railway-domain>/health                             # {"status":"ok"}
```

## 3. Freeze steps (from ~9:15 PM)
1. Railway: 1 replica, **Serverless / app sleeping OFF**, variables `GEMINI_API_KEY`, `GEMINI_API_KEY_2`,
   `GEMINI_API_KEY_3`, `GROQ_API_KEY` set. Checks in section 2 pass.
2. Note the deployed commit hash (Railway → Deployments, or `git log -1` of what was deployed).
3. Railway → Settings → **turn off auto-deploy** (disconnect the GitHub trigger).
4. Push ONE README-only commit filling in "Deployed URL" and "Deployed commit". It must not redeploy (step 3).
5. Record the video, submit the form before 10:00 PM.
6. Repo owner: repo **public by 10:05 PM** (private until 10:00).
7. After 10:00 PM: **no commits, no redeploys, no variable changes** until 14 Dec 10:00 PM. Keep the service up.
8. After the evaluation ends: revoke and regenerate every API key (they were shared in chat).

## 4. Video script (1–2 min, a team member's own voice: AI voices are not allowed)
1. **(0:00–0:15)** "We are <team>. Night Watch is a real-time fraud rule engine. This is our live service on Railway."
   Open `https://<domain>/health` in the browser.
2. **(0:15–0:45)** In a terminal run `python -m tests.smoke https://<domain>`: point at the error codes
   (MALFORMED_JSON, UNKNOWN_SESSION, PAYLOAD_MISMATCH, STALE_SEQ), the 30-request burst that never overdraws,
   and the gap timeout.
3. **(0:45–1:05)** Run `python -m tests.replay tests/night0.json https://<domain>`: 7/7, including the
   out-of-order wave and the English rules translated live into the HOLD on seq 6.
4. **(1:05–1:45)** Code tour:
   - `app/session.py`: one worker per night applies events strictly in seq order: re-ordering, gap timeout,
     duplicates, the ledger and the 7-step decision pipeline.
   - `app/features.py`: every fact and feature of the keyword table, computed from the night's history.
   - `app/rules.py`: strict-typed rule evaluation; missing facts make a leaf false.
   - `app/compiler.py`: English rule → compiled rule through a chain of free LLM APIs (Gemini, Groq),
     one request per ruleset, cached, validated, and checked that every value appears in the text.
5. **(1:45–2:00)** "Assumptions are listed in the README. Thank you."
