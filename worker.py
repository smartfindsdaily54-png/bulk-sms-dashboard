import os, sqlite3, time
from datetime import datetime, timezone
from dotenv import load_dotenv
from twilio.rest import Client

load_dotenv()
DB_PATH = os.getenv("DATABASE_PATH", "sms_dashboard.db")
SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
SERVICE = os.getenv("TWILIO_MESSAGING_SERVICE_SID", "")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
DELAY = float(os.getenv("SMS_DELAY_SECONDS", "1.5"))

if not all([SID, TOKEN, SERVICE]):
    raise SystemExit("Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_MESSAGING_SERVICE_SID in .env")
if not PUBLIC_BASE_URL.startswith("https://"):
    raise SystemExit("Set PUBLIC_BASE_URL to your public HTTPS dashboard URL for Twilio callbacks.")

client = Client(SID, TOKEN)

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def connect():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con

def run():
    print("SMS worker running. Press Ctrl+C to stop.")
    while True:
        with connect() as con:
            campaign = con.execute("SELECT * FROM campaigns WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
            if not campaign:
                time.sleep(2)
                continue
            delivery = con.execute("""
                SELECT d.id delivery_id, d.contact_id, c.phone
                FROM deliveries d JOIN contacts c ON c.id=d.contact_id
                WHERE d.campaign_id=? AND d.status='queued'
                  AND c.opted_in=1 AND c.opted_out_at IS NULL
                ORDER BY d.id LIMIT 1
            """, (campaign["id"],)).fetchone()
            if not delivery:
                con.execute("UPDATE campaigns SET status='completed', finished_at=? WHERE id=?",
                            (now(), campaign["id"]))
                print(f"Campaign {campaign['id']} completed.")
                continue
            # Mark as processing to avoid duplicate sends if multiple workers are started.
            changed = con.execute("UPDATE deliveries SET status='sending', updated_at=? WHERE id=? AND status='queued'",
                                  (now(), delivery["delivery_id"])).rowcount
            if not changed:
                continue
        body = campaign["body"]
        if "reply stop" not in body.lower():
            body += " Reply STOP to unsubscribe."
        callback = (f"{PUBLIC_BASE_URL}/webhooks/status?campaign_id={campaign['id']}"
                    f"&contact_id={delivery['contact_id']}")
        try:
            msg = client.messages.create(
                messaging_service_sid=SERVICE,
                to=delivery["phone"],
                body=body,
                status_callback=callback
            )
            with connect() as con:
                con.execute("UPDATE deliveries SET message_sid=?, status=?, updated_at=? WHERE id=?",
                            (msg.sid, msg.status or "queued", now(), delivery["delivery_id"]))
            print(f"Submitted {delivery['phone']} ({msg.sid})")
        except Exception as exc:
            with connect() as con:
                con.execute("UPDATE deliveries SET status='failed', error=?, updated_at=? WHERE id=?",
                            (str(exc)[:500], now(), delivery["delivery_id"]))
            print(f"Failed {delivery['phone']}: {exc}")
        time.sleep(DELAY)

if __name__ == "__main__":
    run()
