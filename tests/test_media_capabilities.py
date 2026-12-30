"""Live media bindings at the chat, gateway and library boundaries."""

import base64
import json
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from media_plugins import bind_media, enable_media
from test_engine import build
from test_forward_pipeline import forwarded_event
from test_stickers import image_bytes

from buwubot.app import create_app
from buwubot.capabilities import CapabilityRegistry
from buwubot.config import Settings
from buwubot.coordinator import WorkPaused
from buwubot.models import Completion, ModelClient
from buwubot.stickers import StickerCandidate

NOW = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo('Asia/Shanghai'))


def test_sticker_capacity_inherits_then_overrides_legacy_limits(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url='http://127.0.0.1') as client:
        state = client.app.state
        cfg = client.get('/api/config').json()
        assert client.patch('/api/config', json={'revision': cfg['revision'],
            'changes': {'sticker_total': 4, 'sticker_per_category': 3}}).status_code == 200
        enable_media(client, 'stickers')
        endpoint = '/api/skill-plugins/stickers/settings'
        plugin = client.get('/api/skill-plugins').json()['items'][0]
        assert plugin['config'] == {'sticker_total': 4, 'sticker_per_category': 3}
        for name, value in [('sticker_total', 0), ('sticker_per_category', 2001),
                            ('sticker_total', True), ('sticker_total', 10001)]:
            assert client.patch(endpoint, json={'revision': plugin['revision'],
                'changes': {name: value}}).status_code == 422

        def collect(color, category, when):
            asset = state.media.save(image_bytes(color))
            candidate = StickerCandidate(asset_hash=asset['hash'], category=category,
                meaning=color, confidence=1, is_sticker=True)
            client.portal.call(state.coordinator.commit, lambda: state.stickers.commit(candidate, now=when))

        collect('red', 'warm', 1)
        collect('orange', 'warm', 2)
        body = {'revision': plugin['revision'], 'changes': {'sticker_per_category': 1, 'sticker_total': 2}}
        preview = client.patch(endpoint, json=body)
        assert preview.status_code == 409 and state.stickers.count() == 2
        first = preview.json()['detail']['eviction_preview']
        collect('yellow', 'warm', 3)
        body.update(confirm_evictions=True, eviction_preview=first)
        stale = client.patch(endpoint, json=body)
        assert stale.status_code == 409 and state.stickers.count() == 3
        body['eviction_preview'] = stale.json()['detail']['eviction_preview']
        saved = client.patch(endpoint, json=body)
        assert saved.status_code == 200 and saved.json()['config'] == body['changes']
        assert [row['meaning'] for row in state.stickers.list()] == ['yellow']
        collect('blue', 'cool', 4)
        collect('green', 'cool', 5)
        assert {row['meaning'] for row in state.stickers.list()} == {'yellow', 'green'}
        collect('black', 'dark', 6)
        assert {row['meaning'] for row in state.stickers.list()} == {'green', 'black'}
        legacy, _ = state.store.settings()
        assert (legacy.sticker_total, legacy.sticker_per_category) == (4, 3)


def incoming(mid):
    return forwarded_event(NOW) | {'message_id': mid, 'message': [
        {'type': 'image', 'data': {'file': 'fixture'}}, {'type': 'text', 'data': {'text': '你好'}}]}


async def test_text_chat_ignores_inbound_and_merged_images(tmp_path):
    store, engine, qq, models = build(tmp_path, lambda: NOW, capabilities=())
    engine.media.acquire = AsyncMock(side_effect=AssertionError('unexpected download'))
    qq.forwarded = AsyncMock(return_value={'messages': [{'message': incoming(3)['message']}]})
    original = models.call

    async def complete(role, payload, **kwargs):
        assert role != 'vision'
        if role == 'chat':
            assert 'sticker_id' not in payload[0]['content']
            assert '表情包' not in payload[0]['content']
            context = json.loads(payload[1]['content'][0]['text'])
            assert not {'stickers', 'image_analyses', 'image_coverage'} & context.keys()
        return await original(role, payload, **kwargs)

    models.call = complete
    try:
        source = engine.ingest(forwarded_event(NOW))
        await engine.process(engine.queue.claim(NOW.timestamp(), kinds=['forward']))
        assert engine._forward_image_results([engine.memory.archive.get(source.id)], {}) == []
        message = engine.ingest(incoming(2))
        jid = engine.queue.enqueue('reply', {'group_id': '123', 'messages': [vars(message)],
            'reply_id': message.message_id, 'reply_source_id': message.id, 'source_message_ids': [message.id]},
            dedupe_key='text-only', priority=0, source_time=NOW.timestamp())
        await engine.process(engine.queue.get(jid))
        assert qq.sent and 'chat' in models.calls
        engine.media.acquire.assert_not_awaited()
        assert not store.rows("SELECT id FROM jobs WHERE kind IN ('image','forward-images','sticker')")
    finally:
        store.close()


async def test_image_jobs_and_auto_collection_follow_live_bindings(tmp_path):
    store, engine, qq, models = build(tmp_path, lambda: NOW, capabilities=('vision',))
    asset = engine.media.save(image_bytes('red'))
    engine.media.acquire = AsyncMock(return_value=asset)
    models.call = AsyncMock(return_value=Completion('', 'flash', {
        'description': 'red', 'visible_text': '', 'category': 'color', 'meaning': 'red', 'confidence': 1}))
    try:
        engine.ingest(incoming(1))
        await engine.process(engine.queue.claim(NOW.timestamp(), kinds=['image']))
        assert models.call.await_args.args[0] == 'vision'
        assert not store.rows("SELECT id FROM jobs WHERE kind='sticker'")
        bind_media(engine.capabilities, 'vision', 'stickers')
        engine.ingest(incoming(2))
        await engine.process(engine.queue.claim(NOW.timestamp(), kinds=['image']))
        job = engine.queue.claim(NOW.timestamp(), kinds=['sticker'])
        assert job and job['payload']['mode'] == 'collect'
        bind_media(engine.capabilities, 'stickers')
        assert not engine._job_allowed(job)
        models.call.reset_mock()
        await engine.process(job)
        engine.ingest(incoming(3))
        engine.enqueue_sticker_reviews()
        models.call.assert_not_awaited()
        assert len(store.rows("SELECT id FROM jobs WHERE kind='image'")) == 2
        assert len(store.rows("SELECT id FROM jobs WHERE kind='sticker'")) == 1
        qq.capabilities = {'text'}
        context = await engine._build_reply_context(engine.memory, engine.stickers, query='')
        assert 'stickers' not in context
    finally:
        store.close()


async def test_vision_model_selection_and_disable_at_request_boundary():
    registry = CapabilityRegistry()
    bind_media(registry, 'vision')
    settings = Settings(workbuddy_key='fixture', auxiliary_model='')
    calls = []

    async def respond(request):
        calls.append(json.loads(request.content)['model'])
        return httpx.Response(200, json={'choices': [{'message': {'content': 'ok'}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = ModelClient(settings, http=http, capabilities=registry)
        await client.call('vision', [])
        settings.auxiliary_model = 'aux'
        await client.call('vision', [])
        bind_media(registry, 'vision', configurations={'skill:vision': {'vision_model': ' flash '}})
        await client.call('vision', [])
        registry.replace({})
        with pytest.raises(WorkPaused):
            await client.call('vision', [])
        assert calls == [settings.primary_model, 'aux', 'flash']
        assert settings.auxiliary_model == 'aux'


def test_inactive_library_leaves_legacy_schema_untouched(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url='http://127.0.0.1') as client:
        state = client.app.state
        assert not state.store.rows("SELECT name FROM sqlite_master WHERE name='stickers'")
        with state.store.transaction() as db:
            db.execute("CREATE TABLE stickers(id TEXT PRIMARY KEY,group_id TEXT,category TEXT,"
                       "meaning TEXT,tags TEXT,collected_at REAL,revision INTEGER)")
    with TestClient(create_app(tmp_path), base_url='http://127.0.0.1') as client:
        state = client.app.state
        cfg = client.get('/api/config').json()
        assert client.patch('/api/config', json={'revision': cfg['revision'],
                            'changes': {'sticker_total': 1}}).status_code == 200
        assert 'bot_id' not in {r['name'] for r in state.store.rows('PRAGMA table_info(stickers)')}
        enable_media(client, 'stickers')
        assert 'bot_id' in {r['name'] for r in state.store.rows('PRAGMA table_info(stickers)')}


def test_manual_and_classified_imports_survive_uninstall(tmp_path, monkeypatch):
    classify = AsyncMock(return_value=SimpleNamespace(category='开心', meaning='笑', tags=['猫']))
    monkeypatch.setattr('buwubot.admin.classify', classify)
    with TestClient(create_app(tmp_path, run_bot=False), base_url='http://127.0.0.1') as client:
        state = client.app.state
        cfg, revision = state.store.settings()
        cfg.workbuddy_key = 'fixture'
        state.store.save_settings(cfg, revision)
        body = {'filename': 'hello.png', 'content_base64': base64.b64encode(image_bytes('red')).decode()}
        assert client.post('/api/stickers/import', json=body).status_code == 404
        enable_media(client, 'stickers')
        item = client.post('/api/stickers/import', json=body).json()['item']
        assert item['meaning'] == 'hello' and item['category'] == '精选'
        classify.assert_not_awaited()
        enable_media(client, 'vision')
        item = client.post('/api/stickers/import', json=body).json()['item']
        assert item['meaning'] == '笑' and item['tags'] == ['猫']
        disabled = {'revision': 2, 'enabled': False}
        assert client.patch('/api/skill-plugins/vision/enabled', json=disabled).status_code == 200
        body.update(filename='manual.png', content_base64=base64.b64encode(image_bytes('blue')).decode())
        other = client.post('/api/stickers/import', json=body).json()['item']
        assert other['meaning'] == 'manual'
        classify.assert_awaited_once()
        snapshot = state.stickers.list()
        assert client.patch('/api/skill-plugins/stickers/enabled', json=disabled).status_code == 200
        assert client.get('/api/stickers').status_code == 404
        assert client.request('DELETE', '/api/stickers/' + item['id'],
                              params={'revision': item['revision']}, json={}).status_code == 404
        assert client.request('DELETE', '/api/skill-plugins/stickers?revision=3', json={}).status_code == 200
        state.media.cleanup(now=time.time() + 864000, retention_days=1)
        assert state.media.path(item['id']).is_file() and state.stickers.list() == snapshot
        enable_media(client, 'stickers')
        assert client.get('/api/stickers').json()['items'] == snapshot
