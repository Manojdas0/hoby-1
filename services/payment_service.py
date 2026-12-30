from __future__ import annotations
import hashlib, hmac, uuid, json
from cryptography.fernet import Fernet, InvalidToken
from decimal import Decimal
from urllib.parse import quote
import razorpay
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from database.connection import payments, payment_events, channels, refunds, system_settings, tenant_settings, BOT_INSTANCE_ID
from config import settings
from services.subscription_service import activate_subscription
from services.audit import log_action
from utils.common import now_utc

def _credential_box():
    if not settings.clone_encryption_key:
        raise RuntimeError("CLONE_ENCRYPTION_KEY is required to encrypt per-bot payment credentials")
    return Fernet(settings.clone_encryption_key.encode("ascii"))

def payment_config() -> dict:
    row = tenant_settings.find_one({"_id": "payment_config"}) or {}
    is_primary = BOT_INSTANCE_ID in {"", "primary"}
    cfg = {"upi_id": row.get("upi_id", settings.upi_id if is_primary else ""),
           "razorpay_key_id": settings.razorpay_key_id if is_primary else "",
           "razorpay_key_secret": settings.razorpay_key_secret if is_primary else "",
           "razorpay_webhook_secret": settings.razorpay_webhook_secret if is_primary else ""}
    if row.get("credentials_encrypted"):
        try:
            decoded = _credential_box().decrypt(row["credentials_encrypted"].encode()).decode()
            creds = json.loads(decoded)
            cfg.update(creds)
        except Exception as exc:
            raise RuntimeError("Cannot decrypt this bot's payment credentials; verify CLONE_ENCRYPTION_KEY") from exc
    return cfg

def get_upi_id() -> str:
    return payment_config()["upi_id"]

def configure_payment_credentials(actor_id: int, *, upi_id: str | None = None, key_id: str | None = None,
                                  key_secret: str | None = None, webhook_secret: str | None = None) -> None:
    updates = {"updated_at": now_utc(), "updated_by": int(actor_id)}
    if upi_id is not None: updates["upi_id"] = upi_id.strip()
    if any(x is not None for x in (key_id, key_secret, webhook_secret)):
        old = payment_config()
        creds = {"razorpay_key_id": key_id.strip() if key_id is not None else old["razorpay_key_id"],
                 "razorpay_key_secret": key_secret.strip() if key_secret is not None else old["razorpay_key_secret"],
                 "razorpay_webhook_secret": webhook_secret.strip() if webhook_secret is not None else old["razorpay_webhook_secret"]}
        updates["credentials_encrypted"] = _credential_box().encrypt(json.dumps(creds).encode()).decode()
    tenant_settings.update_one({"_id": "payment_config"}, {"$set": updates}, upsert=True)
    log_action(actor_id, "payments.credentials.update", "payment_config", {"upi_changed": upi_id is not None, "razorpay_changed": any(x is not None for x in (key_id, key_secret, webhook_secret))})

def get_razorpay_client():
    cfg = payment_config()
    if not all(cfg.get(k) for k in ("razorpay_key_id", "razorpay_key_secret", "razorpay_webhook_secret")):
        return None
    return razorpay.Client(auth=(cfg["razorpay_key_id"], cfg["razorpay_key_secret"]))


def is_razorpay_enabled() -> bool:
    """Runtime admin switch; defaults to credential availability on first boot."""
    row = system_settings.find_one({"_id": "payments"}) or {}
    cfg = payment_config()
    configured = all(cfg.get(k) for k in ("razorpay_key_id", "razorpay_key_secret", "razorpay_webhook_secret"))
    return bool(row.get("razorpay_enabled", configured)) and configured


def set_razorpay_enabled(enabled: bool, admin_id: int) -> bool:
    if enabled and get_razorpay_client() is None:
        raise ValueError("This bot has no complete Razorpay credentials configured. Use /razorpaykeys in this bot first.")
    system_settings.update_one({"_id": "payments"}, {"$set": {"razorpay_enabled": bool(enabled), "updated_at": now_utc(), "updated_by": int(admin_id)}}, upsert=True)
    log_action(admin_id, "settings.razorpay", "payments", {"enabled": bool(enabled)})
    return bool(enabled)


def create_payment(user_id: int, channel_id: int, minutes: int, amount: float, method: str) -> str:
    payment_id = uuid.uuid4().hex
    payments.insert_one({"payment_id": payment_id, "user_id": int(user_id), "channel_id": int(channel_id),
        "minutes": int(minutes), "amount": float(amount), "currency": "INR", "method": method,
        "status": "pending", "subscription_activated": False, "created_at": now_utc()})
    return payment_id


def create_razorpay_link(payment_id: str) -> str:
    razorpay_client = get_razorpay_client()
    if not is_razorpay_enabled() or not razorpay_client:
        raise RuntimeError("Razorpay payments are currently disabled by admin")
    payment = payments.find_one({"payment_id": payment_id, "method": "razorpay", "status": "pending"})
    if not payment:
        raise ValueError("Payment request not found")
    channel = channels.find_one({"channel_id": payment["channel_id"]}) or {}
    link = razorpay_client.payment_link.create({"amount": int(Decimal(str(payment["amount"])) * 100), "currency": "INR",
        "accept_partial": False, "reference_id": payment_id,
        "description": f"Subscription {channel.get('name', payment['channel_id'])} / {payment['minutes']} minutes",
        "notify": {"sms": False, "email": False}, "reminder_enable": False,
        "notes": {"payment_id": payment_id, "telegram_user_id": str(payment["user_id"]), "channel_id": str(payment["channel_id"])}})
    payments.update_one({"payment_id": payment_id}, {"$set": {"razorpay_payment_link_id": link["id"], "razorpay_short_url": link["short_url"]}})
    return link["short_url"]


def submit_manual_utr(payment_id: str, user_id: int, utr: str, screenshot_file_id: str):
    normalized = utr.strip().upper()
    # The partial unique index rejects reuse of a submitted UTR.
    payments.update_one({"payment_id": payment_id, "user_id": int(user_id), "method": "manual", "status": "pending"},
        {"$set": {"utr": utr, "utr_normalized": normalized, "screenshot_file_id": screenshot_file_id, "submitted_at": now_utc()}})


def approve_manual(payment_id: str, admin_id: int):
    payment = payments.find_one_and_update({"payment_id": payment_id, "method": "manual", "status": "pending", "utr_normalized": {"$exists": True}},
        {"$set": {"status": "approved", "approved_by": admin_id, "approved_at": now_utc()}}, return_document=ReturnDocument.AFTER)
    if not payment:
        raise ValueError("Payment not found, already processed, or UTR not submitted")
    try:
        activate_subscription(payment["user_id"], payment["channel_id"], payment["minutes"], payment_id, admin_id)
    except Exception:
        payments.update_one({"payment_id": payment_id}, {"$set": {"activation_error": "Activation pending retry"}})
        raise
    log_action(admin_id, "payment.approve", payment_id)
    return payment


def reject_manual(payment_id: str, admin_id: int, reason: str = ""):
    result = payments.update_one({"payment_id": payment_id, "method": "manual", "status": "pending"},
        {"$set": {"status": "rejected", "rejected_by": admin_id, "rejected_at": now_utc(), "rejection_reason": reason}})
    if not result.modified_count:
        raise ValueError("Payment not found or already processed")
    log_action(admin_id, "payment.reject", payment_id, {"reason": reason})


def verify_webhook(raw_body: bytes, signature: str) -> bool:
    cfg = payment_config()
    if not all(cfg.get(k) for k in ("razorpay_key_id", "razorpay_key_secret", "razorpay_webhook_secret")) or not signature:
        return False
    expected = hmac.new(cfg["razorpay_webhook_secret"].encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def process_razorpay_event(payload: dict):
    event_id = payload.get("id")
    event_name = payload.get("event")
    if not event_id:
        raise ValueError("Webhook event id missing")
    try:
        payment_events.insert_one({"event_id": event_id, "event": event_name, "received_at": now_utc(), "status": "received", "payload": payload})
    except DuplicateKeyError:
        prior = payment_events.find_one({"event_id": event_id}) or {}
        if prior.get("status") == "processed":
            return "duplicate_event"
        # A prior attempt failed before completion; safely retry processing it.
    if event_name != "payment_link.paid":
        payment_events.update_one({"event_id": event_id}, {"$set": {"status": "processed", "processed_at": now_utc()}})
        return "ignored"
    entity = payload["payload"]["payment_link"]["entity"]
    payment_id = entity.get("reference_id")
    if not payment_id:
        raise ValueError("Payment reference missing")
    payment = payments.find_one({"payment_id": payment_id, "method": "razorpay"})
    if not payment:
        raise ValueError("Unknown payment reference")
    expected_amount = int(Decimal(str(payment["amount"])) * 100)
    if int(entity.get("amount", -1)) != expected_amount or entity.get("currency") != payment.get("currency", "INR"):
        raise ValueError("Payment amount/currency mismatch")
    if entity.get("status") != "paid":
        raise ValueError("Payment link is not marked paid")
    stored_link_id = payment.get("razorpay_payment_link_id")
    if stored_link_id and entity.get("id") != stored_link_id:
        raise ValueError("Payment link ID mismatch")
    payment_entity = payload.get("payload", {}).get("payment", {}).get("entity", {})
    if not payment_entity or payment_entity.get("status") != "captured":
        raise ValueError("Captured payment entity is missing or invalid")
    claimed = payments.find_one_and_update({"payment_id": payment_id, "status": "pending"},
        {"$set": {"status": "approved", "approved_at": now_utc(), "gateway_event_id": event_id,
                  "razorpay_payment_id": payment_entity.get("id"), "razorpay_payment_link_status": entity.get("status")}},
        return_document=ReturnDocument.AFTER)
    if claimed:
        activate_subscription(payment["user_id"], payment["channel_id"], payment["minutes"], payment_id)
        payment_events.update_one({"event_id": event_id}, {"$set": {"status": "processed", "processed_at": now_utc()}})
        return "approved"
    payment_events.update_one({"event_id": event_id}, {"$set": {"status": "processed", "processed_at": now_utc()}})
    return "duplicate_or_already_processed"


def create_refund(payment_id: str, admin_id: int, amount: float | None = None, reason: str = ""):
    payment = payments.find_one({"payment_id": payment_id, "status": "approved"})
    if not payment:
        raise ValueError("Approved payment not found")
    refund_id = uuid.uuid4().hex
    refund_amount = float(amount if amount is not None else payment["amount"])
    if refund_amount <= 0 or refund_amount > float(payment["amount"]):
        raise ValueError("Refund amount must be positive and no greater than the payment")
    record = {"refund_id": refund_id, "payment_id": payment_id, "user_id": payment["user_id"], "amount": refund_amount,
              "reason": reason, "status": "pending", "created_by": admin_id, "created_at": now_utc()}
    if payment["method"] == "razorpay":
        razorpay_client = get_razorpay_client()
        if not razorpay_client or not payment.get("razorpay_payment_id"):
            raise ValueError("Verified Razorpay payment ID unavailable; cannot issue gateway refund")
        result = razorpay_client.payment.refund(payment["razorpay_payment_id"], {"amount": int(Decimal(str(refund_amount)) * 100), "notes": {"refund_id": refund_id, "reason": reason[:200]}})
        record.update({"status": result.get("status", "processed"), "razorpay_refund_id": result.get("id"), "gateway_response": result})
    else:
        # UPI refunds are external bank/UPI actions; never claim money was returned here.
        record["status"] = "awaiting_manual_refund_confirmation"
    refunds.insert_one(record)
    payments.update_one({"payment_id": payment_id}, {"$push": {"refund_ids": refund_id}})
    log_action(admin_id, "refund.create", refund_id, {"payment_id": payment_id, "amount": refund_amount})
    return record


def process_tenant_webhook(payload: dict, tenant_db, bot_token: str):
    """Process a clone's Razorpay event against only that clone's isolated DB."""
    event_id = payload.get("id")
    if not event_id: raise ValueError("Webhook event id missing")
    events = tenant_db.payment_events
    tenant_payments = tenant_db.payments
    try:
        events.insert_one({"event_id": event_id, "event": payload.get("event"), "received_at": now_utc(), "status": "received"})
    except DuplicateKeyError:
        prior = events.find_one({"event_id": event_id}) or {}
        if prior.get("status") == "processed": return "duplicate_event"
    if payload.get("event") != "payment_link.paid":
        events.update_one({"event_id": event_id}, {"$set": {"status": "processed", "processed_at": now_utc()}})
        return "ignored"
    entity = payload["payload"]["payment_link"]["entity"]
    payment_id = entity.get("reference_id")
    payment = tenant_payments.find_one({"payment_id": payment_id, "method": "razorpay"})
    if not payment: raise ValueError("Unknown payment reference for this bot")
    expected_amount = int(Decimal(str(payment["amount"])) * 100)
    if int(entity.get("amount", -1)) != expected_amount or entity.get("currency") != payment.get("currency", "INR") or entity.get("status") != "paid":
        raise ValueError("Payment amount, currency or status mismatch")
    if payment.get("razorpay_payment_link_id") and entity.get("id") != payment.get("razorpay_payment_link_id"):
        raise ValueError("Payment link ID mismatch")
    pe = payload.get("payload", {}).get("payment", {}).get("entity", {})
    if not pe or pe.get("status") != "captured": raise ValueError("Captured payment entity is missing")
    claimed = tenant_payments.find_one_and_update({"payment_id": payment_id, "status": "pending"},
        {"$set": {"status": "approved", "approved_at": now_utc(), "gateway_event_id": event_id, "razorpay_payment_id": pe.get("id")}}, return_document=ReturnDocument.AFTER)
    if claimed:
        from datetime import timedelta
        from telebot import TeleBot
        users_col, channels_col = tenant_db.users, tenant_db.channels
        now = now_utc(); existing = users_col.find_one({"user_id": int(payment["user_id"]), "channel_id": int(payment["channel_id"])})
        base = existing.get("expiry") if existing and existing.get("expiry") and existing["expiry"] > now else now
        expiry = base + timedelta(minutes=int(payment["minutes"]))
        if existing:
            users_col.update_one({"_id": existing["_id"]}, {"$set": {"expiry": expiry, "status": "active", "updated_at": now}, "$addToSet": {"applied_payment_ids": payment_id}})
        else:
            users_col.insert_one({"user_id": int(payment["user_id"]), "channel_id": int(payment["channel_id"]), "expiry": expiry, "status": "active", "applied_payment_ids": [payment_id], "created_at": now, "updated_at": now})
        channel = channels_col.find_one({"channel_id": int(payment["channel_id"])}) or {}
        access_bot = TeleBot(bot_token, threaded=False)
        invite = access_bot.create_chat_invite_link(int(payment["channel_id"]), expire_date=int(expiry.timestamp()), creates_join_request=True, name=f"once-{payment['user_id']}-{payment_id[:8]}")
        users_col.update_one({"user_id": int(payment["user_id"]), "channel_id": int(payment["channel_id"])}, {"$set": {"invite_url": invite.invite_link, "invite_status": "delivered", "invite_used": False}})
        access_bot.send_message(int(payment["user_id"]), f"Payment approved. Your subscription is active until {expiry.isoformat()}.\nChannel: {channel.get('name', payment['channel_id'])}\nOne-time link: {invite.invite_link}")
        tenant_payments.update_one({"payment_id": payment_id}, {"$set": {"subscription_activated": True, "invite_status": "delivered"}})
    events.update_one({"event_id": event_id}, {"$set": {"status": "processed", "processed_at": now_utc()}})
    return "approved" if claimed else "duplicate_or_already_processed"
