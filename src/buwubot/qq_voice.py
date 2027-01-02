"""Optional speech for QQ text replies. Audio stays out of the durable queue."""

import asyncio
import base64
import hashlib
import logging
import re

logger = logging.getLogger(__name__)

AUTO_CHARS = 80
REQUEST_CHARS = 300
_REQUEST = re.compile(
    r'(?:^|[，,。！？!?；;\n])\s*(?:请你?|麻烦你?|你?(?:能否|可以|可不可以|能不能|能))?'
    r'(?:给我)?再?\s*(?:(?:发送?|来)一?[条个段]?语音(?:消息|条)?'
    r'|我?想听(?:你的)?语音|用?语音(?:回复|回答|回|说|读|念)(?:一下)?|用语音)'
    r'(?:给我|我|我的问题)?(?:听听|听)?(?:吧|呀|呗|吗|呢|好不好|可以吗)?\s*(?:$|[，,。！？!?；;：:\n])'
)
_DECLINE = re.compile(r'(?:别|不想|不要|不必|不用|不需要|禁止).{0,6}语音|只(?:用|发)文字')


def _request_text(payload):
    """Only the user message being answered may request speech."""
    source = payload.get('reply_source_id')
    for message in payload.get('messages', []):
        if source and message.get('id') != source:
            continue
        if not source and payload.get('reply_id') and message.get('message_id') != payload['reply_id']:
            continue
        if not message.get('recalled'):
            return message.get('text') or ''
    return ''


def record_digest(record):
    """Compare an echoed OneBot file without persisting the audio in outgoing."""
    file = record.get('data', {}).get('file')
    if isinstance(file, str) and file.startswith('base64://'):
        return hashlib.sha256(file.encode()).hexdigest()
    return None


class QQVoice:
    def __init__(self, get_tts_config, synthesize, *, get_mode, timeout):
        self.get_mode = get_mode
        self.get_tts_config = get_tts_config
        self.synthesize = synthesize
        self.timeout = timeout

    def request(self, payload, segments):
        if payload.get('response_has_non_text'):
            return None
        try:
            mode = self.get_mode()
            if mode not in ('on_request', 'auto'):
                return None
            config = self.get_tts_config()
        except Exception:  # noqa: BLE001
            return None
        if config is None:
            return None
        if not segments or any(part.get('type') != 'text' for part in segments):
            return None
        source = _request_text(payload)
        if _DECLINE.search(source):
            return None
        if mode == 'on_request' and _REQUEST.search(source):
            limit = REQUEST_CHARS
        elif mode == 'auto':
            limit = AUTO_CHARS
        else:
            return None
        text = ''.join(part.get('data', {}).get('text', '') for part in segments).strip()
        # Replacing links, code blocks or a truncated answer would lose information.
        if not text or len(text) > limit or re.search(r'```|~~~|https?://|www\.', text, re.IGNORECASE):
            return None
        return text, config

    async def record(self, text, config):
        try:
            # Include waiting for the shared cache lock in the total time budget.
            async with asyncio.timeout(self.timeout):
                speech = await self.synthesize(text, config)
                if speech.audio:
                    data = base64.b64encode(speech.audio).decode('ascii')
                    return {'type': 'record', 'data': {'file': 'base64://' + data}}
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
        except Exception as exc:  # noqa: BLE001
            # This optional step must never consume a delivery attempt or expose provider errors.
            logger.debug('QQ voice synthesis failed (%s). Sending text.', type(exc).__name__)
        return None
