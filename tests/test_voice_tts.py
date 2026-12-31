"""Exercise the installed binding and HTTP adapter without an external speech service."""

import asyncio
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient
from media_plugins import ROOT, enable_media, media_package

from buwubot import voice_tts
from buwubot.app import create_app
from buwubot.media_capabilities import TTS, tts_available, tts_config
from buwubot.skill_plugins import Manifest
from buwubot.voice_tts import (
    TTSServiceError,
    TTSUnavailable,
    VoiceTTSService,
    prepare_speech_text,
    synthesize_speech,
)

PLUGIN = '/api/skill-plugins/voice_tts'
PREVIEW = '/api/voice/preview'
BASE = 'http://127.0.0.1:8880'
MP3 = b'ID3\x04\x00\x00\x00\x00\x00\x00'
WAV = b'RIFF\x24\x00\x00\x00WAVEfmt '
OGG = b'OggS\x00\x02'


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url='http://127.0.0.1') as api:
        yield api


def test_tts_manifest_defaults_and_binding():
    raw = json.loads((ROOT / 'voice_tts/plugin.json').read_bytes())
    manifest = Manifest.model_validate(raw)
    assert manifest.host_binding and manifest.provides[0].name == TTS
    assert {s.name for s in manifest.settings if s.secret} == {'tts_api_key'}
    assert {s.name: s.default for s in manifest.settings} == {
        'tts_mode': 'openai', 'tts_base_url': '', 'tts_api_key': '', 'tts_model': '',
        'tts_voice': '', 'tts_prompt_text': '', 'tts_speed': '1.0', 'tts_format': 'mp3',
    }
    for name, change in [
        ('tts_api_key', {'secret': False}), ('tts_api_key', {'default': 'packaged'}),
        ('tts_base_url', {'default': BASE}), ('tts_voice', {'secret': True}),
        ('tts_speed', {'default': 'nan'}), ('tts_mode', {'default': 'unknown'}),
        ('tts_format', {'default': 'flac'}),
    ]:
        fields = [f | change if f['name'] == name else f for f in raw['settings']]
        with pytest.raises(ValueError):
            Manifest.model_validate(raw | {'settings': fields})


def test_tts_install_configure_disable_uninstall(client):
    registry = client.app.state.tools.capabilities
    assert tts_config(None) is None and tts_available(None) is None
    installed = client.post('/api/skill-plugins/install', content=media_package('voice_tts'),
                            headers={'Content-Type': 'application/zip'}).json()
    assert not installed['enabled'] and tts_config(registry) is None
    item = client.patch(PLUGIN + '/enabled', json={
        'revision': installed['revision'], 'enabled': True}).json()
    assert item['active'] and tts_available(registry)
    assert tts_config(registry)['tts_base_url'] == ''

    def update(**changes):
        return client.patch(PLUGIN + '/settings', json={
            'revision': item['revision'], 'changes': changes})

    for field, invalid in {
        'tts_mode': ['other', ''],
        'tts_base_url': ['file:///speech', 'ftp://localhost', 'not a url', 'http://',
                         'https:example.org', 'http://host:0', 'http://host:99999',
                         'http://bad host', 'http://user@host', 'http://a:b@host',
                         BASE + '/?key=bad', BASE + '#x', BASE + '?', BASE + '#'],
        'tts_api_key': ['密钥', 'one\ntwo', 'a\x7f'],
        'tts_format': ['aac', 'mp3/../../bad'],
        'tts_speed': ['0.49', '2.1', 'nan', 'inf', 'fast', 1],
        'tts_voice': ['a\nb'], 'tts_prompt_text': ['bad\x00text'], 'tts_model': ['a\tb'],
    }.items():
        for value in invalid:
            assert update(**{field: value}).status_code == 422, (field, value)

    for mode, base, speed, fmt in [
        ('OpenAI', BASE + '/v1', '0.5', 'mp3'),
        ('FISH', 'https://voice.example.org', '2', 'ogg'),
        ('gpt_sovits', 'http://localhost:9880', '1.250', 'wav'),
    ]:
        saved = update(tts_mode=mode, tts_base_url=' ' + base + '/ ', tts_api_key='demo-key',
                       tts_model=' m ', tts_voice=' 音色 ', tts_prompt_text=' 你好 ',
                       tts_speed=speed, tts_format=fmt)
        assert saved.status_code == 200 and 'demo-key' not in saved.text
        item = saved.json()
        assert item['secret_fields_set'] == ['tts_api_key']
        assert item['config'] == {
            'tts_mode': mode.lower(), 'tts_base_url': base, 'tts_model': 'm', 'tts_voice': '音色',
            'tts_prompt_text': '你好', 'tts_speed': str(float(speed)), 'tts_format': fmt,
        }
        snapshot = tts_config(registry)
        assert snapshot == item['config'] | {'tts_api_key': 'demo-key'}
        snapshot.clear()
        assert tts_config(registry)['tts_voice'] == '音色'
    assert 'demo-key' not in client.get('/api/skill-plugins').text
    assert 'demo-key' not in client.get('/api/plugins').text
    item = update(tts_api_key='', tts_base_url='').json()
    assert item['secret_fields_set'] == []
    disabled = client.patch(PLUGIN + '/enabled', json={
        'revision': item['revision'], 'enabled': False}).json()
    assert not disabled['active'] and tts_available(registry) is None
    assert tts_config(registry) is None
    assert client.post(PREVIEW, json={}).status_code == 404
    removed = client.request('DELETE', PLUGIN, params={'revision': disabled['revision']}, json={})
    assert removed.json() == {'removed': True}
    assert not client.get('/api/skill-plugins').json()['items']


def test_prepare_speech_text():
    text = '# **你好**  [世界](https://example.org)\n\n~~~py\nskip()\n~~~\n  www.example.com'
    assert prepare_speech_text(text) == '你好 世界'
    assert prepare_speech_text('你' * 400) == '你' * 300
    for empty in ('  ', '***', 'https://example.org', '```py\nx\n```'):
        with pytest.raises(TTSUnavailable, match='可朗读'):
            prepare_speech_text(empty)


@pytest.mark.parametrize('mode,base,path,fmt,voice,key,body,audio,mime', [
    ('openai', BASE + '/v1', '/v1/audio/speech', 'mp3', 'nova', 'demo',
     {'model': 'm', 'input': '你好', 'voice': 'nova', 'response_format': 'mp3', 'speed': 1.2},
     MP3, 'audio/mpeg'),
    ('openai', BASE + '/audio/speech/', '/audio/speech', 'mp3', 'nova', '',
     {'model': 'm', 'input': '你好', 'voice': 'nova', 'response_format': 'mp3', 'speed': 1.2},
     b'\xff\xfb\x90\x00', 'audio/mpeg'),
    ('fish', BASE, '/v1/tts', 'ogg', 'ref', 'demo',
     {'text': '你好', 'format': 'ogg', 'reference_id': 'ref'}, OGG, 'audio/ogg'),
    ('fish', BASE + '/v1/tts', '/v1/tts', 'mp3', '', '',
     {'text': '你好', 'format': 'mp3'}, MP3, 'audio/mpeg'),
    ('gpt_sovits', BASE, '/tts', 'wav', 'sample.wav', '',
     {'text': '你好', 'text_lang': 'auto', 'ref_audio_path': 'sample.wav', 'prompt_text': '示例',
      'prompt_lang': 'auto', 'media_type': 'wav', 'speed_factor': 1.2}, WAV, 'audio/wav'),
])
async def test_request_and_cache(tmp_path, mode, base, path, fmt, voice, key, body, audio, mime):
    requests = []

    def handle(request):
        requests.append(request)
        assert request.method == 'POST' and str(request.url) == BASE + path
        assert request.headers.get('Authorization') == (f'Bearer {key}' if key else None)
        assert json.loads(request.content) == body
        return httpx.Response(200, content=audio, headers={'Content-Type': mime})

    cfg = {'tts_mode': mode, 'tts_base_url': base, 'tts_model': 'm', 'tts_voice': voice,
           'tts_prompt_text': '示例', 'tts_api_key': key, 'tts_speed': '1.20', 'tts_format': fmt}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        result = await synthesize_speech('**你好**', data_dir=tmp_path, config=cfg, client=http)
        assert not result.cached and result.text == '你好'
        assert re.fullmatch('[0-9a-f]{64}', result.digest)
        assert result.path == tmp_path / 'voice_cache' / f'{result.digest}.{fmt}'
        assert result.path.read_bytes() == result.audio == audio
        assert result.mime_type == mime and result.size_bytes == len(audio)
        again = await synthesize_speech(' 你好 ', data_dir=tmp_path, client=http,
                                        config=cfg | {'tts_api_key': 'changed', 'tts_speed': '1.2'})
        assert again.cached and again.path == result.path and len(requests) == 1
        result.path.write_bytes(b'<html>corrupt</html>')
        rebuilt = await synthesize_speech('你好', data_dir=tmp_path, config=cfg, client=http)
        assert not rebuilt.cached and len(requests) == 2 and result.path.read_bytes() == audio


async def test_concurrent_requests_and_cache_identity(tmp_path):
    requests = []

    async def handle(request):
        requests.append(request)
        await asyncio.sleep(0)
        return httpx.Response(200, content=MP3)

    cfg = {'tts_base_url': BASE}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        service = VoiceTTSService(tmp_path, client=http)
        results = await asyncio.gather(*(service.synthesize('你好', cfg) for _ in range(4)))
        assert sum(r.cached for r in results) == 3 and len(requests) == 1
        assert str(requests[0].url) == BASE + '/audio/speech'
        for field, value in [('tts_mode', 'fish'), ('tts_base_url', BASE + '/v1'),
                             ('tts_model', 'm'), ('tts_voice', 'v'), ('tts_prompt_text', 'a'),
                             ('tts_speed', '1.2')]:
            changed = await service.synthesize('你好', cfg | {field: value})
            assert not changed.cached and changed.digest != results[0].digest
        assert not (await service.synthesize('再见', cfg)).cached
        assert len(requests) == 8


@pytest.mark.parametrize('status,mime,data', [
    (200, 'audio/mpeg', b''), (200, 'audio/mpeg', b'  <html>bad</html>'),
    (200, 'application/octet-stream', b'{"error":"bad"}'),
    (200, 'text/html', MP3), (200, 'application/json', MP3),
    (200, 'audio/mpeg', OGG), (401, 'application/json', b'private message'),
    (307, 'audio/mpeg', MP3),
])
async def test_errors_are_not_cached(tmp_path, status, mime, data):
    def handle(request):
        return httpx.Response(status, headers={'Content-Type': mime}, content=data)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        with pytest.raises(TTSServiceError) as error:
            await synthesize_speech('测试', config={'tts_base_url': BASE},
                                    data_dir=tmp_path, client=http)
        assert 'private message' not in str(error.value)
        assert not (tmp_path / 'voice_cache').exists()


async def test_limits_and_timeout(tmp_path, monkeypatch):
    async def oversized():
        yield MP3
        yield b'!'

    def handle(request):
        match json.loads(request.content)['input']:
            case '慢':
                raise httpx.ReadTimeout('private message')
            case '分块':
                return httpx.Response(200, content=oversized())
            case '压缩':
                return httpx.Response(200, content=oversized(), headers={'Content-Encoding': 'gzip'})
            case _:
                return httpx.Response(200, content=MP3 + b'!')

    monkeypatch.setattr(voice_tts, 'MAX_AUDIO_BYTES', len(MP3))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        service = VoiceTTSService(tmp_path, client=http)
        for text, message in [('慢', '超时'), ('分块', '超过'), ('超大', '超过'), ('压缩', '未压缩')]:
            with pytest.raises(TTSServiceError, match=message):
                await service.synthesize(text, {'tts_base_url': BASE})
    assert not (tmp_path / 'voice_cache').exists()


async def test_sovits_hostname_is_not_a_path(tmp_path):
    def handle(request):
        assert str(request.url) == 'http://tts/tts'
        return httpx.Response(200, content=WAV)

    cfg = {'tts_mode': 'gpt_sovits', 'tts_base_url': 'http://tts', 'tts_format': 'wav'}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        await synthesize_speech('测试', data_dir=tmp_path, config=cfg, client=http)


def test_voice_preview(client):
    assert client.post(PREVIEW, json={}).status_code == 404
    enable_media(client, 'voice_tts')
    missing = client.post(PREVIEW, json={})
    assert missing.status_code == 400 and '接口地址' in missing.json()['detail']
    item = client.get('/api/skill-plugins').json()['items'][0]
    response = client.patch(PLUGIN + '/settings', json={
        'revision': item['revision'], 'changes': {
            'tts_base_url': BASE + '/tts', 'tts_mode': 'gpt_sovits', 'tts_format': 'wav',
            'tts_voice': 'sample.wav', 'tts_prompt_text': '示例',
        }})
    assert response.status_code == 200
    requests = []

    def handle(request):
        assert str(request.url) == BASE + '/tts'
        text = json.loads(request.content)['text']
        requests.append(text)
        if text == '失败':
            return httpx.Response(500, text='private message')
        return httpx.Response(200, content=WAV)

    client.app.state.voice_tts._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    assert client.post(PREVIEW, json={'text': 'a' * 201}).status_code == 422
    assert client.post(PREVIEW, json={'text': '  '}).status_code == 400
    assert client.post(PREVIEW, json={'path': 'arbitrary'}).status_code == 422
    for payload in ({}, {'text': '**早安**'}, {'text': '早安'}):
        result = client.post(PREVIEW, json=payload)
        assert result.status_code == 200 and result.content == WAV
        assert result.headers['content-type'] == 'audio/wav'
        assert 'content-disposition' not in result.headers
        assert "media-src 'self' blob:" in result.headers['content-security-policy']
    assert requests == ['你好呀，语音试听正常。', '早安']
    failure = client.post(PREVIEW, json={'text': '失败'})
    assert failure.status_code == 502 and 'private message' not in failure.text
    assert '500' in failure.json()['detail']
