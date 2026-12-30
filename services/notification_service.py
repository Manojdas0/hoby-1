from datetime import timedelta
from database.connection import users, notifications, channels
from utils.common import now_utc


def queue_reminders():
    now = now_utc()
    windows = [(days, "days") for days in (7, 3, 1)] + [(1, "hours")]
    for amount, unit in windows:
        delta = timedelta(days=amount) if unit == "days" else timedelta(hours=amount)
        lower, upper = now + delta - timedelta(minutes=30), now + delta + timedelta(minutes=30)
        for sub in users.find({"status": "active", "expiry": {"$gte": lower, "$lt": upper}}).limit(2000):
            key = f"expiry:{sub['user_id']}:{sub['channel_id']}:{sub['expiry'].isoformat()}:{amount}{unit}"
            notifications.update_one({"dedupe_key": key}, {"$setOnInsert": {"dedupe_key": key, "user_id": sub["user_id"],
                "channel_id": sub["channel_id"], "run_at": now, "kind": "expiry_reminder", "amount": amount, "unit": unit,
                "status": "pending", "created_at": now}}, upsert=True)


def send_pending_notifications(bot, batch_size: int = 100):
    for item in notifications.find({"status": "pending", "run_at": {"$lte": now_utc()}}).limit(batch_size):
        claimed = notifications.update_one({"_id": item["_id"], "status": "pending"}, {"$set": {"status": "sending", "claimed_at": now_utc()}})
        if not claimed.modified_count:
            continue
        try:
            channel = channels.find_one({"channel_id": item["channel_id"]}) or {}
            bot.send_message(item["user_id"], f"⏰ Reminder: your subscription for {channel.get('name', item['channel_id'])} expires in {item['amount']} {item['unit']}. Renew to keep access.")
            notifications.update_one({"_id": item["_id"]}, {"$set": {"status": "sent", "sent_at": now_utc()}})
        except Exception as exc:
            notifications.update_one({"_id": item["_id"]}, {"$set": {"status": "failed", "error": str(exc)[:500], "failed_at": now_utc()}})
