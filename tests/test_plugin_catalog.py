"""Cross-kind lifecycle and live capability regression tests."""

import io
import json
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from test_skill_plugins import package, setup

from buwubot.app import create_app
from buwubot.config import WEB_CHAT
from buwubot.skill_plugins import ActivityPlugins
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
