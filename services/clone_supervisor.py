from __future__ import annotations
import logging, os, subprocess, sys, threading, time
from database.connection import clones
from services.clone_service import token_for
from utils.common import now_utc

log = logging.getLogger(__name__)

class CloneSupervisor:
    def __init__(self):
        self.processes: dict[int, subprocess.Popen] = {}
        self.lock = threading.Lock()
        self.stop_event = threading.Event()

    def run_forever(self):
        while not self.stop_event.is_set():
            try:
                self.reconcile()
            except Exception:
                log.exception("Clone supervisor reconciliation failed")
            self.stop_event.wait(15)

    def reconcile(self):
        rows = list(clones.find({}))
        active_ids = {int(x["bot_id"]) for x in rows if x.get("active")}
        with self.lock:
            for bot_id, proc in list(self.processes.items()):
                if bot_id not in active_ids or proc.poll() is not None:
                    if proc.poll() is None:
                        proc.terminate()
                        try: proc.wait(timeout=8)
                        except subprocess.TimeoutExpired: proc.kill()
                    self.processes.pop(bot_id, None)
            for row in rows:
                bot_id = int(row["bot_id"])
                if not row.get("active") or bot_id in self.processes:
                    continue
                try:
                    token = token_for(row)
                    env = os.environ.copy()
                    env["BOT_TOKEN"] = token
                    env["BOT_INSTANCE_ID"] = str(bot_id)
                    env["BOT_IS_CLONE"] = "1"
                    proc = subprocess.Popen([sys.executable, "run_bot.py"], env=env, stdin=subprocess.DEVNULL)
                    self.processes[bot_id] = proc
                    clones.update_one({"_id": row["_id"]}, {"$set": {"status": "running", "pid": proc.pid, "updated_at": now_utc()}})
                    log.info("Started clone bot @%s (%s)", row.get("username"), bot_id)
                except Exception as exc:
                    clones.update_one({"_id": row["_id"]}, {"$set": {"status": "error", "last_error": str(exc)[:300], "updated_at": now_utc()}})
                    log.exception("Could not start clone %s", bot_id)

    def stop(self):
        self.stop_event.set()
        with self.lock:
            for proc in self.processes.values():
                if proc.poll() is None: proc.terminate()
            self.processes.clear()
