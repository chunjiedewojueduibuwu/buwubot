"""Cross-kind lifecycle and live capability regression tests."""

import asyncio
import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from media_plugins import enable_media, media_package
from test_skill_plugins import package, setup

from buwubot.app import create_app
from buwubot.capabilities import HookRegistry
from buwubot.config import WEB_CHAT
from buwubot.media_capabilities import ASR, asr_available, asr_config
from buwubot.skill_plugins import ActivityPlugins, Manifest
from buwubot.store import Store

BASE = 'http://127.0.0.1:8765'
PROVIDER = {'kind': 'skill', 'id': 'provider', 'version': '>=1.0,<2'}
ACTIVITY = {'kind': 'activity', 'id': 'bridge'}
AUDIO = {'name': 'message.audio.send'}
CONTEXT = """import json, sys
request = json.load(sys.stdin)
context = request['context']
if 'command' in request:
    print(json.dumps({'handled': True, 'reply': json.dumps(context)}))
else:
    print(json.dumps({'state': 'succeeded', 'data': context}))
"""


def test_optional_media_bindings_follow_catalog_and_restart(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        registry = client.app.state.tools.capabilities
        assert not registry.providers('vision.understand') and not registry.providers('reply.stickers')
        assert client.get('/api/stickers').status_code == 404
        assert client.get('/api/sticker-categories').status_code == 404
        assert 'vision_model' not in client.get('/api/config').json()['settings']
        enable_media(client, 'stickers')
        installed = install(client, media_package('vision')).json()
        assert not installed['active'] and not registry.providers('vision.understand')
        assert installed['config'] == {'vision_model': '', 'vision_base_url': ''}
        assert installed['secret_fields_set'] == []
        assert registry.providers('reply.stickers')[0].provider == 'skill:stickers'
        assert toggle(client, 'vision').json()['active']
        assert registry.providers('vision.understand')[0].provider == 'skill:vision'
        assert not registry.providers('vision.understand', 2)
        changed = client.patch('/api/skill-plugins/vision/settings', json={
            'revision': 2, 'changes': {'vision_model': 'flash'}}).json()
        assert changed['active'] and registry.host_config('vision.understand')['vision_model'] == 'flash'
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        registry = client.app.state.tools.capabilities
        assert registry.host_config('vision.understand')['vision_model'] == 'flash'
        library = next(p for p in client.get('/api/skill-plugins').json()['items'] if p['id'] == 'stickers')
        assert library['optional_capabilities'][0]['available']
        assert not toggle(client, 'vision', 3, False).json()['active']
        assert registry.host_config('vision.understand') is None
        assert remove(client, 'vision', 4).status_code == 200
        library, = client.get('/api/skill-plugins').json()['items']
        assert library['active'] and not library['optional_capabilities'][0]['available']
        assert remove(client, 'stickers', 2).status_code == 200
        assert not registry.providers('reply.stickers') and client.get('/api/stickers').status_code == 404


def test_vision_legacy_manifest_and_gateway_safeguards(tmp_path):
    with ZipFile(io.BytesIO(media_package('vision'))) as archive:
        manifest = json.loads(archive.read('plugin.json'))
    fields = {field['name']: field for field in manifest['settings']}

    def package_with(settings):
        buf = io.BytesIO()
        with ZipFile(buf, 'w') as archive:
            archive.writestr('plugin.json', json.dumps(manifest | {'settings': settings}))
        return buf.getvalue()

    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        model, url, key = (fields[name] for name in ('vision_model', 'vision_base_url', 'vision_api_key'))
        assert install(client, package_with([model, url, key | {'secret': False}])).status_code == 422
        supplied = url | {'default': 'https://packaged.test/v1'}
        assert install(client, package_with([model, supplied, key])).status_code == 422
        assert install(client, package_with([model])).json()['config'] == {'vision_model': ''}
        assert toggle(client, 'vision').json()['active']
        saved = client.patch('/api/skill-plugins/vision/settings', json={
            'revision': 2, 'changes': {'vision_model': 'legacy'}})
        assert saved.json()['config'] == {'vision_model': 'legacy'}
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        config = client.app.state.tools.capabilities.host_config('vision.understand')
        assert config == {'vision_model': 'legacy'}


@pytest.mark.parametrize('field', ['asr_python', 'asr_model_dir'])
def test_asr_package_cannot_supply_runtime_paths(field):
    with ZipFile(io.BytesIO(media_package('asr'))) as archive:
        manifest = json.loads(archive.read('plugin.json'))
    setting = next(item for item in manifest['settings'] if item['name'] == field)
    setting['default'] = 'packaged-path'
    with pytest.raises(ValueError, match='speech runtime paths'):
        Manifest.model_validate(manifest)


async def test_video_receives_only_live_asr_paths(tmp_path):
    store, coordinator, tools, skills = setup(tmp_path)
    registry = tools.capabilities
    # Keep the actual video declarations, replacing network access with a context echo.
    path = Path(__file__).parents[1] / 'plugins/skills/bilibili_video/plugin.json'
    video = package(CONTEXT, **json.loads(path.read_bytes()))
    empty = {'asr_python': '', 'asr_model_dir': ''}
    paths = {'asr_python': str(tmp_path / '语音 环境/python.exe'),
             'asr_model_dir': str(tmp_path / 'models/tiny')}

    async def check(expected):
        assert asr_available(registry) is (expected is not None)
        assert asr_config(registry) == expected
        result = await tools.invoke('video_read', {'url': 'https://www.bilibili.com/video/BV1234567890/'})
        cap, = result['data']['optional_capabilities']
        assert (cap['name'], cap['version']) == (ASR, 1)
        assert cap['available'] is (expected is not None)
        if expected is None:
            assert 'config' not in cap and not cap['providers']
        else:
            assert cap['config'] == expected and cap['providers'] == ['skill:asr']
        consumer = next(item for item in skills.list() if item['id'] == 'bilibili_video')
        assert consumer['active'] and not consumer['blocked_by']
        assert all('config' not in cap for cap in consumer['optional_capabilities'])

    try:
        await coordinator.commit(lambda: skills.install(video))
        await coordinator.commit(lambda: skills.set_enabled('bilibili_video', True, expected_revision=1))
        await check(None)
        installed = await coordinator.commit(lambda: skills.install(media_package('asr')))
        assert not installed['active'] and installed['config'] == empty
        await check(None)
        await coordinator.commit(lambda: skills.set_enabled('asr', True, expected_revision=1))
        await check(empty)
        for field in paths:
            for invalid in (42, 'bad\x00path', 'bad\n', 'bad\tpath', 'bad\x7f'):
                with pytest.raises(ValueError):
                    await coordinator.commit(lambda field=field, invalid=invalid: skills.configure(
                        'asr', {field: invalid}, expected_revision=2))
        saved = await coordinator.commit(lambda: skills.configure(
            'asr', {k: f' {v} ' for k, v in paths.items()}, expected_revision=2))
        assert saved['config'] == paths
        skills.catalog.refresh()
        await check(paths)
        other = skill('other', optional_capabilities=[{'name': ASR, 'version': 2}])
        await coordinator.commit(lambda: skills.install(other))
        await coordinator.commit(lambda: skills.set_enabled('other', True, expected_revision=1))
        assert not (await tools.invoke('other_tool', {}))['data']['optional_capabilities']
        await coordinator.commit(lambda: skills.set_enabled('asr', False, expected_revision=3))
        await check(None)
        await coordinator.commit(lambda: skills.set_enabled('asr', True, expected_revision=4))
        await check(paths)
        await coordinator.commit(lambda: skills.configure('asr', empty, expected_revision=5))
        await check(empty)
        await coordinator.commit(lambda: skills.uninstall('asr', expected_revision=6))
        await check(None)
    finally:
        store.close()


def skill(pid, **changes):
    tool = {'name': pid + '_tool', 'description': 'test', 'input': {'type': 'object'}}
    return package(CONTEXT, id=pid, tools=[tool], **changes)


def activity(**changes):
    manifest = {'format_version': 1, 'kind': 'activity', 'id': 'bridge', 'name': 'Bridge',
                    'description': 'test', 'version': '1.0', 'channel_id': 'qq'} | changes
    buf = io.BytesIO()
    with ZipFile(buf, 'w') as archive:
        archive.writestr('plugin.json', json.dumps(manifest))
    return buf.getvalue()


def install(client, data, kind='skill'):
    return client.post(f'/api/{kind}-plugins/install', content=data,
                       headers={'Content-Type': 'application/zip'})


def toggle(client, pid, revision=1, enabled=True, kind='skill'):
    return client.patch(f'/api/{kind}-plugins/{pid}/enabled',
                        json={'revision': revision, 'enabled': enabled})


def remove(client, pid, revision, kind='skill'):
    return client.request('DELETE', f'/api/{kind}-plugins/{pid}?revision={revision}', json={})


def conflict(response):
    assert response.status_code == 409, response.text
    detail = response.json()['detail']
    assert detail['code'] and detail['message']
    return detail


def test_typed_dependencies_resolve_legacy_storage_keys(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        for kind, data in (
            ('skill', skill('legacy', kind='skill')),
            ('skill', skill('typed', kind='tool', requires=[{'kind': 'tool', 'id': 'legacy'}])),
            ('skill', skill('sense', kind='capability', requires=[{'kind': 'skill', 'id': 'typed'}],
                            provides=[{'name': 'test.read', 'handler': 'sense_tool'}])),
            ('activity', activity(requires=[{'kind': 'capability', 'id': 'sense'}])),
        ):
            item = install(client, data, kind).json()
            assert toggle(client, item['id'], kind=kind).json()['active']
        items = {p['key']: p for p in client.get('/api/plugins').json()['items']}
        expected = {'skill:legacy': 'tool', 'skill:typed': 'tool',
                    'skill:sense': 'capability', 'activity:bridge': 'activity'}
        assert {k: p['category'] for k, p in items.items()} == expected
        assert all(item['plugin_type'] == item['category'] for item in items.values())
        assert items['skill:sense']['required_by'] == ['activity:bridge']
        assert client.app.state.tools.capabilities.resolve('test.read') == 'sense_tool'
        assert all(t['name'] != 'sense_tool' for t in client.get('/api/tools').json()['items'])
        wrong = skill('wrong', requires=[{'kind': 'capability', 'id': 'legacy'}])
        assert conflict(install(client, wrong))['incompatible'][0]['key'] == 'skill:legacy'
        assert conflict(toggle(client, 'sense', 2, False))['dependents'] == ['activity:bridge']


async def test_hooks_isolate_events_errors_and_stale_results():
    hooks = HookRegistry()
    event = {'messages': ['hello']}
    assert await hooks.run('inbound.enrich', event) == []

    def broken(snapshot):
        snapshot['messages'].clear()
        raise RuntimeError('optional failure')

    async def enrich(snapshot):
        await asyncio.sleep(0)
        return {'caption': snapshot['messages'][0]}

    async def cancelled(_):
        raise asyncio.CancelledError

    hooks.register('inbound.enrich', broken, owner='broken')
    hooks.register('inbound.enrich', cancelled, owner='cancelled')
    hooks.register('inbound.enrich', lambda _: {'sync': True}, owner='sync')
    hooks.register('inbound.enrich', enrich, owner='async')
    assert await hooks.run('inbound.enrich', event) == [{'sync': True}, {'caption': 'hello'}]
    assert event == {'messages': ['hello']}
    hooks.unregister('sync')
    assert await hooks.run('reply.context', event) == []
    assert await hooks.run('inbound.enrich', event) == [{'caption': 'hello'}]

    started, release = asyncio.Event(), asyncio.Event()

    async def slow(_):
        started.set()
        await release.wait()
        return {'text': 'stale'}

    hooks.register('reply.finalize', slow, owner='reload')
    pending = asyncio.create_task(hooks.run('reply.finalize', {}))
    await asyncio.wait_for(started.wait(), 1)
    hooks.register('reply.finalize', lambda _: {'text': 'new'}, owner='reload')
    release.set()
    assert await pending == []
    assert await hooks.run('reply.finalize', {}) == [{'text': 'new'}]


async def test_capability_package_hook_lifecycle(tmp_path):
    store, coordinator, tools, skills = setup(tmp_path)
    script = """import json, sys
request = json.load(sys.stdin)
print(json.dumps({'text': request['config']['prefix'] + request['arguments']['text'],
                  'handler': request['handler'], 'hook': request['hook']}))
"""
    data = package(script, kind='capability', hooks={'reply.finalize': 'decorate'}, tools=[])
    hooks = skills.catalog.hooks
    assert hooks is tools.capabilities.hooks

    async def run():
        return await hooks.run('reply.finalize', {'text': '!', 'group_id': '123'})

    try:
        await coordinator.commit(lambda: skills.install(data))
        assert await run() == []
        await coordinator.commit(lambda: skills.set_enabled('sample', True, expected_revision=1))
        skills.catalog.refresh()
        assert await run() == [{'text': '完成!', 'handler': 'decorate', 'hook': 'reply.finalize'}]
        await coordinator.commit(lambda: skills.configure('sample', {'prefix': 'new'}, expected_revision=2))
        assert await run() == [{'text': 'new!', 'handler': 'decorate', 'hook': 'reply.finalize'}]
        await coordinator.commit(lambda: skills.set_enabled('sample', False, expected_revision=3))
        assert await run() == []
        await coordinator.commit(lambda: skills.set_enabled('sample', True, expected_revision=4))
        assert len(await run()) == 1
        await coordinator.commit(lambda: skills.uninstall('sample', expected_revision=5))
        assert await run() == []
    finally:
        store.close()


def test_hard_dependencies_and_structured_conflicts(tmp_path):
    child = skill('child', requires=[PROVIDER])
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        missing = conflict(install(client, child))['missing']
        assert missing[0]['key'] == 'skill:provider'
        assert install(client, skill('provider', version='legacy')).status_code == 200
        mismatch = conflict(install(client, child))['incompatible']
        assert mismatch[0]['installed_version'] == 'legacy'
        assert remove(client, 'provider', 1).status_code == 200
        assert install(client, skill('provider', version='1.10.0')).status_code == 200
        item = install(client, child).json()
        assert not item['enabled'] and not item['can_enable']
        assert conflict(toggle(client, 'child'))['blocked_by'][0]['reason'] == 'disabled'
        assert toggle(client, 'provider').json()['active']
        assert toggle(client, 'child').json()['active']
        items = {i['id']: i for i in client.get('/api/skill-plugins').json()['items']}
        assert items['provider']['required_by'] == ['skill:child']
        assert not items['provider']['can_disable'] and not items['provider']['can_uninstall']
        assert conflict(toggle(client, 'provider', 2, False))['dependents'] == ['skill:child']
        assert not toggle(client, 'child', 2, False).json()['active']
        assert not toggle(client, 'provider', 2, False).json()['active']
        assert conflict(remove(client, 'provider', 3))['dependents'] == ['skill:child']
        assert remove(client, 'child', 3).status_code == 200
        assert remove(client, 'provider', 3).status_code == 200


def test_activity_alias_guard_and_atomic_config(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        assert install(client, skill('provider')).status_code == 200
        assert install(client, activity(requires=[PROVIDER]), 'activity').status_code == 200
        assert install(client, skill('child', requires=[ACTIVITY])).status_code == 200
        item, = client.get('/api/activity-plugins').json()['items']
        assert item['id'] == 'bridge' and item['channel_id'] == item['page_id'] == 'qq'
        assert item['key'] == 'activity:bridge' and not item['can_enable']

        def check_guards(enabled, field, expected):
            before = client.get('/api/config').json()
            row, = client.get('/api/activity-plugins').json()['items']
            blocked = conflict(toggle(client, 'bridge', row['revision'], enabled, 'activity'))
            assert blocked[field] == expected
            for path in ('/api/config', '/api/plugins/qq/settings', '/api/plugins/bridge/settings'):
                response = client.patch(path, json={'revision': before['revision'],
                    'changes': {'qq_enabled': enabled, 'group_id': '123'}})
                assert conflict(response)[field] == expected
                assert client.get('/api/config').json() == before
                assert client.get('/api/activity-plugins').json()['items'] == [row]

        check_guards(True, 'blocked_by', item['blocked_by'])
        assert toggle(client, 'provider').json()['active']
        assert toggle(client, 'bridge', kind='activity').json()['active']
        assert client.get('/api/config').json()['settings']['qq_enabled']
        assert toggle(client, 'child').json()['active']
        check_guards(False, 'dependents', ['skill:child'])
        assert conflict(toggle(client, 'provider', 2, False))['dependents'] == ['activity:bridge']
        catalog = {i['key']: i for i in client.get('/api/plugins').json()['items']}
        assert catalog['activity:bridge']['required_by'] == ['skill:child']
        assert catalog['skill:child']['active']
        assert not toggle(client, 'child', 2, False).json()['active']
        assert conflict(remove(client, 'bridge', 2, 'activity'))['dependents'] == ['skill:child']
        assert remove(client, 'child', 3).status_code == 200
        revision = client.get('/api/config').json()['revision']
        result = client.patch('/api/plugins/bridge/settings',
                              json={'revision': revision, 'changes': {'qq_enabled': False}})
        assert result.status_code == 200
        item, = client.get('/api/activity-plugins').json()['items']
        assert not item['enabled'] and item['revision'] == 3
        assert toggle(client, 'qq', 3, kind='activity').json()['active']
        assert remove(client, 'bridge', 4, 'activity').status_code == 200
        assert client.get('/api/activity-plugins').json()['items'] == []
        # An old enabled setting by itself must not activate a fresh install.
        reinstalled = install(client, activity(), 'activity').json()
        assert not reinstalled['enabled'] and not reinstalled['active']


def test_startup_dependency_order_and_repair(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        for pid, data, kind in [('provider', skill('provider'), 'skill'),
                                ('bridge', activity(requires=[PROVIDER]), 'activity'),
                                ('child', skill('child', requires=[ACTIVITY]), 'skill')]:
            assert install(client, data, kind).status_code == 200
            assert toggle(client, pid, kind=kind).json()['active']
        store = client.app.state.store
        digest = store.rows("SELECT digest FROM skill_plugins WHERE id='provider'")[0][0]
    entry = tmp_path / 'skills' / 'objects' / digest / 'main.py'
    entry.unlink()
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        items = {i['id']: i for i in client.get('/api/plugins').json()['items']}
        for pid in ('provider', 'bridge', 'child'):
            assert items[pid]['enabled'] and not items[pid]['active'] and items[pid]['blocked_by']
        assert items['bridge']['blocked_by'][0]['reason'] == 'broken'
        assert 'child_tool' not in client.app.state.tools.handlers
        assert conflict(toggle(client, 'child', 2))['blocked_by'][0]['key'] == 'activity:bridge'
        queue = client.app.state.coordinator.queue
        jid = queue.enqueue('tool', {'tool_name': 'child_tool'}, dedupe_key='recovery',
                            priority=1, source_time=1)
        queue.defer(jid, '工具处理器未加载，请检查配置', now=1, needs_attention=True)
    entry.write_text(CONTEXT, encoding='utf-8')
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        items = client.get('/api/plugins').json()['items']
        assert all(i['active'] and i['revision'] == 2 and not i['blocked_by'] for i in items)
        assert list(client.app.state.tools.handlers) == ['provider_tool', 'child_tool']
        assert client.app.state.coordinator.queue.get(jid)['state'] == 'pending'


def test_missing_db_dependency_and_cycle_rejected_before_install(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        assert install(client, skill('provider')).status_code == 200
        assert toggle(client, 'provider').json()['active']
    # Simulate an imported DB with a reference to a missing activity.
    store = Store(tmp_path / 'bot.db')
    try:
        with store.transaction() as db:
            db.execute("UPDATE skill_plugins SET manifest=json_set(manifest,'$.requires',json(?))",
                       (json.dumps([ACTIVITY]),))
    finally:
        store.close()
    with TestClient(create_app(tmp_path, run_bot=False), base_url=BASE) as client:
        item, = client.get('/api/skill-plugins').json()['items']
        assert item['enabled'] and not item['active']
        assert item['blocked_by'][0]['reason'] == 'missing'
        detail = conflict(install(client, activity(requires=[PROVIDER]), 'activity'))
        assert set(detail['cycle']) == {'skill:provider', 'activity:bridge'}
        assert client.get('/api/activity-plugins').json()['items'] == []
        assert not list((tmp_path / 'activities' / 'objects').iterdir())
        assert install(client, activity(), 'activity').status_code == 200
        assert toggle(client, 'bridge', kind='activity').json()['active']
        assert client.get('/api/skill-plugins').json()['items'][0]['active']


@pytest.mark.parametrize('provider_first', [True, False])
async def test_optional_integrations_update_without_restarting_consumer(tmp_path, provider_first):
    store, coordinator, tools, skills = setup(tmp_path)
    activities = ActivityPlugins(store, tmp_path / 'activities')
    consumer = skill('consumer', optional_requires=[PROVIDER, ACTIVITY | {'version': '>=2'}],
        optional_capabilities=[AUDIO, {'name': 'audio.synthesize'}, AUDIO | {'version': 2}],
        commands=[{'name': 'speak', 'prefixes': ['.s'], 'description': 'speak'}])
    provider = skill('provider', provides=[{'name': 'audio.synthesize', 'handler': 'provider_tool'}])
    empty = {'optional_requires': [], 'optional_capabilities': []}

    async def enable(pid, data):
        await coordinator.commit(lambda: skills.install(data))
        await coordinator.commit(lambda: skills.set_enabled(pid, True, expected_revision=1))

    async def context(key='123'):
        return (await tools.invoke('consumer_tool', {}, destination=key))['data']

    try:
        if provider_first:
            await enable('provider', provider)
        await enable('consumer', consumer)
        if not provider_first:
            assert await context() == empty
            await enable('provider', provider)
        await coordinator.commit(lambda: activities.install(activity(provides=[AUDIO]), known_channels={'qq'}))
        assert len((await context())['optional_capabilities']) == 1
        await coordinator.commit(lambda: activities.set_enabled('bridge', True, expected_revision=1))
        live = await context()
        assert [ref['key'] for ref in live['optional_requires']] == ['skill:provider']
        assert [c['providers'] for c in live['optional_capabilities']] == [
            ['activity:bridge'], ['skill:provider']]
        assert live['optional_capabilities'][1]['handlers'] == {'skill:provider': 'provider_tool'}
        assert (await context(WEB_CHAT))['optional_capabilities'] == live['optional_capabilities'][1:]
        command = await skills.run_command(skills.match_command('.s'), text='.s', group_id='123')
        assert json.loads(command['reply']) == live
        await coordinator.commit(lambda: activities.uninstall('qq', expected_revision=2))
        await coordinator.commit(lambda: skills.set_enabled('provider', False, expected_revision=2))
        assert await context() == empty
        await coordinator.commit(lambda: skills.uninstall('provider', expected_revision=3))
        item, = skills.list()
        assert item['active'] and not item['optional_requires'][0]['available']
        assert not any(c['available'] for c in item['optional_capabilities'])
        assert await context() == empty
    finally:
        store.close()
