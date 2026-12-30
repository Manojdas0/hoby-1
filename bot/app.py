from __future__ import annotations
import logging, re
from telebot import TeleBot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from pymongo.errors import DuplicateKeyError
from config import settings
from database.connection import channels, users, payments, states, admins, clones, clone_author_access
from services.admin_service import bootstrap_owner, can, add_admin, remove_admin
from services.payment_service import create_payment, create_razorpay_link, submit_manual_utr, approve_manual, reject_manual, is_razorpay_enabled, set_razorpay_enabled, get_upi_id, configure_payment_credentials
from services.subscription_service import manual_adjust, pause_subscription, resume_subscription
from services.analytics_service import snapshot, revenue_report
from services.audit import log_action
from services.clone_service import add_clone, remove_clone, assign_author, remove_author
from utils.common import parse_plans, money, duration_label, contact_url, upi_uri, now_utc

log = logging.getLogger(__name__)
bot = TeleBot(settings.bot_token, threaded=True, num_threads=8)


def require(call, permission: str) -> bool:
    if not can(call.from_user.id, permission):
        bot.answer_callback_query(call.id, "Not authorized", show_alert=True)
        return False
    return True


def menu(ch_id: int, plans: dict):
    markup = InlineKeyboardMarkup(row_width=1)
    for mins, price in sorted(plans.items(), key=lambda x: int(x[0])):
        markup.add(InlineKeyboardButton(f"💳 {duration_label(int(mins))} — {money(price)}", callback_data=f"plan:{ch_id}:{mins}"))
    markup.add(InlineKeyboardButton("📞 Contact Admin", url=contact_url()))
    return markup


@bot.message_handler(commands=["start"])
def start(message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and re.fullmatch(r"-?\d+", parts[1]):
        ch_id = int(parts[1]); channel = channels.find_one({"channel_id": ch_id, "active": {"$ne": False}})
        if channel:
            bot.send_message(message.chat.id, f"Welcome!\n\nChannel: {channel['name']}\nChoose a subscription plan:", reply_markup=menu(ch_id, channel.get("plans", {})))
            return
    bot.send_message(message.chat.id, "Welcome to Subscription Management Bot. Open the subscription link shared by the channel admin.",
                     reply_markup=InlineKeyboardMarkup().add(InlineKeyboardButton("Contact Admin", url=contact_url())))


@bot.callback_query_handler(func=lambda c: c.data.startswith("plan:"))
def select_plan(call):
    try:
        _, cid, mins = call.data.split(":"); cid, mins = int(cid), int(mins)
        channel = channels.find_one({"channel_id": cid, "active": {"$ne": False}})
        if not channel or str(mins) not in channel.get("plans", {}): raise ValueError("Plan unavailable")
        price = float(channel["plans"][str(mins)])
        kb = InlineKeyboardMarkup(row_width=1)
        if get_upi_id(): kb.add(InlineKeyboardButton("📷 Manual UPI", callback_data=f"upi:{cid}:{mins}"))
        if is_razorpay_enabled(): kb.add(InlineKeyboardButton("⚡ Razorpay", callback_data=f"rzp:{cid}:{mins}"))
        if not kb.keyboard: raise ValueError("Payment methods are not configured")
        bot.answer_callback_query(call.id)
        bot.send_message(call.message.chat.id, f"{channel['name']}\nPlan: {duration_label(mins)}\nAmount: {money(price)}\nChoose payment method:", reply_markup=kb)
    except Exception as exc:
        bot.answer_callback_query(call.id, str(exc)[:180], show_alert=True)


@bot.callback_query_handler(func=lambda c: c.data.startswith("upi:"))
def start_upi(call):
    try:
        _, cid, mins = call.data.split(":"); cid, mins = int(cid), int(mins)
        channel = channels.find_one({"channel_id": cid})
        if not channel or str(mins) not in channel.get("plans", {}) or not get_upi_id(): raise ValueError("UPI unavailable")
        price = float(channel["plans"][str(mins)]); pid = create_payment(call.from_user.id, cid, mins, price, "manual")
        uri = upi_uri(get_upi_id(), price, pid)
        qr = "https://api.qrserver.com/v1/create-qr-code/?size=320x320&data=" + __import__('urllib.parse').parse.quote(uri, safe="")
        states.update_one({"user_id": call.from_user.id}, {"$set": {"user_id": call.from_user.id, "state": "awaiting_screenshot", "payment_id": pid, "updated_at": now_utc()}, "$setOnInsert": {"created_at": now_utc()}}, upsert=True)
        bot.answer_callback_query(call.id)
        bot.send_photo(call.message.chat.id, qr, caption=f"Manual UPI payment\nAmount: {money(price)}\nUPI ID: {get_upi_id()}\nReference: {pid[:12]}\n\nPay and send screenshot here. Never share UPI PIN or OTP.")
    except Exception as exc: bot.answer_callback_query(call.id, str(exc)[:180], show_alert=True)


@bot.message_handler(content_types=["photo"])
def screenshot(message):
    state = states.find_one({"user_id": message.from_user.id, "state": "awaiting_screenshot"})
    if not state: return
    states.update_one({"_id": state["_id"]}, {"$set": {"state": "awaiting_utr", "screenshot_file_id": message.photo[-1].file_id}})
    bot.reply_to(message, "Screenshot received. Now send your 8–30 character UTR/reference ID.")


@bot.message_handler(content_types=["text"], func=lambda m: bool(states.find_one({"user_id": m.from_user.id, "state": "awaiting_utr"})))
def utr(message):
    from utils.common import valid_utr
    state = states.find_one({"user_id": message.from_user.id, "state": "awaiting_utr"})
    try:
        normalized = valid_utr(message.text or "")
        submit_manual_utr(state["payment_id"], message.from_user.id, normalized, state["screenshot_file_id"])
        states.delete_one({"_id": state["_id"]})
        p = payments.find_one({"payment_id": state["payment_id"]})
        kb = InlineKeyboardMarkup(row_width=2).add(InlineKeyboardButton("Approve", callback_data=f"approve:{p['payment_id']}"), InlineKeyboardButton("Reject", callback_data=f"reject:{p['payment_id']}"))
        bot.send_photo(settings.owner_admin_id, state["screenshot_file_id"], caption=f"Manual payment review\nID: {p['payment_id']}\nUser: {p['user_id']}\nChannel: {p['channel_id']}\nAmount: {money(p['amount'])}\nUTR: {normalized}", reply_markup=kb)
        bot.reply_to(message, "Payment submitted. Access will be activated after admin verification.")
    except DuplicateKeyError:
        bot.reply_to(message, "This UTR has already been submitted. Please contact admin if this is an error.")
    except Exception as exc: bot.reply_to(message, f"Could not submit: {str(exc)[:150]}")


@bot.callback_query_handler(func=lambda c: c.data.startswith("rzp:"))
def razorpay_start(call):
    try:
        if not is_razorpay_enabled(): raise ValueError("Razorpay payments are currently disabled. Choose Manual UPI.")
        _, cid, mins = call.data.split(":"); cid, mins = int(cid), int(mins)
        channel = channels.find_one({"channel_id": cid})
        if not channel or str(mins) not in channel.get("plans", {}): raise ValueError("Plan unavailable")
        pid = create_payment(call.from_user.id, cid, mins, float(channel["plans"][str(mins)]), "razorpay")
        try: url = create_razorpay_link(pid)
        except Exception:
            payments.update_one({"payment_id": pid}, {"$set": {"status": "failed", "failure_at": now_utc()}}); raise
        bot.answer_callback_query(call.id)
        bot.send_message(call.message.chat.id, f"Complete your payment securely: {url}\nAccess is activated after gateway confirmation.", disable_web_page_preview=True)
    except Exception as exc: bot.answer_callback_query(call.id, str(exc)[:180], show_alert=True)


@bot.callback_query_handler(func=lambda c: c.data.startswith("approve:"))
def approve(call):
    if not require(call, "payments"): return
    pid = call.data.split(":", 1)[1]
    try:
        p = approve_manual(pid, call.from_user.id)
        bot.answer_callback_query(call.id, "Approved")
        bot.send_message(p["user_id"], "✅ Your payment is approved. Your subscription is active; use the invite link sent separately if configured.")
        try: bot.edit_message_caption("✅ Approved", call.message.chat.id, call.message.message_id)
        except Exception: pass
    except Exception as exc: bot.answer_callback_query(call.id, str(exc)[:180], show_alert=True)


@bot.callback_query_handler(func=lambda c: c.data.startswith("reject:"))
def reject(call):
    if not require(call, "payments"): return
    pid = call.data.split(":", 1)[1]
    try:
        reject_manual(pid, call.from_user.id, "Rejected by admin")
        bot.answer_callback_query(call.id, "Rejected")
        try: bot.edit_message_caption("❌ Rejected", call.message.chat.id, call.message.message_id)
        except Exception: pass
    except Exception as exc: bot.answer_callback_query(call.id, str(exc)[:180], show_alert=True)


@bot.chat_join_request_handler()
def join_request(req):
    # Only the buyer who owns the current invite URL may use it. Claim the
    # invite atomically, revoke it, then approve the subscriber.
    invite_url = getattr(getattr(req, "invite_link", None), "invite_link", None)
    sub = users.find_one({"user_id": req.from_user.id, "channel_id": req.chat.id, "status": "active",
                          "blocked": {"$ne": True}, "expiry": {"$gt": now_utc()},
                          "invite_url": invite_url, "invite_used": {"$ne": True}}) if invite_url else None
    try:
        if not sub:
            bot.decline_chat_join_request(req.chat.id, req.from_user.id)
            return
        claimed = users.update_one({"_id": sub["_id"], "invite_used": {"$ne": True}, "invite_url": invite_url},
                                   {"$set": {"invite_used": True, "invite_used_at": now_utc()}})
        if not claimed.modified_count:
            bot.decline_chat_join_request(req.chat.id, req.from_user.id)
            return
        try:
            bot.revoke_chat_invite_link(req.chat.id, invite_url)
        finally:
            bot.approve_chat_join_request(req.chat.id, req.from_user.id)
    except Exception: log.exception("One-time invite processing failed")


@bot.message_handler(commands=["help"])
def help_cmd(message):
    bot.send_message(message.chat.id, "/start – Open subscription\n/my – View your subscriptions\n/cancel – Cancel payment input")


@bot.message_handler(commands=["my"])
def my_subs(message):
    rows = list(users.find({"user_id": message.from_user.id}).limit(30))
    if not rows: bot.send_message(message.chat.id, "No subscription records found."); return
    lines = ["Your subscriptions:"]
    for row in rows:
        ch = channels.find_one({"channel_id": row["channel_id"]}) or {}
        exp = row.get("expiry"); exp_txt = exp.astimezone(__import__('zoneinfo').ZoneInfo(settings.timezone)).strftime("%d %b %Y, %I:%M %p") if exp else "—"
        lines.append(f"• {ch.get('name', row['channel_id'])}: {row.get('status')} · expires {exp_txt} ({settings.timezone})")
    bot.send_message(message.chat.id, "\n".join(lines))


@bot.message_handler(commands=["cancel"])
def cancel(message):
    states.delete_one({"user_id": message.from_user.id}); bot.send_message(message.chat.id, "Current payment input cancelled.")


@bot.message_handler(commands=["add"])
def add_channel(message):
    if not can(message.from_user.id, "channels"): return
    msg = bot.reply_to(message, "Forward a message from the channel where this bot is an administrator.")
    bot.register_next_step_handler(msg, receive_forward)


def receive_forward(message):
    forwarded = getattr(message, "forward_from_chat", None)
    if not forwarded or forwarded.type != "channel": bot.send_message(message.chat.id, "Please forward a channel post and retry /add."); return
    try:
        member = bot.get_chat_member(forwarded.id, bot.get_me().id)
        if member.status not in ("administrator", "creator"): raise ValueError("Bot must be channel admin")
        prompt = bot.send_message(message.chat.id, f"Channel: {forwarded.title}\nSend plans MINUTES:PRICE, e.g. 1440:99,43200:199")
        bot.register_next_step_handler(prompt, save_channel, forwarded.id, forwarded.title)
    except Exception as exc: bot.send_message(message.chat.id, f"Could not verify channel: {exc}")


def save_channel(message, channel_id: int, title: str):
    try:
        plans = parse_plans(message.text or "")
        channels.update_one({"channel_id": channel_id}, {"$set": {"channel_id": channel_id, "name": title, "plans": plans, "active": True, "updated_at": now_utc()}, "$setOnInsert": {"created_at": now_utc()}}, upsert=True)
        log_action(message.from_user.id, "channel.save", str(channel_id))
        bot.send_message(message.chat.id, f"Channel saved. Link: https://t.me/{bot.get_me().username}?start={channel_id}")
    except Exception as exc: bot.send_message(message.chat.id, f"Could not save channel: {exc}")


@bot.message_handler(commands=["channels"])
def list_channels(message):
    if not can(message.from_user.id, "channels"): return
    rows = list(channels.find({}).limit(100))
    bot.send_message(message.chat.id, "Managed channels:\n" + ("\n".join(f"{x['channel_id']} · {x['name']} · {'active' if x.get('active', True) else 'disabled'}" for x in rows) or "None"))


@bot.message_handler(commands=["pending"])
def pending(message):
    if not can(message.from_user.id, "payments"): return
    rows = list(payments.find({"status": "pending", "method": "manual"}).sort("created_at", 1).limit(30))
    if not rows: bot.send_message(message.chat.id, "No pending manual payments."); return
    for p in rows:
        kb = InlineKeyboardMarkup().add(InlineKeyboardButton("Approve", callback_data=f"approve:{p['payment_id']}"), InlineKeyboardButton("Reject", callback_data=f"reject:{p['payment_id']}"))
        caption = f"{p['payment_id']}\nUser {p['user_id']} · Channel {p['channel_id']}\n{money(p['amount'])} · UTR {p.get('utr', 'not submitted')}"
        if p.get("screenshot_file_id"): bot.send_photo(message.chat.id, p["screenshot_file_id"], caption=caption, reply_markup=kb)
        else: bot.send_message(message.chat.id, caption, reply_markup=kb)


@bot.message_handler(commands=["users"])
def users_list(message):
    if not can(message.from_user.id, "users"): return
    rows = list(users.find({}).sort("updated_at", -1).limit(25))
    bot.send_message(message.chat.id, "Recent subscriptions:\n" + ("\n".join(f"{x['user_id']} | {x['channel_id']} | {x['status']} | {x.get('expiry')}" for x in rows) or "No users"))


@bot.message_handler(commands=["user"])
def user_detail(message):
    if not can(message.from_user.id, "users"): return
    try: uid = int(message.text.split()[1])
    except Exception: bot.reply_to(message, "Usage: /user TELEGRAM_USER_ID"); return
    rows = list(users.find({"user_id": uid}).limit(50))
    bot.send_message(message.chat.id, "\n".join(f"Channel {x['channel_id']} · {x['status']} · expiry {x.get('expiry')}" for x in rows) or "No subscription found")


@bot.message_handler(commands=["extend"])
def extend(message):
    if not can(message.from_user.id, "users"): return
    try:
        _, uid, cid, mins = message.text.split(maxsplit=3)
        expiry = manual_adjust(int(uid), int(cid), int(mins), message.from_user.id, "Admin extension")
        bot.reply_to(message, f"Subscription updated. Expiry: {expiry}")
    except Exception as exc: bot.reply_to(message, f"Usage: /extend USER_ID CHANNEL_ID MINUTES\n{exc}")


@bot.message_handler(commands=["pause", "resume"])
def pause_resume(message):
    if not can(message.from_user.id, "users"): return
    try:
        _, uid, cid = message.text.split()
        if message.text.startswith("/pause"):
            pause_subscription(int(uid), int(cid), message.from_user.id)
            # Pause freezes remaining validity and revokes current channel membership.
            bot.ban_chat_member(int(cid), int(uid)); bot.unban_chat_member(int(cid), int(uid))
        else:
            resume_subscription(int(uid), int(cid), message.from_user.id)
            row = users.find_one({"user_id": int(uid), "channel_id": int(cid)})
            invite = bot.create_chat_invite_link(int(cid), expire_date=int(row["expiry"].timestamp()), creates_join_request=True)
            bot.send_message(int(uid), f"Subscription resumed. Join again: {invite.invite_link}")
        bot.reply_to(message, "Subscription updated.")
    except Exception as exc: bot.reply_to(message, f"Usage: /pause USER_ID CHANNEL_ID or /resume USER_ID CHANNEL_ID\n{exc}")


@bot.message_handler(commands=["block", "unblock"])
def block_user(message):
    if not can(message.from_user.id, "users"): return
    try:
        _, uid = message.text.split()
        blocked = message.text.startswith("/block")
        users.update_many({"user_id": int(uid)}, {"$set": {"blocked": blocked, "updated_at": now_utc()}})
        log_action(message.from_user.id, "user.block" if blocked else "user.unblock", uid)
        bot.reply_to(message, "User blocked from future join approvals." if blocked else "User unblocked.")
    except Exception as exc:
        bot.reply_to(message, f"Usage: /block USER_ID or /unblock USER_ID\n{exc}")


@bot.message_handler(commands=["adminadd"])
def admin_add_cmd(message):
    if not can(message.from_user.id, "admins"): return
    try:
        _, uid, role = message.text.split()
        add_admin(message.from_user.id, int(uid), role)
        bot.reply_to(message, "Admin added.")
    except Exception as exc: bot.reply_to(message, f"Usage: /adminadd USER_ID ROLE\nRoles: super_admin payment_admin channel_admin support_admin analyst\n{exc}")


@bot.message_handler(commands=["adminremove"])
def admin_remove_cmd(message):
    if not can(message.from_user.id, "admins"): return
    try:
        _, uid = message.text.split(); remove_admin(message.from_user.id, int(uid)); bot.reply_to(message, "Admin disabled.")
    except Exception as exc: bot.reply_to(message, f"Usage: /adminremove USER_ID\n{exc}")


@bot.message_handler(commands=["stats"])
def stats(message):
    if not can(message.from_user.id, "analytics"): return
    s = snapshot()
    r = revenue_report()
    bot.send_message(message.chat.id, f"📊 Analytics\nChannels: {s['channels']}\nActive: {s['active']}\nExpired: {s['expired']}\nPaused: {s['paused']}\nPending payments: {s['pending_payments']}\nApproved payments: {s['approved_payments']}\nRecorded revenue (all time): {money(s['revenue'])}\n\nToday net: {money(r['today']['net'])}\nWeekly net: {money(r['weekly']['net'])}\nMonthly net: {money(r['monthly']['net'])}")


@bot.message_handler(commands=["revenue"])
def revenue_cmd(message):
    if not can(message.from_user.id, "analytics"): return
    r = revenue_report()
    def line(label, key):
        x = r[key]
        return f"{label}:\n  Gross: {money(x['gross'])} | Refunds: {money(x['refunds'])}\n  Net: {money(x['net'])} | Payments: {x['payments']}"
    bot.send_message(message.chat.id, "💰 Revenue History\n\n" + line("Today", "today") + "\n\n" +
                     line("This week (Monday–today)", "weekly") + "\n\n" +
                     line("This month", "monthly") + f"\n\nTimezone: {r['timezone']}")


@bot.message_handler(commands=["razorpay"])
def razorpay_toggle(message):
    if not can(message.from_user.id, "payments"): return
    parts = (message.text or "").split()
    if len(parts) != 2 or parts[1].lower() not in {"on", "off", "status"}:
        bot.reply_to(message, "Usage: /razorpay on | off | status")
        return
    try:
        if parts[1].lower() == "status":
            enabled = is_razorpay_enabled()
            bot.reply_to(message, f"Razorpay is {'ON' if enabled else 'OFF'}.")
            return
        enabled = parts[1].lower() == "on"
        set_razorpay_enabled(enabled, message.from_user.id)
        bot.reply_to(message, f"Razorpay automatic payments turned {'ON' if enabled else 'OFF'}.")
    except Exception as exc:
        bot.reply_to(message, f"Could not update Razorpay setting: {exc}")


@bot.message_handler(commands=["setupi"])
def set_upi_cmd(message):
    if not can(message.from_user.id, "payments"): return
    value = (message.text or "").partition(" ")[2].strip()
    if not value:
        bot.reply_to(message, "Usage: /setupi your-upi@bank\nCurrent UPI: " + (get_upi_id() or "Not configured")); return
    configure_payment_credentials(message.from_user.id, upi_id=value)
    bot.reply_to(message, "UPI ID updated for this bot only.")

@bot.message_handler(commands=["razorpaykeys"])
def razorpay_keys_cmd(message):
    if not can(message.from_user.id, "payments"): return
    if message.chat.type != "private":
        bot.reply_to(message, "Security: credentials sirf private chat mein set karein."); return
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) != 4:
        bot.reply_to(message, "Usage: /razorpaykeys KEY_ID KEY_SECRET WEBHOOK_SECRET\nKeys sirf is bot ke isolated database mein store honge."); return
    try: bot.delete_message(message.chat.id, message.message_id)
    except Exception: pass
    configure_payment_credentials(message.from_user.id, key_id=parts[1], key_secret=parts[2], webhook_secret=parts[3])
    instance = __import__('os').getenv('BOT_INSTANCE_ID', 'primary')
    webhook_path = "/razorpay/webhook" if instance in {"", "primary"} else f"/razorpay/webhook/{instance}"
    bot.send_message(message.chat.id, "Razorpay credentials saved for this bot. Ab /razorpay on se enable karein. Configure webhook URL: " + webhook_path)

@bot.message_handler(commands=["payments"])
def payment_history(message):
    if not can(message.from_user.id, "payments"): return
    parts = message.text.split(); query = {}
    if len(parts) > 1: query["user_id"] = int(parts[1])
    rows = list(payments.find(query).sort("created_at", -1).limit(20))
    bot.send_message(message.chat.id, "Payment history:\n" + ("\n".join(f"{p['payment_id'][:10]} | user {p['user_id']} | {money(p['amount'])} | {p['status']} | {p['method']}" for p in rows) or "No payments"))


@bot.message_handler(commands=["refund"])
def refund_cmd(message):
    if not can(message.from_user.id, "refunds"): return
    try:
        from services.payment_service import create_refund
        parts = message.text.split(maxsplit=3)
        if len(parts) < 2: raise ValueError("Usage: /refund PAYMENT_ID [AMOUNT] [REASON]")
        amount = float(parts[2]) if len(parts) > 2 else None
        reason = parts[3] if len(parts) > 3 else "Admin refund"
        r = create_refund(parts[1], message.from_user.id, amount, reason)
        bot.reply_to(message, f"Refund record {r['refund_id']} · {r['status']} · {money(r['amount'])}")
    except Exception as exc: bot.reply_to(message, f"Refund failed: {exc}")


@bot.message_handler(commands=["refundconfirm"])
def refund_confirm(message):
    if not can(message.from_user.id, "refunds"): return
    try:
        _, refund_id = message.text.split(maxsplit=1)
        from database.connection import refunds
        result = refunds.update_one({"refund_id": refund_id.strip(), "status": "awaiting_manual_refund_confirmation"},
            {"$set": {"status": "manually_confirmed", "confirmed_by": message.from_user.id, "confirmed_at": now_utc()}})
        if not result.modified_count: raise ValueError("Manual refund record not found or already processed")
        log_action(message.from_user.id, "refund.manual_confirm", refund_id.strip())
        bot.reply_to(message, "Manual refund marked confirmed. Ensure the bank/UPI transfer was actually completed.")
    except Exception as exc:
        bot.reply_to(message, f"Usage: /refundconfirm REFUND_ID\n{exc}")


@bot.message_handler(commands=["broadcast"])
def broadcast_cmd(message):
    if not can(message.from_user.id, "broadcast"): return
    body = message.text.partition(" ")[2].strip()
    if not body: bot.reply_to(message, "Usage: /broadcast MESSAGE"); return
    rows = users.distinct("user_id", {"status": {"$in": ["active", "paused"]}})
    sent = failed = 0
    for uid in rows:
        try: bot.send_message(uid, body); sent += 1
        except Exception: failed += 1
    log_action(message.from_user.id, "broadcast.send", "all_users", {"sent": sent, "failed": failed})
    bot.reply_to(message, f"Broadcast completed. Sent: {sent}; failed: {failed}")



@bot.message_handler(commands=["cloneadd"])
def clone_add_cmd(message):
    if __import__("os").getenv("BOT_IS_CLONE") == "1":
        bot.reply_to(message, "Clone management is available only from the master bot."); return
    if not can(message.from_user.id, "clones"):
        bot.reply_to(message, "Not authorized."); return
    if message.chat.type != "private":
        bot.reply_to(message, "Security: clone token sirf owner ke private chat mein bhejein."); return
    prompt = bot.reply_to(message, "Naye Telegram bot ka token bhejein. Token private chat mein hi bhejein; bot ise encrypted form mein store karega.")
    bot.register_next_step_handler(prompt, receive_clone_token)

def receive_clone_token(message):
    if not can(message.from_user.id, "clones") or message.chat.type != "private": return
    # Remove the raw token message as soon as possible; it is never echoed or logged.
    try: bot.delete_message(message.chat.id, message.message_id)
    except Exception: pass
    try:
        meta = add_clone(message.from_user.id, message.text or "")
        bot.reply_to(message, f"✅ Clone connected: @{meta['username']}\nBot ID: {meta['bot_id']}\nSupervisor ise automatically start karega. Token dobara display nahi kiya jayega.")
    except Exception as exc:
        bot.reply_to(message, f"Clone connect nahi hua: {str(exc)[:180]}")

@bot.message_handler(commands=["clones"])
def clones_cmd(message):
    if __import__("os").getenv("BOT_IS_CLONE") == "1":
        bot.reply_to(message, "Clone management is available only from the master bot."); return
    if not can(message.from_user.id, "clones"):
        bot.reply_to(message, "Not authorized."); return
    rows = list(clones.find({}).sort("created_at", -1).limit(100))
    if not rows:
        bot.reply_to(message, "Abhi koi clone connected nahi hai."); return
    lines = [f"Connected bots: {sum(1 for x in rows if x.get('active'))} / {len(rows)}"]
    lines += [f"• @{x.get('username') or 'unknown'} | ID {x['bot_id']} | {'🟢 ' + x.get('status','running') if x.get('active') else '🔴 removed'}" for x in rows]
    bot.reply_to(message, "\n".join(lines))

@bot.message_handler(commands=["cloneremove"])
def clone_remove_cmd(message):
    if __import__("os").getenv("BOT_IS_CLONE") == "1":
        bot.reply_to(message, "Clone management is available only from the master bot."); return
    if not can(message.from_user.id, "clones"):
        bot.reply_to(message, "Not authorized."); return
    try:
        _, bot_id = message.text.split(maxsplit=1)
        remove_clone(message.from_user.id, int(bot_id))
        bot.reply_to(message, "Clone disabled and token erased from database. Supervisor will stop its process.")
    except Exception as exc:
        bot.reply_to(message, f"Usage: /cloneremove BOT_ID\n{exc}")

@bot.message_handler(commands=["authoradd"])
def author_add_cmd(message):
    if __import__("os").getenv("BOT_IS_CLONE") == "1":
        bot.reply_to(message, "Author assignment is available only from the master bot."); return
    if not can(message.from_user.id, "clones"):
        bot.reply_to(message, "Not authorized."); return
    try:
        _, uid, bot_id = message.text.split()
        assign_author(message.from_user.id, int(uid), int(bot_id))
        bot.reply_to(message, "Author access granted. Author can manage channels, users and analytics only on the assigned clone.")
    except Exception as exc:
        bot.reply_to(message, f"Usage: /authoradd USER_ID BOT_ID\n{exc}")

@bot.message_handler(commands=["authorremove"])
def author_remove_cmd(message):
    if __import__("os").getenv("BOT_IS_CLONE") == "1":
        bot.reply_to(message, "Author assignment is available only from the master bot."); return
    if not can(message.from_user.id, "clones"):
        bot.reply_to(message, "Not authorized."); return
    try:
        _, uid, bot_id = message.text.split()
        remove_author(message.from_user.id, int(uid), int(bot_id))
        bot.reply_to(message, "Author access removed from this clone.")
    except Exception as exc:
        bot.reply_to(message, f"Usage: /authorremove USER_ID BOT_ID\n{exc}")

@bot.message_handler(commands=["authors"])
def authors_cmd(message):
    if __import__("os").getenv("BOT_IS_CLONE") == "1":
        bot.reply_to(message, "Author assignment is available only from the master bot."); return
    if not can(message.from_user.id, "clones"):
        bot.reply_to(message, "Not authorized."); return
    from database.connection import database_for_bot
    lines = []
    for clone in clones.find({"active": True}).limit(200):
        tenant_rows = list(database_for_bot(clone["bot_id"]).clone_author_access.find({"active": True}).limit(100))
        lines.extend(f"User {x['user_id']} → @{clone.get('username') or clone['bot_id']}" for x in tenant_rows)
    bot.reply_to(message, "Authors:\n" + ("\n".join(lines) or "No active authors"))


def run_polling():
    bootstrap_owner()
    bot.remove_webhook()
    bot.infinity_polling(timeout=25, long_polling_timeout=20, skip_pending=True)
