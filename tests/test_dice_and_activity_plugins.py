import asyncio
import hashlib
import importlib.util
import json
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from test_engine import build

from buwubot.app import create_app
from buwubot.config import WEB_CHAT, Settings
from buwubot.conversations import ConversationRef, MessageArchive
from buwubot.qq import QQAdapter
from buwubot.skill_plugins import SkillPlugins
from buwubot.store import Store

ROOT = Path(__file__).resolve().parents[1]


def _load_packager():
    spec = importlib.util.spec_from_file_location('package_skills', ROOT / 'scripts/package_skills.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_dice_module():
    spec = importlib.util.spec_from_file_location('dice_plugin', ROOT / 'plugins/skills/dice/main.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_large_roll_keeps_every_round_total(monkeypatch):
    dice = _load_dice_module()
    monkeypatch.setattr(dice.RNG, 'randint', lambda low, high: 3)
    reply = dice.handle_command({'prefix': '.r', 'args_text': '10#100d6'})['reply']
    assert len(reply) <= 1900 and '10#100d6' in reply
    assert reply.splitlines()[1:] == [f'第{i}次：300' for i in range(1, 11)]
    assert '[3, 3]' in dice.handle_command({'prefix': '.r', 'args_text': '2d6'})['reply']


def test_dice_commands_and_tool_outputs():
    dice = _load_dice_module()
    res = dice.handle_command({'prefix': '.r', 'args_text': '3d6+2 力量'})
    assert res['handled'] and '掷骰（力量）3d6+2' in res['reply']

    res_rd = dice.handle_command({'prefix': '.rd', 'args_text': '20'})
    assert res_rd['handled'] and '1d20 =' in res_rd['reply']

    res_multi = dice.handle_command({'prefix': '.r', 'args_text': '3#1d20'})
    assert res_multi['handled'] and '第3次' in res_multi['reply']

    res_ra = dice.handle_command({'prefix': '.ra', 'args_text': '侦查 60'})
    assert res_ra['handled'] and '侦查检定 1d100 =' in res_ra['reply'] and '/60（' in res_ra['reply']

    res_rh = dice.handle_command({'prefix': '.rh', 'args_text': '1d100', 'sender_name': '测试员', 'is_group': True})
    assert res_rh['handled'] and '暗骰' in res_rh['reply'] and '1d100 =' in res_rh['private_reply']

    tool_res = dice.handle_tool({'arguments': {'expression': '4d6k3', 'reason': '属性'}})
    assert tool_res['state'] == 'succeeded' and '4d6k3' in tool_res['message']

    check_res = dice.handle_tool({'arguments': {'target': 50, 'reason': '闪避'}})
    assert check_res['state'] == 'succeeded' and '闪避检定' in check_res['message']


async def test_dice_direct_reply_live_only_and_skips_offline_or_backfill(tmp_path):
    packager = _load_packager()
    dice_zip = next(p for p in packager.package_skills(ROOT, tmp_path / 'dist') if p.name.startswith('dice-'))
    now = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    plugins = SkillPlugins(store, engine.tools, tmp_path / 'skills', media=engine.media)
    engine.skill_plugins = plugins
    try:
        installed = await engine.coordinator.commit(lambda: plugins.install(dice_zip.read_bytes()))
        await engine.coordinator.commit(
            lambda: plugins.set_enabled('dice', True, expected_revision=installed['revision'])
        )
        # Non-matching English extension should not trigger
        assert plugins.match_command('.readme 1d100') is None
        assert plugins.match_command('.r 1d100') is not None
        assert plugins.match_command('。rd') is not None

        # 1. Historical backfill message must NOT direct-reply and must NOT enqueue scan
        engine.ingest({
            'post_type': 'message', 'message_type': 'group', 'group_id': 123,
            'self_id': 11, 'user_id': 22, 'message_id': 10, 'time': now.timestamp() - 10,
            'message': [{'type': 'text', 'data': {'text': '.r 1d100'}}],
        }, historical=True)
        await asyncio.sleep(0.05)
        assert not qq.sent
        engine._enqueue_conversation('123')
        assert not store.rows("SELECT id FROM jobs WHERE kind='scan'")

        # 2. Disconnected live message must NOT reply or enqueue retry
        qq.connected = False
        engine.ingest({
            'post_type': 'message', 'message_type': 'group', 'group_id': 123,
            'self_id': 11, 'user_id': 22, 'message_id': 11, 'time': now.timestamp(),
            'message': [{'type': 'text', 'data': {'text': '.r 1d20'}}],
        })
        await asyncio.sleep(0.05)
        assert not qq.sent
        assert not store.rows("SELECT id FROM jobs WHERE kind='scan'")

        # 3. Connected live message replies immediately without creating a scan job
        qq.connected = True
        engine.ingest({
            'post_type': 'message', 'message_type': 'group', 'group_id': 123,
            'self_id': 11, 'user_id': 22, 'message_id': 12, 'time': now.timestamp(),
            'message': [{'type': 'text', 'data': {'text': '.r 1d100 运气'}}],
        })
        if engine._direct_command_tasks:
            await asyncio.gather(*list(engine._direct_command_tasks))
        assert len(qq.sent) == 1
        assert '🎲 掷骰（运气）1d100 =' in qq.sent[0][1][0]['data']['text']
        engine._enqueue_conversation('123')
        assert not store.rows("SELECT id FROM jobs WHERE kind='scan'")
    finally:
        await engine.close()
        store.close()


def test_activity_plugin_install_toggle_and_uninstall_lifecycle(tmp_path):
    packager = _load_packager()
    qq_zip = next(p for p in packager.package_activities(ROOT, tmp_path / 'dist') if p.name.startswith('qq-'))
    dice_zip = next(p for p in packager.package_skills(ROOT, tmp_path / 'dist') if p.name.startswith('dice-'))
    with TestClient(create_app(tmp_path, run_bot=False), base_url='http://127.0.0.1:8765') as client:
        # Fresh install: no activity plugins installed yet
        assert client.get('/api/activity-plugins').json()['items'] == []
        qq_item = client.get('/api/plugins').json()['items'][0]
        assert qq_item['id'] == 'qq' and not qq_item['installed']
        dice = client.post('/api/skill-plugins/install', content=dice_zip.read_bytes(),
                           headers={'Content-Type': 'application/zip'}).json()
        assert dice['plugin_type'] == dice['category'] == 'tool'
        assert client.patch('/api/skill-plugins/dice/enabled',
                            json={'revision': 1, 'enabled': True}).json()['active']

        def private_send():
            item, = client.get('/api/skill-plugins').json()['items']
            cap, = item['optional_capabilities']
            assert cap['name'] == 'message.private.send' and cap['version'] == 1
            assert item['active'] and cap['available'] == bool(cap['providers'])
            return cap['providers']

        assert private_send() == []

        # Install QQ activity plugin
        resp = client.post('/api/activity-plugins/install', content=qq_zip.read_bytes(),
                           headers={'Content-Type': 'application/zip'})
        assert resp.status_code == 200
        installed = resp.json()
        assert installed['id'] == 'qq' and installed['revision'] == 1
        assert private_send() == []

        # Now visible in /api/activity-plugins and installed=True in /api/plugins
        listed = client.get('/api/activity-plugins').json()['items']
        assert len(listed) == 1 and listed[0]['id'] == 'qq' and listed[0]['installed']
        assert client.get('/api/plugins').json()['items'][0]['installed']

        # Toggle enabled
        toggled = client.patch('/api/activity-plugins/qq/enabled',
                               json={'revision': 1, 'enabled': True})
        assert toggled.status_code == 200 and toggled.json()['enabled']
        assert private_send() == ['activity:qq']

        # Uninstall
        removed = client.request('DELETE', '/api/activity-plugins/qq?revision=1', json={})
        assert removed.status_code == 409 and toggled.json()['revision'] == 2
        removed = client.request('DELETE', '/api/activity-plugins/qq?revision=2', json={})
        assert removed.status_code == 200
        assert client.get('/api/activity-plugins').json()['items'] == []
        assert not client.get('/api/plugins').json()['items'][0]['installed']
        assert private_send() == []


def test_legacy_qq_database_reopens_with_installed_activity(tmp_path):
    # Keep the runtime paused so the real adapter never contacts an external service.
    cfg = Settings(qq_enabled=True, qq_provider="snowluma", qq_url="http://127.0.0.1:9000",
                   qq_ws_url="ws://127.0.0.1:9001", group_id="123", private_ids=["22"],
                   self_id="11", persona="助手", workbuddy_key="fixture", runtime_enabled=False)
    store = Store(tmp_path / "bot.db")
    try:
        revision = store.save_settings(cfg, store.settings()[1])
        archive = MessageArchive(store)
        for kind, mid in (("group", 1), ("private", 2)):
            archive.accept({"post_type": "message", "message_type": kind, "group_id": 123,
                            "user_id": 22, "message_id": mid, "time": 100,
                            "message": [{"type": "text", "data": {"text": kind}}]}, cfg)
    finally:
        store.close()

    url = "http://127.0.0.1"
    source = ROOT / "plugins/activities/qq"
    legacy = json.loads((source / "plugin.json").read_text(encoding="utf-8"))
    legacy.pop("provides")
    assert legacy["version"] == "1.0.0"
    package = tmp_path / "qq-1.0.0.zip"
    with ZipFile(package, "w") as bundle:
        bundle.writestr("plugin.json", json.dumps(legacy, ensure_ascii=False))
        bundle.write(source / "README.md", "README.md")
    # Reproduce the pre-catalog schema with QQ already installed.
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    with ZipFile(package) as bundle:
        bundle.extractall(tmp_path / "activities" / "objects" / digest)
        manifest = bundle.read("plugin.json").decode()
    store = Store(tmp_path / "bot.db")
    try:
        with store.transaction() as db:
            db.execute("CREATE TABLE activity_plugins(id TEXT PRIMARY KEY, manifest TEXT NOT NULL, "
                       "digest TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1)")
            db.execute("INSERT INTO activity_plugins VALUES('qq',?,?,7)", (manifest, digest))
    finally:
        store.close()

    with TestClient(create_app(tmp_path), base_url=url) as client:
        bot = client.app.state.bot
        saved, current = bot.store.settings()
        assert saved.storage() == cfg.storage() and current == revision
        assert saved.core_ready and saved.ready
        assert saved.conversation_keys == ["123", "private:22"]
        assert isinstance(bot.qq, QQAdapter) and bot.qq is bot.coordinator.qq
        item = client.get("/api/activity-plugins").json()["items"][0]
        assert item["enabled"] and item["active"] and item["revision"] == 7
        expected = {"message.private.send", "message.forward.read"}
        assert {c["name"] for c in item["provides"]} == expected
        for name in expected:
            bindings = bot.tools.capabilities.providers(name, destination="123")
            assert [binding.provider for binding in bindings] == ["activity:qq"]
            assert not bot.tools.capabilities.providers(name, destination=WEB_CHAT)
        row = bot.store.rows("SELECT manifest,digest FROM activity_plugins WHERE id='qq'")[0]
        assert row["manifest"] == manifest and row["digest"] == digest
        assert {spec["name"] for spec in bot._chat_tools("123")} == {"qq_operation", "search_chat_history"}
        catalog = client.get("/api/plugins").json()["available_tools"]
        assert catalog == client.get("/api/tools").json()["items"] == bot._chat_tools("123")
        assert [spec["name"] for spec in bot._chat_tools(WEB_CHAT)] == ["search_chat_history"]
        for key, mid in (("group:123", "123:id:1"), ("private:22", "private:22:id:2")):
            ref = ConversationRef.from_key(key)
            assert bot.channels.resolve(ref) is bot.qq
            assert bot.memory.archive.get(mid).group_id == ref.storage_key
            records = client.get("/api/messages", params={"conversation_id": key}).json()
            assert [item["id"] for item in records["items"]] == [mid]
        assert client.get("/api/chat/messages").json() == {"items": [], "can_send": False}
