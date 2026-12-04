import csv, io, os, sqlite3
from datetime import datetime, timezone
from functools import wraps

from dotenv import load_dotenv
from flask import Flask, flash, redirect, render_template, request, session, url_for, abort
from flask_wtf.csrf import CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix
from twilio.request_validator import RequestValidator

load_dotenv()
app = Flask(__name__)
# Trust Render's reverse-proxy headers so Twilio HTTPS webhook signatures validate.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "change-this-before-deploying")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
csrf = CSRFProtect(app)

DB_PATH = os.getenv("DATABASE_PATH", "sms_dashboard.db")
ADMIN_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
VALIDATE_SIGNATURES = os.getenv("TWILIO_VALIDATE_SIGNATURE", "true").lower() == "true"

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS contacts (
            id INTEGER PRIMARY KEY, phone TEXT UNIQUE NOT NULL,
            opted_in INTEGER NOT NULL DEFAULT 0, consent_source TEXT,
            consent_at TEXT, opted_out_at TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS campaigns (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft', created_at TEXT NOT NULL,
            queued_at TEXT, finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS deliveries (
            id INTEGER PRIMARY KEY, campaign_id INTEGER NOT NULL,
            contact_id INTEGER NOT NULL, message_sid TEXT UNIQUE,
            status TEXT NOT NULL DEFAULT 'queued', error TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(campaign_id, contact_id),
            FOREIGN KEY(campaign_id) REFERENCES campaigns(id),
            FOREIGN KEY(contact_id) REFERENCES contacts(id)
        );
        CREATE TABLE IF NOT EXISTS inbound_events (
            id INTEGER PRIMARY KEY, phone TEXT NOT NULL, keyword TEXT,
            body TEXT, received_at TEXT NOT NULL
        );
        """)
init_db()

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

@app.before_request
def require_configured_password():
    # Require an admin password in .env; this avoids exposing an open dashboard.
    if request.endpoint not in ("login", "static", "inbound", "status") and not ADMIN_PASSWORD:
        abort(503, "Set DASHBOARD_PASSWORD in .env before using the dashboard.")

def verify_twilio_request():
    if not VALIDATE_SIGNATURES:
        return True
    if not TWILIO_AUTH_TOKEN:
        return False
    signature = request.headers.get("X-Twilio-Signature", "")
    validator = RequestValidator(TWILIO_AUTH_TOKEN)
    return validator.validate(request.url, request.form, signature)

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if request.form.get("password", "") == ADMIN_PASSWORD and ADMIN_PASSWORD:
            session["logged_in"] = True
            return redirect(url_for("dashboard"))
        flash("Incorrect password.", "danger")
    return render_template("login.html")

@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/")
@login_required
def dashboard():
    with db() as con:
        stats = {
            "contacts": con.execute("SELECT COUNT(*) FROM contacts").fetchone()[0],
            "subscribed": con.execute("SELECT COUNT(*) FROM contacts WHERE opted_in=1 AND opted_out_at IS NULL").fetchone()[0],
            "suppressed": con.execute("SELECT COUNT(*) FROM contacts WHERE opted_out_at IS NOT NULL").fetchone()[0],
            "campaigns": con.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0],
        }
        campaigns = con.execute("""
            SELECT c.*,
            COUNT(d.id) AS total,
            SUM(CASE WHEN d.status IN ('sent','delivered','undelivered','failed') THEN 1 ELSE 0 END) AS processed,
            SUM(CASE WHEN d.status='delivered' THEN 1 ELSE 0 END) AS delivered
            FROM campaigns c LEFT JOIN deliveries d ON d.campaign_id=c.id
            GROUP BY c.id ORDER BY c.id DESC LIMIT 20
        """).fetchall()
    return render_template("dashboard.html", stats=stats, campaigns=campaigns)

@app.route("/contacts", methods=["GET", "POST"])
@login_required
def contacts():
    if request.method == "POST":
        upload = request.files.get("csv_file")
        if not upload or not upload.filename.lower().endswith(".csv"):
            flash("Upload a .csv file.", "danger")
            return redirect(url_for("contacts"))
        try:
            text = upload.stream.read().decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text))
            required = {"phone", "consent", "consent_source", "consent_at"}
            if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                raise ValueError("CSV needs columns: phone, consent, consent_source, consent_at")
            added = skipped = 0
            with db() as con:
                for row in reader:
                    phone = (row.get("phone") or "").strip()
                    consent = (row.get("consent") or "").strip().lower() in ("true", "yes", "1")
                    source = (row.get("consent_source") or "").strip()
                    consent_at = (row.get("consent_at") or "").strip()
                    if not (phone.startswith("+") and phone[1:].isdigit() and 8 <= len(phone) <= 16):
                        skipped += 1; continue
                    # Import as subscribed only when the CSV explicitly records consent evidence.
                    opted_in = int(consent and bool(source) and bool(consent_at))
                    existing = con.execute("SELECT id, opted_out_at FROM contacts WHERE phone=?", (phone,)).fetchone()
                    if existing:
                        # Never overwrite a previous opt-out through CSV import.
                        if not existing["opted_out_at"] and opted_in:
                            con.execute("UPDATE contacts SET opted_in=1, consent_source=?, consent_at=? WHERE id=?",
                                        (source, consent_at, existing["id"]))
                        skipped += 1
                    else:
                        con.execute("""INSERT INTO contacts(phone,opted_in,consent_source,consent_at,created_at)
                                       VALUES(?,?,?,?,?)""",
                                    (phone, opted_in, source if opted_in else None,
                                     consent_at if opted_in else None, now()))
                        added += 1
            flash(f"Imported {added} new contacts. Skipped {skipped} invalid or duplicate rows.", "success")
        except Exception as exc:
            flash(f"Import failed: {exc}", "danger")
        return redirect(url_for("contacts"))
    with db() as con:
        rows = con.execute("SELECT * FROM contacts ORDER BY id DESC LIMIT 500").fetchall()
    return render_template("contacts.html", contacts=rows)

@app.route("/contacts/<int:contact_id>/suppress", methods=["POST"])
@login_required
def suppress_contact(contact_id):
    with db() as con:
        con.execute("UPDATE contacts SET opted_in=0, opted_out_at=? WHERE id=?", (now(), contact_id))
    flash("Contact suppressed; future campaigns will skip this number.", "success")
    return redirect(url_for("contacts"))

@app.route("/campaigns/new", methods=["GET", "POST"])
@login_required
def new_campaign():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        body = request.form.get("body", "").strip()
        if not name or not body:
            flash("Campaign name and message are required.", "danger")
        elif len(body) > 1400:
            flash("Message is too long (maximum 1,400 characters before the opt-out footer).", "danger")
        else:
            with db() as con:
                con.execute("INSERT INTO campaigns(name,body,created_at) VALUES(?,?,?)", (name, body, now()))
            flash("Draft campaign created.", "success")
            return redirect(url_for("dashboard"))
    return render_template("campaign_new.html")

@app.route("/campaigns/<int:campaign_id>/queue", methods=["POST"])
@login_required
def queue_campaign(campaign_id):
    with db() as con:
        campaign = con.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        if not campaign or campaign["status"] != "draft":
            flash("Only draft campaigns can be queued.", "danger")
            return redirect(url_for("dashboard"))
        contacts = con.execute("""SELECT id FROM contacts
                                  WHERE opted_in=1 AND opted_out_at IS NULL
                                  ORDER BY id LIMIT 10000""").fetchall()
        if not contacts:
            flash("No currently opted-in contacts are eligible.", "warning")
            return redirect(url_for("dashboard"))
        for contact in contacts:
            con.execute("""INSERT OR IGNORE INTO deliveries
                           (campaign_id,contact_id,status,updated_at) VALUES(?,?,?,?)""",
                        (campaign_id, contact["id"], "queued", now()))
        con.execute("UPDATE campaigns SET status='queued', queued_at=? WHERE id=?", (now(), campaign_id))
    flash(f"Campaign queued for {len(contacts)} opted-in contacts. Start the worker to send.", "success")
    return redirect(url_for("dashboard"))

@app.route("/campaigns/<int:campaign_id>")
@login_required
def campaign_detail(campaign_id):
    with db() as con:
        campaign = con.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        if not campaign: abort(404)
        deliveries = con.execute("""SELECT d.*, c.phone FROM deliveries d
                                    JOIN contacts c ON c.id=d.contact_id
                                    WHERE d.campaign_id=? ORDER BY d.id DESC LIMIT 500""",
                                 (campaign_id,)).fetchall()
        counts = con.execute("""SELECT status, COUNT(*) n FROM deliveries
                                WHERE campaign_id=? GROUP BY status""", (campaign_id,)).fetchall()
    return render_template("campaign_detail.html", campaign=campaign, deliveries=deliveries, counts=counts)

@app.route("/webhooks/inbound", methods=["POST"])
@csrf.exempt
def inbound():
    if not verify_twilio_request():
        abort(403)
    phone = request.form.get("From", "").strip()
    body = request.form.get("Body", "").strip()
    keyword = body.split()[0].upper() if body else ""
    with db() as con:
        con.execute("INSERT INTO inbound_events(phone,keyword,body,received_at) VALUES(?,?,?,?)",
                    (phone, keyword, body[:1000], now()))
        if keyword in {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT"}:
            con.execute("UPDATE contacts SET opted_in=0, opted_out_at=? WHERE phone=?", (now(), phone))
        elif keyword in {"START", "UNSTOP"}:
            # Explicit inbound re-subscription; keep an audit trail in consent_source.
            con.execute("""INSERT INTO contacts(phone,opted_in,consent_source,consent_at,created_at)
                           VALUES(?,1,'SMS keyword START',?,?)
                           ON CONFLICT(phone) DO UPDATE SET opted_in=1, consent_source='SMS keyword START',
                           consent_at=excluded.consent_at, opted_out_at=NULL""", (phone, now(), now()))
    # Configure Twilio Advanced Opt-Out on the Messaging Service for carrier-side keyword handling.
    return ("", 204)

@app.route("/webhooks/status", methods=["POST"])
@csrf.exempt
def status():
    if not verify_twilio_request():
        abort(403)
    sid = request.form.get("MessageSid", "")
    message_status = request.form.get("MessageStatus", "unknown").lower()
    error_code = request.form.get("ErrorCode", "")
    with db() as con:
        con.execute("""UPDATE deliveries SET status=?, error=?, updated_at=?
                       WHERE message_sid=?""",
                    (message_status, error_code or None, now(), sid))
    return ("", 204)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=False)
