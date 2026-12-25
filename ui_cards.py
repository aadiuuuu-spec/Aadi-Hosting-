"""Telegram Bot API card layouts for Aadi-Hosting.

Use Telegram's native blockquote rendering as a clean, shaded content panel.
This deliberately stays within the Bot API; it is not an MTProto Rich Message.
Existing reply/inline keyboards and callback payloads are managed elsewhere.
"""
import html

from ui_text import small_caps


def card(title, body, footer=None):
    """Render a compact heading and a native Telegram blockquote content panel."""
    heading = html.escape(small_caps(str(title).strip()))
    content = str(body or "").strip()
    parts = [f"✦ <b>{heading}</b> ✦", "<blockquote>"]
    parts.append(content if content else "<i>No details available.</i>")
    parts.append("</blockquote>")
    if footer:
        parts.extend(["", f"<i>{html.escape(str(footer))}</i>"])
    return "\n".join(parts)
