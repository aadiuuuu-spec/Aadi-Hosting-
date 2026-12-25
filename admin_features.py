import html
import json
import os
import re
import sqlite3
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from contextlib import contextmanager

from telebot import types


def parse_decision_callback(data, expected_action):
    """Validate owner decision callback payloads before touching stored requests."""
    if not isinstance(data, str):
        return None
    parts = data.split(":", 2)
    if (
        len(parts) != 3
        or parts[0] != expected_action
        or parts[1] not in {"yes", "no"}
        or not re.fullmatch(r"[a-f0-9]{12}", parts[2])
    ):
        return None
    return parts[1], parts[2]


def register_admin_features(bot, db_path, admin_id, default_limit, file_keyboard, upload_dir):
    @contextmanager
    def connect():
        conn = sqlite3.connect(db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    with connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS pending_uploads (
            id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
            filename TEXT NOT NULL, path TEXT NOT NULL, language TEXT NOT NULL,
            source_archive_path TEXT,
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
        CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS force_join_channels (channel TEXT PRIMARY KEY, invite_link TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS dependency_requests (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL, user_id INTEGER NOT NULL,
            chat_id INTEGER NOT NULL, language TEXT NOT NULL, packages TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS pending_broadcasts (
            id TEXT PRIMARY KEY, actor_id INTEGER NOT NULL, source_chat_id INTEGER NOT NULL,
            source_message_id INTEGER NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER NOT NULL,
            action TEXT NOT NULL, target TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        INSERT OR IGNORE INTO bot_settings(key,value) VALUES('locked','0');
        """)
        conn.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (admin_id,))

    def is_owner(uid):
        return uid == admin_id

    def is_admin(uid):
        with connect() as conn:
            return bool(conn.execute("SELECT 1 FROM admins WHERE user_id=?", (uid,)).fetchone())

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
        if is_owner(uid):
            return float("inf")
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
        # Match the reference bot's hard ceiling: subscriptions and
        # custom limits cannot raise a regular account above five projects.
        plan_limit = min(5, max(0, int(default_limit)))
        effective = custom if custom is not None else (5 if subscribed else plan_limit)
        try:
            return min(5, max(0, int(effective)))
        except (TypeError, ValueError):
            return plan_limit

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
            users = conn.execute("SELECT COUNT(*) FROM user_controls").fetchone()[0]
            projects = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM pending_uploads").fetchone()[0]
        bot.reply_to(message, f"🟢 <b>Bot online</b>\n👥 Users: {users}\n📁 Approved projects: {projects}\n🕓 Pending approvals: {pending}\n🔒 Locked: {'Yes' if locked() else 'No'}")

    @bot.message_handler(commands=["botspeed"])
    def botspeed(message):
        started = time.monotonic()
        sent = bot.reply_to(message, "✦ ᴄʜᴇᴄᴋɪɴɢ ʀᴇsᴘᴏɴsᴇ sᴘᴇᴇᴅ…")
        elapsed = (time.monotonic() - started) * 1000
        bot.edit_message_text(
            "╭─「 ᴀᴀᴅɪ × ʜᴏsᴛ 」─╮\n"
            "⚡ <b>ʙᴏᴛ sᴘᴇᴇᴅ</b>\n"
            f"╰➤ ᴛᴇʟᴇɢʀᴀᴍ ʀᴇsᴘᴏɴsᴇ: <b>{elapsed:.0f} ms</b>",
            message.chat.id, sent.message_id,
        )

    @bot.message_handler(commands=["myinfo"])
    def myinfo(message):
        uid = message.from_user.id
        with connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM files WHERE user_id=?", (uid,)).fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM pending_uploads WHERE user_id=?", (uid,)).fetchone()[0]
            sub = conn.execute("SELECT expires_at FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
        bot.reply_to(
            message,
            "╭─「 ᴀᴀᴅɪ × ʜᴏsᴛ 」─╮\n"
            "👤 <b>ᴍʏ ᴀᴄᴄᴏᴜɴᴛ</b>\n"
            "────────────────────\n"
            f"🆔 ɪᴅ: <code>{uid}</code>\n"
            f"📁 ᴘʀᴏᴊᴇᴄᴛs: <b>{count}/{user_limit(uid)}</b>\n"
            f"🕓 ᴘᴇɴᴅɪɴɢ: <b>{pending}</b>\n"
            f"💳 ᴘʟᴀɴ: <b>{html.escape(sub['expires_at']) if sub else 'Free'}</b>\n"
            "╰────────────────────"
        )

    @bot.message_handler(commands=["statistics"])
    def statistics(message):
        with connect() as conn:
            users = conn.execute("SELECT COUNT(*) FROM user_controls").fetchone()[0]
            projects = conn.execute("SELECT id,user_id FROM files").fetchall()
            pending = conn.execute("SELECT COUNT(*) FROM pending_uploads").fetchone()[0]
            banned = conn.execute("SELECT COUNT(*) FROM user_controls WHERE banned=1").fetchone()[0]
        running = 0
        own_running = 0
        for project in projects:
            try:
                check = subprocess.run(
                    ["docker", "inspect", "-f", "{{.State.Running}}", f"aadi-host-{project['id']}"],
                    capture_output=True, text=True, timeout=4, check=False,
                )
                if check.returncode == 0 and check.stdout.strip().lower() == "true":
                    running += 1
                    if project["user_id"] == message.from_user.id:
                        own_running += 1
            except Exception:
                continue
        started_at = getattr(bot, "_aadi_host_started_at", None)
        uptime = max(0, int(time.monotonic() - started_at)) if started_at else 0
        days, rem = divmod(uptime, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, seconds = divmod(rem, 60)
        uptime_text = f"{days}d {hours}h {minutes}m {seconds}s"
        bot.reply_to(
            message,
            "╭─「 ᴀᴀᴅɪ × ʜᴏsᴛ 」─╮\n"
            "📊 <b>ʜᴏsᴛɪɴɢ sᴛᴀᴛɪsᴛɪᴄs</b>\n"
            "────────────────────\n"
            f"👥 ᴜsᴇʀs: <b>{users}</b>\n"
            f"📁 ᴘʀᴏᴊᴇᴄᴛs: <b>{len(projects)}</b>\n"
            f"🟢 ʀᴜɴɴɪɴɢ: <b>{running}</b>\n"
            f"🤖 ʏᴏᴜʀ ʀᴜɴɴɪɴɢ: <b>{own_running}</b>\n"
            f"🕓 ᴘᴇɴᴅɪɴɢ: <b>{pending}</b>\n"
            f"🚫 ʀᴇsᴛʀɪᴄᴛᴇᴅ: <b>{banned}</b>\n"
            f"⏱️ ᴜᴘᴛɪᴍᴇ: <b>{uptime_text}</b>\n"
            f"🔒 sᴛᴀᴛᴜs: <b>{'Locked' if locked() else 'Unlocked'}</b>\n"
            "╰────────────────────"
        )

    @bot.message_handler(commands=["updateschannel"])
    def updates(message):
        keyboard = types.InlineKeyboardMarkup()
        keyboard.add(types.InlineKeyboardButton("✦ ᴊᴏɪɴ ᴜᴘᴅᴀᴛᴇs", url="https://t.me/Aadixbots"))
        bot.send_message(
            message.chat.id,
            "╭─「 ᴀᴀᴅɪ × ʜᴏsᴛ 」─╮\n"
            "📣 <b>sᴛᴀʏ ɪɴ ᴛʜᴇ ʟᴏᴏᴘ!</b>\n"
            "────────────────────\n"
            "ɢᴇᴛ ɴᴏᴛɪғɪᴇᴅ ᴀʙᴏᴜᴛ:\n"
            "› 🆕 ɴᴇᴡ ғᴇᴀᴛᴜʀᴇs & ᴜᴘᴅᴀᴛᴇs\n"
            "› 🐛 ʙᴜɢ ғɪxᴇs & ᴘᴀᴛᴄʜᴇs\n"
            "› 📢 ɪᴍᴘᴏʀᴛᴀɴᴛ ᴀɴɴᴏᴜɴᴄᴇᴍᴇɴᴛs\n\n"
            "👇 <i>ᴛᴀᴘ ʙᴇʟᴏᴡ ᴛᴏ ᴊᴏɪɴ ᴛʜᴇ ᴄʜᴀɴɴᴇʟ</i>\n"
            "╰────────────────────",
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )

    @bot.message_handler(commands=["contactowner"])
    def contact(message):
        keyboard = types.InlineKeyboardMarkup()
        keyboard.add(types.InlineKeyboardButton("✦ ᴄᴏɴᴛᴀᴄᴛ ᴏᴡɴᴇʀ", url="https://t.me/Chocopie_paglu"))
        bot.send_message(
            message.chat.id,
            "╭─「 ᴀᴀᴅɪ × ʜᴏsᴛ 」─╮\n"
            "💬 <b>ᴄᴏɴᴛᴀᴄᴛ & sᴜᴘᴘᴏʀᴛ</b>\n"
            "────────────────────\n"
            "ɴᴇᴇᴅ ʜᴇʟᴘ ᴡɪᴛʜ ʏᴏᴜʀ ᴘʀᴏᴊᴇᴄᴛ?\n"
            "sᴇɴᴅ ᴀ ᴍᴇssᴀɢᴇ ᴛᴏ ᴛʜᴇ ᴏᴡɴᴇʀ ᴜsɪɴɢ ᴛʜᴇ ʙᴜᴛᴛᴏɴ ʙᴇʟᴏᴡ.\n"
            "╰────────────────────",
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )

    def admin_panel_keyboard():
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.row(
            types.InlineKeyboardButton("➕ Add Admin", callback_data="adm:add_admin"),
            types.InlineKeyboardButton("➖ Remove Admin", callback_data="adm:remove_admin"),
        )
        kb.add(types.InlineKeyboardButton("📋 List Admins", callback_data="adm:list_admins"))
        kb.add(types.InlineKeyboardButton("🔙 Back to Main", callback_data="adm:back"))
        return kb

    @bot.message_handler(commands=["admin", "adminpanel"])
    def admin_panel(message):
        if not owner_only(message):
            return
        with connect() as conn:
            users = conn.execute("SELECT COUNT(*) FROM user_controls").fetchone()[0]
            projects = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM pending_uploads").fetchone()[0]
            banned = conn.execute("SELECT COUNT(*) FROM user_controls WHERE banned=1").fetchone()[0]
            admins = conn.execute("SELECT COUNT(*) FROM admins").fetchone()[0]
        body = (
            "👑 <b>Admin Panel</b>\n"
            "────────────────────\n"
            f"👥 Users: <b>{users}</b>\n"
            f"📁 Projects: <b>{projects}</b>\n"
            f"🕓 Pending approvals: <b>{pending}</b>\n"
            f"🚫 Banned users: <b>{banned}</b>\n"
            f"🛡️ Admin accounts: <b>{admins}</b>\n\n"
            "<i>Manage who can access the hosting administration.</i>"
        )
        bot.reply_to(message, body, reply_markup=admin_panel_keyboard())

    def process_admin_id_prompt(message, action):
        if not is_owner(message.from_user.id):
            bot.reply_to(message, "⛔ Owner access only.")
            return
        raw = (message.text or "").strip()
        if raw.lower() == "/cancel":
            bot.reply_to(message, "✖ Admin action cancelled.")
            return
        if not raw.isdigit() or int(raw) <= 0:
            prompt = bot.reply_to(message, "Send a valid positive numeric Telegram user ID, or /cancel.")
            bot.register_next_step_handler(prompt, lambda m: process_admin_id_prompt(m, action))
            return
        target_id = int(raw)
        if target_id == admin_id:
            bot.reply_to(message, "ℹ️ The primary owner is already protected as owner.")
            return
        with connect() as conn:
            if action == "add":
                result = conn.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (target_id,))
                changed = result.rowcount > 0
            else:
                result = conn.execute("DELETE FROM admins WHERE user_id=? AND user_id<>?", (target_id, admin_id))
                changed = result.rowcount > 0
        if changed:
            audit(message.from_user.id, "add_admin" if action == "add" else "remove_admin", target_id)
            bot.reply_to(message, f"✅ Admin {'added' if action == 'add' else 'removed'}: <code>{target_id}</code>.")
            if action == "add":
                try:
                    bot.send_message(target_id, "🛡️ You have been granted Aadi X Host admin access.")
                except Exception:
                    pass
            else:
                try:
                    bot.send_message(target_id, "ℹ️ Your Aadi X Host admin access has been removed.")
                except Exception:
                    pass
        else:
            bot.reply_to(message, f"ℹ️ User <code>{target_id}</code> is {'already an admin' if action == 'add' else 'not an admin'}.")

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
            body = (f"🕓 <b>Review request</b>\nProject: <code>{html.escape(row['project_name'] or row['filename'])}</code>\n"
                    f"Source: <code>{html.escape(row['source_filename'] or row['filename'])}</code>\n"
                    f"User: <code>{row['user_id']}</code>\nLanguage: {row['language']}\nRequest: <code>{row['id']}</code>")
            archive_path = Path(row["source_archive_path"]).resolve() if row["source_archive_path"] else None
            archive_root = (Path(upload_dir).resolve().parent / "pending_zips").resolve()
            if archive_path and archive_root in archive_path.parents and archive_path.is_file():
                with archive_path.open("rb") as archive:
                    bot.send_document(chat_id, archive, caption=body, reply_markup=kb)
            else:
                bot.send_message(chat_id, body, reply_markup=kb)

    def subscription_menu_keyboard():
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.row(types.InlineKeyboardButton("➕ Add Subscription", callback_data="sub:add"),
               types.InlineKeyboardButton("➖ Remove Subscription", callback_data="sub:remove"))
        kb.add(types.InlineKeyboardButton("🔍 Check Subscription", callback_data="sub:check"))
        kb.add(types.InlineKeyboardButton("🔙 Back to Main", callback_data="sub:back"))
        return kb

    def show_subscription_menu(chat_id, message_id=None):
        body = "💳 <b>Subscription Management</b>\nSelect an action:"
        if message_id is None:
            bot.send_message(chat_id, body, reply_markup=subscription_menu_keyboard())
        else:
            bot.edit_message_text(body, chat_id, message_id, reply_markup=subscription_menu_keyboard())

    def process_subscription_menu_input(message, action):
        if not is_owner(message.from_user.id):
            bot.reply_to(message, "⛔ Owner access only.")
            return
        raw = (message.text or "").strip()
        if raw.lower() == "/cancel":
            bot.reply_to(message, "✖ Cancelled.")
            return
        parts = raw.split()
        if action == "add":
            if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit() or int(parts[0]) <= 0 or not 1 <= int(parts[1]) <= 3650:
                prompt = bot.reply_to(message, "Send USER_ID DAYS (example: 123456789 30; days 1–3650), or /cancel.")
                bot.register_next_step_handler(prompt, lambda m: process_subscription_menu_input(m, action))
                return
            from datetime import datetime, timedelta, timezone
            uid, days = int(parts[0]), int(parts[1])
            expiry = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
            with connect() as conn:
                conn.execute("INSERT INTO subscriptions(user_id,expires_at) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET expires_at=excluded.expires_at", (uid, expiry))
            audit(message.from_user.id, "add_subscription", f"{uid}:{days}")
            bot.reply_to(message, f"✅ Subscription active for <code>{uid}</code> until <code>{expiry[:10]}</code>.")
        elif action == "remove":
            if len(parts) != 1 or not parts[0].isdigit() or int(parts[0]) <= 0:
                prompt = bot.reply_to(message, "Send the numeric USER_ID to remove, or /cancel.")
                bot.register_next_step_handler(prompt, lambda m: process_subscription_menu_input(m, action))
                return
            uid = int(parts[0])
            with connect() as conn:
                conn.execute("DELETE FROM subscriptions WHERE user_id=?", (uid,))
            audit(message.from_user.id, "remove_subscription", uid)
            bot.reply_to(message, f"✅ Subscription removed for <code>{uid}</code>.")
        elif action == "check":
            if len(parts) != 1 or not parts[0].isdigit() or int(parts[0]) <= 0:
                prompt = bot.reply_to(message, "Send the numeric USER_ID to check, or /cancel.")
                bot.register_next_step_handler(prompt, lambda m: process_subscription_menu_input(m, action))
                return
            uid = int(parts[0])
            with connect() as conn:
                row = conn.execute("SELECT expires_at FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
            if row:
                bot.reply_to(message, f"💳 Subscription for <code>{uid}</code> expires: <code>{html.escape(row['expires_at'])}</code>.")
            else:
                bot.reply_to(message, f"ℹ️ No subscription found for <code>{uid}</code>.")

    def show_channel_management(chat_id, message_id=None):
        with connect() as conn:
            rows = conn.execute("SELECT channel,invite_link FROM force_join_channels ORDER BY channel").fetchall()
        kb = types.InlineKeyboardMarkup(row_width=1)
        lines = []
        for row in rows:
            channel_id = str(row["channel"])
            title = channel_id
            try:
                title = bot.get_chat(channel_id).title or channel_id
            except Exception:
                pass
            lines.append(f"• <b>{html.escape(title)}</b> · <code>{html.escape(channel_id)}</code>")
            kb.add(types.InlineKeyboardButton(f"✖ Remove {title[:35]}", callback_data=f"channel:remove:{channel_id}"))
        kb.add(types.InlineKeyboardButton("➕ Add Channel", callback_data="channel:add"))
        kb.add(types.InlineKeyboardButton("↻ Refresh", callback_data="channel:refresh"))
        kb.add(types.InlineKeyboardButton("🔙 Back to Main", callback_data="channel:back"))
        body = ("📢 <b>Force-join Channels</b>\n" +
                (f"🔒 {len(rows)} channel(s) active. Users must join every channel before uploading.\n\n" + "\n".join(lines)
                 if rows else "🔕 No required channels configured. Users can upload without a channel gate."))
        if message_id is None:
            bot.send_message(chat_id, body, reply_markup=kb, disable_web_page_preview=True)
        else:
            try:
                bot.edit_message_text(body, chat_id, message_id, reply_markup=kb, disable_web_page_preview=True)
            except Exception as exc:
                if "message is not modified" not in str(exc).lower():
                    raise

    @bot.callback_query_handler(func=lambda c: bool(c.data) and (c.data.startswith("approval:") or c.data.startswith("depapproval:") or c.data.startswith("adm:") or c.data.startswith("broadcast:") or c.data.startswith("users:") or c.data.startswith("userpanel:") or c.data.startswith("user:") or c.data.startswith("userprojects:") or c.data.startswith("sub:") or c.data.startswith("channel:")))
    def admin_callbacks(call):
        if not is_owner(call.from_user.id):
            bot.answer_callback_query(call.id, "Owner only.", show_alert=True)
            return
        if call.data.startswith("sub:"):
            action = call.data.split(":", 1)[1]
            if action == "back":
                bot.answer_callback_query(call.id)
                keyboard_factory = getattr(bot, "_aadi_host_main_menu_keyboard", None)
                bot.send_message(call.message.chat.id, "Main menu",
                                 reply_markup=keyboard_factory(call.from_user.id) if keyboard_factory else None)
                return
            if action not in {"add", "remove", "check"}:
                bot.answer_callback_query(call.id, "Unknown subscription action.", show_alert=True)
                return
            bot.answer_callback_query(call.id)
            prompt_text = {
                "add": "Send USER_ID DAYS (example: 123456789 30). /cancel to abort.",
                "remove": "Send the USER_ID whose subscription should be removed. /cancel to abort.",
                "check": "Send the USER_ID whose subscription you want to check. /cancel to abort.",
            }[action]
            prompt = bot.send_message(call.message.chat.id, prompt_text)
            bot.register_next_step_handler(prompt, lambda m: process_subscription_menu_input(m, action))
            return

        if call.data.startswith("channel:"):
            parts = call.data.split(":", 2)
            action = parts[1] if len(parts) > 1 else ""
            if action == "back":
                bot.answer_callback_query(call.id)
                keyboard_factory = getattr(bot, "_aadi_host_main_menu_keyboard", None)
                bot.send_message(call.message.chat.id, "Main menu",
                                 reply_markup=keyboard_factory(call.from_user.id) if keyboard_factory else None)
                return
            if action == "add":
                bot.answer_callback_query(call.id)
                prompt = bot.send_message(call.message.chat.id,
                    "Send a public @channel or private channel ID followed by its invite link. "
                    "You can also forward a channel post. /cancel to abort.")
                bot.register_next_step_handler(prompt, process_channel_add_prompt)
                return
            if action == "refresh":
                bot.answer_callback_query(call.id)
                show_channel_management(call.message.chat.id, call.message.message_id)
                return
            if action == "remove" and len(parts) == 3:
                channel_id = parts[2]
                with connect() as conn:
                    result = conn.execute("DELETE FROM force_join_channels WHERE channel=?", (channel_id,))
                    removed = result.rowcount > 0
                if removed:
                    audit(call.from_user.id, "force_join_remove", channel_id)
                bot.answer_callback_query(call.id, "Channel removed." if removed else "Channel not found.")
                show_channel_management(call.message.chat.id, call.message.message_id)
                return
            bot.answer_callback_query(call.id, "Invalid channel action.", show_alert=True)
            return

        if call.data == "users:noop":
            bot.answer_callback_query(call.id)
            return
        if call.data.startswith("users:page:"):
            try:
                page = int(call.data.split(":")[2])
                bot.answer_callback_query(call.id)
                show_users_page(call.message.chat.id, call.message.message_id, page)
            except (ValueError, IndexError):
                bot.answer_callback_query(call.id, "Invalid page.", show_alert=True)
            return
        if call.data.startswith("userpanel:"):
            try:
                uid = int(call.data.split(":", 1)[1])
            except ValueError:
                bot.answer_callback_query(call.id, "Invalid user.", show_alert=True)
                return
            with connect() as conn:
                user = conn.execute("SELECT banned,file_limit FROM user_controls WHERE user_id=?", (uid,)).fetchone()
                projects = conn.execute("SELECT id,filename,language FROM files WHERE user_id=? ORDER BY created_at DESC", (uid,)).fetchall()
                pending = conn.execute("SELECT COUNT(*) FROM pending_uploads WHERE user_id=?", (uid,)).fetchone()[0]
            if not user:
                bot.answer_callback_query(call.id, "User not found.", show_alert=True)
                return
            keyboard = types.InlineKeyboardMarkup(row_width=2)
            keyboard.row(types.InlineKeyboardButton("📁 Projects", callback_data=f"userprojects:{uid}"),
                         types.InlineKeyboardButton("💬 Message", callback_data=f"user:message:{uid}"))
            keyboard.row(types.InlineKeyboardButton("🔧 Set limit", callback_data=f"user:setlimit:{uid}"),
                         types.InlineKeyboardButton("🚫 Ban" if not user["banned"] else "♻ Unban",
                                                    callback_data=f"user:ban:{uid}" if not user["banned"] else f"user:unban:{uid}"))
            keyboard.add(types.InlineKeyboardButton("‹ Back", callback_data="users:page:0"))
            limit = user["file_limit"] if user["file_limit"] is not None else user_limit(uid)
            bot.answer_callback_query(call.id)
            bot.edit_message_text(
                f"👤 <b>User profile</b>\nID: <code>{uid}</code>\n"
                f"Status: {'Banned' if user['banned'] else 'Active'}\n"
                f"Projects: <b>{len(projects)}/{limit}</b>\nPending uploads: <b>{pending}</b>",
                call.message.chat.id, call.message.message_id, reply_markup=keyboard,
            )
            return
        if call.data.startswith("userprojects:"):
            try:
                uid = int(call.data.split(":", 1)[1])
            except ValueError:
                bot.answer_callback_query(call.id, "Invalid user.", show_alert=True)
                return
            with connect() as conn:
                rows = conn.execute("SELECT id,filename,language FROM files WHERE user_id=? ORDER BY created_at DESC", (uid,)).fetchall()
            bot.answer_callback_query(call.id)
            if not rows:
                bot.send_message(call.message.chat.id, f"No approved projects for <code>{uid}</code>.")
            else:
                for row in rows:
                    bot.send_message(
                        call.message.chat.id,
                        f"📁 <b>{html.escape(row['filename'])}</b> · {html.escape(row['language'])}\n"
                        f"Owner: <code>{uid}</code> · ID: <code>{row['id']}</code>",
                        reply_markup=file_keyboard(row["id"], back_user_id=uid),
                    )
            return
        if call.data.startswith("user:"):
            parts = call.data.split(":")
            if len(parts) != 3 or not parts[2].isdigit():
                bot.answer_callback_query(call.id, "Invalid user action.", show_alert=True)
                return
            action, uid = parts[1], int(parts[2])
            if action in {"ban", "unban"}:
                with connect() as conn:
                    conn.execute("INSERT OR IGNORE INTO user_controls(user_id) VALUES(?)", (uid,))
                    conn.execute("UPDATE user_controls SET banned=?,updated_at=CURRENT_TIMESTAMP WHERE user_id=?",
                                 (1 if action == "ban" else 0, uid))
                    projects = conn.execute("SELECT id FROM files WHERE user_id=?", (uid,)).fetchall()
                if action == "ban":
                    for project in projects:
                        subprocess.run(["docker", "rm", "-f", f"aadi-host-{project['id']}"],
                                       capture_output=True, text=True, timeout=20, check=False)
                audit(call.from_user.id, f"user_{action}", uid)
                bot.answer_callback_query(call.id, "User banned and project containers stopped." if action == "ban" else "User unbanned.")
                with connect() as conn:
                    user = conn.execute("SELECT banned,file_limit FROM user_controls WHERE user_id=?", (uid,)).fetchone()
                    projects_count = conn.execute("SELECT COUNT(*) FROM files WHERE user_id=?", (uid,)).fetchone()[0]
                    pending_count = conn.execute("SELECT COUNT(*) FROM pending_uploads WHERE user_id=?", (uid,)).fetchone()[0]
                keyboard = types.InlineKeyboardMarkup(row_width=2)
                keyboard.row(types.InlineKeyboardButton("📁 Projects", callback_data=f"userprojects:{uid}"),
                             types.InlineKeyboardButton("💬 Message", callback_data=f"user:message:{uid}"))
                keyboard.row(types.InlineKeyboardButton("🔧 Set limit", callback_data=f"user:setlimit:{uid}"),
                             types.InlineKeyboardButton("🚫 Ban" if not user["banned"] else "♻ Unban",
                                                        callback_data=f"user:ban:{uid}" if not user["banned"] else f"user:unban:{uid}"))
                keyboard.add(types.InlineKeyboardButton("‹ Back", callback_data="users:page:0"))
                limit = user["file_limit"] if user["file_limit"] is not None else user_limit(uid)
                bot.edit_message_text(
                    f"👤 <b>User profile</b>\nID: <code>{uid}</code>\nStatus: {'Banned' if user['banned'] else 'Active'}\n"
                    f"Projects: <b>{projects_count}/{limit}</b>\nPending uploads: <b>{pending_count}</b>",
                    call.message.chat.id, call.message.message_id, reply_markup=keyboard,
                )
                return
            if action == "message":
                bot.answer_callback_query(call.id)
                prompt = bot.send_message(call.message.chat.id, f"Send a message to <code>{uid}</code> or /cancel.")
                bot.register_next_step_handler(prompt, lambda m: send_admin_user_message(m, uid))
                return
            if action == "setlimit":
                bot.answer_callback_query(call.id)
                prompt = bot.send_message(call.message.chat.id, f"Enter the new project limit for <code>{uid}</code> or /cancel.")
                bot.register_next_step_handler(prompt, lambda m: set_admin_user_limit(m, uid))
                return
            bot.answer_callback_query(call.id, "Unknown user action.", show_alert=True)
            return
        if call.data.startswith("broadcast:"):
            parsed = parse_decision_callback(call.data, "broadcast")
            if parsed is None:
                bot.answer_callback_query(call.id, "Invalid broadcast action.", show_alert=True)
                return
            decision, request_id = parsed
            if decision not in {"yes", "no"}:
                bot.answer_callback_query(call.id, "Invalid broadcast action.", show_alert=True)
                return
            with connect() as conn:
                pending = conn.execute("SELECT * FROM pending_broadcasts WHERE id=? AND actor_id=?", (request_id, call.from_user.id)).fetchone()
                if pending:
                    conn.execute("DELETE FROM pending_broadcasts WHERE id=?", (request_id,))
            if not pending:
                bot.answer_callback_query(call.id, "Broadcast request expired.", show_alert=True)
                return
            bot.answer_callback_query(call.id, "Broadcast cancelled." if decision == "no" else "Broadcast started.")
            try:
                bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
            except Exception:
                pass
            if decision == "no":
                audit(call.from_user.id, "cancel_broadcast", request_id)
                bot.send_message(call.message.chat.id, "Broadcast cancelled.")
                return
            with connect() as conn:
                ids = [r[0] for r in conn.execute("SELECT user_id FROM user_controls ORDER BY user_id").fetchall()]
            sent = failed = 0
            for uid in ids:
                try:
                    bot.copy_message(uid, pending["source_chat_id"], pending["source_message_id"])
                    sent += 1
                except Exception:
                    failed += 1
            audit(call.from_user.id, "broadcast", f"sent={sent},failed={failed}")
            bot.send_message(call.message.chat.id, f"📢 Broadcast complete. Sent: {sent}; failed: {failed}.")
            return
        if call.data.startswith("depapproval:"):
            parsed = parse_decision_callback(call.data, "depapproval")
            if parsed is None:
                bot.answer_callback_query(call.id, "Invalid dependency decision.", show_alert=True)
                return
            decision, request_id = parsed
            with connect() as conn:
                request = conn.execute("SELECT * FROM dependency_requests WHERE id=? AND status='pending'", (request_id,)).fetchone()
                if not request:
                    bot.answer_callback_query(call.id, "Request already processed.", show_alert=True)
                    return
                project = conn.execute(
                    "SELECT * FROM files WHERE id=? AND user_id=?",
                    (request["project_id"], request["user_id"]),
                ).fetchone()
                if decision == "yes" and not project:
                    bot.answer_callback_query(call.id, "Project no longer exists.", show_alert=True)
                    return
                if decision == "no":
                    conn.execute("DELETE FROM dependency_requests WHERE id=?", (request_id,))
                else:
                    conn.execute("UPDATE dependency_requests SET status='building' WHERE id=?", (request_id,))
            if decision == "no":
                audit(call.from_user.id, "reject_dependency_request", request_id)
                bot.send_message(request["chat_id"], "✖ Your dependency installation request was rejected.")
                bot.answer_callback_query(call.id, "Rejected.")
                bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
                return
            bot.answer_callback_query(call.id, "Dependency build started. Results will be sent when ready.")
            progress = None
            try:
                progress = bot.send_message(call.message.chat.id, f"⏳ Building dependencies for <code>{html.escape(project['filename'])}</code>…")
                project_path = Path(project["path"]).resolve()
                upload_root = Path(upload_dir).resolve()
                if upload_root not in project_path.parents or not project_path.is_file():
                    raise ValueError("Project files are no longer available.")
                project_root = project_path.parent
                while project_root.parent != upload_root and upload_root in project_root.parents:
                    project_root = project_root.parent
                from dependency_manager import install_project_dependencies
                packages = json.loads(request["packages"])
                result = install_project_dependencies(
                    project["id"], project_path, project["language"], Path(upload_dir).parent,
                    packages=packages, project_root=project_root,
                )
                with connect() as conn:
                    conn.execute("DELETE FROM dependency_requests WHERE id=?", (request_id,))
                audit(call.from_user.id, "approve_dependency_request", request_id)
                try:
                    bot.send_message(request["chat_id"], f"✅ Dependencies ready for <code>{html.escape(project['filename'])}</code>. Restart the project from /files to load them.\n<pre>{html.escape(result[-2200:])}</pre>")
                except Exception:
                    pass
                if progress:
                    try:
                        bot.edit_message_text("✅ Dependency build completed. Restart the project to load the packages.", call.message.chat.id, progress.message_id)
                    except Exception:
                        pass
            except Exception as exc:
                with connect() as conn:
                    conn.execute("UPDATE dependency_requests SET status='failed' WHERE id=?", (request_id,))
                audit(call.from_user.id, "dependency_build_failed", request_id)
                try:
                    bot.send_message(request["chat_id"], f"⚠️ Dependency build failed:\n<pre>{html.escape(str(exc)[-2200:])}</pre>")
                except Exception:
                    pass
                if progress:
                    try:
                        bot.edit_message_text(f"⚠️ Dependency build failed:\n<pre>{html.escape(str(exc)[-2200:])}</pre>", call.message.chat.id, progress.message_id)
                    except Exception:
                        pass
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
            return
        if call.data.startswith("approval:"):
            parsed = parse_decision_callback(call.data, "approval")
            if parsed is None:
                bot.answer_callback_query(call.id, "Invalid upload decision.", show_alert=True)
                return
            decision, request_id = parsed
            with connect() as conn:
                row = conn.execute("SELECT * FROM pending_uploads WHERE id=?", (request_id,)).fetchone()
                if not row:
                    bot.answer_callback_query(call.id, "Request already processed.", show_alert=True)
                    return
                if decision == "yes":
                    current = conn.execute("SELECT COUNT(*) FROM files WHERE user_id=?", (row["user_id"],)).fetchone()[0]
                    if row["user_id"] != admin_id and current >= user_limit(row["user_id"]):
                        bot.answer_callback_query(call.id, "User quota reached; increase limit first.", show_alert=True)
                        return
                    conn.execute(
                        "INSERT INTO files(id,user_id,filename,path,language,project_name,source_filename) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (row["id"], row["user_id"], row["filename"], row["path"], row["language"],
                         row["project_name"] or row["filename"], row["source_filename"] or row["filename"]),
                    )
                    text = "✅ Your upload was approved. Use /files to manage it."
                    action = "approve_upload"
                else:
                    rejected_path = Path(row["path"]).resolve()
                    upload_root = Path(upload_dir).resolve()
                    project_root = rejected_path.parent
                    while project_root.parent != upload_root and upload_root in project_root.parents:
                        project_root = project_root.parent
                    if project_root != upload_root and upload_root in project_root.parents:
                        shutil.rmtree(project_root, ignore_errors=True)
                    elif upload_root in rejected_path.parents:
                        rejected_path.unlink(missing_ok=True)
                    text = "✖ Your upload was rejected by the owner."
                    action = "reject_upload"
                conn.execute("DELETE FROM pending_uploads WHERE id=?", (request_id,))
            archive_path = Path(row["source_archive_path"]).resolve() if row["source_archive_path"] else None
            archive_root = (Path(upload_dir).resolve().parent / "pending_zips").resolve()
            if archive_path and archive_root in archive_path.parents:
                archive_path.unlink(missing_ok=True)
            audit(call.from_user.id, action, f"{request_id}:{row['user_id']}")
            try:
                bot.send_message(row["chat_id"], text)
            except Exception:
                pass
            bot.answer_callback_query(call.id, "Upload decision saved. Checking dependencies…")

            # Approval authorizes dependency setup. Existing manifests are preferred;
            # otherwise imports are discovered statically and built only in the disposable
            # dependency container (never in the controller's Python/npm environment).
            if decision == "yes":
                approved_path = Path(row["path"]).resolve()
                upload_root = Path(upload_dir).resolve()
                project_root = approved_path.parent
                while project_root.parent != upload_root and upload_root in project_root.parents:
                    project_root = project_root.parent
                try:
                    from dependency_manager import has_dependency_manifest, install_project_dependencies
                    from project_workflows import (
                        detect_javascript_packages, detect_python_import_packages,
                        persist_detected_manifest,
                    )
                    detected = (
                        detect_python_import_packages(project_root)
                        if row["language"] == "python"
                        else detect_javascript_packages(project_root)
                    )
                    if detected:
                        persist_detected_manifest(project_root, row["language"], detected)
                    manifest_present = has_dependency_manifest(project_root, row["language"])
                    if manifest_present:
                        bot.send_message(
                            row["chat_id"],
                            "📦 Upload approved. Building project dependencies in an isolated builder…",
                        )
                        result = install_project_dependencies(
                            row["id"], approved_path, row["language"], Path(upload_dir).parent,
                            packages=(), project_root=project_root,
                        )
                        bot.send_message(
                            row["chat_id"],
                            "✅ Dependency setup completed. Use /files to start or restart the project.\n"
                            f"<pre>{html.escape(result[-1800:])}</pre>",
                        )
                        audit(call.from_user.id, "auto_install_dependencies", row["id"])
                    else:
                        bot.send_message(
                            row["chat_id"],
                            "✅ Upload approved. No dependency manifest or third-party imports were detected.",
                        )
                except Exception as exc:
                    bot.send_message(
                        row["chat_id"],
                        "⚠️ Upload approved, but automatic dependency setup failed. "
                        "Fix the project manifest or use /manualinstall to request packages.\n"
                        f"<pre>{html.escape(str(exc)[-1800:])}</pre>",
                    )
                    audit(call.from_user.id, "auto_install_failed", row["id"])
            try:
                bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
            except Exception:
                pass
            return
        if call.data == "adm:add_admin":
            bot.answer_callback_query(call.id)
            prompt = bot.send_message(call.message.chat.id, "➕ Send the Telegram user ID to promote to admin, or /cancel.")
            bot.register_next_step_handler(prompt, lambda m: process_admin_id_prompt(m, "add"))
            return
        if call.data == "adm:remove_admin":
            bot.answer_callback_query(call.id)
            prompt = bot.send_message(call.message.chat.id, "➖ Send the Telegram user ID to remove from admins, or /cancel.")
            bot.register_next_step_handler(prompt, lambda m: process_admin_id_prompt(m, "remove"))
            return
        if call.data == "adm:list_admins":
            with connect() as conn:
                rows = conn.execute("SELECT user_id FROM admins ORDER BY user_id").fetchall()
            lines = [
                f"• <code>{row['user_id']}</code> {'👑 Owner' if row['user_id'] == admin_id else '🛡️ Admin'}"
                for row in rows
            ]
            bot.answer_callback_query(call.id)
            body = "📋 <b>Current Admins</b>\n\n" + ("\n".join(lines) if lines else "<i>No admins configured.</i>")
            bot.edit_message_text(body, call.message.chat.id, call.message.message_id, reply_markup=admin_panel_keyboard())
            return
        if call.data == "adm:back":
            bot.answer_callback_query(call.id)
            keyboard_factory = getattr(bot, "_aadi_host_main_menu_keyboard", None)
            bot.send_message(
                call.message.chat.id,
                "🏠 Main menu",
                reply_markup=keyboard_factory(call.from_user.id) if keyboard_factory else None,
            )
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


    @bot.message_handler(commands=["addadmin"])
    def add_admin(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            bot.reply_to(message, "Usage: /addadmin USER_ID")
            return
        uid = int(parts[1])
        with connect() as conn:
            conn.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (uid,))
        audit(message.from_user.id, "add_admin", uid)
        bot.reply_to(message, f"✅ Admin added: <code>{uid}</code>.")

    @bot.message_handler(commands=["removeadmin"])
    def remove_admin(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            bot.reply_to(message, "Usage: /removeadmin USER_ID")
            return
        uid = int(parts[1])
        if uid == admin_id:
            bot.reply_to(message, "The primary owner cannot be removed.")
            return
        with connect() as conn:
            conn.execute("DELETE FROM admins WHERE user_id=?", (uid,))
        audit(message.from_user.id, "remove_admin", uid)
        bot.reply_to(message, f"✅ Admin removed: <code>{uid}</code>.")

    @bot.message_handler(commands=["admins"])
    def list_admins(message):
        if not owner_only(message):
            return
        with connect() as conn:
            rows = conn.execute("SELECT user_id FROM admins ORDER BY user_id").fetchall()
        bot.reply_to(message, "👑 <b>Admins</b>\n" + "\n".join(f"• <code>{r['user_id']}</code>" for r in rows))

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
            projects = conn.execute("SELECT id FROM files WHERE user_id=?", (uid,)).fetchall() if banned else []
        if banned:
            for project in projects:
                try:
                    subprocess.run(["docker", "rm", "-f", f"aadi-host-{project['id']}"], capture_output=True, text=True, timeout=20)
                except Exception:
                    pass
        audit(message.from_user.id, "ban_user" if banned else "unban_user", uid)
        bot.reply_to(message, f"{'🚫 Banned' if banned else '✅ Unbanned'} <code>{uid}</code>.")

    @bot.message_handler(commands=["setlimit", "allow"])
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

    def prepare_menu_broadcast(message):
        if not is_owner(message.from_user.id):
            bot.reply_to(message, "⛔ Owner access only.")
            return
        if (message.text or "").strip().lower() == "/cancel":
            bot.reply_to(message, "✖ Broadcast cancelled.")
            return
        request_id = uuid.uuid4().hex[:12]
        with connect() as conn:
            conn.execute(
                "INSERT INTO pending_broadcasts(id,actor_id,source_chat_id,source_message_id) VALUES(?,?,?,?)",
                (request_id, message.from_user.id, message.chat.id, message.message_id),
            )
        kb = types.InlineKeyboardMarkup()
        kb.row(
            types.InlineKeyboardButton("✅ Confirm broadcast", callback_data=f"broadcast:yes:{request_id}"),
            types.InlineKeyboardButton("✖ Cancel", callback_data=f"broadcast:no:{request_id}"),
        )
        bot.reply_to(message, "⚠️ <b>Confirm broadcast</b>\nThis will copy the message you just sent to every known user.", reply_markup=kb)

    def broadcast_menu(message):
        if not owner_only(message):
            return
        prompt = bot.send_message(message.chat.id, "📢 Send the message to broadcast, or /cancel.")
        bot.register_next_step_handler(prompt, prepare_menu_broadcast)

    @bot.message_handler(commands=["broadcast"])
    def broadcast(message):
        if not owner_only(message):
            return
        if not message.reply_to_message:
            bot.reply_to(message, "Reply to a message with /broadcast to send it to known users.")
            return
        request_id = uuid.uuid4().hex[:12]
        with connect() as conn:
            conn.execute(
                "INSERT INTO pending_broadcasts(id,actor_id,source_chat_id,source_message_id) VALUES(?,?,?,?)",
                (request_id, message.from_user.id, message.chat.id, message.reply_to_message.message_id),
            )
        kb = types.InlineKeyboardMarkup()
        kb.row(
            types.InlineKeyboardButton("✅ Confirm broadcast", callback_data=f"broadcast:yes:{request_id}"),
            types.InlineKeyboardButton("✖ Cancel", callback_data=f"broadcast:no:{request_id}"),
        )
        bot.reply_to(message, "⚠️ <b>Confirm broadcast</b>\nThis will copy your replied message to every user registered with the bot.", reply_markup=kb)




    @bot.message_handler(commands=["user", "userprofile"])
    def user_profile(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            bot.reply_to(message, "Usage: /user USER_ID")
            return
        uid = int(parts[1])
        with connect() as conn:
            projects = conn.execute("SELECT id,filename,language,created_at FROM files WHERE user_id=? ORDER BY created_at DESC", (uid,)).fetchall()
            pending = conn.execute("SELECT COUNT(*) FROM pending_uploads WHERE user_id=?", (uid,)).fetchone()[0]
            control = conn.execute("SELECT banned,file_limit FROM user_controls WHERE user_id=?", (uid,)).fetchone()
            sub = conn.execute("SELECT expires_at FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
        status = "Banned" if control and control["banned"] else "Active"
        custom = control["file_limit"] if control else None
        limit = custom if custom is not None else user_limit(uid)
        lines = [f"👤 <b>User profile</b>", f"ID: <code>{uid}</code>", f"Status: {status}",
                 f"Projects: {len(projects)} / {limit}", f"Pending uploads: {pending}",
                 f"Subscription: {html.escape(sub['expires_at']) if sub else 'Free'}"]
        bot.reply_to(message, "\n".join(lines))

    @bot.message_handler(commands=["userprojects"])
    def user_projects(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            bot.reply_to(message, "Usage: /userprojects USER_ID")
            return
        uid = int(parts[1])
        with connect() as conn:
            rows = conn.execute("SELECT id,filename,language FROM files WHERE user_id=? ORDER BY created_at DESC", (uid,)).fetchall()
        if not rows:
            bot.reply_to(message, "This user has no approved projects.")
            return
        bot.send_message(message.chat.id, f"📁 <b>Projects for</b> <code>{uid}</code>")
        for row in rows:
            kb = file_keyboard(row["id"], back_user_id=uid)
            bot.send_message(message.chat.id,
                f"<b>{html.escape(row['filename'])}</b> · {html.escape(row['language'])}\n<code>{row['id']}</code>",
                reply_markup=kb)

    @bot.message_handler(commands=["resetlimit"])
    def reset_user_limit(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            bot.reply_to(message, "Usage: /resetlimit USER_ID")
            return
        uid = int(parts[1])
        with connect() as conn:
            conn.execute("UPDATE user_controls SET file_limit=NULL,updated_at=CURRENT_TIMESTAMP WHERE user_id=?", (uid,))
        audit(message.from_user.id, "reset_user_limit", uid)
        bot.reply_to(message, f"✅ Custom project limit cleared for <code>{uid}</code>. The default/subscription limit now applies.")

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
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            active = expiry > datetime.now(timezone.utc)
        except ValueError:
            active = False
        bot.reply_to(message, f"{'💎 Active subscription' if active else '⌛ Subscription expired'}\nExpiry: <code>{html.escape(row['expires_at'])}</code>\nProject limit: {user_limit(uid)}")


    def submit_dependency_request(message, project_id, packages):
        if not is_owner(message.from_user.id) and not member_of_required_channels(message.from_user.id):
            bot.reply_to(
                message,
                "🔐 Join the support group and every required channel before requesting dependencies.",
                reply_markup=join_keyboard(),
            )
            return
        if len(packages) > 20:
            bot.reply_to(message, "Maximum 20 packages per request.")
            return
        with connect() as conn:
            project = conn.execute(
                "SELECT * FROM files WHERE id=? AND user_id=?",
                (project_id, message.from_user.id),
            ).fetchone()
            if not project and is_admin(message.from_user.id):
                project = conn.execute("SELECT * FROM files WHERE id=?", (project_id,)).fetchone()
        if not project:
            bot.reply_to(message, "Project not found or permission denied.")
            return
        if not packages:
            project_path = Path(project["path"]).resolve()
            upload_root = Path(upload_dir).resolve()
            project_root = project_path.parent
            while project_root.parent != upload_root and upload_root in project_root.parents:
                project_root = project_root.parent
            from dependency_manager import has_dependency_manifest
            if not has_dependency_manifest(project_root, project["language"]):
                bot.reply_to(message, "No dependency manifest found. Specify one or more package names to install.")
                return
        from dependency_manager import validate_packages
        try:
            packages = validate_packages(project["language"], packages)
        except ValueError as exc:
            bot.reply_to(message, html.escape(str(exc)))
            return
        request_id = uuid.uuid4().hex[:12]
        with connect() as conn:
            pending = conn.execute(
                "SELECT 1 FROM dependency_requests WHERE project_id=? AND status IN ('pending','building')",
                (project_id,),
            ).fetchone()
            if pending:
                bot.reply_to(message, "A dependency request for this project is already awaiting review or installation.")
                return
            conn.execute(
                "INSERT INTO dependency_requests(id,project_id,user_id,chat_id,language,packages) VALUES(?,?,?,?,?,?)",
                (request_id, project_id, project["user_id"], message.chat.id, project["language"], json.dumps(packages)),
            )
        keyboard = types.InlineKeyboardMarkup()
        keyboard.row(
            types.InlineKeyboardButton("✅ Approve install", callback_data=f"depapproval:yes:{request_id}"),
            types.InlineKeyboardButton("✖ Reject", callback_data=f"depapproval:no:{request_id}"),
        )
        package_text = ", ".join(packages) if packages else "Read project dependency manifest"
        bot.send_message(
            admin_id,
            f"📦 <b>Dependency installation approval</b>\n"
            f"Project: <code>{html.escape(project['project_name'] or project['filename'])}</code> (<code>{project_id}</code>)\n"
            f"User: <code>{project['user_id']}</code>\nPackages: <code>{html.escape(package_text)}</code>\n"
            f"Request: <code>{request_id}</code>\n\n"
            "Build runs in a disposable restricted container with no bot credentials or Docker socket.",
            reply_markup=keyboard,
        )
        bot.reply_to(message, "🕓 Dependency request sent to the owner for approval.")

    def manual_install_from_menu(message, project_id):
        raw = (message.text or "").strip()
        if raw.lower() == "/cancel":
            bot.reply_to(message, "Installation request cancelled.")
            return
        submit_dependency_request(message, project_id, raw.split())

    @bot.message_handler(commands=["manualinstall", "install"])
    def manual_install_request(message):
        parts = (message.text or "").split()
        if len(parts) < 2:
            bot.reply_to(message, "Usage: /manualinstall PROJECT_ID [package1 package2 ...]\nUse /files to select a project. Leave packages blank to use its requirements.txt, pyproject.toml, or package.json.")
            return
        submit_dependency_request(message, parts[1].strip(), parts[2:])

    @bot.message_handler(func=lambda m: bool(m.text) and m.text.strip() == "📦 Manual Install")
    def manual_install_menu(message):
        admin_view = is_admin(message.from_user.id)
        with connect() as conn:
            if admin_view:
                rows = conn.execute(
                    "SELECT id,user_id,project_name,filename,language FROM files ORDER BY created_at DESC LIMIT 100"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id,user_id,project_name,filename,language FROM files WHERE user_id=? ORDER BY created_at DESC",
                    (message.from_user.id,),
                ).fetchall()
        if not rows:
            bot.reply_to(message, "Upload and get approval for a project before installing dependencies.")
            return
        keyboard = types.InlineKeyboardMarkup(row_width=1)
        for row in rows:
            label = row["project_name"] or row["filename"]
            owner_suffix = f" · {row['user_id']}" if admin_view and row["user_id"] != message.from_user.id else ""
            keyboard.add(types.InlineKeyboardButton(
                f"{label} · {row['language']}{owner_suffix}"[:64],
                callback_data=f"manualproject:{row['id']}",
            ))
        bot.send_message(message.chat.id, "Choose the project to install dependencies for:", reply_markup=keyboard)

    @bot.callback_query_handler(func=lambda c: bool(c.data) and c.data.startswith("manualproject:"))
    def manual_project_selected(call):
        project_id = call.data.split(":", 1)[1]
        with connect() as conn:
            project = conn.execute("SELECT * FROM files WHERE id=?", (project_id,)).fetchone()
        if not project or (project["user_id"] != call.from_user.id and not is_admin(call.from_user.id)):
            bot.answer_callback_query(call.id, "Project not found or permission denied.", show_alert=True)
            return
        bot.answer_callback_query(call.id)
        prompt = bot.send_message(
            call.message.chat.id,
            f"📦 Send package names for <b>{html.escape(project['project_name'] or project['filename'])}</b>, separated by spaces.\n"
            "Leave the message empty to use the project's dependency manifest, or send /cancel.",
        )
        bot.register_next_step_handler(prompt, lambda m: manual_install_from_menu(m, project_id))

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


    def member_of_required_channels(uid):
        # Owner and trusted admins retain access when membership cannot be
        # checked, matching the reference bot's admin exemption.
        if is_admin(uid):
            return True
        # The support group is mandatory in addition to every owner-configured
        # force-join channel. Missing configuration or an API verification
        # failure blocks access rather than silently bypassing the gate.
        support_group_id = os.getenv("SUPPORT_GROUP_ID", "-1004445995145").strip()
        if not support_group_id:
            return False
        try:
            member = bot.get_chat_member(support_group_id, uid)
            if member.status not in ("creator", "administrator", "member") and not (
                member.status == "restricted" and bool(getattr(member, "is_member", False))
            ):
                return False
        except Exception:
            return False

        with connect() as conn:
            channels = conn.execute("SELECT channel FROM force_join_channels").fetchall()
        for item in channels:
            try:
                member = bot.get_chat_member(item["channel"], uid)
                if member.status not in ("creator", "administrator", "member") and not (
                    member.status == "restricted" and bool(getattr(member, "is_member", False))
                ):
                    return False
            except Exception:
                return False
        return True

    def join_keyboard():
        kb = types.InlineKeyboardMarkup()
        support_group_url = os.getenv("SUPPORT_GROUP_URL", "https://t.me/Aadixbots").strip()
        if support_group_url:
            kb.add(types.InlineKeyboardButton("💬 Join Support Group", url=support_group_url))
        with connect() as conn:
            channels = conn.execute("SELECT channel,invite_link FROM force_join_channels").fetchall()
        for item in channels:
            if item["invite_link"]:
                kb.add(types.InlineKeyboardButton("📢 Join channel", url=item["invite_link"]))
        kb.add(types.InlineKeyboardButton("🔄 I have joined — Verify", callback_data="join:check"))
        return kb

    @bot.callback_query_handler(func=lambda c: bool(c.data) and c.data == "join:check")
    def verify_required_membership(call):
        if member_of_required_channels(call.from_user.id):
            bot.answer_callback_query(call.id, "✅ Membership verified.")
            try:
                bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
            except Exception:
                pass
            bot.send_message(call.message.chat.id, "✅ Membership verified. Send /start to continue.")
        else:
            bot.answer_callback_query(
                call.id,
                "❌ Join the support group and every required channel first.",
                show_alert=True,
            )

    def add_channel_from_text(message, raw):
        if not is_owner(message.from_user.id):
            bot.reply_to(message, "⛔ Owner access only.")
            return
        parts = (raw or "").split()
        if len(parts) not in (1, 2):
            bot.reply_to(message, "Send: @channel [invite_link]")
            return
        channel = parts[0]
        try:
            chat = bot.get_chat(channel)
            bot_member = bot.get_chat_member(chat.id, bot.get_me().id)
            if bot_member.status not in ("administrator", "creator"):
                bot.reply_to(message, "⛔ Make the bot an administrator in that channel before adding it.")
                return
            invite = parts[1] if len(parts) == 2 else (f"https://t.me/{channel.lstrip('@')}" if channel.startswith("@") else "")
            if not invite:
                bot.reply_to(message, "Private channels require an invite link.")
                return
            with connect() as conn:
                conn.execute("INSERT OR REPLACE INTO force_join_channels(channel,invite_link) VALUES(?,?)", (str(chat.id), invite))
            audit(message.from_user.id, "force_join_add", chat.id)
            bot.reply_to(message, f"✅ Force-join channel added: <b>{html.escape(chat.title or channel)}</b>")
        except Exception as exc:
            bot.reply_to(message, f"Could not add channel: <code>{html.escape(str(exc)[:200])}</code>")

    def process_channel_add_prompt(message):
        # Next-step handlers can receive messages from any group member; re-check
        # authorization here instead of trusting the user who opened the prompt.
        if not is_owner(message.from_user.id):
            bot.reply_to(message, "⛔ Owner access only.")
            return
        if (message.text or "").strip().lower() == "/cancel":
            bot.reply_to(message, "Channel setup cancelled.")
            return

        # Also accept a forwarded channel post, matching the original owner workflow.
        forwarded_chat = getattr(message, "forward_from_chat", None)
        if forwarded_chat is not None:
            try:
                if getattr(forwarded_chat, "type", None) != "channel":
                    bot.reply_to(message, "Forward a post from a channel, not a group or private chat.")
                    return
                chat = bot.get_chat(forwarded_chat.id)
                bot_member = bot.get_chat_member(chat.id, bot.get_me().id)
                if bot_member.status not in ("administrator", "creator"):
                    bot.reply_to(message, "⛔ Make the bot an administrator in that channel before adding it.")
                    return
                invite = getattr(chat, "invite_link", None)
                if not invite and getattr(chat, "username", None):
                    invite = f"https://t.me/{chat.username}"
                if not invite:
                    try:
                        invite = bot.export_chat_invite_link(chat.id)
                    except Exception:
                        invite = None
                if not invite:
                    bot.reply_to(
                        message,
                        "I found the forwarded channel, but cannot obtain an invite link. "
                        "Make the bot an administrator with invite-link permission, or send "
                        "@channel for a public channel / channel ID plus invite link for a private one.",
                    )
                    return
                with connect() as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO force_join_channels(channel,invite_link) VALUES(?,?)",
                        (str(chat.id), invite),
                    )
                audit(message.from_user.id, "force_join_add_forwarded", chat.id)
                bot.reply_to(
                    message,
                    f"✅ Force-join channel added: <b>{html.escape(chat.title or str(chat.id))}</b>",
                )
            except Exception as exc:
                bot.reply_to(message, f"Could not add forwarded channel: <code>{html.escape(str(exc)[:200])}</code>")
            return

        add_channel_from_text(message, message.text)

    @bot.message_handler(commands=["channeladd"])
    def channel_add(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) > 1 and (message.text or "").strip() != "📢 Channel Add":
            add_channel_from_text(message, " ".join(parts[1:]))
            return
        show_channel_management(message.chat.id)

    @bot.message_handler(commands=["channelremove"])
    def channel_remove(message):
        if not owner_only(message):
            return
        parts = (message.text or "").split()
        if len(parts) != 2:
            bot.reply_to(message, "Usage: /channelremove @channel_or_chat_id")
            return
        channel = parts[1]
        try:
            chat = bot.get_chat(channel)
            channel_id = str(chat.id)
        except Exception:
            channel_id = channel
        with connect() as conn:
            conn.execute("DELETE FROM force_join_channels WHERE channel=?", (channel_id,))
        audit(message.from_user.id, "force_join_remove", channel_id)
        bot.reply_to(message, "✅ Force-join channel removed.")

    @bot.message_handler(commands=["channels"])
    def channel_list(message):
        if not owner_only(message):
            return
        with connect() as conn:
            rows = conn.execute("SELECT channel,invite_link FROM force_join_channels ORDER BY channel").fetchall()
        if not rows:
            bot.reply_to(message, "No force-join channels configured.")
            return
        bot.reply_to(message, "\n".join(f"• <code>{html.escape(r['channel'])}</code> — {html.escape(r['invite_link'])}" for r in rows))

    def show_users_page(chat_id, message_id=None, page=0):
        page_size = 15
        with connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM user_controls").fetchone()[0]
            rows = conn.execute(
                "SELECT user_id,banned,file_limit FROM user_controls ORDER BY updated_at DESC,user_id DESC LIMIT ? OFFSET ?",
                (page_size, page * page_size),
            ).fetchall()
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = max(0, min(page, total_pages - 1))
        keyboard = types.InlineKeyboardMarkup(row_width=1)
        for row in rows:
            uid = row["user_id"]
            with connect() as conn:
                projects = conn.execute("SELECT COUNT(*) FROM files WHERE user_id=?", (uid,)).fetchone()[0]
                pending = conn.execute("SELECT COUNT(*) FROM pending_uploads WHERE user_id=?", (uid,)).fetchone()[0]
            status = "🚫" if row["banned"] else "🟢"
            limit = row["file_limit"] if row["file_limit"] is not None else user_limit(uid)
            keyboard.add(types.InlineKeyboardButton(
                f"{status} {uid} · 📁 {projects}/{limit} · ⏳ {pending}",
                callback_data=f"userpanel:{uid}",
            ))
        nav = []
        if page > 0:
            nav.append(types.InlineKeyboardButton("‹", callback_data=f"users:page:{page-1}"))
        nav.append(types.InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="users:noop"))
        if page + 1 < total_pages:
            nav.append(types.InlineKeyboardButton("›", callback_data=f"users:page:{page+1}"))
        keyboard.row(*nav)
        text = (
            "👥 <b>User management</b>\n"
            f"Registered: <b>{total}</b> · Page <b>{page+1}/{total_pages}</b>\n"
            "Select a user to view projects, update limits, send a message or change access."
        )
        if message_id is None:
            bot.send_message(chat_id, text, reply_markup=keyboard)
        else:
            bot.edit_message_text(text, chat_id, message_id, reply_markup=keyboard)

    @bot.message_handler(commands=["usermanagement"])
    def user_management(message):
        if not owner_only(message):
            return
        show_users_page(message.chat.id)

    def send_admin_user_message(message, uid):
        if message.from_user.id != admin_id:
            bot.reply_to(message, "Owner only.")
            return
        if (message.text or "").strip().lower() == "/cancel":
            bot.reply_to(message, "Cancelled.")
            return
        try:
            if message.content_type == "text":
                bot.send_message(uid, message.text)
            else:
                bot.copy_message(uid, message.chat.id, message.message_id)
            bot.reply_to(message, "Message delivered.")
        except Exception as exc:
            bot.reply_to(message, f"Could not deliver message: <code>{html.escape(str(exc)[:200])}</code>")

    def set_admin_user_limit(message, uid):
        if message.from_user.id != admin_id:
            bot.reply_to(message, "Owner only.")
            return
        raw = (message.text or "").strip()
        if raw.lower() == "/cancel":
            bot.reply_to(message, "Cancelled.")
            return
        if not raw.isdigit() or not 1 <= int(raw) <= 100:
            prompt = bot.reply_to(message, "Enter a number from 1 to 100, or /cancel.")
            bot.register_next_step_handler(prompt, lambda m: set_admin_user_limit(m, uid))
            return
        with connect() as conn:
            conn.execute("INSERT OR IGNORE INTO user_controls(user_id) VALUES(?)", (uid,))
            conn.execute("UPDATE user_controls SET file_limit=?,updated_at=CURRENT_TIMESTAMP WHERE user_id=?", (int(raw), uid))
        audit(message.from_user.id, "set_user_limit", f"{uid}:{raw}")
        bot.reply_to(message, f"Project limit for <code>{uid}</code> set to <b>{raw}</b>.")

    @bot.message_handler(commands=["runallcode"])
    def run_all_projects(message):
        if not owner_only(message):
            return
        with connect() as conn:
            rows = conn.execute("SELECT * FROM files ORDER BY created_at ASC").fetchall()
        started = skipped = failed = 0
        root = Path(upload_dir).resolve()
        for row in rows:
            path = Path(row["path"]).resolve()
            if not path.is_file() or root not in path.parents:
                skipped += 1
                continue
            name = f"aadi-host-{row['id']}"
            project_root = path.parent
            while project_root.parent != root and root in project_root.parents:
                project_root = project_root.parent
            entry_path = path.name if project_root == root else path.relative_to(project_root).as_posix()
            container_entry = f"/app/{entry_path}"
            image, command = (("python:3.12-alpine", ["python", "-I", "-c", "import runpy,sys,os;sys.path[:0]=['/deps','/app',os.path.dirname(sys.argv[1])];runpy.run_path(sys.argv[1],run_name='__main__')", container_entry])
                              if row["language"] == "python"
                              else ("node:22-alpine", ["node", container_entry]))
            try:
                check = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True, timeout=10)
                if check.returncode == 0 and check.stdout.strip() == "true":
                    skipped += 1
                    continue
                image_check = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True, timeout=10)
                if image_check.returncode != 0:
                    pull = subprocess.run(["docker", "pull", image], capture_output=True, text=True, timeout=180)
                    if pull.returncode != 0:
                        failed += 1
                        continue
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True, timeout=15)
                mount = (["-v", f"{path}:/app/{path.name}:ro"] if project_root == root
                         else ["-v", f"{project_root}:/app:ro"])
                project_data = Path(upload_dir).resolve().parent / "project_data" / row["id"]
                if len(row["id"]) != 12 or any(ch not in "0123456789abcdef" for ch in row["id"]):
                    raise ValueError("Invalid project identifier.")
                project_data.mkdir(parents=True, exist_ok=True, mode=0o700)
                quota = subprocess.run(
                    ["sudo", "-n", "/usr/local/sbin/aadi-host-project-quota", row["id"]],
                    capture_output=True, text=True, timeout=20, check=False,
                )
                if quota.returncode != 0:
                    raise RuntimeError(f"Project disk quota unavailable: {(quota.stderr or quota.stdout)[-500:]}")
                project_data.chmod(0o700)
                mount += ["-v", f"{project_data}:/data:rw"]
                dependency_dir = Path(upload_dir).resolve().parent / "dependencies" / row["id"]
                if dependency_dir.is_dir() and row["language"] == "python":
                    mount += ["-v", f"{dependency_dir}:/deps:ro"]
                elif (dependency_dir / "node_modules").is_dir() and row["language"] == "javascript":
                    mount += ["-v", f"{dependency_dir / 'node_modules'}:/app/node_modules:ro"]
                args = ["docker", "run", "-d", "--name", name, "--restart", "unless-stopped", "--network", os.getenv("HOSTING_NETWORK", "bridge"),
                        "--memory", "192m", "--memory-swap", "192m", "--cpus", "0.50",
                        "--pids-limit", "48", "--read-only", "--user", f"{os.getuid()}:{os.getgid()}",
                        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                        "--log-driver", "local", "--log-opt", "max-size=1m", "--log-opt", "max-file=2",
                        "--init", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", *mount, image, *command]
                result = subprocess.run(args, capture_output=True, text=True, timeout=90)
                if result.returncode == 0:
                    started += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
        audit(message.from_user.id, "run_all_projects", f"started={started},skipped={skipped},failed={failed}")
        bot.reply_to(message, f"▶ Run-all complete\nStarted: {started}\nAlready running/skipped: {skipped}\nFailed: {failed}")

    @bot.message_handler(commands=["stopall"])
    def stop_all_projects(message):
        if not owner_only(message):
            return
        with connect() as conn:
            rows = conn.execute("SELECT id FROM files").fetchall()
        stopped = failed = 0
        for row in rows:
            try:
                result = subprocess.run(["docker", "rm", "-f", f"aadi-host-{row['id']}"], capture_output=True, text=True, timeout=20)
                if result.returncode in (0, 1):
                    stopped += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
        audit(message.from_user.id, "stop_all_projects", f"stopped={stopped},failed={failed}")
        bot.reply_to(message, f"■ Stop-all complete\nStopped: {stopped}\nFailed: {failed}")

    bot._aadi_host_started_at = time.monotonic()
    bot._aadi_host_check_membership = member_of_required_channels
    bot._aadi_host_join_keyboard = join_keyboard

    # Expose shared policy checks to the main upload handler.
    bot._aadi_host_is_admin = is_admin
    bot._aadi_host_is_locked = locked
    bot._aadi_host_user_limit = user_limit

    def owner_menu_action(message):
        if not owner_only(message):
            return
        value = "0" if locked() else "1"
        with connect() as conn:
            conn.execute("UPDATE bot_settings SET value=? WHERE key='locked'", (value,))
        audit(message.from_user.id, "lock_bot" if value == "1" else "unlock_bot")
        keyboard_factory = getattr(bot, "_aadi_host_main_menu_keyboard", None)
        bot.send_message(
            message.chat.id,
            "🔒 Uploads locked." if value == "1" else "🔓 Uploads unlocked.",
            reply_markup=keyboard_factory(message.from_user.id) if keyboard_factory else None,
        )

    def subscription_menu(message):
        if not owner_only(message):
            return
        show_subscription_menu(message.chat.id)

    def admin_all_files(message):
        if not owner_only(message):
            return
        with connect() as conn:
            rows = conn.execute(
                "SELECT id,user_id,filename,language FROM files ORDER BY created_at DESC LIMIT 30"
            ).fetchall()
        if not rows:
            bot.reply_to(message, "📂 No hosted projects found.")
            return
        bot.reply_to(message, "📂 <b>All hosted projects</b> (latest 30)")
        for row in rows:
            bot.send_message(
                message.chat.id,
                f"📁 <b>{html.escape(row['filename'])}</b> · {html.escape(row['language'])}\n"
                f"Owner: <code>{row['user_id']}</code> · ID: <code>{row['id']}</code>",
                reply_markup=file_keyboard(row["id"]),
            )

    @bot.message_handler(func=lambda m: bool(m.text) and m.text.strip() in {
        "⚡ Bot Speed", "📊 Statistics", "📦 Manual Install", "🛠️ Manual Install", "👤 My Info",
        "📢 Updates Channel", "📞 Contact Owner", "💳 Subscriptions",
        "📢 Broadcast", "🔒 Lock Bot", "🔓 Unlock Bot", "🟢 Run All Code",
        "👥 User Management", "📋 Pending Files", "👑 Admin Panel",
        "📢 Channel Add", "📂 Check All Files",
    })
    def reply_menu_dispatch(message):
        label = message.text.strip()
        actions = {
            "⚡ Bot Speed": botspeed,
            "📊 Statistics": statistics,
            "👤 My Info": myinfo,
            "📢 Updates Channel": updates,
            "📞 Contact Owner": contact,
            "📦 Manual Install": manual_install_menu,
            "🛠️ Manual Install": manual_install_menu,
            "📢 Broadcast": broadcast_menu,
            "🟢 Run All Code": run_all_projects,
            "👥 User Management": user_management,
            "📋 Pending Files": pending_cmd,
            "👑 Admin Panel": admin_panel,
            "📢 Channel Add": channel_add,
            "📂 Check All Files": admin_all_files,
        }
        if label == "💳 Subscriptions":
            subscription_menu(message)
        elif label in {"🔒 Lock Bot", "🔓 Unlock Bot"}:
            owner_menu_action(message)
        else:
            action = actions.get(label)
            if action:
                action(message)
