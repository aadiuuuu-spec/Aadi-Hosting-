"""Telegram Bot API-compatible card layouts for Aadi-Hosting.

These are HTML-formatted Bot API messages, not MTProto Rich Messages.
Existing inline keyboards and callback payloads remain unchanged.
"""
import html

from ui_text import small_caps


def card(title, body, footer=None):
    """Wrap trusted, already-escaped Telegram HTML content in a clean card."""
    heading = html.escape(small_caps(str(title).strip()))
    content = str(body or "").strip()
    lines = [f"╭─ <b>{heading}</b> ─╮", "", content]
    if footer:
        lines.extend(["", f"<i>{html.escape(str(footer))}</i>"])
    lines.extend(["", "╰────────────────────"])
    return "\n".join(lines)
