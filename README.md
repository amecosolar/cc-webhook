# Ameco CallConfident DeviceChecker Webhook

A tiny Flask service that receives async DeviceChecker callbacks from
[CallConfident](https://app.callconfident.com) and exposes them through a few
authenticated GET endpoints. Designed to run on Render's free tier with no
persistent storage (in-memory only).

## Use case

Before purchasing new phone numbers from RingCentral, run them through CC's
DeviceChecker for accurate per-carrier (T-Mobile / Verizon / AT&T) spam
detection. CC processes the batch async and POSTs results to this webhook.
The webhook holds them in memory so we can poll a few minutes later to see
which numbers are clean.

## Endpoints

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| POST | `/webhook` | ApiKey in body | Receives CC DeviceChecker callbacks |
| GET | `/health` | none | Liveness probe |
| GET | `/` | none | Service banner |
| GET | `/latest?n=20` | Bearer | Most recent N events |
| GET | `/by-phone/<phone>` | Bearer | All events for a phone (10-digit) |
| GET | `/by-request/<id>` | Bearer | All events for a CC ApiRequestId |
| GET | `/stats` | Bearer | Counts + last-received timestamp |
| POST | `/clear` | Bearer | Wipes the in-memory store (testing) |

Authenticated endpoints expect `Authorization: Bearer <SHARED_SECRET>`.

## Environment variables

| Name | Required | Notes |
|------|----------|-------|
| `ACCOUNT_API_KEY` | yes | Your CC account API key. Webhook rejects callbacks whose `ApiKey` body field doesn't match. |
| `SHARED_SECRET` | yes | Long random string. Used as the Bearer token for GET endpoints. |
| `MAX_EVENTS` | no | In-memory ring buffer size. Default `500`. |

Generate `SHARED_SECRET` with `openssl rand -hex 32`.

## Render setup (free tier)

1. Push this repo to GitHub (e.g. `amecosolar/cc-webhook`).
2. In the Render dashboard: **New + → Blueprint → connect this repo.**
3. Render reads `render.yaml` and creates a new service named
   `ameco-cc-webhook` on the free plan. **This is a brand-new service —
   nothing about any existing Render services on your account is touched.**
4. When prompted, set the two env vars:
   - `ACCOUNT_API_KEY` = your CC API key (from `config/credentials.json` →
     `callconfident.api_key`).
   - `SHARED_SECRET` = the random string you generated.
5. Wait ~2 min for the first deploy. Render assigns a URL:
   `https://ameco-cc-webhook.onrender.com` (or similar — check the dashboard).
6. Test the deploy: `curl https://<your-url>.onrender.com/health` → should
   return `{"ok": true, "ts": "..."}`.

## Configure CallConfident

In CallConfident: account profile → DeviceChecker webhook URL. Set it to:

```
https://<your-render-url>.onrender.com/webhook
```

## Trigger DeviceChecker

```javascript
fetch('https://api.callconfident.com/DeviceChecker', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    apiKey: 'YOUR_CC_API_KEY',
    phone: '2135167890',
    pingTypes: '1',          // 1 = DeviceSpamCheckByCarrier
    sourceTypeId: '2'
  })
}).then(r => r.json()).then(console.log)
```

Response is immediate with an `ApiRequestId`. CC POSTs the actual result to
your webhook a few minutes later. Then fetch results:

```bash
curl -H "Authorization: Bearer $SHARED_SECRET" \
  https://<your-render-url>.onrender.com/by-request/<ApiRequestId>
```

Or by phone:

```bash
curl -H "Authorization: Bearer $SHARED_SECRET" \
  https://<your-render-url>.onrender.com/by-phone/2135167890
```

## Free tier caveats

- Render's free web services spin down after ~15 min of inactivity. Cold-start
  adds ~30 s.
- When the service spins down, the in-memory store is **wiped**. That's fine
  for our workflow (results are only useful for ~5–10 min after a batch).
- To keep it warm during a batch: ping `/health` once a minute after triggering
  DeviceChecker.

## Local development

```bash
pip install -r requirements.txt
ACCOUNT_API_KEY=test SHARED_SECRET=test python app.py
# then in another shell:
curl -X POST localhost:5000/webhook -H 'Content-Type: application/json' \
  -d '{"ApiKey":"test","Phone":"2135164178","IsSpamDetected":true,"ApiRequestId":12345}'
curl -H 'Authorization: Bearer test' localhost:5000/latest
```
