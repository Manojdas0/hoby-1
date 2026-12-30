from __future__ import annotations
import os
from cryptography.fernet import Fernet, InvalidToken
from telebot import TeleBot
from config import settings
from database.connection import clones, clone_author_access, admins, database_for_bot
from services.audit import log_action
from utils.common import now_utc


def _fernet() -> Fernet:
    key = settings.clone_encryption_key
    if not key:
        raise RuntimeError("CLONE_ENCRYPTION_KEY is not configured")
    try:
        return Fernet(key.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("CLONE_ENCRYPTION_KEY must be a valid Fernet key") from exc


def validate_token(token: str) -> dict:
    token = token.strip()
    if len(token) < 30 or ":" not in token:
        raise ValueError("Invalid Telegram bot token format")
    info = TeleBot(token, threaded=False).get_me()
    return {"bot_id": int(info.id), "username": info.username or "", "name": info.first_name or "Bot"}


def add_clone(actor_id: int, token: str) -> dict:
    meta = validate_token(token)
    encrypted = _fernet().encrypt(token.strip().encode()).decode()
    clones.update_one({"bot_id": meta["bot_id"]}, {"$set": {**meta, "token_encrypted": encrypted, "active": True, "status": "starting", "updated_at": now_utc()}, "$setOnInsert": {"created_at": now_utc(), "created_by": int(actor_id)}}, upsert=True)
    log_action(actor_id, "clone.add", str(meta["bot_id"]), {"username": meta["username"]})
    return meta


def token_for(row: dict) -> str:
    try:
        return _fernet().decrypt(row["token_encrypted"].encode()).decode()
    except (InvalidToken, KeyError) as exc:
        raise RuntimeError("Stored clone token cannot be decrypted; check CLONE_ENCRYPTION_KEY") from exc


def remove_clone(actor_id: int, bot_id: int) -> None:
    row = clones.find_one({"bot_id": int(bot_id)})
    if not row:
        raise ValueError("Clone not found")
    clones.update_one({"bot_id": int(bot_id)}, {"$set": {"active": False, "status": "stopped", "token_encrypted": "", "updated_at": now_utc()}})
    clone_author_access.update_many({"bot_instance_id": str(int(bot_id))}, {"$set": {"active": False, "updated_at": now_utc()}})
    log_action(actor_id, "clone.remove", str(bot_id))


def assign_author(actor_id: int, user_id: int, bot_id: int) -> None:
    row = clones.find_one({"bot_id": int(bot_id), "active": True})
    if not row:
        raise ValueError("Active clone not found")
    tenant = database_for_bot(bot_id)
    tenant.clone_author_access.create_index([("user_id", 1), ("bot_instance_id", 1)], unique=True)
    tenant.clone_author_access.update_one(
        {"user_id": int(user_id), "bot_instance_id": str(int(bot_id))},
        {"$set": {"user_id": int(user_id), "bot_instance_id": str(int(bot_id)), "bot_id": int(bot_id),
                  "active": True, "granted_by": int(actor_id), "updated_at": now_utc()},
         "$setOnInsert": {"created_at": now_utc()}}, upsert=True)
    tenant.admins.update_one({"user_id": int(user_id)},
        {"$set": {"user_id": int(user_id), "role": "author", "active": True, "updated_at": now_utc()},
         "$setOnInsert": {"created_at": now_utc()}}, upsert=True)
    log_action(actor_id, "clone.author.add", str(user_id), {"bot_id": int(bot_id)})

def remove_author(actor_id: int, user_id: int, bot_id: int) -> None:
    row = clones.find_one({"bot_id": int(bot_id)})
    if not row:
        raise ValueError("Clone not found")
    tenant = database_for_bot(bot_id)
    tenant.clone_author_access.update_one(
        {"user_id": int(user_id), "bot_instance_id": str(int(bot_id))},
        {"$set": {"active": False, "updated_at": now_utc()}})
    if not tenant.clone_author_access.find_one({"user_id": int(user_id), "active": True}):
        tenant.admins.update_one({"user_id": int(user_id), "role": "author"},
            {"$set": {"active": False, "updated_at": now_utc()}})
    log_action(actor_id, "clone.author.remove", str(user_id), {"bot_id": int(bot_id)})
