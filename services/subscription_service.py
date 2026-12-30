from datetime import timedelta
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from database.connection import users, payments, channels
from services.audit import log_action
from utils.common import now_utc
from config import settings
from telebot import TeleBot


def activate_subscription(user_id: int, channel_id: int, minutes: int, payment_id: str, actor_id: int | None = None) -> dict:
    payment = payments.find_one({"payment_id": payment_id, "status": "approved"})
    if not payment:
        raise ValueError("Payment must be approved before activation")
    for _ in range(12):
        existing = users.find_one({"user_id": int(user_id), "channel_id": int(channel_id)})
        if existing and payment_id in existing.get("applied_payment_ids", []):
            payments.update_one({"payment_id": payment_id}, {"$set": {"subscription_activated": True, "activated_at": existing.get("updated_at", now_utc())}})
            return existing
        now = now_utc()
        base = existing.get("expiry") if existing else now
        if not base or base < now:
            base = now
        expiry = base + timedelta(minutes=int(minutes))
        if existing:
            result = users.update_one({"_id": existing["_id"], "applied_payment_ids": {"$ne": payment_id}, "expiry": existing.get("expiry")},
                {"$set": {"expiry": expiry, "status": "active", "updated_at": now}, "$addToSet": {"applied_payment_ids": payment_id}})
            if result.modified_count:
                users.update_one({"_id": existing["_id"]}, {"$push": {"history": {"event": "activated_or_extended", "payment_id": payment_id, "minutes": minutes, "at": now}}})
                break
        else:
            try:
                users.insert_one({"user_id": int(user_id), "channel_id": int(channel_id), "expiry": expiry,
                    "status": "active", "paused_remaining_seconds": None, "applied_payment_ids": [payment_id],
                    "created_at": now, "updated_at": now, "history": [{"event": "activated", "payment_id": payment_id, "minutes": minutes, "at": now}]})
                break
            except DuplicateKeyError:
                continue
    else:
        raise RuntimeError("Concurrent subscription update; retry activation")
    # Access delivery is tracked separately from payment activation. A failed invite
    # must not make the payment disappear; the worker retries it.
    invite_url = None
    try:
        channel = channels.find_one({"channel_id": int(channel_id)}) or {}
        access_bot = TeleBot(settings.bot_token, threaded=False)
        # Revoke any older subscription invite before issuing a new one.
        old_invite = users.find_one({"user_id": int(user_id), "channel_id": int(channel_id)}, {"invite_url": 1}) or {}
        if old_invite.get("invite_url"):
            try: access_bot.revoke_chat_invite_link(int(channel_id), old_invite["invite_url"])
            except Exception: pass
        # Join-request invite is bound to this subscriber in the database. It is
        # revoked immediately after the first valid join request, preventing reuse.
        invite = access_bot.create_chat_invite_link(int(channel_id), expire_date=int(expiry.timestamp()),
                                                    creates_join_request=True, name=f"once-{user_id}-{payment_id[:8]}")
        invite_url = invite.invite_link
        users.update_one({"user_id": int(user_id), "channel_id": int(channel_id)},
                         {"$set": {"invite_status": "delivered", "invite_url": invite_url,
                                   "invite_used": False, "invite_created_at": now_utc()}})
        access_bot.send_message(int(user_id), f"✅ Payment approved. Subscription active until {expiry.isoformat()}.\nChannel: {channel.get('name', channel_id)}\n\nYour personal one-time join link (do not forward):\n{invite_url}\n\nThis link will be revoked after the first successful join request.")
    except Exception as exc:
        users.update_one({"user_id": int(user_id), "channel_id": int(channel_id)}, {"$set": {"invite_status": "pending", "invite_error": str(exc)[:500]}})
    payments.update_one({"payment_id": payment_id}, {"$set": {"subscription_activated": True, "activated_at": now_utc(), "invite_status": "delivered" if invite_url else "pending"}})
    log_action(actor_id or 0, "subscription.activate", f"{user_id}:{channel_id}", {"payment_id": payment_id, "minutes": minutes})
    return users.find_one({"user_id": int(user_id), "channel_id": int(channel_id)})


def manual_adjust(user_id: int, channel_id: int, minutes: int, actor_id: int, reason: str):
    now = now_utc()
    row = users.find_one({"user_id": int(user_id), "channel_id": int(channel_id)})
    base = row.get("expiry") if row and row.get("expiry") and row["expiry"] > now else now
    expiry = base + timedelta(minutes=int(minutes))
    users.update_one({"user_id": int(user_id), "channel_id": int(channel_id)},
        {"$set": {"expiry": expiry, "status": "active", "updated_at": now},
         "$setOnInsert": {"created_at": now, "applied_payment_ids": []},
         "$push": {"history": {"event": "admin_adjustment", "minutes": minutes, "reason": reason, "actor_id": actor_id, "at": now}}}, upsert=True)
    log_action(actor_id, "subscription.adjust", f"{user_id}:{channel_id}", {"minutes": minutes, "reason": reason})
    return expiry


def pause_subscription(user_id: int, channel_id: int, actor_id: int):
    row = users.find_one({"user_id": int(user_id), "channel_id": int(channel_id), "status": "active"})
    if not row or not row.get("expiry"):
        raise ValueError("Active subscription not found")
    remaining = max(0, int((row["expiry"] - now_utc()).total_seconds()))
    users.update_one({"_id": row["_id"], "status": "active"}, {"$set": {"status": "paused", "paused_remaining_seconds": remaining, "updated_at": now_utc()}, "$push": {"history": {"event": "paused", "actor_id": actor_id, "at": now_utc()}}})
    log_action(actor_id, "subscription.pause", f"{user_id}:{channel_id}")


def resume_subscription(user_id: int, channel_id: int, actor_id: int):
    row = users.find_one({"user_id": int(user_id), "channel_id": int(channel_id), "status": "paused"})
    if not row:
        raise ValueError("Paused subscription not found")
    expiry = now_utc() + timedelta(seconds=int(row.get("paused_remaining_seconds") or 0))
    users.update_one({"_id": row["_id"], "status": "paused"}, {"$set": {"status": "active", "expiry": expiry, "paused_remaining_seconds": None, "updated_at": now_utc()}, "$push": {"history": {"event": "resumed", "actor_id": actor_id, "at": now_utc()}}})
    log_action(actor_id, "subscription.resume", f"{user_id}:{channel_id}")


def expire_subscriptions(bot):
    now = now_utc()
    for sub in users.find({"status": "active", "expiry": {"$lte": now}}).limit(500):
        claim = users.update_one({"_id": sub["_id"], "status": "active", "expiry": {"$lte": now}}, {"$set": {"status": "expiring", "expiry_claimed_at": now}})
        if not claim.modified_count:
            continue
        try:
            if sub.get("invite_url") and not sub.get("invite_used"):
                try: bot.revoke_chat_invite_link(int(sub["channel_id"]), sub["invite_url"])
                except Exception: pass
            bot.ban_chat_member(int(sub["channel_id"]), int(sub["user_id"]))
            bot.unban_chat_member(int(sub["channel_id"]), int(sub["user_id"]))
            users.update_one({"_id": sub["_id"], "status": "expiring"}, {"$set": {"status": "expired", "expired_at": now_utc()}, "$push": {"history": {"event": "expired", "at": now_utc()}}})
            try:
                bot.send_message(int(sub["user_id"]), "⌛ Your subscription has expired. Use /start with your channel link to renew.")
            except Exception:
                pass
        except Exception as exc:
            users.update_one({"_id": sub["_id"], "status": "expiring"}, {"$set": {"status": "expiry_failed", "last_expiry_error": str(exc)[:500], "last_expiry_error_at": now_utc()}})


def reconcile_expiry_failures(bot):
    for sub in users.find({"status": "expiry_failed"}).limit(100):
        users.update_one({"_id": sub["_id"], "status": "expiry_failed"}, {"$set": {"status": "active", "expiry": now_utc() - timedelta(seconds=1)}})
    expire_subscriptions(bot)


def retry_pending_invites():
    access_bot = TeleBot(settings.bot_token, threaded=False)
    for sub in users.find({"status": "active", "invite_status": "pending"}).limit(100):
        try:
            invite = access_bot.create_chat_invite_link(int(sub["channel_id"]), expire_date=int(sub["expiry"].timestamp()),
                                                        creates_join_request=True, name=f"once-retry-{sub['user_id']}")
            users.update_one({"_id": sub["_id"]}, {"$set": {"invite_status": "delivered", "invite_url": invite.invite_link,
                                                               "invite_used": False, "invite_delivered_at": now_utc()}})
            access_bot.send_message(int(sub["user_id"]), f"Your personal one-time subscription link is ready (do not forward): {invite.invite_link}")
        except Exception as exc:
            users.update_one({"_id": sub["_id"]}, {"$set": {"invite_error": str(exc)[:500], "invite_retry_at": now_utc()}})
