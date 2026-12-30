from __future__ import annotations
import json, logging
from flask import Flask, request, jsonify, abort
from config import settings
from database.connection import ping, client, clones, tenant_settings
from services.payment_service import verify_webhook, process_razorpay_event, process_tenant_webhook, _credential_box
from utils.common import now_utc
from services.clone_service import token_for

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
log = logging.getLogger(__name__)

@app.get("/")
def health():
    try:
        ping()
        return jsonify({"status": "ok", "service": "subscription-webhook", "database": "connected", "time": now_utc().isoformat()}), 200
    except Exception:
        log.exception("Health check failed")
        return jsonify({"status": "degraded", "database": "unavailable"}), 503

@app.get("/healthz")
def healthz():
    return jsonify({"status": "ok"}), 200

@app.post("/razorpay/webhook")
def razorpay_webhook():
    raw = request.get_data(cache=False)
    signature = request.headers.get("X-Razorpay-Signature", "")
    if not verify_webhook(raw, signature):
        abort(400, "Invalid webhook signature")
    try:
        payload = json.loads(raw.decode("utf-8"))
        result = process_razorpay_event(payload)
        return jsonify({"received": True, "result": result}), 200
    except Exception as exc:
        # Non-2xx asks Razorpay to retry. The event ID unique index prevents duplicate application.
        log.exception("Webhook processing failed")
        return jsonify({"error": str(exc)[:200]}), 500

@app.post("/razorpay/webhook/<int:bot_id>")
def clone_razorpay_webhook(bot_id: int):
    """Each clone gets a webhook endpoint routed to its own database and secret."""
    clone = clones.find_one({"bot_id": int(bot_id), "active": True})
    if not clone: abort(404, "Clone not found or disabled")
    tenant = client[f"{settings.mongo_db}_tenant_{int(bot_id)}"]
    cfgrow = tenant.tenant_settings.find_one({"_id": "payment_config"}) or {}
    if not cfgrow.get("credentials_encrypted"): abort(503, "Clone Razorpay credentials are not configured")
    try:
        import json, hmac, hashlib
        cfg = json.loads(_credential_box().decrypt(cfgrow["credentials_encrypted"].encode()).decode())
    except Exception:
        abort(503, "Clone payment credentials cannot be decrypted")
    raw = request.get_data(cache=False)
    signature = request.headers.get("X-Razorpay-Signature", "")
    expected = hmac.new(cfg["razorpay_webhook_secret"].encode(), raw, hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature): abort(400, "Invalid webhook signature")
    try:
        from services.clone_service import token_for
        result = process_tenant_webhook(json.loads(raw.decode("utf-8")), tenant, token_for(clone))
        return jsonify({"received": True, "bot_id": bot_id, "result": result}), 200
    except Exception as exc:
        log.exception("Clone Razorpay webhook failed for bot %s", bot_id)
        return jsonify({"error": str(exc)[:200]}), 500
