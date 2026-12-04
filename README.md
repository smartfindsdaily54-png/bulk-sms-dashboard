# Bulk SMS Dashboard (Flask + Twilio)

A small, self-hosted web dashboard for consent-based US marketing SMS. It includes CSV imports, consent evidence, a suppression list, campaign drafts/queueing, a separate sending worker, inbound STOP/START handling, and delivery status callbacks.

## Important costs and compliance

- The dashboard software is free/open-source-style sample code, but **Twilio SMS, phone numbers, carrier fees, and registration are not free**.
- US application-to-person SMS from a US 10-digit long-code number requires A2P 10DLC registration. Twilio trial accounts cannot register A2P 10DLC. Check current requirements and charges in Twilio's console.
- Only import people who affirmatively opted in to receive marketing SMS from your business. Keep the actual signup evidence and timestamp. A purchased, scraped, or otherwise unconsented list must not be messaged.
- Configure Twilio Advanced Opt-Out for your Messaging Service. This app also records inbound STOP/START events and suppresses STOP contacts locally.
- START is treated as an explicit re-subscription keyword. Confirm your campaign's opt-in language and process meet applicable law and carrier rules.
- This is a starter application, not legal advice or a production-certified bulk messaging platform.

## 1. Install

Python 3.10+ is recommended.

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

Copy `.env.example` to `.env`, then fill in:
- Twilio Account SID and Auth Token
- Twilio Messaging Service SID
- A long random `FLASK_SECRET_KEY`
- A strong `DASHBOARD_PASSWORD`
- `PUBLIC_BASE_URL` (public HTTPS URL for this app)

Do not commit `.env` or share your Auth Token.

## 2. Twilio setup

1. Create a Twilio account and a Messaging Service.
2. Add an SMS-capable US sender to the service.
3. Complete the required US A2P 10DLC brand/campaign registration for a US 10-digit long code, and wait for approval before marketing sends.
4. Enable/configure Advanced Opt-Out on the Messaging Service (STOP/START/HELP keywords and replies).
5. Set the inbound message webhook to `https://YOUR_PUBLIC_HOST/webhooks/inbound` (HTTP POST).
6. The worker uses a per-message status callback URL under `/webhooks/status`; ensure this URL is publicly reachable over HTTPS.
7. Set `PUBLIC_BASE_URL` to the exact public origin (for example `https://sms.example.com`). Twilio signature validation requires the public URL and request parameters to match.

For local development, use a trusted HTTPS tunnel and put its HTTPS URL in `PUBLIC_BASE_URL`. Do not expose Flask's development server directly to the public internet.

## 3. Run the dashboard and worker

Terminal 1:
```bash
python app.py
```
Open http://127.0.0.1:5000 and sign in with `DASHBOARD_PASSWORD`.

Terminal 2:
```bash
python worker.py
```
Keep the worker running to process queued campaigns. For a real deployment, use a production WSGI server and a process supervisor.

## 4. Import contacts

Use the supplied `contacts_template.csv`. Required columns:

- `phone`: E.164 format, e.g. `+12145550123`
- `consent`: `true` only when explicit consent exists
- `consent_source`: where/how the person opted in
- `consent_at`: timestamp of consent

A row is marked subscribed only if consent is true and both evidence fields are present. CSV imports never reactivate a previously opted-out contact. The dashboard supports manual suppression.

## 5. Campaigns

Create a draft, then queue it. The queue snapshots the currently opted-in contacts (maximum 10,000 per campaign). The worker re-checks consent and suppression immediately before each send. Message text should identify your business and include clear STOP instructions; the worker adds a STOP footer if one is missing.

## 6. Known starter limitations

- SQLite is intended for a single small deployment; use PostgreSQL and a proper job queue for higher scale/multiple workers.
- No automated retries are performed, to avoid accidental duplicate messages.
- Delivery status depends on Twilio's callbacks reaching the app.
- Add your own privacy policy, terms, role-based users, audit exports, retention policy, and monitoring before production use.
- This dashboard does not determine whether a recipient's consent is legally sufficient. You are responsible for validating consent and applicable TCPA/state/carrier rules.
