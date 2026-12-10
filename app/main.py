"""Night Watch HTTP API: GET /health and POST /decide."""
import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .features import MONEY_IN, MONEY_OUT
from .session import Session
from .validate import validate

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None)
SESSIONS = {}


def error(status, code):
    return JSONResponse({"error": code}, status_code=status)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        event = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return error(400, "MALFORMED_JSON")
    if not isinstance(event, dict):
        return error(400, "MALFORMED_JSON")

    code = validate(event)
    if code:
        return error(400, code)

    sid = event["session_id"]
    session = SESSIONS.get(sid)
    if session is None:
        if event["type"] != "SESSION_START":
            return error(400, "UNKNOWN_SESSION")
        session = SESSIONS[sid] = Session(event)

    etype = event["type"]
    if etype in MONEY_IN or etype in MONEY_OUT:
        if event["account_id"] not in session.balance:
            return error(400, "UNKNOWN_ACCOUNT")
        if (etype == "TRANSFER" and event["rail"] == "INTERNAL"
                and event["counterparty"]["account_id"] not in session.balance):
            return error(400, "UNKNOWN_ACCOUNT")

    status, body = await session.submit(event)
    return JSONResponse(body, status_code=status)
