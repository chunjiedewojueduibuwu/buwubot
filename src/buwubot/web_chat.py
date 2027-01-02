"""Local inbox. The coordinator's committed outgoing row is the delivery."""

import json
import re
import uuid

from .channels import ChannelError
from .config import WEB_ASSISTANT, WEB_CHAT, WEB_OWNER
from .conversations import Message, MessageArchive
from .voice_tts import TTSUnavailable, prepare_speech_text


def _sticker_id(part: dict) -> str | None:
    if part.get("type") == "image":
        digest = part.get("data", {}).get("sticker_id")
        if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest):
            return digest
    return None


class LocalWebChannel:
    plugin_id = "web"
    capabilities = frozenset({"private", "text", "stickers"})
    receipt_only = True
    connected = True

    async def close(self):
        self.connected = False

    async def send(self, conversation_id, segments, reply_id=None):
        if not self.connected or conversation_id != WEB_CHAT:
            raise ChannelError("local chat unavailable")
        if not segments or any(part.get("type") != "text" and not _sticker_id(part) for part in segments):
            raise ChannelError("local chat supports text and library stickers only")
        return uuid.uuid4().hex

    @staticmethod
    def incoming(text: str, now: float) -> Message:
        mid = "web:" + uuid.uuid4().hex
        return Message(
            id=mid, message_id=mid, group_id=WEB_CHAT, user_id=WEB_OWNER,
            self_id=WEB_ASSISTANT, time=now, display_name="我", nickname="我",
            text=text, segments=[{"type": "text", "data": {"text": text}}],
            called=True, source_provider="web",
        )


def _readable_text(parts: list[dict]) -> str:
    # Never synthesize display placeholders such as [图片].
    text = ''.join(p['data']['text'] for p in parts if p.get('type') == 'text')
    try:
        prepare_speech_text(text)
    except TTSUnavailable:
        return ''
    return text


def chat_voice_text(store, message_id: str) -> str | None:
    if not message_id.startswith('outgoing:'):
        return None
    rows = store.rows(
        "SELECT segments FROM outgoing WHERE job_id=? AND group_id=? AND status='sent'",
        (message_id.removeprefix('outgoing:'), WEB_CHAT),
    )
    return _readable_text(json.loads(rows[0]['segments'])) if rows else None


def chat_history(store, limit: int, *, voice_enabled: bool = False) -> list[dict]:
    # Expose only display text, sticker IDs and receipt state, never native segments.
    rows = store.rows("""
        SELECT id, time, 'user' AS role, json_extract(payload, '$.text') AS body,
               NULL AS reply_to, 'received' AS status, received_order AS sequence
        FROM messages WHERE group_id=? AND recalled=0
        UNION ALL
        SELECT 'outgoing:' || job_id, started_at, 'assistant', segments, reply_id, status, rowid
        FROM outgoing WHERE group_id=? AND status='sent' AND segments!='[]'
        ORDER BY time DESC, role ASC, sequence DESC LIMIT ?
    """, (WEB_CHAT, WEB_CHAT, limit))
    items = []
    for row in reversed(rows):
        item = dict(row)
        item.pop("sequence")
        body = item.pop("body")
        if item["role"] == "assistant":
            parts = json.loads(body)
            item["text"] = MessageArchive._outgoing_text(parts)
            if voice_enabled and _readable_text(parts):
                item["can_voice"] = True
            for part in parts:
                if digest := _sticker_id(part):
                    item["sticker_id"] = digest
                    break
        else:
            item["text"] = body
        items.append(item)
    # A tool may take over from a completed reply job. Expose its outstanding state.
    users = {item["id"]: item for item in items if item["role"] == "user"}
    if users:
        pending = store.rows("""
            SELECT json_extract(payload,'$.reply_id') AS parent, state FROM jobs
            WHERE kind IN ('reply','tool') AND state != 'succeeded'
              AND json_extract(payload,'$.group_id')=?
              AND json_extract(payload,'$.reply_id') IN (SELECT value FROM json_each(?))
            ORDER BY created_at
        """, (WEB_CHAT, json.dumps(list(users))))
        for job in pending:
            users[job["parent"]]["status"] = job["state"]
    return items
