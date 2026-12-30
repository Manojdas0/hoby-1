from database.connection import audit_logs
from utils.common import now_utc


def log_action(actor_id: int, action: str, target: str = "", details: dict | None = None):
    audit_logs.insert_one({"actor_id": int(actor_id), "action": action, "target": target,
                           "details": details or {}, "created_at": now_utc()})
