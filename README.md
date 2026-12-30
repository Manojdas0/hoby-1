# Subscription Management Bot 3.0 – Advanced

Modular Telegram subscription bot with Manual UPI + Razorpay, multi-admin roles, multi-channel plans, user controls, reminders, payment history, refunds, analytics, broadcasts and MongoDB-backed records.

## Important production notes

- This is an advanced starter implementation, not a substitute for staging/UAT and payment-provider certification. Run the test checklist before accepting live money.
- Use one Render instance each for the `bot`, `web`, and `worker` processes. Do not scale the bot or worker horizontally without adding a distributed lease/lock and webhook/event processing coordination.
- Render filesystems are ephemeral. `mongodump` backups must be copied to durable external storage (for example an S3-compatible bucket) before treating backup as disaster recovery. The included backup helper writes a local archive only.
- Razorpay webhook must be configured to `https://YOUR-WEB-SERVICE.onrender.com/razorpay/webhook`, with event `payment_link.paid`. Copy the same webhook secret into `RAZORPAY_WEBHOOK_SECRET`.
- Manual UPI screenshot + UTR is an admin-review workflow. UTR format and uniqueness do not prove settlement. Admin must independently verify the transaction in the bank/UPI app.
- Refunds for Razorpay are submitted to the gateway. Manual UPI refunds are only marked as awaiting manual refund confirmation; the bot cannot send a bank refund.
- Bot must be administrator in each managed channel with permission to invite users, approve join requests, ban/unban members and manage invite links.

## Project structure

```text
subscription_bot_3/
├── bot/app.py                 # Telegram handlers and admin commands
├── database/connection.py     # MongoDB collections and indexes
├── services/                  # payment, subscription, admin, analytics, backup, reminders
├── workers/                   # reserved for worker modules
├── web.py                     # Flask health + Razorpay webhook
├── run_bot.py                 # Render bot process
├── run_web.py                 # local web runner
├── run_worker.py              # expiry + reminder process
├── requirements.txt
├── Procfile
└── .env.example
```

## Local setup (Windows)

1. Install Python 3.11 or 3.12 (recommended) from python.org. During setup select **Add Python to PATH**.
2. Open PowerShell in this folder.
3. Create environment: `py -3.12 -m venv .venv`
4. Activate: `.\.venv\Scripts\Activate.ps1`
5. Install: `python -m pip install --upgrade pip` then `pip install -r requirements.txt`
6. Copy `.env.example` to `.env` and fill credentials. Never upload `.env` to GitHub.
7. Start web: `python run_web.py` (local webhook tests can use a tunnel).
8. Start bot in another terminal: `python run_bot.py`.
9. Start worker in a third terminal: `python run_worker.py`.

## Render deployment

Create three separate Render services from the same Git repository:

### 1) Web Service
- Runtime: Python
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn --workers 2 --threads 4 --timeout 120 run_web:app`
- Health check path: `/healthz`
- Add shared environment variables listed below.

### 2) Background Worker – Telegram bot
- Build command: `pip install -r requirements.txt`
- Start command: `python run_bot.py`
- Add same shared environment variables.

### 3) Background Worker – subscription scheduler
- Build command: `pip install -r requirements.txt`
- Start command: `python run_worker.py`
- Add same shared environment variables.

Do not use `gunicorn run_bot:app`: Telegram polling belongs in its own worker, not in the web process.

## Required Render environment variables

`BOT_TOKEN`, `MONGO_URI`, `MONGO_DB`, `OWNER_ADMIN_ID`, `UPI_ID`, `CONTACT_USERNAME`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, `TIMEZONE`, `REMINDER_DAYS`, `REMINDER_HOURS`, `LOG_LEVEL`.

For Razorpay disabled, leave all three Razorpay variables empty. The app intentionally does not treat placeholder strings such as `0` as valid credentials.

## Payment and access controls

- Razorpay starts enabled only when all three credentials are configured; the owner/admin can then switch it at runtime with `/razorpay on` or `/razorpay off`. OFF hides the option and blocks stale callback buttons. Turning it OFF does not discard already-created payment links; their signed webhook events can still settle.
- Revenue reports use `TIMEZONE` (default `Asia/Kolkata`). Gross revenue counts approved payments by approval time; net subtracts completed/confirmed refunds recorded in the same reporting period.
- Channel invite links are personal, join-request based, and revoked after the first valid request. A forwarded link cannot be used by another Telegram account. Telegram channel admin permissions are required to create/revoke invite links and approve/decline join requests.

## Telegram admin commands

- `/add` – add a channel (forward a post, then enter `MINUTES:PRICE` plans)
- `/channels` – list managed channels
- `/pending` – pending manual UPI reviews
- `/users` – recent subscriptions
- `/user USER_ID` – view subscription records for a user
- `/extend USER_ID CHANNEL_ID MINUTES` – add subscription time
- `/pause USER_ID CHANNEL_ID`
- `/resume USER_ID CHANNEL_ID`
- `/adminadd USER_ID ROLE` – roles: `super_admin`, `payment_admin`, `channel_admin`, `support_admin`, `analyst`
- `/adminremove USER_ID`
- `/payments [USER_ID]` – payment history
- `/refund PAYMENT_ID [AMOUNT] [REASON]` – initiate Razorpay refund or create manual UPI refund confirmation record
- `/refundconfirm REFUND_ID` – mark a manual UPI refund as confirmed after the real bank transfer is completed
- `/stats` – analytics summary with today/week/month net totals
- `/revenue` – separate gross, refunds and net revenue for today, current week (Monday–today) and current month
- `/razorpay on|off|status` – runtime Razorpay payment switch (payment-admin permission required)
- `/cloneadd`, `/clones`, `/cloneremove BOT_ID` – multi-bot clone management
- `/authoradd USER_ID BOT_ID`, `/authorremove USER_ID BOT_ID`, `/authors` – scoped author management
- `/broadcast MESSAGE` – send to users with active or paused subscription

Owner is configured by `OWNER_ADMIN_ID`. Other admins are stored in MongoDB. Role permission mapping is in `services/admin_service.py`.


## Multi-bot clone manager and author access

The primary Render bot can connect multiple Telegram bot tokens as clones. Each clone runs the same bot code in a supervised child process and shares the same MongoDB subscription/channel/payment backend. This is a multi-bot frontend setup, not isolated per-clone databases. Keep the primary bot worker at one instance; the supervisor starts/stops clone workers and restarts exited clones on its next reconciliation.

- Generate `CLONE_ENCRYPTION_KEY` once using the command in `.env.example`; store it as a Render secret. Never rotate it without re-encrypting existing clone tokens.
- `/cloneadd` – connect a clone by sending its BotFather token in the primary bot's private chat. Token is validated with Telegram and stored encrypted; never send it in a group.
- `/clones` – list connected/active clones and their status.
- `/cloneremove BOT_ID` – stop a clone, deactivate it and erase its stored token.
- `/authoradd USER_ID BOT_ID` – grant scoped author access to one active clone.
- `/authorremove USER_ID BOT_ID` – revoke that assignment.
- `/authors` – list active author assignments.

Only the configured owner and admins with the `clones` permission can manage clone tokens and authors. Authors are limited to channel management, user management and analytics on the clone they were assigned to; they cannot manage payments/refunds, admins, backups, Razorpay settings or other clones. Public users can still use `/start` and subscriber commands, but cannot access privileged admin commands. Clone bot tokens are encrypted at rest with Fernet; access to Render environment variables and MongoDB remains highly privileged.

Clone processes share channels, subscriptions, payment records and Razorpay webhook handling with the primary bot. A clone's author permission is scoped to that bot instance, but its channel/user actions affect the shared backend. For fully separate businesses/data per clone, a separate database and webhook routing design is required.

## Payment lifecycle

- Manual UPI: payment created → screenshot → UTR → unique UTR check → admin review → approved → subscription activated.
- Razorpay: payment link created → signed webhook verified → event ID deduplicated → payment reference/amount/currency/status matched → subscription activated.
- The subscription update is idempotent per payment ID. Invite delivery is tracked separately. Paid users receive a personal join-request link bound to their Telegram user ID; the bot atomically consumes and revokes it after the first valid join request. Forwarded links are declined for other accounts.

## Backup and recovery

`run_backup.py create` and `run_backup.py restore ARCHIVE --confirm RESTORE_DATABASE` provide `mongodump`/`mongorestore` wrappers. Install MongoDB Database Tools in the environment where backup is executed. For production, schedule backups to durable object storage, encrypt them, restrict access, and regularly test restore into a separate database. Do not run restore against production without a verified backup and explicit approval.

## Test checklist before going live

1. Razorpay disabled with empty credentials; automatic payment option is hidden.
2. Invalid webhook signature is rejected.
3. Duplicate webhook event is acknowledged without double activation.
4. Wrong amount, currency, reference or payment status is rejected.
5. Repeated approval of one payment does not extend twice.
6. Duplicate UTR is rejected by the database unique index.
7. Admin role restrictions are checked for every privileged command/callback.
8. Expired users are removed from channel and failed removals are surfaced for retry.
9. Join request admits only active, unexpired subscribers.
10. Reminder dedupe prevents duplicate reminders for the same expiry.
11. Razorpay refund is tested in test mode; manual UPI refund is not falsely reported as gateway-refunded.
12. Backup restore is tested in an isolated database.

## Limitations to address before a large-scale launch

- The worker currently assumes a single worker instance; distributed locking is required before horizontal scaling.
- Reminder scheduler currently queues 7-day, 3-day, 1-day and 1-hour reminders. Tune the window and timezone display for the business policy.
- Admin commands are Telegram-based; a separate web dashboard is not included in this build.
- Broadcast currently sends synchronously and should be moved to a persistent queue for large audiences.
- For strong auditability, retain webhook payloads with a retention policy and avoid storing unnecessary personal data.


## V4: isolated token-based bot cloning

The master bot accepts a Telegram BotFather token through `/cloneadd` in a private chat. The token is verified with Telegram, encrypted at rest, and the raw token message is deleted on a best-effort basis. The master supervisor starts each clone as a separate process.

### Tenant isolation

- Master data remains in `MONGO_DB`.
- Clone bot ID `123456789` uses database `MONGO_DB_tenant_123456789`.
- Users, subscriptions, channels, payments, refunds, notifications, revenue, audit logs, admin records, and settings are therefore isolated by database.
- Clone processes run their own expiry/reminder worker against their tenant database.
- Authors are assigned from the master bot, but their role and assignment are stored only in the selected clone's tenant database.

### Per-clone payment settings

Run these commands in the target bot's private chat as its owner/payment admin:

- `/setupi your-upi@bank` — set that bot's UPI ID.
- `/razorpaykeys KEY_ID KEY_SECRET WEBHOOK_SECRET` — configure that bot's Razorpay credentials. Send only in private chat; the command message is deleted on a best-effort basis.
- `/razorpay on`, `/razorpay off`, `/razorpay status` — toggle that bot's automatic Razorpay option.

Razorpay webhook URL for each clone is `https://YOUR-WEB-SERVICE.onrender.com/razorpay/webhook/BOT_ID`. Configure the `payment_link.paid` event and the same webhook secret used in `/razorpaykeys`. The master bot continues to use `/razorpay/webhook` and its own primary environment credentials.

### Clone commands (master bot only)

- `/cloneadd` — add token and start a clone.
- `/clones` — list connected bots and status.
- `/cloneremove BOT_ID` — stop a clone and erase its encrypted token.
- `/authoradd USER_ID BOT_ID` — assign author access to one clone.
- `/authorremove USER_ID BOT_ID` — revoke that clone's author access.
- `/authors` — list assignments across clones.

Do not run multiple primary bot workers against the same MongoDB master database. Keep one master polling process and one clone supervisor. Each clone must be an administrator in its own Telegram channels with permission to create invite links, approve join requests, and ban/unban members.

### Operational security

Keep `CLONE_ENCRYPTION_KEY` stable and backed up securely. It encrypts clone bot tokens and per-bot Razorpay credentials. If it is lost, encrypted values cannot be recovered. Never share it or put it in GitHub. Rotate only with a planned decrypt-and-re-encrypt migration. Clone webhook endpoints are isolated by bot ID and use that tenant's webhook secret.
