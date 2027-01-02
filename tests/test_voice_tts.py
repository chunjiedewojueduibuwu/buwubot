"""Exercise the installed binding and HTTP adapter without an external speech service."""

import asyncio
import base64
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient
from media_plugins import ROOT, enable_media, media_package

from buwubot import voice_tts
from buwubot.affect import EMOTIONS, AffectProfile
from buwubot.app import create_app
from buwubot.config import WEB_CHAT, Settings
from buwubot.media_capabilities import TTS, normalize_tts_config, tts_available, tts_config
from buwubot.qq import QQAdapter
from buwubot.skill_plugins import Manifest
from buwubot.voice_tts import (
    TTSServiceError,
    TTSUnavailable,
    VoiceTTSService,
    indextts2_style,
    prepare_speech_text,
    synthesize_speech,
)

PLUGIN = '/api/skill-plugins/voice_tts'
PREVIEW = '/api/voice/preview'
UNLOAD = '/api/voice/unload'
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
    assert all(field['name'] != 'qq_voice_mode' for field in raw['settings'])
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
        'qq_voice_mode': ['off', 'auto', 'on_request'],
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
        ('IndexTTS2', BASE + '/v1', '1', 'wav'),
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


@pytest.mark.parametrize('emotion,channels', [
    ('happy', {0}), ('excited', {0}), ('proud', {0}), ('angry', {1}), ('sad', {2, 5}),
    ('worried', {3, 5}), ('surprised', {6}), ('curious', {6}), ('awkward', {3, 7}),
])
def test_index_emotion_channels(emotion, channels):
    vector, alpha, rate = indextts2_style(AffectProfile(emotions={emotion: 1.0}))
    assert len(vector) == 8 and {i for i, score in enumerate(vector) if score} == channels
    assert all(0 <= score <= 0.7 for score in vector) and 0 < alpha <= 0.7
    if emotion in ('sad', 'worried'):
        assert 0.92 <= rate < 1
    if emotion == 'excited':
        assert 1 < rate <= 1.08
    if emotion == 'awkward':
        assert 0 < vector[3] < vector[7]
    if emotion == 'worried':
        assert vector[3] < vector[5]
    if emotion == 'curious':
        assert vector[6] < indextts2_style(AffectProfile(emotions={'surprised': 1.0}))[0][6]


def test_index_style_bounds_and_neutral_fallback():
    neutral, _, rate = indextts2_style(AffectProfile())
    assert neutral[:7] == [0.0] * 7 and neutral[7] > 0 and rate == 1
    weak, _, _ = indextts2_style(AffectProfile(emotions={'sad': 0.01}))
    assert weak == neutral
    strong = AffectProfile(emotions=dict.fromkeys(EMOTIONS, 1.0), arousal=1.0)
    vector, alpha, rate = indextts2_style(strong)
    assert max(vector) == alpha == 0.7 and vector[4] == 0
    assert 0.92 <= rate <= 1.08
    assert indextts2_style(AffectProfile(arousal=1.0))[2] > 1


async def test_index_request_and_quantized_cache(tmp_path):
    assert voice_tts.TIMEOUT == 90
    bodies = []

    def handle(request):
        assert str(request.url) == BASE + '/v1/audio/speech'
        assert request.method == 'POST' and request.extensions['timeout']['read'] == 90
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=WAV)

    cfg = {'tts_mode': 'indextts2', 'tts_base_url': BASE + '/v1', 'tts_model': 'index',
           'tts_voice': 'v', 'tts_speed': '1.2', 'tts_format': 'wav'}
    excited = AffectProfile(emotions={'excited': 1.0}, arousal=1.0)
    sad = AffectProfile(emotions={'sad': 1.0, 'worried': 1.0})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        service = VoiceTTSService(tmp_path, client=http)
        first = await service.synthesize('早安', cfg, affect=excited)
        assert bodies == [{'model': 'index', 'input': '早安', 'voice': 'v', 'response_format': 'wav',
                           'speed': 1.296, 'emo_vector': [0.6, 0, 0, 0, 0, 0, 0, 0], 'emo_alpha': 0.7}]
        near = await service.synthesize('早安', cfg, mood={
            'emotions': {'excited': 0.999}, 'arousal': 0.999, 'updated_at': 123})
        assert near.cached and first.digest == near.digest and len(bodies) == 1
        changed = await service.synthesize('早安', cfg, mood=sad)
        assert not changed.cached and first.digest != changed.digest and bodies[-1]['speed'] == 1.104
        await service.synthesize('早安', cfg, affect=AffectProfile(emotions={'excited': 1.0}))
        assert bodies[-1]['emo_vector'] == bodies[0]['emo_vector'] and bodies[-1]['speed'] == 1.272
        for speed, affect in [('2', excited), ('0.5', sad)]:
            await synthesize_speech('早安', data_dir=tmp_path, client=http,
                                    config=cfg | {'tts_speed': speed}, affect=affect)
            assert bodies[-1]['speed'] == float(speed)
        await service.synthesize('早安', cfg | {'tts_base_url': BASE + '/v1/audio/speech'})
        assert 'emo_vector' not in bodies[-1] and bodies[-1]['speed'] == 1.2
        legacy = cfg | {'tts_mode': 'openai'}
        original = await service.synthesize('早安', legacy)
        again = await service.synthesize('早安', legacy, affect=sad)
        assert again.cached and again.digest == original.digest
        assert not {'emo_vector', 'emo_alpha'} & bodies[-1].keys()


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


def test_qq_voice_mode_saved_through_activity_settings(client):
    endpoint = '/api/plugins/qq/settings'
    cfg = client.get('/api/config').json()
    assert cfg['settings']['qq_voice_mode'] == 'off'
    qq = next(item for item in client.get('/api/plugins').json()['items'] if item['id'] == 'qq')
    field = next(f for section in qq['settings_sections'] for f in section['fields']
                 if f['key'] == 'qq_voice_mode')
    assert [value for value, _ in field['options']] == ['off', 'on_request', 'auto']
    assert '语音合成' in field['hint']
    for invalid in ('always', True, ''):
        result = client.patch(endpoint, json={
            'revision': cfg['revision'], 'changes': {'qq_voice_mode': invalid}})
        assert result.status_code == 422
    for mode in ('on_request', 'auto', 'off'):
        result = client.patch(endpoint, json={
            'revision': cfg['revision'], 'changes': {'qq_voice_mode': mode}})
        assert result.status_code == 200
        cfg = client.get('/api/config').json()
        assert cfg['settings']['qq_voice_mode'] == mode
        assert client.app.state.coordinator.settings.qq_voice_mode == mode


def test_legacy_voice_manifest_and_config_on_restart(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        enable_media(client, 'voice_tts')
        legacy = {'name': 'qq_voice_mode', 'label': 'QQ语音策略', 'type': 'string', 'default': 'off'}
        with client.app.state.store.transaction() as db:
            db.execute("UPDATE skill_plugins SET manifest=json_insert(manifest, '$.settings[#]', "
                       "json(?)), config=json_set(config, '$.qq_voice_mode', 'auto', "
                       "'$.tts_voice', 'demo') WHERE id='voice_tts'", (json.dumps(legacy),))

    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        state = client.app.state
        item = client.get('/api/skill-plugins').json()['items'][0]
        assert item['active'] and item['config']['tts_voice'] == 'demo'
        assert 'qq_voice_mode' not in item['config']
        assert all(field['name'] != 'qq_voice_mode' for field in item['settings'])
        assert 'qq_voice_mode' not in tts_config(state.tools.capabilities)
        assert normalize_tts_config({'qq_voice_mode': 'obsolete'}) == normalize_tts_config({})
        assert state.coordinator.settings.qq_voice_mode == 'off'
        result = client.patch(PLUGIN + '/settings', json={
            'revision': item['revision'], 'changes': {'tts_speed': '1.1'}})
        assert result.status_code == 200 and result.json()['config']['tts_voice'] == 'demo'
        assert 'qq_voice_mode' not in result.json()['config']


def configure_index(client, base):
    enable_media(client, 'voice_tts')
    item = client.get('/api/skill-plugins').json()['items'][0]
    saved = client.patch(PLUGIN + '/settings', json={
        'revision': item['revision'], 'changes': {'tts_mode': 'indextts2', 'tts_base_url': base},
    })
    assert saved.status_code == 200


def test_index_preview_uses_current_mood(client):
    configure_index(client, BASE)
    bodies = []

    def handle(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=MP3)

    client.app.state.voice_tts._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    assert client.post(PREVIEW, json={}).content == MP3
    assert bodies[0]['input'] == '你好呀，语音试听正常。'
    assert bodies[0]['emo_vector'] == indextts2_style(AffectProfile())[0]
    assert bodies[0]['speed'] == 1.0
    mood = client.post('/api/mood', json={
        'revision': client.get('/api/mood').json()['config_revision'], 'operation_id': 'voice',
        'valence': 0.8, 'intensity': 1.0, 'emotions': {'excited': 0.9}, 'arousal': 0.9,
    })
    assert mood.status_code == 200
    assert client.post(PREVIEW, json={}).content == MP3
    assert len(bodies) == 2 and bodies[1]['emo_vector'][0] > 0 and bodies[1]['speed'] > 1.0
    assert set(bodies[1]) == {
        'model', 'input', 'voice', 'speed', 'response_format', 'emo_vector', 'emo_alpha',
    }


def test_local_chat_voice_uses_only_sent_assistant_text(client):
    state = client.app.state
    endpoint = '/api/chat/messages'

    def insert(group, parts, status='sent'):
        jid = state.coordinator.queue.enqueue(
            'reply', {'group_id': group}, dedupe_key=group + status + json.dumps(parts),
            priority=0, source_time=1)
        with state.store.transaction() as db:
            db.execute('INSERT INTO outgoing(job_id,group_id,segments,started_at,status) '
                       'VALUES(?,?,?,1,?)', (jid, group, json.dumps(parts), status))
        return f'{endpoint}/outgoing:{jid}/voice'

    parts = [{'type': 'text', 'data': {'text': '早上好'}}]
    url = insert(WEB_CHAT, parts)
    denied = client.post(url, json={})
    assert denied.status_code == 404 and '启用' in denied.json()['detail']
    assert 'can_voice' not in client.get(endpoint).json()['items'][0]
    configure_index(client, BASE)
    bodies = []

    def handle(request):
        bodies.append(json.loads(request.content))
        if bodies[-1]['input'] == '失败':
            return httpx.Response(503)
        return httpx.Response(200, content=MP3)

    state.voice_tts._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    for target in (endpoint + '/web:1/voice', insert('123', parts), insert(WEB_CHAT, parts, 'failed')):
        denied = client.post(target, json={})
        assert denied.status_code == 404 and '助手' in denied.json()['detail']
    for segments in ([{'type': 'image', 'data': {}}],
                     [{'type': 'text', 'data': {'text': 'https://example.org'}}]):
        empty = client.post(insert(WEB_CHAT, segments), json={})
        assert empty.status_code == 400 and '可朗读' in empty.json()['detail']
    assert not bodies
    items = client.get(endpoint).json()['items']
    assert [item['text'] for item in items if item.get('can_voice')] == ['早上好']
    for _ in range(2):
        result = client.post(url, json={'text': '不能指定朗读内容'})
        assert result.status_code == 200 and result.content == MP3
        assert result.headers['content-type'] == 'audio/mpeg'
    assert len(bodies) == 1 and bodies[0]['input'] == '早上好'
    assert bodies[0]['emo_vector'] == indextts2_style(AffectProfile())[0]
    failed = client.post(insert(WEB_CHAT, [{'type': 'text', 'data': {'text': '失败'}}]), json={})
    assert failed.status_code == 502 and '语音服务' in failed.json()['detail']


@pytest.mark.parametrize('mode,source,scenario,expect_voice', [
    ('auto', '请发语音', 'disabled', False),
    ('off', '请发语音', 'normal', False),
    ('on_request', '语音识别怎么用', 'normal', False),
    ('on_request', '请用语音回复我', 'normal', True),
    ('auto', '早', 'private', True),
    ('auto', '早', 'long', False),
    ('auto', '早', 'timeout', False),
    ('auto', '早', 'exception', False),
    ('auto', '早', 'rejected', False),
    ('auto', '早', 'deactivate', False),
    ('auto', '早', 'turn_off', False),
    ('auto', '早', 'uncertain', True),
])
async def test_qq_voice_delivery(tmp_path, mode, source, scenario, expect_voice):
    app = create_app(tmp_path, run_bot=False)
    sent, syntheses = [], []

    def onebot(request):
        body = json.loads(request.content)
        if request.url.path.endswith('history'):
            return httpx.Response(200, json={'data': {'messages': [
                {'user_id': '11', 'message_id': 5, 'time': 101, 'message': sent[0]['message']},
            ]}})
        sent.append(body)
        if len(sent) == 1:
            if scenario == 'rejected':
                return httpx.Response(200, json={'retcode': 100, 'status': 'failed'})
            if scenario == 'uncertain':
                return httpx.Response(500)
        return httpx.Response(200, json={'data': {'message_id': 5}})

    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.MockTransport(onebot)) as http):
        state = app.state
        coordinator, plugins = state.coordinator, state.skill_plugins
        cfg = Settings(qq_enabled=True, runtime_enabled=True, self_id='11', group_id='123',
                       private_ids=['22'], qq_voice_mode=mode)
        coordinator.settings = cfg
        coordinator.qq = QQAdapter(cfg, client=http)
        coordinator.qq.connected = True
        await coordinator.commit(lambda: plugins.install(media_package('voice_tts')))
        if scenario != 'disabled':
            await coordinator.commit(lambda: plugins.configure('voice_tts', {
                'tts_mode': 'indextts2', 'tts_base_url': BASE,
            }, expected_revision=1))
            await coordinator.commit(lambda: plugins.set_enabled('voice_tts', True, expected_revision=2))

        async def speech(request):
            syntheses.append(json.loads(request.content))
            if scenario == 'deactivate':
                await coordinator.commit(lambda: plugins.set_enabled(
                    'voice_tts', False, expected_revision=3))
            if scenario == 'turn_off':
                coordinator.settings = cfg.model_copy(update={'qq_voice_mode': 'off'})
            if scenario == 'timeout':
                raise httpx.ReadTimeout('timeout')
            if scenario == 'exception':
                raise RuntimeError('provider error')
            return httpx.Response(200, content=MP3)

        state.voice_tts._client = httpx.AsyncClient(transport=httpx.MockTransport(speech))
        group = 'private:22' if scenario == 'private' else '123'
        text = '好' * 81 if scenario == 'long' else '早上好'
        parts = [{'type': 'text', 'data': {'text': text}}]
        payload = {'group_id': group, 'reply_id': '4', 'reply_source_id': 'target',
                   'messages': [{'id': 'target', 'message_id': '4', 'text': source}],
                   'persona_id': cfg.persona_id, 'segments': parts}
        jid = coordinator.queue.enqueue('reply', payload, dedupe_key='voice', priority=0,
                                        source_time=1)
        async with asyncio.timeout(5):
            await coordinator.send(jid, parts, now=100)
            if scenario == 'uncertain':
                pending = state.store.rows('SELECT segments FROM outgoing WHERE job_id=?', (jid,))
                assert 'base64://' not in pending[0]['segments']
                await coordinator.recover()
        assert coordinator.queue.get(jid)['state'] == 'succeeded'
        assert len(sent) == (2 if scenario == 'rejected' else 1)
        assert bool(syntheses) == (expect_voice or scenario in {
            'timeout', 'exception', 'deactivate', 'turn_off', 'rejected'})
        if syntheses:
            assert len(syntheses) == 1
            assert syntheses[0]['emo_vector'] == indextts2_style(AffectProfile())[0]
        if expect_voice or scenario == 'rejected':
            file = 'base64://' + base64.b64encode(MP3).decode('ascii')
            assert sent[0]['message'] == [{'type': 'record', 'data': {'file': file}}]
        if not expect_voice:
            assert sent[-1]['message'] == [{'type': 'reply', 'data': {'id': '4'}}, *parts]
        receipt = state.store.rows('SELECT * FROM outgoing WHERE job_id=?', (jid,))[0]
        assert receipt['status'] == 'sent' and json.loads(receipt['segments']) == parts
        assert receipt['qq_message_id'] == '5'


@pytest.mark.parametrize('origin', [BASE, 'http://localhost:9090', 'http://[::1]:8880'])
def test_unload_only_targets_saved_loopback_origin(client, origin):
    configure_index(client, origin + '/v1/audio/speech')
    calls = []

    def handle(request):
        calls.append((request.method, str(request.url)))
        return httpx.Response(204)

    client.app.state.voice_tts._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    result = client.post(UNLOAD, json={'tts_base_url': 'https://example.org'})
    assert result.status_code == 200 and '释放显存' in result.json()['message']
    assert calls == [('POST', origin + '/unload')]


@pytest.mark.parametrize('base', [
    'https://example.org/v1', 'http://localhost.example.org', 'http://127.0.0.1.example.org',
    'http://192.168.0.1', 'http://127.0.0.2', 'http://[::2]',
])
def test_unload_rejects_remote_before_http(client, base):
    configure_index(client, base)

    def unexpected(request):
        pytest.fail('a remote unload request was attempted')

    client.app.state.voice_tts._client = httpx.AsyncClient(transport=httpx.MockTransport(unexpected))
    result = client.post(UNLOAD, json={'tts_base_url': BASE})
    assert result.status_code == 403 and '本机' in result.json()['detail']


def test_unload_missing_settings_and_upstream_errors(client):
    assert client.post(UNLOAD, json={}).status_code == 404
    enable_media(client, 'voice_tts')
    assert client.post(UNLOAD, json={}).status_code == 400
    item = client.get('/api/skill-plugins').json()['items'][0]
    assert client.patch(PLUGIN + '/settings', json={
        'revision': item['revision'], 'changes': {'tts_base_url': BASE},
    }).status_code == 200
    responses = iter([307, 404, None])

    def handle(request):
        assert str(request.url) == BASE + '/unload'
        status = next(responses)
        if status is None:
            raise httpx.ReadTimeout('private message')
        return httpx.Response(status, headers={'Location': 'https://example.org'}, text='private message')

    client.app.state.voice_tts._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handle), follow_redirects=True)
    for expected in ('307', '404', '超时'):
        result = client.post(UNLOAD, json={})
        assert result.status_code == 502 and expected in result.json()['detail']
        assert 'private message' not in result.text
