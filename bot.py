import html
import json
import os
import io
import shutil
import stat
import zipfile
from pathlib import PurePosixPath
import sqlite3
import subprocess
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import telebot
from telebot import types
from admin_features import register_admin_features
from project_workflows import (
    detect_javascript_packages, detect_python_import_packages,
    entrypoint_candidates, resolve_entrypoint, validate_project_name,
)

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
CHANNEL_URL = "https://t.me/Aadixbots"
SUPPORT_URL = "https://t.me/Aadixbots"
START_IMAGE_URL = "https://raw.githubusercontent.com/aadiuuuu-spec/Aadi-Hosting-/main/0279df19-df34-4a12-a95c-a1402be44ec6.jpeg"
OWNER_USERNAME = "@Chocopie_paglu"
DATA_DIR = Path(os.getenv("DATA_DIR", "data")).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
PROJECT_DATA_DIR = DATA_DIR / "project_data"
PENDING_ZIPS_DIR = DATA_DIR / "pending_zips"
PROJECT_QUOTA_HELPER = "/usr/local/sbin/aadi-host-project-quota"
DB_PATH = DATA_DIR / "hosting.db"
MAX_UPLOAD_BYTES = 20_000_000
MAX_PROJECT_FILES = 100
MAX_PROJECT_UNPACKED_BYTES = 10_000_000
MAX_PROJECT_FILE_BYTES = 2_000_000
MAX_FILES_PER_USER = 5
HOSTING_NETWORK = os.getenv("HOSTING_NETWORK", "bridge").strip()
if HOSTING_NETWORK == "host":
    raise RuntimeError("HOSTING_NETWORK=host is not permitted; use bridge or an isolated custom network.")

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
PROJECT_DATA_DIR.mkdir(parents=True, exist_ok=True)
PENDING_ZIPS_DIR.mkdir(parents=True, exist_ok=True)
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML", threaded=True, num_threads=8)
_IMAGE_LOCKS = {}
_IMAGE_LOCKS_GUARD = threading.Lock()


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA busy_timeout=15000")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                path TEXT NOT NULL,
                language TEXT NOT NULL,
                container_id TEXT,
                project_name TEXT,
                source_filename TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(files)")}
        if "project_name" not in columns:
            conn.execute("ALTER TABLE files ADD COLUMN project_name TEXT")
        if "source_filename" not in columns:
            conn.execute("ALTER TABLE files ADD COLUMN source_filename TEXT")
        pending_columns = {row[1] for row in conn.execute("PRAGMA table_info(pending_uploads)")}
        if "project_name" not in pending_columns:
            conn.execute("ALTER TABLE pending_uploads ADD COLUMN project_name TEXT")
        if "source_filename" not in pending_columns:
            conn.execute("ALTER TABLE pending_uploads ADD COLUMN source_filename TEXT")
        if "source_archive_path" not in pending_columns:
            conn.execute("ALTER TABLE pending_uploads ADD COLUMN source_archive_path TEXT")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS upload_wizards (
                id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
                filename TEXT NOT NULL, path TEXT NOT NULL, language TEXT NOT NULL,
                project_name TEXT, candidates TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        wizard_columns = {row[1] for row in conn.execute("PRAGMA table_info(upload_wizards)")}
        if wizard_columns and "project_name" not in wizard_columns:
            conn.execute("ALTER TABLE upload_wizards ADD COLUMN project_name TEXT")
        if wizard_columns and "source_archive_path" not in wizard_columns:
            conn.execute("ALTER TABLE upload_wizards ADD COLUMN source_archive_path TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_user_created ON files(user_id, created_at DESC)")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")


def run_docker(args, timeout=25):
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def ensure_image(image):
    """Pull a runtime image once, without making every start pay the cold-pull cost."""
    with _IMAGE_LOCKS_GUARD:
        lock = _IMAGE_LOCKS.setdefault(image, threading.Lock())
    with lock:
        check = run_docker(["image", "inspect", image], timeout=10)
        if check.returncode == 0:
            return
        pulled = run_docker(["pull", image], timeout=180)
        if pulled.returncode != 0:
            detail = (pulled.stderr or pulled.stdout).strip()
            raise RuntimeError(f"Could not prepare runtime image: {detail[-900:]}")


def extract_zip_project(data, request_id, allow_ambiguous=False):
    """Safely extract a small ZIP project into an isolated per-project directory."""
    project_dir = (UPLOAD_DIR / request_id).resolve()
    if UPLOAD_DIR not in project_dir.parents:
        raise ValueError("Invalid project directory.")
    project_dir.mkdir(parents=True, exist_ok=False)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            all_entries = archive.infolist()
            entries = [info for info in all_entries if not info.is_dir()]
            if not entries or len(all_entries) > MAX_PROJECT_FILES:
                raise ValueError("ZIP must contain 1–100 files.")
            total_size = 0
            extracted = []
            seen_paths = set()
            for info in entries:
                normalized = info.filename.replace("\\", "/")
                member = PurePosixPath(normalized)
                if member.is_absolute() or not member.parts or any(part in ("", ".", "..") for part in member.parts):
                    raise ValueError("ZIP contains an unsafe file path.")
                if ":" in member.parts[0] or info.flag_bits & 0x1:
                    raise ValueError("ZIP contains an unsupported path or encrypted file.")
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise ValueError("ZIP symlinks are not allowed.")
                if info.file_size > MAX_PROJECT_FILE_BYTES:
                    raise ValueError("A ZIP file exceeds the 2 MB per-file limit.")
                total_size += info.file_size
                if total_size > MAX_PROJECT_UNPACKED_BYTES:
                    raise ValueError("ZIP expands beyond the 10 MB project limit.")
                if info.file_size and (not info.compress_size or info.file_size / info.compress_size > 100):
                    raise ValueError("ZIP compression ratio is too high.")
                destination = (project_dir.joinpath(*member.parts)).resolve()
                if destination in seen_paths:
                    raise ValueError("ZIP contains duplicate file paths.")
                seen_paths.add(destination)
                if project_dir not in destination.parents:
                    raise ValueError("ZIP path escapes the project directory.")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as source:
                    content = source.read(MAX_PROJECT_FILE_BYTES + 1)
                if len(content) != info.file_size or len(content) > MAX_PROJECT_FILE_BYTES:
                    raise ValueError("ZIP entry size does not match its directory record.")
                destination.write_bytes(content)
                extracted.append(destination)
        candidates = [p for p in extracted if p.suffix.lower() in {".py", ".js"}]
        preferred = [p for p in candidates if p.name.lower() in {"main.py", "app.py", "bot.py", "index.js", "server.js"}]
        if len(preferred) == 1:
            main_file = preferred[0]
        elif len(candidates) == 1:
            main_file = candidates[0]
        elif allow_ambiguous and candidates:
            main_file = candidates[0]
        else:
            raise ValueError("ZIP must contain a Python or JavaScript entry point.")
        return main_file, ("python" if main_file.suffix.lower() == ".py" else "javascript")
    except Exception:
        shutil.rmtree(project_dir, ignore_errors=True)
        raise


def project_root_for(path):
    """Resolve the per-project directory, including nested ZIP entry points."""
    path = Path(path).resolve()
    if path.parent == UPLOAD_DIR:
        return UPLOAD_DIR
    root = path.parent
    while root.parent != UPLOAD_DIR and UPLOAD_DIR in root.parents:
        root = root.parent
    return root


def project_data_dir(file_id):
    """Return an isolated persistent writable data directory for one project."""
    if len(str(file_id)) != 12 or any(ch not in "0123456789abcdef" for ch in str(file_id)):
        raise ValueError("Invalid project identifier.")
    path = (PROJECT_DATA_DIR / str(file_id)).resolve()
    if PROJECT_DATA_DIR.resolve() not in path.parents:
        raise ValueError("Invalid project data path.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    # A root-owned, narrowly scoped helper applies an actual filesystem
    # project quota. Fail closed: never start an unmetered writable data mount.
    result = subprocess.run(
        ["sudo", "-n", PROJECT_QUOTA_HELPER, str(file_id)],
        capture_output=True, text=True, timeout=20, check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"Could not enforce the per-project disk quota: {detail[-700:]}")
    path.chmod(0o700)
    return path


def owned_file(file_id, user_id):
    with db() as conn:
        return conn.execute(
            "SELECT * FROM files WHERE id=? AND user_id=?",
            (file_id, user_id),
        ).fetchone()


def main_menu_keyboard(user_id):
    """Match the reference bot's persistent reply-keyboard layout."""
    kb = types.ReplyKeyboardMarkup(row_width=2, resize_keyboard=True, is_persistent=True)
    kb.row(types.KeyboardButton("📢 Updates Channel"))
    kb.row(types.KeyboardButton("📤 Upload File"), types.KeyboardButton("📂 Check Files"))
    kb.row(types.KeyboardButton("⚡ Bot Speed"), types.KeyboardButton("📊 Statistics"))
    if user_id == ADMIN_ID:
        locked = getattr(bot, "_aadi_host_is_locked", lambda: False)()
        kb.row(types.KeyboardButton("💳 Subscriptions"), types.KeyboardButton("📢 Broadcast"))
        kb.row(
            types.KeyboardButton("🔓 Unlock Bot" if locked else "🔒 Lock Bot"),
            types.KeyboardButton("🟢 Run All Code"),
        )
        kb.row(types.KeyboardButton("👥 User Management"), types.KeyboardButton("📋 Pending Files"))
        kb.row(types.KeyboardButton("👑 Admin Panel"), types.KeyboardButton("🛠️ Manual Install"))
        kb.row(types.KeyboardButton("📢 Channel Add"), types.KeyboardButton("👤 My Info"))
    else:
        kb.row(types.KeyboardButton("📦 Manual Install"), types.KeyboardButton("👤 My Info"))
    kb.row(types.KeyboardButton("📞 Contact Owner"))
    return kb


bot._aadi_host_main_menu_keyboard = main_menu_keyboard




def _project_is_running(file_id):
    try:
        state = run_docker(
            ["inspect", "-f", "{{.State.Running}}", f"aadi-host-{file_id}"],
            timeout=5,
        )
        return state.returncode == 0 and state.stdout.strip().lower() == "true"
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def file_keyboard(file_id, include_back=True, back_user_id=None):
    """Render state-aware controls for a single project."""
    kb = types.InlineKeyboardMarkup()
    is_running = _project_is_running(file_id)
    if is_running:
        kb.row(
            types.InlineKeyboardButton("🔴 Stop", callback_data=f"stop:{file_id}"),
            types.InlineKeyboardButton("🔄 Restart", callback_data=f"restart:{file_id}"),
        )
        kb.row(
            types.InlineKeyboardButton("🗑 Delete", callback_data=f"delete:{file_id}"),
            types.InlineKeyboardButton("📜 Logs", callback_data=f"logs:{file_id}"),
        )
    else:
        kb.row(
            types.InlineKeyboardButton("🟢 Start", callback_data=f"start:{file_id}"),
            types.InlineKeyboardButton("🗑 Delete", callback_data=f"delete:{file_id}"),
        )
        kb.row(types.InlineKeyboardButton("📜 View Logs", callback_data=f"logs:{file_id}"))
    kb.row(types.InlineKeyboardButton("✏️ Change Main File", callback_data=f"mainfile:{file_id}"))
    if include_back:
        kb.row(types.InlineKeyboardButton("🔙 Back to Projects", callback_data=f"files:back:{back_user_id if back_user_id is not None else 'self'}"))
    return kb


def _project_detail_text(row, is_running=None):
    if is_running is None:
        is_running = _project_is_running(row["id"])
    status = "🟢 Running" if is_running else "🔴 Stopped"
    return (
        f"⚙️ <b>Project:</b> {html.escape(row['project_name'] or row['filename'])}\n"
        f"📄 <b>Main File:</b> <code>{html.escape(Path(row['path']).name)}</code> "
        f"(<code>{html.escape(row['language'])}</code>)\n"
        f"📦 <b>Uploaded:</b> <code>{html.escape(row['source_filename'] or row['filename'])}</code>\n"
        f"🆔 <b>Project ID:</b> <code>{html.escape(row['id'])}</code>\n"
        f"👤 <b>Owner:</b> <code>{row['user_id']}</code>\n"
        f"📊 <b>Status:</b> {status}"
    )


def _project_list_content(user_id):
    with db() as conn:
        rows = conn.execute(
            "SELECT id, user_id, filename, project_name, source_filename, path, language "
            "FROM files WHERE user_id=? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()
    if not rows:
        return (
            "📂 <b>Your Projects</b>\n\n"
            "<i>You have no projects yet.</i>\n\n"
            "Use 📤 <b>Upload File</b> to add your first script!",
            None,
        )
    keyboard = types.InlineKeyboardMarkup(row_width=1)
    for row in rows:
        status_icon = "🟢" if _project_is_running(row["id"]) else "🔴"
        name = row["project_name"] or row["filename"]
        keyboard.add(types.InlineKeyboardButton(
            f"{status_icon} {name}"[:64],
            callback_data=f"project:{row['id']}",
        ))
    return (
        f"📂 <b>Your Projects</b>\n"
        f"──────────────────────\n"
        f"📁 Total: <b>{len(rows)}</b>\n\n"
        "<i>Tap a project to open its controls.</i>",
        keyboard,
    )




# Register administrative handlers before the catch-all project callback handler.
register_admin_features(bot, DB_PATH, ADMIN_ID, MAX_FILES_PER_USER, file_keyboard, UPLOAD_DIR)



@bot.message_handler(commands=["start"])
def start(message):
    """Render the reference welcome screen while retaining this bot's DB-backed account data."""
    user = message.from_user
    user_id = user.id
    membership_check = getattr(bot, "_aadi_host_check_membership", None)
    if membership_check and not membership_check(user_id):
        bot.send_message(
            message.chat.id,
            "🔐 Join the support group and every required channel to use Aadi X Host.",
            reply_markup=getattr(bot, "_aadi_host_join_keyboard", lambda: None)(),
        )
        return
    if getattr(bot, "_aadi_host_is_locked", lambda: False)() and user_id != ADMIN_ID:
        bot.send_message(message.chat.id, "🔒 <b>Bot Temporarily Locked</b>\n\nThe owner has temporarily disabled hosting.")
        return

    with db() as conn:
        conn.execute("INSERT OR IGNORE INTO user_controls(user_id) VALUES (?)", (user_id,))
        approved_count = conn.execute(
            "SELECT COUNT(*) FROM files WHERE user_id=?", (user_id,)
        ).fetchone()[0]
        subscription = conn.execute(
            "SELECT expires_at FROM subscriptions WHERE user_id=?", (user_id,)
        ).fetchone()

    # Only approved projects count as the reference bot's "Files" total.
    project_count = approved_count
    quota = getattr(bot, "_aadi_host_user_limit", lambda uid: MAX_FILES_PER_USER)(user_id)
    quota_label = "Unlimited" if quota == float("inf") else str(quota)

    from datetime import datetime, timezone
    if user_id == ADMIN_ID:
        rank = "👑 Owner"
        expiry_info = ""
    elif getattr(bot, "_aadi_host_is_admin", lambda uid: False)(user_id):
        rank = "🛡️ Admin"
        expiry_info = ""
    else:
        rank = "🆓 Free User"
        expiry_info = ""
        if subscription:
            try:
                expiry = datetime.fromisoformat(subscription["expires_at"])
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                remaining = expiry - datetime.now(timezone.utc)
                if remaining.total_seconds() > 0:
                    rank = "⭐ Premium"
                    days_left = max(0, remaining.days)
                    expiry_info = f"\n⏳ Subscription expires in: <b>{days_left} days</b>"
                else:
                    with db() as conn:
                        conn.execute("DELETE FROM subscriptions WHERE user_id=?", (user_id,))
            except (TypeError, ValueError):
                pass

    display_name = html.escape(user.first_name or "there")
    username = html.escape(f"@{user.username}" if user.username else "Not set")
    welcome_text = (
        "╔═════════════════════╗\n"
        "      🚀 <b>˹ᴧᴧᴅɪ ꭙ ʜᴏsᴛ˼</b>\n"
        "╚═════════════════════╝\n"
        f"👋 Hey <b>{display_name}</b>, welcome back!\n\n"
        "──────────────────────\n"
        f"🆔 <b>ID:</b> <code>{user_id}</code>\n"
        f"✳️ <b>Username:</b> <code>{username}</code>\n"
        f"🏖️ <b>Rank:</b> {rank}{expiry_info}\n"
        f"📁 <b>Projects:</b> <code>{project_count}</code> / <code>{quota_label}</code>\n"
        "──────────────────────\n\n"
        "⚡ <b>What can I do for you?</b>\n"
        "› Upload .py / .js scripts or .zip archives\n"
        "› Run &amp; manage your bots 24/7\n"
        "› Auto-install missing packages\n\n"
        "👇 <b>Tap a button below to get started!</b>"
    )
    bot.send_photo(
        message.chat.id,
        photo=START_IMAGE_URL,
        caption=welcome_text,
        reply_markup=main_menu_keyboard(user_id),
    )




@bot.message_handler(commands=["help"])
def help_command(message):
    text = (
        "📖 <b>Aadi X Host — Help & Guide</b>\n"
        "────────────────────\n"
        "📤 <code>/uploadfile</code> — Upload a .py, .js or .zip project\n"
        "📂 <code>/files</code> — View and manage your projects\n"
        "📦 <code>/manualinstall PROJECT_ID [packages]</code> — Request project dependencies\n"
        "✏️ <code>/renameproject PROJECT_ID NEW_NAME</code> — Rename a project\n"
        "👤 <code>/myinfo</code> — Account and usage details\n"
        "🏓 <code>/ping</code> — Check bot availability\n"
        "⚡ <code>/botspeed</code> — Measure Telegram response time\n"
        "📊 <code>/statistics</code> — Hosting statistics\n"
        "📢 <code>/updateschannel</code> — Updates channel\n"
        "📞 <code>/contactowner</code> — Contact the owner\n\n"
        "📁 <b>Supported formats</b>\n"
        "🐍 .py · 🟨 .js · 📦 .zip\n"
        "Every project upload requires owner review. ZIP projects let you select the main entry point."
    )
    if message.from_user.id == ADMIN_ID:
        text += (
            "\n\n👑 <b>Owner commands</b>\n"
            "<code>/adminpanel</code> · <code>/pending</code> · <code>/usermanagement</code>\n"
            "<code>/setlimit</code> · <code>/resetlimit</code> · <code>/ban</code> · <code>/unban</code>\n"
            "<code>/addsubscription</code> · <code>/removesubscription</code> · <code>/checksubscription</code>\n"
            "<code>/lockbot</code> · <code>/unlockbot</code> · <code>/runallcode</code> · <code>/stopall</code>\n"
            "<code>/channeladd</code> · <code>/channelremove</code> · <code>/channels</code> · <code>/broadcast</code>"
        )
    bot.reply_to(message, text)


@bot.message_handler(commands=["files", "checkfiles"])
def list_files(message):
    user_id = message.from_user.id
    if user_id != ADMIN_ID and getattr(bot, "_aadi_host_user_limit", lambda uid: MAX_FILES_PER_USER)(user_id) <= 0:
        bot.reply_to(message, "⛔ Your hosting access is restricted. Contact the owner.")
        return
    membership_check = getattr(bot, "_aadi_host_check_membership", None)
    if user_id != ADMIN_ID and membership_check and not membership_check(user_id):
        bot.reply_to(
            message,
            "🔐 Join the support group and required channels before viewing your projects.",
            reply_markup=getattr(bot, "_aadi_host_join_keyboard", lambda: None)(),
        )
        return
    text, keyboard = _project_list_content(user_id)
    bot.send_message(message.chat.id, text, reply_markup=keyboard, disable_web_page_preview=True)




@bot.message_handler(commands=["uploadfile"])
def upload_file_prompt(message):
    bot.reply_to(message, "📤 Send your .py, .js, or validated .zip project as a Telegram document. Every upload is reviewed by the owner before it can run.")


def cleanup_expired_upload_wizards():
    """Remove abandoned upload drafts and their original ZIP archives after 30 minutes."""
    with db() as conn:
        expired = conn.execute(
            "SELECT id,path,source_archive_path FROM upload_wizards "
            "WHERE created_at <= datetime('now','-30 minutes')"
        ).fetchall()
        conn.execute(
            "DELETE FROM upload_wizards WHERE created_at <= datetime('now','-30 minutes')"
        )
    for row in expired:
        target = Path(row["path"]).resolve()
        if UPLOAD_DIR.resolve() in target.parents and target.is_file():
            root = project_root_for(target)
            if root != UPLOAD_DIR.resolve():
                shutil.rmtree(root, ignore_errors=True)
            else:
                target.unlink(missing_ok=True)
        archive = Path(row["source_archive_path"]).resolve() if row["source_archive_path"] else None
        if archive and PENDING_ZIPS_DIR.resolve() in archive.parents:
            archive.unlink(missing_ok=True)
    return len(expired)


@bot.message_handler(func=lambda message: bool(message.text) and message.text.strip() in {"📤 Upload File", "📂 Check Files", "🆘 Help"})
def main_menu_action(message):
    """Route the core reply-keyboard actions to their canonical handlers."""
    action = message.text.strip()
    if action == "📤 Upload File":
        upload_file_prompt(message)
    elif action == "📂 Check Files":
        list_files(message)
    else:
        help_command(message)


@bot.message_handler(content_types=["document"])
def upload(message):
    doc = message.document
    source_filename = Path(doc.file_name or "upload").name
    suffix = Path(source_filename).suffix.lower()
    if suffix not in {".py", ".js", ".zip"}:
        bot.reply_to(message, "Send a .py, .js, or validated .zip project.")
        return
    if doc.file_size is None or doc.file_size > MAX_UPLOAD_BYTES:
        bot.reply_to(message, "File too large. Maximum upload size is 20 MB.")
        return

    user_id = message.from_user.id
    membership_check = getattr(bot, "_aadi_host_check_membership", None)
    if user_id != ADMIN_ID and membership_check and not membership_check(user_id):
        bot.reply_to(message, "🔐 Join the required channel(s) before uploading your project.",
                     reply_markup=getattr(bot, "_aadi_host_join_keyboard", lambda: None)())
        return
    if getattr(bot, "_aadi_host_is_locked", lambda: False)() and user_id != ADMIN_ID:
        bot.reply_to(message, "🔒 Hosting is temporarily locked by the owner.")
        return
    limit = getattr(bot, "_aadi_host_user_limit", lambda uid: MAX_FILES_PER_USER)(user_id)
    if limit <= 0 and user_id != ADMIN_ID:
        bot.reply_to(message, "⛔ Your account is restricted. Contact the owner.")
        return

    cleanup_expired_upload_wizards()
    with db() as conn:
        approved = conn.execute("SELECT COUNT(*) FROM files WHERE user_id=?", (user_id,)).fetchone()[0]
        pending = conn.execute("SELECT COUNT(*) FROM pending_uploads WHERE user_id=?", (user_id,)).fetchone()[0]
        wizard = conn.execute("SELECT COUNT(*) FROM upload_wizards WHERE user_id=?", (user_id,)).fetchone()[0]
    if wizard:
        bot.reply_to(message, "You already have an upload setup in progress. Finish it or send /cancel before starting another upload.")
        return
    if approved + pending >= limit and user_id != ADMIN_ID:
        bot.reply_to(message, f"Project limit reached ({limit}), including pending reviews. Delete a project or contact the owner.")
        return

    request_id = uuid.uuid4().hex[:12]
    project_dir = None
    source_archive_path = None
    try:
        info = bot.get_file(doc.file_id)
        data = bot.download_file(info.file_path)
        if len(data) > MAX_UPLOAD_BYTES:
            raise ValueError("File exceeds upload limit.")
        if suffix == ".zip":
            target, language = extract_zip_project(data, request_id, allow_ambiguous=True)
            project_dir = project_root_for(target)
            candidates = entrypoint_candidates(project_dir)
            source_archive_path = PENDING_ZIPS_DIR / f"{request_id}.zip"
            source_archive_path.write_bytes(data)
        else:
            project_dir = (UPLOAD_DIR / request_id).resolve()
            if UPLOAD_DIR not in project_dir.parents:
                raise ValueError("Invalid project directory.")
            project_dir.mkdir(parents=True, exist_ok=False)
            target = project_dir / source_filename
            target.write_bytes(data)
            language = "python" if suffix == ".py" else "javascript"
            candidates = [source_filename]
        if not candidates:
            raise ValueError("Project contains no Python or JavaScript entry point.")
        with db() as conn:
            conn.execute("INSERT OR IGNORE INTO user_controls(user_id) VALUES (?)", (user_id,))
            conn.execute(
                "INSERT INTO upload_wizards(id,user_id,chat_id,filename,path,language,candidates,source_archive_path) VALUES(?,?,?,?,?,?,?,?)",
                (request_id, user_id, message.chat.id, source_filename, str(target), language, json.dumps(candidates),
                 str(source_archive_path) if source_archive_path else None),
            )
        prompt = bot.reply_to(
            message,
            "📁 <b>Choose a project name</b>\n"
            "Send a name using letters, numbers, _ or - (up to 40 characters).\n"
            "Send /cancel to abort.",
        )
        bot.register_next_step_handler(prompt, process_upload_project_name, request_id)
    except Exception as exc:
        if project_dir and project_dir != UPLOAD_DIR:
            shutil.rmtree(project_dir, ignore_errors=True)
        if source_archive_path:
            source_archive_path.unlink(missing_ok=True)
        with db() as conn:
            conn.execute("DELETE FROM upload_wizards WHERE id=?", (request_id,))
        bot.reply_to(message, f"Upload failed: <code>{html.escape(str(exc)[:250])}</code>")


def _upload_wizard(request_id, user_id):
    with db() as conn:
        return conn.execute("SELECT * FROM upload_wizards WHERE id=? AND user_id=?", (request_id, user_id)).fetchone()


def _cancel_upload_wizard(request_id, user_id, chat_id):
    row = _upload_wizard(request_id, user_id)
    if row:
        root = project_root_for(row["path"])
        if root != UPLOAD_DIR and UPLOAD_DIR in root.parents:
            shutil.rmtree(root, ignore_errors=True)
        archive = Path(row["source_archive_path"]).resolve() if row["source_archive_path"] else None
        if archive and PENDING_ZIPS_DIR.resolve() in archive.parents:
            archive.unlink(missing_ok=True)
        with db() as conn:
            conn.execute("DELETE FROM upload_wizards WHERE id=? AND user_id=?", (request_id, user_id))
    bot.send_message(chat_id, "✖ Upload cancelled.")


def process_upload_project_name(message, request_id):
    user_id = message.from_user.id
    state = _upload_wizard(request_id, user_id)
    if not state:
        bot.reply_to(message, "Upload session expired. Please send the file again.")
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        _cancel_upload_wizard(request_id, user_id, message.chat.id)
        return
    try:
        project_name = validate_project_name(raw)
    except ValueError as exc:
        prompt = bot.reply_to(message, html.escape(str(exc)) + "\nSend a different name or /cancel.")
        bot.register_next_step_handler(prompt, process_upload_project_name, request_id)
        return

    with db() as conn:
        duplicate = conn.execute(
            "SELECT 1 FROM files WHERE user_id=? AND COALESCE(project_name,filename)=? "
            "UNION ALL SELECT 1 FROM pending_uploads WHERE user_id=? AND COALESCE(project_name,filename)=? LIMIT 1",
            (user_id, project_name, user_id, project_name),
        ).fetchone()
        candidates = json.loads(state["candidates"])
    if duplicate:
        prompt = bot.reply_to(message, "That project name already exists. Choose another name or /cancel.")
        bot.register_next_step_handler(prompt, process_upload_project_name, request_id)
        return

    if len(candidates) > 1:
        shown = candidates[:30]
        listing = "\n".join(f"• <code>{html.escape(item)}</code>" for item in shown)
        suffix = "\n…more files exist; you may type any exact .py/.js path in the ZIP." if len(candidates) > len(shown) else ""
        prompt = bot.send_message(
            message.chat.id,
            f"✅ Project name: <b>{html.escape(project_name)}</b>\n\n"
            "📌 <b>Select the main file</b>\n"
            f"{listing}{suffix}\n\nSend the exact relative path, or /cancel.",
        )
        with db() as conn:
            conn.execute("UPDATE upload_wizards SET project_name=? WHERE id=?", (project_name, request_id))
        bot.register_next_step_handler(prompt, process_upload_main_file, request_id)
        return
    _finish_upload_wizard(message, request_id, project_name, candidates[0])


def process_upload_main_file(message, request_id):
    user_id = message.from_user.id
    state = _upload_wizard(request_id, user_id)
    if not state:
        bot.reply_to(message, "Upload session expired. Please send the file again.")
        return
    selected = (message.text or "").strip()
    if selected.lower() == "/cancel":
        _cancel_upload_wizard(request_id, user_id, message.chat.id)
        return
    try:
        candidates = json.loads(state["candidates"])
        root = project_root_for(state["path"])
        if selected.lower() == "/skip":
            selected = Path(state["path"]).resolve().relative_to(root).as_posix()
        target = resolve_entrypoint(root, selected)
        if selected not in candidates:
            raise ValueError("Choose one of the project's Python/JavaScript entry points.")
        language = "python" if target.suffix.lower() == ".py" else "javascript"
    except (ValueError, OSError) as exc:
        prompt = bot.reply_to(message, html.escape(str(exc)) + "\nTry again or /cancel.")
        bot.register_next_step_handler(prompt, process_upload_main_file, request_id)
        return
    _finish_upload_wizard(message, request_id, state["project_name"], selected, target=target, language=language)


def _finish_upload_wizard(message, request_id, project_name, selected, target=None, language=None):
    user_id = message.from_user.id
    state = _upload_wizard(request_id, user_id)
    if not state:
        bot.reply_to(message, "Upload session expired. Please send the file again.")
        return
    if target is None:
        target = resolve_entrypoint(project_root_for(state["path"]), selected)
        language = "python" if target.suffix.lower() == ".py" else "javascript"
    with db() as conn:
        conn.execute(
            "INSERT INTO pending_uploads(id,user_id,chat_id,filename,path,language,project_name,source_filename,source_archive_path) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (request_id, user_id, state["chat_id"], project_name, str(target), language, project_name,
             state["filename"], state["source_archive_path"]),
        )
        conn.execute("DELETE FROM upload_wizards WHERE id=?", (request_id,))
    review = types.InlineKeyboardMarkup()
    review.row(
        types.InlineKeyboardButton("✅ Approve", callback_data=f"approval:yes:{request_id}"),
        types.InlineKeyboardButton("✖ Reject", callback_data=f"approval:no:{request_id}"),
    )
    bot.send_message(
        ADMIN_ID,
        "🕓 <b>New hosting approval request</b>\n"
        f"Project: <code>{html.escape(project_name)}</code>\n"
        f"File: <code>{html.escape(state['filename'])}</code>\n"
        f"Main: <code>{html.escape(str(selected))}</code>\n"
        f"User: <code>{user_id}</code>\nLanguage: {language}\nRequest: <code>{request_id}</code>",
        reply_markup=review,
    )
    bot.reply_to(message, f"🕓 Project <b>{html.escape(project_name)}</b> sent to the owner for approval.")


@bot.message_handler(commands=["renameproject"])
def rename_project(message):
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) != 3:
        bot.reply_to(message, "Usage: /renameproject PROJECT_ID NEW_NAME")
        return
    file_id, raw_name = parts[1], parts[2]
    try:
        name = validate_project_name(raw_name)
    except ValueError as exc:
        bot.reply_to(message, html.escape(str(exc)))
        return
    with db() as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not row or (row["user_id"] != message.from_user.id and message.from_user.id != ADMIN_ID):
            bot.reply_to(message, "Project not found or permission denied.")
            return
        duplicate = conn.execute(
            "SELECT 1 FROM files WHERE user_id=? AND COALESCE(project_name,filename)=? AND id<>? "
            "UNION ALL SELECT 1 FROM pending_uploads WHERE user_id=? AND COALESCE(project_name,filename)=? LIMIT 1",
            (row["user_id"], name, file_id, row["user_id"], name),
        ).fetchone()
        if duplicate:
            bot.reply_to(message, "You already have a project with that name.")
            return
        conn.execute("UPDATE files SET project_name=? WHERE id=?", (name, file_id))
    bot.reply_to(message, f"Project renamed to <b>{html.escape(name)}</b>.")


@bot.callback_query_handler(func=lambda call: bool(call.data) and (call.data.startswith("project:") or call.data.startswith("files:back:")))
def project_navigation(call):
    user_id = call.from_user.id
    if call.data.startswith("files:back:"):
        target_part = call.data.split(":", 2)[2]
        target_user_id = user_id if target_part == "self" else int(target_part) if target_part.isdigit() else None
        is_admin = getattr(bot, "_aadi_host_is_admin", lambda uid: uid == ADMIN_ID)(user_id)
        if target_user_id is None or (target_user_id != user_id and not is_admin):
            bot.answer_callback_query(call.id, "Permission denied.", show_alert=True)
            return
        text, keyboard = _project_list_content(target_user_id)
        bot.answer_callback_query(call.id)
        try:
            bot.edit_message_text(
                text, call.message.chat.id, call.message.message_id,
                reply_markup=keyboard, disable_web_page_preview=True,
            )
        except Exception as exc:
            if "message is not modified" not in str(exc).lower():
                bot.send_message(call.message.chat.id, text, reply_markup=keyboard)
        return

    file_id = call.data.split(":", 1)[1]
    with db() as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    is_admin = getattr(bot, "_aadi_host_is_admin", lambda uid: uid == ADMIN_ID)(user_id)
    if not row or (row["user_id"] != user_id and not is_admin):
        bot.answer_callback_query(call.id, "Project not found or permission denied.", show_alert=True)
        return
    if user_id != ADMIN_ID and getattr(bot, "_aadi_host_user_limit", lambda uid: MAX_FILES_PER_USER)(user_id) <= 0:
        bot.answer_callback_query(call.id, "Your hosting access is restricted.", show_alert=True)
        return
    bot.answer_callback_query(call.id)
    try:
        bot.edit_message_text(
            _project_detail_text(row),
            call.message.chat.id,
            call.message.message_id,
            reply_markup=file_keyboard(file_id, back_user_id=row["user_id"]),
            disable_web_page_preview=True,
        )
    except Exception as exc:
        if "message is not modified" not in str(exc).lower():
            bot.send_message(
                call.message.chat.id, _project_detail_text(row),
                reply_markup=file_keyboard(file_id, back_user_id=row["user_id"]),
            )


@bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith("mainfile:"))
def main_file_actions(call):
    parts = call.data.split(":")
    if len(parts) not in {2, 4}:
        bot.answer_callback_query(call.id, "Invalid main-file action.", show_alert=True)
        return
    file_id = parts[1] if len(parts) == 2 else parts[2]
    with db() as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    is_admin = getattr(bot, "_aadi_host_is_admin", lambda uid: uid == ADMIN_ID)(call.from_user.id)
    if not row or (row["user_id"] != call.from_user.id and not is_admin):
        bot.answer_callback_query(call.id, "Project not found or permission denied.", show_alert=True)
        return
    project_root = project_root_for(row["path"])
    candidates = entrypoint_candidates(project_root)
    if len(parts) == 2:
        if not candidates:
            bot.answer_callback_query(call.id, "No Python or JavaScript entry points found.", show_alert=True)
            return
        keyboard = types.InlineKeyboardMarkup(row_width=1)
        for index, candidate in enumerate(candidates[:100]):
            keyboard.add(types.InlineKeyboardButton(candidate[:60], callback_data=f"mainfile:set:{row['id']}:{index}"))
        bot.answer_callback_query(call.id)
        bot.send_message(call.message.chat.id, f"Choose a new main file for <b>{html.escape(row['project_name'] or row['filename'])}</b>:", reply_markup=keyboard)
        return
    if parts[1] != "set" or not parts[3].isdigit():
        bot.answer_callback_query(call.id, "Invalid main-file selection.", show_alert=True)
        return
    index = int(parts[3])
    if index >= len(candidates) or index >= 100:
        bot.answer_callback_query(call.id, "That file option expired. Open the selector again.", show_alert=True)
        return
    try:
        target = resolve_entrypoint(project_root, candidates[index])
    except ValueError as exc:
        bot.answer_callback_query(call.id, str(exc), show_alert=True)
        return
    try:
        run_docker(["rm", "-f", f"aadi-host-{row['id']}"])
    except FileNotFoundError:
        pass
    language = "python" if target.suffix.lower() == ".py" else "javascript"
    shutil.rmtree(DATA_DIR / "dependencies" / row["id"], ignore_errors=True)
    with db() as conn:
        conn.execute("UPDATE files SET path=?,language=? WHERE id=?", (str(target), language, row["id"]))
    bot.answer_callback_query(call.id, "Main file updated.")
    bot.send_message(call.message.chat.id, f"Main file set to <code>{html.escape(candidates[index])}</code>. Restart the project to apply it.")


@bot.callback_query_handler(func=lambda call: True)
def manage_file(call):
    try:
        action, file_id = call.data.split(":", 1)
    except ValueError:
        bot.answer_callback_query(call.id, "Invalid action.")
        return

    row = owned_file(file_id, call.from_user.id)
    if not row and getattr(bot, "_aadi_host_is_admin", lambda uid: False)(call.from_user.id):
        with db() as conn:
            row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    if not row:
        bot.answer_callback_query(call.id, "File not found or you do not have permission.", show_alert=True)
        return
    if call.from_user.id != ADMIN_ID and getattr(bot, "_aadi_host_user_limit", lambda uid: MAX_FILES_PER_USER)(call.from_user.id) <= 0:
        bot.answer_callback_query(call.id, "Your hosting access is restricted.", show_alert=True)
        return
    if action in ("start", "restart") and call.from_user.id != ADMIN_ID:
        membership_check = getattr(bot, "_aadi_host_check_membership", None)
        if membership_check and not membership_check(call.from_user.id):
            bot.answer_callback_query(call.id, "Join the support group and required channels first.", show_alert=True)
            bot.send_message(
                call.message.chat.id,
                "🔐 Membership is required before starting or restarting hosted projects.",
                reply_markup=getattr(bot, "_aadi_host_join_keyboard", lambda: None)(),
            )
            return

    container_name = f"aadi-host-{row['id']}"
    path = Path(row["path"]).resolve()
    if not path.is_file() or UPLOAD_DIR not in path.parents:
        bot.answer_callback_query(call.id, "Stored file is unavailable.", show_alert=True)
        return

    # Acknowledge immediately; Docker operations can take time on cold starts.
    bot.answer_callback_query(call.id, "Working…")
    progress = None
    try:
        if action in ("start", "restart"):
            project_root = project_root_for(path)
            entry_path = path.name if project_root == UPLOAD_DIR else path.relative_to(project_root).as_posix()
            container_entry = f"/app/{entry_path}"
            image, command = (
                ("python:3.12-alpine", ["python", "-I", "-c", "import runpy,sys,os;sys.path[:0]=['/deps','/app',os.path.dirname(sys.argv[1])];runpy.run_path(sys.argv[1],run_name='__main__')", container_entry])
                if row["language"] == "python"
                else ("node:22-alpine", ["node", container_entry])
            )
            progress = bot.send_message(call.message.chat.id, f"⏳ Preparing <b>{html.escape(row['filename'])}</b>…")
            ensure_image(image)
            existing = run_docker(["inspect", "-f", "{{.State.Running}}", container_name])
            if action == "start" and existing.returncode == 0 and existing.stdout.strip() == "true":
                bot.edit_message_text(
                    f"▶ <b>{html.escape(row['filename'])}</b> is already running.",
                    call.message.chat.id,
                    progress.message_id,
                )
                return
            run_docker(["rm", "-f", container_name])
            mount_args = (
                ["-v", f"{path}:/app/{path.name}:ro"]
                if project_root == UPLOAD_DIR
                else ["-v", f"{project_root}:/app:ro"]
            )
            dependency_dir = DATA_DIR / "dependencies" / file_id
            if dependency_dir.is_dir() and row["language"] == "python":
                mount_args += ["-v", f"{dependency_dir}:/deps:ro"]
            elif (dependency_dir / "node_modules").is_dir() and row["language"] == "javascript":
                mount_args += ["-v", f"{dependency_dir / 'node_modules'}:/app/node_modules:ro"]
            persistent_data = project_data_dir(file_id)
            mount_args += ["-v", f"{persistent_data}:/data:rw"]
            args = [
                "run", "-d", "--name", container_name, "--restart", "unless-stopped",
                "--network", HOSTING_NETWORK,
                "--memory", "192m", "--memory-swap", "192m",
                "--cpus", "0.50", "--pids-limit", "48",
                "--read-only", "--user", f"{os.getuid()}:{os.getgid()}",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--log-driver", "local", "--log-opt", "max-size=1m", "--log-opt", "max-file=2",
                "--init", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
                *mount_args,
                image, *command,
            ]
            result = run_docker(args, timeout=90)
            if result.returncode != 0:
                raise RuntimeError(result.stderr[-1200:] or "Docker start failed.")
            with db() as conn:
                conn.execute("UPDATE files SET container_id=? WHERE id=?", (container_name, file_id))
            bot.edit_message_text(
                f"▶ Started <b>{html.escape(row['filename'])}</b>",
                call.message.chat.id,
                progress.message_id,
            )
            try:
                bot.edit_message_text(
                    _project_detail_text(row, is_running=True),
                    call.message.chat.id,
                    call.message.message_id,
                    reply_markup=file_keyboard(file_id),
                    disable_web_page_preview=True,
                )
            except Exception:
                pass
        elif action == "stop":
            result = run_docker(["rm", "-f", container_name])
            if result.returncode not in (0, 1):
                raise RuntimeError(result.stderr[-500:])
            with db() as conn:
                conn.execute("UPDATE files SET container_id=NULL WHERE id=?", (file_id,))
            bot.send_message(call.message.chat.id, "■ Container stopped.")
            try:
                bot.edit_message_text(
                    _project_detail_text(row, is_running=False),
                    call.message.chat.id,
                    call.message.message_id,
                    reply_markup=file_keyboard(file_id),
                    disable_web_page_preview=True,
                )
            except Exception:
                pass
        elif action == "logs":
            result = run_docker(["logs", "--tail", "25", container_name])
            output = (result.stdout + result.stderr).strip() or "No logs available."
            bot.send_message(call.message.chat.id, f"<pre>{html.escape(output[-3500:])}</pre>")
            try:
                bot.edit_message_reply_markup(
                    call.message.chat.id, call.message.message_id,
                    reply_markup=file_keyboard(file_id),
                )
            except Exception:
                pass
        elif action == "delete":
            run_docker(["rm", "-f", container_name])
            with db() as conn:
                conn.execute("DELETE FROM files WHERE id=? AND user_id=?", (file_id, row["user_id"]))
            project_root = project_root_for(path)
            if project_root != UPLOAD_DIR:
                shutil.rmtree(project_root, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            shutil.rmtree(DATA_DIR / "dependencies" / file_id, ignore_errors=True)
            shutil.rmtree(PROJECT_DATA_DIR / file_id, ignore_errors=True)
            bot.send_message(call.message.chat.id, "🗑 File deleted.")
            try:
                bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
            except Exception:
                pass
        else:
            bot.send_message(call.message.chat.id, "Unknown action.")
    except Exception as exc:
        error_text = f"Error: <code>{html.escape(str(exc)[:900])}</code>"
        if progress is not None:
            try:
                bot.edit_message_text(error_text, call.message.chat.id, progress.message_id)
            except Exception:
                bot.send_message(call.message.chat.id, error_text)
        else:
            bot.send_message(call.message.chat.id, error_text)


class HealthHandler(BaseHTTPRequestHandler):
    def _send(self, status, payload, content_type="application/json"):
        body = payload if isinstance(payload, bytes) else (
            json.dumps(payload).encode("utf-8") if content_type == "application/json" else str(payload).encode("utf-8")
        )
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self._send(200, "I'm ˹ᴧᴧᴅɪ ꭙ ʜᴏsᴛ˼", "text/plain; charset=utf-8")
            return
        if self.path == "/health/live":
            self._send(200, {"ok": True, "service": "Aadi X Host control plane"})
            return
        if self.path == "/health/ready":
            checks = {"database": False, "docker_cli": bool(shutil.which("docker")),
                      "docker_daemon": False, "project_quota_helper": Path(PROJECT_QUOTA_HELPER).is_file()}
            try:
                with db() as conn:
                    conn.execute("SELECT 1").fetchone()
                checks["database"] = True
            except Exception:
                pass
            if checks["docker_cli"]:
                try:
                    checks["docker_daemon"] = run_docker(["info"], timeout=5).returncode == 0
                except Exception:
                    checks["docker_daemon"] = False
            ready = all(checks.values())
            self._send(200 if ready else 503, {
                "ok": ready,
                "service": "Aadi X Host execution controller",
                "checks": checks,
            })
            return
        self._send(404, {"ok": False, "error": "not_found"})

    def log_message(self, _format, *_args):
        return


def start_health_server():
    """Expose liveness separately from full Docker/quota execution readiness."""
    port = int(os.getenv("PORT", "8080"))
    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
        thread = threading.Thread(target=server.serve_forever, name="aadi-host-health", daemon=True)
        thread.start()
        return server
    except OSError as exc:
        print(f"Health server could not bind port {port}: {exc}")
        return None


if __name__ == "__main__":
    init_db()
    _health_server = start_health_server()
    print("Aadi Hosting bot started.")
    bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=30)
