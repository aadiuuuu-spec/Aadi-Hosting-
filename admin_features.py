import html
import os
import sqlite3
import shutil
import time
import uuid
from pathlib import Path

from telebot import types

def register_admin_features(bot, db_path, admin_id, default_limit, file_keyboard, upload_dir):
    def connect():
        conn = sqlite3.connect(db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    with connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS pending_uploads (
            id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
            filename TEXT NOT NULL, path TEXT NOT NULL, language TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS user_controls (
            user_id INTEGER PRIMARY KEY, banned INTEGER NOT NULL DEFAULT 0,
            file_limit INTEGER, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS bot_settings (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS subscriptions (
            user_id INTEGER PRIMARY KEY, expires_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER NOT NULL,
            action TEXT NOT NULL, target TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        INSERT OR IGNORE INTO bot_settings(key,value) VALUES('locked','0');
        """)

    def is_owner(uid):
        return uid == admin_id

    def audit(actor, action, target=""):
        with connect() as conn:
            conn.execute("INSERT INTO audit_log(actor_id,action,target) VALUES(?,?,?)",
                         (actor, action, str(target)[:250]))

    def locked():
        with connect() as conn:
            row = conn.execute("SELECT value FROM bot_settings WHERE key='locked'").fetchone()
        return bool(row and row["value"] == "1")

    def user_limit(uid):
        from datetime import datetime, timezone
        with connect() as conn:
            row = conn.execute("SELECT file_limit,banned FROM user_controls WHERE user_id=?", (uid,)).fetchone()
            sub = conn.execute("SELECT expires_at FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
        if row and row["banned"]:
            return 0
        custom = row["file_limit"] if row and row["file_limit"] is not None else None
        subscribed = False
        if sub:
            try:
                expiry = datetime.fromisoformat(sub["expires_at"])
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                subscribed = expiry > datetime.now(timezone.utc)
            except ValueError:
                subscribed = False
        plan_limit = max(default_limit, 5) if subscribed else default_limit
        return custom if custom is not None else plan_limit

    def owner_only(message):
        if not is_owner(message.from_user.id):
            bot.reply_to(message, "⛔ Owner access only.")
            return False
        return True

    @bot.message_handler(commands=["status", "ping"])
    def status(message):
        if message.text and message.text.split()[0].split("@")[0] == "/ping":
            bot.reply_to(message, "🏓 Pong! Aadi X Host is online.")
            return
        with connect() as conn:
            users = conn.execute("SELECT COUNT(DISTINCT user_id) FROM files").fetchone()[0]
            projects = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM pending_uploads").fetchone()[0]
        bot.reply_to(message, f"🟢 <b>Bot online</b>\n👥 Users: {users}\n📁 Approved projects: {projects}\n🕓 Pending approvals: {pending}\n🔒 Locked: {'Yes' if locked() else 'No'}")

    @bot.message_handler(commands=["botspeed"])
    def botspeed(message):
        started = time.monotonic()
        sent = bot.reply_to(message, "⚡ Checking response speed…")
        elapsed = (time.monotonic() - started) * 1000
        bot.edit_message_text(f"⚡ Telegram response: <b>{elapsed:.0f} ms</b>", message.chat.id, sent.message_id)

    @bot.message_handler(commands=["myinfo"])
    def myinfo(message):
        uid = message.from_user.id
        with connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM files WHERE user_id=?", (uid,)).fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM pending_uploads WHERE user_id=?", (uid,)).fetchone()[0]
            sub = conn.execute("SELECT expires_at FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
        bot.reply_to(message, f"👤 <b>Your account</b>\nID: <code>{uid}</code>\nProjects: {count}/{user_limit(uid)}\nPending: {pending}\nSubscription: {html.escape(sub['expires_at']) if sub else 'Free'}")

    @bot.message_handler(commands=["statistics"])
    def statistics(message):
        with connect() as conn:
            users = conn.execute("SELECT COUNT(DISTINCT user_id) FROM files").fetchone()[0]
            projects = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM pending_uploads").fetchone()[0]
            banned = conn.execute("SELECT COUNT(*) FROM user_controls WHERE banned=1").fetchone()[0]
        bot.reply_to(message, f"📊 <b>Aadi X Host statistics</b>\nUsers: {users}\nProjects: {projects}\nPending: {pending}\nBanned: {banned}")

    @bot.message_handler(commands=["updateschannel"])
    def updates(message):
        bot.reply_to(message, "📢 Updates: https://t.me/Aadixbots")

    @bot.message_handler(commands=["contactowner"])
    def contact(message):
        bot.reply_to(message, "💬 Contact owner: https://t.me/Chocopie_paglu")

    @bot.message_handler(commands=["admin", "adminpanel"])
    def admin_panel(message):
        if not owner_only(message):
            return
        with connect() as conn:
            users = conn.execute("SELECT COUNT(DISTINCT user_id) FROM files").fetchone()[0]
            projects = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM pending_uploads").fetchone()[0]
            banned = conn.execute("SELECT COUNT(*) FROM user_controls WHERE banned=1").fetchone()[0]
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(types.InlineKeyboardButton("🕓 Pending approvals", callback_data="adm:pending"))
        kb.add(types.InlineKeyboardButton("🔒 Lock bot" if not locked() else "🔓 Unlock bot", callback_data="adm:toggle_lock"))
        bot.reply_to(message, f"👑 <b>Owner panel</b>\nUsers: {users}\nProjects: {projects}\nPending: {pending}\nBanned: {banned}\n\nCommands: /ban ID, /unban ID, /setlimit ID COUNT, /broadcast (reply to a message)", reply_markup=kb)

    @bot.message_handler(commands=["pending"])
    def pending_cmd(message):
        if not owner_only(message):
            return
        show_pending(message.chat.id)

    def show_pending(chat_id):
        with connect() as conn:
            rows = conn.execute("SELECT * FROM pending_uploads ORDER BY created_at ASC LIMIT 30").fetchall()
        if not rows:
            bot.send_message(chat_id, "✅ No pending uploads.")
            return
        for row in rows:
            kb = types.InlineKeyboardMarkup()
            kb.row(types.InlineKeyboardButton("✅ Approve", callback_data=f"approval:yes:{row['id']}"),
                   types.InlineKeyboardButton("✖ Reject", callback_data=f"approval:no:{row['id']}"))
            bot.send_message(chat_id, f"🕓 <b>Review request</b>\nProject: <code>{html.escape(row['filename'])}</code>\nUser: <code>{row['user_id']}</code>\nLanguage: {row['language']}\nRequest: <code>{row['id']}</code>", reply_markup=kb)

    @bot.callback_query_handler(func=lambda c: bool(c.data) and (c.data.startswith("approval:") or c.data.startswith("adm:")))
    def admin_callbacks(call):
        if not is_owner(call.from_user.id):
            bot.answer_callback_query(call.id, "Owner only.", show_alert=True)
            return
        if call.data.startswith("approval:"):
            _, decision, request_id = call.data.split(":", 2)
            with connect() as conn:
                row = conn.execute("SELECT * FROM pending_uploads WHERE id=?", (request_id,)).fetchone()
                if not row:
                    bot.answer_callback_query(call.id, "Request already processed.", show_alert=True)
                    return
                if decision == "yes":
                    current = conn.execute("SELECT COUNT(*) FROM files WHERE user_id=?", (row["user_id"],)).fetchone()[0]
                    if current >= user_limit(row["user_id"]):
                        bot.answer_callback_query(call.id, "User quota reached; increase limit first.", show_alert=True)
                        return
                    conn.execute("INSERT INTO files(id,user_id,filename,path,language) VALUES(?,?,?,?,?)",
                                 (row["id"], row["user_id"], row["filename"], row["path"], row["language"]))
                    text = "✅ Your upload was approved. Use /files to manage it."
                    action = "approve_upload"
                else:
                    rejected_path = Path(row["path"]).resolve()
                    upload_root = Path(upload_dir).resolve()
                    if upload_root in rejected_path.parents and rejected_path.parent != upload_root:
                        shutil.rmtree(rejected_path.parent, ignore_errors=True)
                    elif upload_root in rejected_path.parents:
                        rejected_path.unlink(missing_ok=True)
                    text = "✖ Your upload was rejected by the owner."
                    action = "reject_upload"
                conn.execute("DELETE FROM pending_uploads WHERE id=?", (request_id,))
            audit(call.from_user.id, action, f"{request_id}:{row['user_id']}")
            try:
                bot.send_message(row["chat_id"], text)
            except Exception:
                pass
            bot.answer_callback_query(call.id, "Processed.")
            try:
                bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
            except Exception:
                pass
            return
        if call.data == "adm:pending":
            bot.answer_callback_query(call.id)
            show_pending(call.message.chat.id)
        elif call.data == "adm:toggle_lock":
            value = "0" if locked() else "1"
            with connect() as conn:
                conn.execute("UPDATE bot_settings SET value=? WHERE key='locked'", (value,))
            audit(call.from_user.id, "lock_bot" if value == "1" else "unlock_bot")
            bot.answer_callback_query(call.id, "Bot locked." if value == "1" else "Bot unlocked.")
            try:
                bot.edit_message_text("🔒 Bot locked." if value == "1" else "🔓 Bot unlocked.", call.message.chat.id, call.message.message_id)
            except Exception:
                pass

    @bot.message_handler(commands=["ban", "unban"])
    def ban_user(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            bot.reply_to(message, "Usage: /ban USER_ID or /unban USER_ID")
            return
        uid = int(parts[1])
        banned = parts[0].split("@")[0] == "/ban"
        with connect() as conn:
            conn.execute("INSERT INTO user_controls(user_id,banned) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET banned=excluded.banned,updated_at=CURRENT_TIMESTAMP", (uid, int(banned)))
        audit(message.from_user.id, "ban_user" if banned else "unban_user", uid)
        bot.reply_to(message, f"{'🚫 Banned' if banned else '✅ Unbanned'} <code>{uid}</code>.")

    @bot.message_handler(commands=["setlimit"])
    def set_limit(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
            bot.reply_to(message, "Usage: /setlimit USER_ID COUNT")
            return
        uid, limit = int(parts[1]), min(int(parts[2]), 100)
        with connect() as conn:
            conn.execute("INSERT INTO user_controls(user_id,file_limit) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET file_limit=excluded.file_limit,updated_at=CURRENT_TIMESTAMP", (uid, limit))
        audit(message.from_user.id, "set_user_limit", f"{uid}:{limit}")
        bot.reply_to(message, f"✅ User <code>{uid}</code> limit set to {limit}.")

    @bot.message_handler(commands=["broadcast"])
    def broadcast(message):
        if not owner_only(message):
            return
        if not message.reply_to_message:
            bot.reply_to(message, "Reply to a message with /broadcast to send it to known users.")
            return
        with connect() as conn:
            ids = [r[0] for r in conn.execute("SELECT DISTINCT user_id FROM user_controls").fetchall()]
        ok = failed = 0
        for uid in ids:
            try:
                bot.copy_message(uid, message.chat.id, message.reply_to_message.message_id)
                ok += 1
            except Exception:
                failed += 1
        audit(message.from_user.id, "broadcast", f"sent={ok},failed={failed}")
        bot.reply_to(message, f"📢 Broadcast complete. Sent: {ok}; failed: {failed}.")


    @bot.message_handler(commands=["lockbot", "unlockbot"])
    def lock_commands(message):
        if not owner_only(message):
            return
        value = "1" if message.text.split()[0].split("@")[0] == "/lockbot" else "0"
        with connect() as conn:
            conn.execute("UPDATE bot_settings SET value=? WHERE key='locked'", (value,))
        audit(message.from_user.id, "lock_bot" if value == "1" else "unlock_bot")
        bot.reply_to(message, "🔒 Uploads locked." if value == "1" else "🔓 Uploads unlocked.")


    @bot.message_handler(commands=["subscriptions"])
    def my_subscription(message):
        uid = message.from_user.id
        with connect() as conn:
            row = conn.execute("SELECT expires_at FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
        if not row:
            bot.reply_to(message, f"🆓 Free plan · project limit {user_limit(uid)}.")
            return
        from datetime import datetime, timezone
        try:
            expiry = datetime.fromisoformat(row["expires_at"])
            active = expiry > datetime.now(timezone.utc)
        except ValueError:
            active = False
        bot.reply_to(message, f"{'💎 Active subscription' if active else '⌛ Subscription expired'}\nExpiry: <code>{html.escape(row['expires_at'])}</code>\nProject limit: {user_limit(uid)}")

    @bot.message_handler(commands=["addsubscription"])
    def add_subscription(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
            bot.reply_to(message, "Usage: /addsubscription USER_ID DAYS")
            return
        from datetime import datetime, timedelta, timezone
        uid, days = int(parts[1]), min(int(parts[2]), 3650)
        expiry = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
        with connect() as conn:
            conn.execute("INSERT INTO subscriptions(user_id,expires_at) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET expires_at=excluded.expires_at", (uid, expiry))
        audit(message.from_user.id, "add_subscription", f"{uid}:{days}")
        bot.reply_to(message, f"💳 Subscription active for <code>{uid}</code> until <code>{expiry[:10]}</code>.")

    @bot.message_handler(commands=["removesubscription"])
    def remove_subscription(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            bot.reply_to(message, "Usage: /removesubscription USER_ID")
            return
        uid = int(parts[1])
        with connect() as conn:
            conn.execute("DELETE FROM subscriptions WHERE user_id=?", (uid,))
        audit(message.from_user.id, "remove_subscription", uid)
        bot.reply_to(message, f"Subscription removed for <code>{uid}</code>.")

    @bot.message_handler(commands=["checksubscription"])
    def check_subscription(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            bot.reply_to(message, "Usage: /checksubscription USER_ID")
            return
        with connect() as conn:
            row = conn.execute("SELECT expires_at FROM subscriptions WHERE user_id=?", (int(parts[1]),)).fetchone()
        if not row:
            bot.reply_to(message, "No subscription found.")
            return
        bot.reply_to(message, f"Subscription expiry: <code>{html.escape(row['expires_at'])}</code>")

    # Expose shared policy checks to the main upload handler.
    bot._aadi_host_is_locked = locked
    bot._aadi_host_user_limit = user_limit
