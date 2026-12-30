from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from database.connection import users, payments, channels, refunds
from utils.common import now_utc
from config import settings


def snapshot():
    approved = list(payments.aggregate([{"$match": {"status": "approved"}}, {"$group": {"_id": None, "revenue": {"$sum": "$amount"}, "count": {"$sum": 1}}}]))
    return {"channels": channels.count_documents({}), "active": users.count_documents({"status": "active", "expiry": {"$gt": now_utc()}}),
            "expired": users.count_documents({"status": "expired"}), "paused": users.count_documents({"status": "paused"}),
            "pending_payments": payments.count_documents({"status": "pending"}), "approved_payments": payments.count_documents({"status": "approved"}),
            "revenue": approved[0]["revenue"] if approved else 0, "updated_at": now_utc()}


def _period_bounds(local_now: datetime, period: str):
    today = local_now.date()
    if period == "today":
        start_date = today
    elif period == "weekly":
        start_date = today - timedelta(days=today.weekday())
    elif period == "monthly":
        start_date = today.replace(day=1)
    else:
        raise ValueError("period must be today, weekly or monthly")
    start_local = datetime.combine(start_date, time.min, tzinfo=local_now.tzinfo)
    return start_local.astimezone(timezone.utc), local_now.astimezone(timezone.utc)


def revenue_report():
    """Gross paid receipts, completed refunds and net revenue in app timezone."""
    local_now = now_utc().astimezone(ZoneInfo(settings.timezone))
    result = {}
    for period in ("today", "weekly", "monthly"):
        start_utc, end_utc = _period_bounds(local_now, period)
        match = {"status": "approved", "$or": [{"approved_at": {"$gte": start_utc, "$lt": end_utc}},
                                                   {"approved_at": {"$exists": False}, "created_at": {"$gte": start_utc, "$lt": end_utc}}]}
        paid = list(payments.aggregate([{"$match": match}, {"$group": {"_id": None, "amount": {"$sum": "$amount"}, "count": {"$sum": 1}}}]))
        refund_rows = list(refunds.aggregate([
            {"$match": {"status": {"$in": ["processed", "manually_confirmed", "processed_by_gateway"]}, "created_at": {"$gte": start_utc, "$lt": end_utc}}},
            {"$group": {"_id": None, "amount": {"$sum": "$amount"}, "count": {"$sum": 1}}}
        ]))
        gross = float(paid[0]["amount"]) if paid else 0.0
        refunded = float(refund_rows[0]["amount"]) if refund_rows else 0.0
        result[period] = {"gross": gross, "refunds": refunded, "net": gross - refunded,
                          "payments": int(paid[0]["count"]) if paid else 0,
                          "refund_count": int(refund_rows[0]["count"]) if refund_rows else 0}
    result["timezone"] = settings.timezone
    return result
