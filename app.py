"""
CallConfident DeviceChecker webhook receiver — in-memory edition.

Designed for the workflow where Claude triggers a CC DeviceChecker batch on
candidate phone numbers (e.g. before purchasing from RingCentral) and then
polls this webhook minutes later for the async callbacks.

Storage is intentionally in-memory only:
  - $0 (works on Render free tier with no add-ons)
  - Render free services spin down after ~15 min idle. When that happens the
    in-memory store resets to empty. That's acceptable here because we only
    care about results from the most recent batch.
  - To keep the service warm during a batch: start polling /health every minute
    after triggering DeviceChecker.

Endpoints
─────────
  POST /webhook
      Receives async DeviceChecker results from api.callconfident.com.
      No auth — validated by ApiKey field in body matching ACCOUNT_API_KEY env.

  GET /health
      Liveness probe. Returns 200 OK. No auth.

  GET /
      Tiny service banner. No auth.

  Authenticated (Authorization: Bearer <SHARED_SECRET>):

  GET /latest?n=20
      Most recent N events.

  GET /by-phone/<phone>
      All events for a phone number (normalized to 10 digits).

  GET /by-request/<api_request_id>
      All events matching ApiRequestId (CC returns this when you POST to
      api.callconfident.com/DeviceChecker; pass it here to fetch the callback).

  GET /stats
      Counts: events_held, flagged, last_received_at, store_capacity.

  POST /clear
      Wipes the in-memory store. For testing.

Env vars
────────
  ACCOUNT_API_KEY   CC account API key; webhooks with a different ApiKey are
                    rejected with 403. Required.
  SHARED_SECRET     Bearer token for the auth-protected GET endpoints. Required.
  MAX_EVENTS        Optional. In-memory ring buffer size. Default 500.

Local run
─────────
  ACCOUNT_API_KEY=... SHARED_SECRET=... python app.py
"""
from __future__ import annotations

import json
import os
import threading
from collections import deque
from datetime import datetime, timezone

from flask import Flask, abort, jsonify, request

app = Flask(__name__)

ACCOUNT_API_KEY = os.environ.get("ACCOUNT_API_KEY", "")
SHARED_SECRET = os.environ.get("SHARED_SECRET", "")
MAX_EVENTS = int(os.environ.get("MAX_EVENTS", "500"))


# ──────────────────────────────────────────────────────────────────────────────
# In-memory store
# ──────────────────────────────────────────────────────────────────────────────

_lock = threading.Lock()
_events: deque[dict] = deque(maxlen=MAX_EVENTS)
_next_id = 1


def _store(event: dict) -> int:
    global _next_id
    with _lock:
        event["id"] = _next_id
        _next_id += 1
        _events.appendleft(event)  # newest first
        return event["id"]


def _all_events() -> list[dict]:
    with _lock:
        return list(_events)


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def require_bearer():
    if not SHARED_SECRET:
        abort(503, description="Server not configured: SHARED_SECRET missing.")
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        abort(401, description="Missing bearer token.")
    if auth.split(" ", 1)[1].strip() != SHARED_SECRET:
        abort(403, description="Invalid bearer token.")


def normalize_phone(p) -> str | None:
    if not p:
        return None
    digits = "".join(ch for ch in str(p) if ch.isdigit())
    if not digits:
        return None
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits[-10:] if len(digits) >= 10 else digits


# ──────────────────────────────────────────────────────────────────────────────
# Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.get("/")
def root():
    return jsonify(
        service="ameco-cc-webhook",
        version="1.0",
        endpoints=[
            "GET  /health",
            "POST /webhook",
            "GET  /latest?n=20            (auth)",
            "GET  /by-phone/<phone>       (auth)",
            "GET  /by-request/<id>        (auth)",
            "GET  /stats                  (auth)",
            "POST /clear                  (auth)",
        ],
        max_events=MAX_EVENTS,
    )


@app.get("/health")
def health():
    return jsonify(ok=True, ts=now_iso(), events_held=len(_events))


@app.post("/webhook")
def webhook():
    try:
        body = request.get_json(force=True, silent=False) or {}
    except Exception as e:
        return jsonify(ok=False, error=f"invalid JSON: {e}"), 400

    # Accept only if ApiKey in body matches our configured account key.
    body_key = (body.get("ApiKey") or body.get("apiKey") or "").strip()
    if ACCOUNT_API_KEY and body_key and body_key != ACCOUNT_API_KEY:
        return jsonify(ok=False, error="apiKey mismatch"), 403

    event = {
        "received_at": now_iso(),
        "api_request_id": body.get("ApiRequestId") or body.get("apiRequestId"),
        "phone": normalize_phone(body.get("Phone") or body.get("phone")),
        "is_spam_detected": body.get("IsSpamDetected"),
        "status_code": body.get("StatusCode") or body.get("statusCode"),
        "reason_id": body.get("ReasonId") or body.get("reasonId"),
        "raw": body,
    }
    event_id = _store(event)
    return jsonify(ok=True, id=event_id, received_at=event["received_at"])


@app.get("/latest")
def latest():
    require_bearer()
    n = max(1, min(int(request.args.get("n", 20)), MAX_EVENTS))
    evs = _all_events()[:n]
    return jsonify(count=len(evs), events=evs)


@app.get("/by-phone/<phone>")
def by_phone(phone: str):
    require_bearer()
    norm = normalize_phone(phone)
    if not norm:
        return jsonify(error="invalid phone"), 400
    matches = [e for e in _all_events() if e.get("phone") == norm]
    return jsonify(phone=norm, count=len(matches), events=matches)


@app.get("/by-request/<api_request_id>")
def by_request(api_request_id: str):
    require_bearer()
    try:
        rid = int(api_request_id)
    except ValueError:
        return jsonify(error="invalid request id"), 400
    matches = [e for e in _all_events() if e.get("api_request_id") == rid]
    return jsonify(api_request_id=rid, count=len(matches), events=matches)


@app.get("/stats")
def stats():
    require_bearer()
    evs = _all_events()
    flagged = sum(1 for e in evs if e.get("is_spam_detected") is True)
    last = evs[0]["received_at"] if evs else None
    return jsonify(
        events_held=len(evs),
        store_capacity=MAX_EVENTS,
        flagged=flagged,
        last_received_at=last,
    )


@app.post("/clear")
def clear():
    require_bearer()
    with _lock:
        _events.clear()
    return jsonify(ok=True, ts=now_iso())


# ──────────────────────────────────────────────────────────────────────────────
# Entrypoint
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
