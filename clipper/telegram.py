"""Send run reports to your Telegram via a bot (no extra libraries needed)."""
import json
import os
import urllib.parse
import urllib.request

API = "https://api.telegram.org/bot{token}/{method}"


def _call(method: str, **params):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        return None
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(API.format(token=token, method=method), data=data, timeout=30) as r:
        return json.loads(r.read())


def send(text: str) -> bool:
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not (chat and os.environ.get("TELEGRAM_BOT_TOKEN")):
        print("[telegram not configured]\n" + text)
        return False
    for i in range(0, len(text), 4000):  # Telegram limit 4096 chars
        _call("sendMessage", chat_id=chat, text=text[i:i + 4000], parse_mode="HTML",
              disable_web_page_preview="true")
    return True


def find_chat_ids() -> list[tuple[str, str]]:
    """Chats that have messaged the bot (used once during setup)."""
    res = _call("getUpdates") or {}
    seen = {}
    for u in res.get("result", []):
        msg = u.get("message") or u.get("channel_post") or {}
        chat = msg.get("chat", {})
        if chat:
            seen[str(chat["id"])] = chat.get("username") or chat.get("title") or chat.get("first_name", "")
    return list(seen.items())


def esc(s) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
