from __future__ import annotations
import os
from dataclasses import dataclass
from decimal import Decimal


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    mongo_uri: str = os.getenv("MONGO_URI", "")
    mongo_db: str = os.getenv("MONGO_DB", "subscription_bot")
    owner_admin_id: int = int(os.getenv("OWNER_ADMIN_ID", os.getenv("ADMIN_ID", "0")) or 0)
    upi_id: str = os.getenv("UPI_ID", "").strip()
    contact_username: str = os.getenv("CONTACT_USERNAME", "").strip().lstrip("@")
    currency: str = os.getenv("CURRENCY", "INR").upper()
    razorpay_key_id: str = os.getenv("RAZORPAY_KEY_ID", "").strip()
    razorpay_key_secret: str = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    razorpay_webhook_secret: str = os.getenv("RAZORPAY_WEBHOOK_SECRET", "").strip()
    port: int = int(os.getenv("PORT", "10000"))
    timezone: str = os.getenv("TIMEZONE", "Asia/Kolkata")
    reminder_days: tuple[int, ...] = tuple(int(x) for x in os.getenv("REMINDER_DAYS", "7,3,1").split(",") if x.strip())
    reminder_hours: int = int(os.getenv("REMINDER_HOURS", "1"))
    backup_dir: str = os.getenv("BACKUP_DIR", "backups")
    clone_encryption_key: str = os.getenv("CLONE_ENCRYPTION_KEY", "").strip()
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    allow_public_health: bool = env_bool("ALLOW_PUBLIC_HEALTH", True)

    @property
    def razorpay_enabled(self) -> bool:
        values = (self.razorpay_key_id, self.razorpay_key_secret, self.razorpay_webhook_secret)
        return all(v and v not in {"0", "changeme", "CHANGE_ME"} for v in values)

    def validate(self, service: str) -> None:
        if not self.mongo_uri:
            raise RuntimeError("MONGO_URI is required")
        if service in {"bot", "all"} and (not self.bot_token or self.owner_admin_id <= 0):
            raise RuntimeError("BOT_TOKEN and OWNER_ADMIN_ID (or ADMIN_ID) are required")
        if self.currency != "INR":
            raise RuntimeError("This build's UPI flow is configured for INR only")
        if bool(self.razorpay_key_id or self.razorpay_key_secret or self.razorpay_webhook_secret) and not self.razorpay_enabled:
            raise RuntimeError("Set all three Razorpay credentials, or leave all three empty")

settings = Settings()
