import logging, time
from telebot import TeleBot
from config import settings
from database.connection import ensure_indexes, ping
from services.subscription_service import expire_subscriptions, reconcile_expiry_failures, retry_pending_invites
from services.notification_service import queue_reminders, send_pending_notifications

if __name__ == "__main__":
    logging.basicConfig(level=settings.log_level)
    settings.validate("bot"); ping(); ensure_indexes()
    bot = TeleBot(settings.bot_token, threaded=False)
    logging.info("Background worker started")
    while True:
        try:
            queue_reminders()
            send_pending_notifications(bot)
            expire_subscriptions(bot)
            reconcile_expiry_failures(bot)
            retry_pending_invites()
        except Exception:
            logging.exception("Worker cycle failed")
        time.sleep(60)
