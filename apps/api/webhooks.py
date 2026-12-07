import os
import logging
import requests
from fastapi import APIRouter, Request, HTTPException
from svix.webhooks import Webhook, WebhookVerificationError
import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv()

router = APIRouter()
logger = logging.getLogger("clerk_webhook")

CLERK_TEST_USER_ID = "user_2g7np7Hrk0SN6kj5EDMLDaKNL0S"

def get_db_conn():
    return psycopg2.connect(
        host=os.getenv("DB_HOST"),
        port=os.getenv("DB_PORT", 5432),
        dbname=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        cursor_factory=psycopg2.extras.RealDictCursor,
    )

def notify_new_signup(email: str, username: str, clerk_id: str):
    """Best-effort — a signup should never fail because this did. Mirrors
    the contact form's Resend call (apps/web/src/app/api/contact/route.ts),
    just from the API side since this webhook is where signups land."""
    resend_key = os.getenv("RESEND_API_KEY")
    if not resend_key:
        logger.warning("RESEND_API_KEY not set — skipping new-signup notification")
        return
    try:
        res = requests.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {resend_key}", "Content-Type": "application/json"},
            json={
                "from": "Timbermap <notifications@timbermap.com>",
                "to": ["sebastian@timbermap.com"],
                "subject": f"New signup — {email or username}",
                "html": f"""
                  <div style="font-family:-apple-system,sans-serif;max-width:560px;margin:0 auto;padding:2rem;background:#f8faf8;border-radius:12px;">
                    <div style="background:#2C5F45;padding:1.25rem 1.5rem;border-radius:8px;margin-bottom:1.5rem;">
                      <h2 style="color:white;margin:0;font-size:1.1rem;font-weight:500;">New Timbermap signup</h2>
                    </div>
                    <table style="width:100%;border-collapse:collapse;">
                      <tr><td style="padding:8px 0;color:#666;font-size:0.85rem;width:90px;vertical-align:top;">Email</td><td style="padding:8px 0;font-weight:500;color:#1a2e1e;">{email or '—'}</td></tr>
                      <tr><td style="padding:8px 0;color:#666;font-size:0.85rem;vertical-align:top;">Username</td><td style="padding:8px 0;color:#1a2e1e;">{username}</td></tr>
                      <tr><td style="padding:8px 0;color:#666;font-size:0.85rem;vertical-align:top;">Clerk ID</td><td style="padding:8px 0;color:#1a2e1e;font-family:monospace;font-size:0.8rem;">{clerk_id}</td></tr>
                    </table>
                  </div>
                """,
            },
            timeout=10,
        )
        if not res.ok:
            logger.error("Resend new-signup notification failed: %s", res.text)
    except Exception as e:
        logger.error("Resend new-signup notification error: %s", e)


_email_nullable_ensured = False

def ensure_email_nullable(conn):
    """users.email is UNIQUE but was also NOT NULL — a user with no email
    yet (Clerk test events, phone/SSO-only signups) has nothing valid to
    store: '' collides with any other empty-email row under the UNIQUE
    constraint, so NULL (exempt from UNIQUE) is the only option, but the
    NOT NULL constraint blocked that too. Idempotent — DROP NOT NULL on an
    already-nullable column is a no-op, not an error."""
    global _email_nullable_ensured
    if _email_nullable_ensured:
        return
    cur = conn.cursor()
    cur.execute("ALTER TABLE users ALTER COLUMN email DROP NOT NULL")
    conn.commit()
    cur.close()
    _email_nullable_ensured = True

@router.post("/webhooks/clerk")
async def clerk_webhook(request: Request):
    payload = await request.body()
    headers = dict(request.headers)
    secret = os.getenv("CLERK_WEBHOOK_SECRET")

    try:
        wh = Webhook(secret)
        event = wh.verify(payload, headers)
    except WebhookVerificationError:
        raise HTTPException(status_code=400, detail="Invalid signature")

    event_type = event.get("type")
    data = event.get("data", {})
    logger.warning("CLERK_WEBHOOK event=%s data=%s", event_type, data)

    # Clerk's "Send test event" button always uses this same fixed fake user
    # (John Doe) on every Clerk instance, not a random one — skip it so test
    # clicks from the Dashboard don't create a real row in production.
    if CLERK_TEST_USER_ID in str(data):
        return {"status": "ok", "test_event_skipped": True}

    if event_type == "user.created":
        clerk_id = data.get("id")
        email_addresses = data.get("email_addresses") or []
        email = email_addresses[0].get("email_address", "") if email_addresses else ""
        username = data.get("username") or (email.split("@")[0] if email else clerk_id[-8:])

        conn = get_db_conn()
        ensure_email_nullable(conn)
        cur = conn.cursor()
        # Every user gets a personal account by default. If they're actually
        # joining someone else's org, the organizationMembership.created
        # event (which follows shortly after for invited signups) moves
        # them onto the org's account instead.
        cur.execute("INSERT INTO accounts DEFAULT VALUES RETURNING id")
        account_id = cur.fetchone()["id"]
        cur.execute("""
            INSERT INTO users (clerk_id, email, username, account_id)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (clerk_id) DO NOTHING
            RETURNING id
        """, (clerk_id, email or None, username, account_id))
        new_user = cur.fetchone()
        # Free models are a base entitlement, not something anyone has to
        # activate — grant them immediately so they're already active/visible.
        if new_user:
            cur.execute("""
                INSERT INTO user_model_permissions (user_id, model_id)
                SELECT %s, id FROM models WHERE is_free = true AND is_active = true
                ON CONFLICT DO NOTHING
            """, (new_user["id"],))
        conn.commit()
        cur.close()
        conn.close()

        if new_user:
            notify_new_signup(email, username, clerk_id)

    elif event_type == "user.deleted":
        clerk_id = data.get("id")
        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute("DELETE FROM users WHERE clerk_id = %s", (clerk_id,))
        conn.commit()
        cur.close()
        conn.close()

    elif event_type == "organization.created":
        # Fired when the org itself is created — Clerk does not reliably
        # follow this with a separate organizationMembership.created event
        # for the creator, so this is the one place that's guaranteed to
        # fire. Adopt the creator's existing personal account as the org's
        # shared account, same as the "first membership" branch below.
        org_id  = data.get("id")
        user_id = data.get("created_by")
        if org_id and user_id:
            conn = get_db_conn()
            cur = conn.cursor()
            # Same "teams are a paid-plan perk" gate as the app's own team
            # creation (database.create_team) — Clerk Organizations is a
            # parallel path the frontend no longer exposes, but Clerk-side
            # org creation (dashboard/API) still fires this event, so it
            # needs the same restriction or it'd be a free way to become a
            # team admin.
            cur.execute(
                "SELECT plan FROM accounts WHERE id = (SELECT account_id FROM users WHERE clerk_id = %s)",
                (user_id,),
            )
            acct = cur.fetchone()
            if acct and acct["plan"] != "basic":
                cur.execute("""
                    UPDATE accounts SET clerk_org_id = %s
                    WHERE id = (SELECT account_id FROM users WHERE clerk_id = %s)
                      AND clerk_org_id IS NULL
                """, (org_id, user_id))
                cur.execute(
                    "UPDATE users SET org_role = 'admin' WHERE clerk_id = %s",
                    (user_id,),
                )
                conn.commit()
            cur.close()
            conn.close()

    elif event_type == "organizationMembership.created":
        org_id   = data.get("organization", {}).get("id")
        user_id  = data.get("public_user_data", {}).get("user_id")
        role     = data.get("role", "")  # "org:admin" or "org:member"
        org_role = "admin" if role.endswith("admin") else "member"

        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute("SELECT id FROM accounts WHERE clerk_org_id = %s", (org_id,))
        account = cur.fetchone()
        if not account:
            # First membership event for this org — this is the creator.
            # Adopt their existing personal account as the org's account
            # rather than spinning up a new one. Same paid-plan gate as
            # organization.created above — only applies to the admin/creator
            # path, not to members joining below.
            cur.execute(
                "SELECT plan FROM accounts WHERE id = (SELECT account_id FROM users WHERE clerk_id = %s)",
                (user_id,),
            )
            acct = cur.fetchone()
            if not acct or acct["plan"] == "basic":
                cur.close()
                conn.close()
                return {"status": "ok"}
            cur.execute("""
                UPDATE accounts SET clerk_org_id = %s
                WHERE id = (SELECT account_id FROM users WHERE clerk_id = %s)
                RETURNING id
            """, (org_id, user_id))
            account = cur.fetchone()
        else:
            # An invited member joining an existing org — move them onto
            # the org's shared account. Their old personal account (if any)
            # is simply left behind, unused.
            cur.execute(
                "UPDATE users SET account_id = %s WHERE clerk_id = %s",
                (account["id"], user_id),
            )
        cur.execute(
            "UPDATE users SET org_role = %s WHERE clerk_id = %s",
            (org_role, user_id),
        )
        conn.commit()
        cur.close()
        conn.close()

    elif event_type == "organizationMembership.deleted":
        user_id = data.get("public_user_data", {}).get("user_id")
        conn = get_db_conn()
        cur = conn.cursor()
        # Removed from the org — give them back a personal account rather
        # than leaving them attached to their former team's shared quota.
        cur.execute("INSERT INTO accounts DEFAULT VALUES RETURNING id")
        new_account_id = cur.fetchone()["id"]
        cur.execute(
            "UPDATE users SET account_id = %s, org_role = NULL WHERE clerk_id = %s",
            (new_account_id, user_id),
        )
        conn.commit()
        cur.close()
        conn.close()

    return {"status": "ok"}
