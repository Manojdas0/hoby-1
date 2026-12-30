import os
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import PyMongoError
from config import settings

client = MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=10000, connectTimeoutMS=10000, retryWrites=True)
# Master bot uses the base database. Every clone runs in its own database namespace.
BOT_INSTANCE_ID = os.getenv("BOT_INSTANCE_ID", "primary")
MASTER_DB = client[settings.mongo_db]
TENANT_DB_NAME = settings.mongo_db if BOT_INSTANCE_ID in {"", "primary"} else f"{settings.mongo_db}_tenant_{BOT_INSTANCE_ID}"
db = client[TENANT_DB_NAME]
channels = db.channels
users = db.users
payments = db.payments
states = db.user_states
admins = db.admins
audit_logs = db.audit_logs
payment_events = db.payment_events
notifications = db.notifications
refunds = db.refunds
broadcasts = db.broadcasts
system_settings = db.system_settings
jobs = db.jobs
clones = db.clones
clone_author_access = db.clone_author_access
tenant_settings = db.tenant_settings

def database_for_bot(bot_id: int):
    """Return isolated database for a cloned bot ID."""
    return client[f"{settings.mongo_db}_tenant_{int(bot_id)}"]


def ensure_indexes() -> None:
    channels.create_index([("channel_id", ASCENDING)], unique=True)
    users.create_index([("user_id", ASCENDING), ("channel_id", ASCENDING)], unique=True)
    users.create_index([("status", ASCENDING), ("expiry", ASCENDING)])
    users.create_index([("user_id", ASCENDING)])
    users.create_index([("invite_url", ASCENDING)], sparse=True)
    payments.create_index([("payment_id", ASCENDING)], unique=True)
    payments.create_index([("razorpay_payment_link_id", ASCENDING)], sparse=True)
    payments.create_index([("status", ASCENDING), ("approved_at", DESCENDING)])
    # UTR uniqueness applies only to non-empty UTR values.
    payments.create_index([("utr_normalized", ASCENDING)], unique=True, partialFilterExpression={"utr_normalized": {"$type": "string"}})
    admins.create_index([("user_id", ASCENDING)], unique=True)
    states.create_index([("user_id", ASCENDING)], unique=True)
    payment_events.create_index([("event_id", ASCENDING)], unique=True)
    notifications.create_index([("dedupe_key", ASCENDING)], unique=True)
    notifications.create_index([("status", ASCENDING), ("run_at", ASCENDING)])
    refunds.create_index([("refund_id", ASCENDING)], unique=True)
    audit_logs.create_index([("created_at", DESCENDING)])
    jobs.create_index([("job_key", ASCENDING)], unique=True)
    jobs.create_index([("status", ASCENDING), ("created_at", ASCENDING)])
    clones.create_index([("bot_id", ASCENDING)], unique=True)
    clones.create_index([("active", ASCENDING), ("updated_at", DESCENDING)])
    clone_author_access.create_index([("user_id", ASCENDING), ("bot_instance_id", ASCENDING)], unique=True)
    tenant_settings.create_index([("_id", ASCENDING)], unique=True)


def ping() -> bool:
    client.admin.command("ping")
    return True
