import os
from config import settings
from database.connection import clone_author_access
from database.connection import admins
from services.audit import log_action
from utils.common import now_utc

ROLE_PERMISSIONS = {
    "owner": {"*"},
    "super_admin": {"channels", "users", "payments", "refunds", "broadcast", "analytics", "admins", "backup", "clones"},
    "payment_admin": {"payments", "refunds", "users"},
    "channel_admin": {"channels", "users"},
    "support_admin": {"users", "channels"},
    "analyst": {"analytics"},
    # Authors are restricted to the specific clone they were assigned to.
    "author": {"channels", "users", "analytics"},
}


def bootstrap_owner():
    if settings.owner_admin_id:
        admins.update_one({"user_id": settings.owner_admin_id}, {"$set": {"user_id": settings.owner_admin_id,
            "role": "owner", "active": True, "updated_at": now_utc()}, "$setOnInsert": {"created_at": now_utc()}}, upsert=True)


def role_of(user_id: int) -> str | None:
    row = admins.find_one({"user_id": int(user_id), "active": True})
    if row:
        return row.get("role")
    return "owner" if int(user_id) == settings.owner_admin_id else None


def can(user_id: int, permission: str) -> bool:
    role = role_of(user_id)
    if not role:
        return False
    if role == "author":
        instance_id = os.getenv("BOT_INSTANCE_ID", "primary")
        assignment = clone_author_access.find_one({
            "user_id": int(user_id), "bot_instance_id": instance_id, "active": True
        })
        return bool(assignment and permission in ROLE_PERMISSIONS["author"])
    return "*" in ROLE_PERMISSIONS.get(role, set()) or permission in ROLE_PERMISSIONS.get(role, set())


def add_admin(actor_id: int, user_id: int, role: str):
    if role not in ROLE_PERMISSIONS or role == "owner":
        raise ValueError("Invalid admin role")
    admins.update_one({"user_id": int(user_id)}, {"$set": {"role": role, "active": True, "updated_at": now_utc()}, "$setOnInsert": {"created_at": now_utc()}}, upsert=True)
    log_action(actor_id, "admin.add", str(user_id), {"role": role})


def remove_admin(actor_id: int, user_id: int):
    if int(user_id) == settings.owner_admin_id:
        raise ValueError("Owner admin cannot be removed")
    admins.update_one({"user_id": int(user_id)}, {"$set": {"active": False, "updated_at": now_utc()}})
    log_action(actor_id, "admin.remove", str(user_id))
