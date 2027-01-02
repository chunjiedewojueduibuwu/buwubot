"""HTTP speech synthesis for the host's audio.synthesize v1 capability."""

import asyncio
import hashlib
import json
import re
import time
from copy import copy
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

import httpx

from .affect import AffectProfile
from .media_capabilities import TTS_MIME_TYPES, normalize_tts_config

MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_SPEECH_CHARS = 300
TIMEOUT = 90
UNLOAD_TIMEOUT = 10
_ENDPOINTS = {
    'openai': '/audio/speech', 'indextts2': '/audio/speech', 'fish': '/v1/tts', 'gpt_sovits': '/tts',
}


class TTSUnavailable(ValueError):
    """A safe, user-facing synthesis or configuration error."""


class TTSServiceError(TTSUnavailable):
    """The configured service or local cache failed."""


class TTSLocalOnly(TTSUnavailable):
    """The saved service is outside the local control boundary."""


@dataclass(frozen=True)
class SpeechResult:
    path: Path
    digest: str
    mime_type: str
    size_bytes: int
    cached: bool
    text: str
    audio: bytes = field(repr=False)


def prepare_speech_text(text: str) -> str:
    """Keep link captions and inline text, but never read a code block or URL aloud."""
    text = re.sub(r'(```|~~~).*?(?:\1|\Z)', ' ', text, flags=re.DOTALL)
    text = re.sub(r'!?\[([^\]\n]*)\]\([^)\n]*\)', r'\1', text)
    text = re.sub(r'(?:https?://|www\.)[^\s<>()，。！？、；]+', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'(?m)^\s*(?:[-+*]|\d+[.)])\s+', '', text)
    text = re.sub(r'[`*_~#>|<\[\]]', '', text)
    clean = ' '.join(text.split())[:MAX_SPEECH_CHARS].strip()
    if not clean:
        raise TTSUnavailable('清理后没有可朗读的文字，请输入试听文本。')
    return clean


def indextts2_style(affect: AffectProfile) -> tuple[list[float], float, float]:
    """Return the quantized IndexTTS2 vector, emotion strength and speech rate multiplier."""
    emotions = affect.emotions
    peak = max(emotions.values(), default=0.0)
    excited = emotions.get('excited', 0.0)
    sad = emotions.get('sad', 0.0)
    worried = emotions.get('worried', 0.0)
    awkward = emotions.get('awkward', 0.0)
    # IndexTTS2 order is fixed. There is no direct disgust signal in AffectProfile.
    components = (
        0.7 * emotions.get('happy', 0.0) + 0.6 * excited + 0.45 * emotions.get('proud', 0.0),
        0.7 * emotions.get('angry', 0.0),
        0.6 * sad,
        0.25 * worried + 0.1 * awkward,
        0.0,
        0.35 * sad + 0.55 * worried,
        0.7 * emotions.get('surprised', 0.0) + 0.25 * emotions.get('curious', 0.0),
        0.6 * (1 - peak) + 0.5 * awkward,
    )
    vector = [round(min(0.7, value), 1) for value in components]
    alpha = round(0.3 + 0.4 * peak, 1)
    high_arousal = max(0.0, (affect.arousal or 0.0) - 0.5)
    rate = 1 + 0.06 * excited + 0.1 * high_arousal - 0.06 * sad - 0.04 * worried
    return vector, alpha, round(max(0.92, min(1.08, rate)), 2)


def _index_options(profile, speed):
    if profile is None:
        return {'emo_alpha': 0.0}
    if isinstance(profile, dict):
        # Mood.view() also contains timestamps and other metadata that stay local.
        profile = AffectProfile(emotions=profile.get('emotions') or {}, arousal=profile.get('arousal'))
    vector, alpha, factor = indextts2_style(profile)
    return {'emo_vector': vector, 'emo_alpha': alpha,
            'speed': max(0.5, min(2.0, round(float(speed) * factor, 4)))}


def _request(config, text, options):
    mode, fmt = config['tts_mode'], config['tts_format']
    voice, speed = config['tts_voice'], float(config['tts_speed'])
    base, suffix = config['tts_base_url'], _ENDPOINTS[mode]
    url = base if urlsplit(base).path.endswith(suffix) else base + suffix
    if mode in ('openai', 'indextts2'):
        body = {'model': config['tts_model'], 'input': text, 'voice': voice,
                'response_format': fmt, 'speed': speed}
        body.update(options)
    elif mode == 'fish':
        body = {'text': text, 'format': fmt}
        if voice:
            body['reference_id'] = voice
    else:
        body = {'text': text, 'text_lang': 'auto', 'ref_audio_path': voice,
                'prompt_text': config['tts_prompt_text'], 'prompt_lang': 'auto',
                'media_type': fmt, 'speed_factor': speed}
    headers = {'Accept-Encoding': 'identity'}
    if key := config['tts_api_key']:
        headers['Authorization'] = f'Bearer {key}'
    return url, body, headers


def _valid_audio(data, fmt):
    if fmt == 'wav':
        return data.startswith(b'RIFF') and data[8:12] == b'WAVE'
    if fmt == 'ogg':
        return data.startswith(b'OggS')
    return data.startswith(b'ID3') or (
        len(data) >= 4 and data[0] == 0xff and data[1] & 0xe0 == 0xe0
    )


async def _download(client, config, text, options):
    url, body, headers = _request(config, text, options)
    try:
        async with asyncio.timeout(TIMEOUT), client.stream(
            'POST', url, json=body, headers=headers, timeout=TIMEOUT, follow_redirects=False,
        ) as response:
            if not response.is_success:
                raise TTSServiceError(f'语音服务返回 HTTP {response.status_code}，请检查接口配置。')
            content_type = response.headers.get('content-type', '').lower()
            if content_type.startswith('text/') or 'json' in content_type or 'html' in content_type:
                raise TTSServiceError('语音服务返回了非音频内容，请检查接口和参数。')
            # Bound memory before httpx attempts any decompression.
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                raise TTSServiceError('语音接口需支持未压缩的 HTTP 响应。')
            size = response.headers.get('content-length')
            if size is not None and (not size.isdecimal() or len(size) > 20):
                raise TTSServiceError('语音服务返回的文件长度无效。')
            if size is not None and int(size) > MAX_AUDIO_BYTES:
                raise TTSServiceError('语音文件超过 10 MiB。')
            audio = bytearray()
            async for chunk in response.aiter_bytes():
                if len(audio) + len(chunk) > MAX_AUDIO_BYTES:
                    raise TTSServiceError('语音文件超过 10 MiB。')
                audio.extend(chunk)
    except (TimeoutError, httpx.TimeoutException):
        raise TTSServiceError('语音合成超时，请稍后重试。') from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise TTSServiceError('无法访问语音服务，请检查接口地址和网络。') from None
    if not _valid_audio(audio, config['tts_format']):
        raise TTSServiceError('语音服务未返回有效音频，请检查音频格式。')
    return bytes(audio)


def _read_cache(path, fmt):
    if path.parent.is_symlink() or path.parent.is_junction():
        raise OSError('linked voice cache directory')
    if path.is_symlink() or not path.is_file():
        return None
    with path.open('rb') as stream:
        data = stream.read(MAX_AUDIO_BYTES + 1)
    if len(data) <= MAX_AUDIO_BYTES and _valid_audio(data, fmt):
        return data
    return None


def _write_cache(path, audio):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.parent.is_junction():
        raise OSError('linked voice cache directory')
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(audio)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class VoiceTTSService:
    """Share HTTP connections and coalesce identical requests in this application."""

    def __init__(self, data_dir: Path, *, client: httpx.AsyncClient | None = None):
        self.cache_dir = data_dir / 'voice_cache'
        self._client = client
        self._owns_client = client is None
        self._locks = WeakValueDictionary()

    def _http(self):
        if self._client is None:
            self._client = httpx.AsyncClient(trust_env=False)
        return self._client

    async def aclose(self):
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def unload(self, base_url: str) -> None:
        """POST only to the root control endpoint of the saved loopback service."""
        if not base_url:
            raise TTSUnavailable('请在语音合成插件中填写本机接口地址并保存。')
        base = urlsplit(base_url)
        if (base.scheme not in ('http', 'https') or base.username is not None
                or base.hostname not in ('127.0.0.1', 'localhost', '::1')):
            raise TTSLocalOnly('仅允许为本机回环地址的语音服务释放显存。')
        url = base._replace(path='/unload', query='', fragment='').geturl()
        try:
            async with asyncio.timeout(UNLOAD_TIMEOUT), self._http().stream(
                'POST', url, timeout=UNLOAD_TIMEOUT, follow_redirects=False,
            ) as response:
                if not response.is_success:
                    raise TTSServiceError(
                        f'释放显存失败，语音服务返回 HTTP {response.status_code}，请确认支持 /unload。')
        except (TimeoutError, httpx.TimeoutException):
            raise TTSServiceError('释放显存请求超时，请检查本机语音服务。') from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise TTSServiceError('无法连接本机语音服务，请检查接口地址。') from None

    async def synthesize(self, text: str, config: dict, *, affect: AffectProfile | None = None,
                         mood: dict | AffectProfile | None = None) -> SpeechResult:
        clean = prepare_speech_text(text)
        try:
            settings = normalize_tts_config(config)
        except ValueError:
            raise TTSUnavailable('语音合成配置无效，请检查插件设置。') from None
        if not settings['tts_base_url']:
            raise TTSUnavailable('请在语音合成插件中填写接口地址并保存。')
        fmt = settings['tts_format']
        # Explicit field boundaries avoid collisions. Keys never enter filenames or metadata.
        identity = [settings[k] for k in ('tts_mode', 'tts_base_url', 'tts_model', 'tts_voice',
                                          'tts_prompt_text', 'tts_speed', 'tts_format')]
        options = {}
        if settings['tts_mode'] == 'indextts2':
            profile = affect if affect is not None else mood
            options = _index_options(profile, settings['tts_speed'])
            # Hash exactly the rounded parameters sent to the model as mood decays.
            identity.append(options)
        payload = json.dumps([*identity, clean], ensure_ascii=False)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        path = self.cache_dir / f'{digest}.{fmt}'
        async with self._locks.setdefault(digest, asyncio.Lock()):
            try:
                audio = await asyncio.to_thread(_read_cache, path, fmt)
                cached = audio is not None
                if audio is None:
                    audio = await _download(self._http(), settings, clean, options)
                    await asyncio.to_thread(_write_cache, path, audio)
            except OSError:
                raise TTSServiceError('语音缓存读写失败，请检查数据目录。') from None
        return SpeechResult(path, digest, TTS_MIME_TYPES[fmt], len(audio), cached, clean, audio)


async def synthesize_with_mood(service: VoiceTTSService, text: str, config: dict, memory) -> SpeechResult:
    if config['tts_mode'] != 'indextts2':
        return await service.synthesize(text, config)
    memory = copy(memory)
    memory.settings, _ = memory.store.settings()
    current = memory.mood.view(now=time.time()) or {}
    affect = AffectProfile(emotions=current.get('emotions') or {}, arousal=current.get('arousal'))
    return await service.synthesize(text, config, affect=affect)


async def synthesize_speech(text: str, *, data_dir: Path, config: dict,
                            client: httpx.AsyncClient | None = None,
                            affect: AffectProfile | None = None,
                            mood: dict | AffectProfile | None = None) -> SpeechResult:
    """One-shot entry point. An injected HTTP client stays open for its owner."""
    service = VoiceTTSService(data_dir, client=client)
    try:
        return await service.synthesize(text, config, affect=affect, mood=mood)
    finally:
        await service.aclose()
