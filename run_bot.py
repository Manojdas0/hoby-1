import logging, os, threading
from config import settings
from database.connection import ensure_indexes, ping
from bot.app import run_polling

if __name__ == "__main__":
    logging.basicConfig(level=settings.log_level)
    settings.validate("bot")
    ping(); ensure_indexes()
    # Only the primary bot supervises clone processes. Clone workers never recurse.
    if os.getenv("BOT_IS_CLONE") != "1":
        from services.clone_supervisor import CloneSupervisor
        supervisor = CloneSupervisor()
        threading.Thread(target=supervisor.run_forever, name="clone-supervisor", daemon=True).start()
    if os.getenv("BOT_IS_CLONE") == "1":
        # A clone owns its scheduler too; it only touches its own tenant database.
        def tenant_worker():
            import time
            from telebot import TeleBot
            from services.subscription_service import expire_subscriptions, reconcile_expiry_failures, retry_pending_invites
            from services.notification_service import queue_reminders, send_pending_notifications
            worker_bot = TeleBot(settings.bot_token, threaded=False)
            while True:
                try:
                    queue_reminders(); send_pending_notifications(worker_bot)
                    expire_subscriptions(worker_bot); reconcile_expiry_failures(worker_bot); retry_pending_invites()
                except Exception:
                    logging.exception("Clone tenant worker cycle failed")
                time.sleep(60)
        threading.Thread(target=tenant_worker, name="tenant-worker", daemon=True).start()
    run_polling()
