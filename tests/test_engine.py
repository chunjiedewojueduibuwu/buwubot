import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from media_plugins import bind_media

from buwubot.channels import ChannelError, SendUncertain
from buwubot.config import WEB_CHAT, Settings
from buwubot.conversations import Message
from buwubot.coordinator import Coordinator, JobQueue
from buwubot.engine import BotEngine
from buwubot.memory import MemoryService
from buwubot.models import Completion
from buwubot.qq import MessageArchive
from buwubot.stickers import MediaStore, StickerService
from buwubot.store import Store
from buwubot.tools import ToolRegistry


class QQFixture:
    capabilities = frozenset({"standalone_video"})

    def __init__(self):
        self.connected = True
        self.sent = []

    async def send(self, group_id, segments, reply_id=None):
        self.sent.append((group_id, segments, reply_id))
        return "ack-1"

    async def history(self, *args, **kwargs):
        return []

    async def close(self):
        pass


class ModelsFixture:
    def __init__(self):
        self.calls = []

    async def call(self, role, payload, **kwargs):
        self.calls.append(role)
        if role == "planning":
            data = {"replies": [{"source_message_ids": ["123:id:1"],
                                  "reply_source_id": "123:id:1", "reason": "被叫到"}]}
        elif role == "chat":
            data = {"text": "你好呀", "sticker_id": None, "tool": None}
        elif role in {"auxiliary", "memory"}:
            data = {"memories": []}
        else:
            data = {"terms": [], "ids": []}
        return Completion("fixture", "cn:deepseek-v4.1-flash", data)

    async def close(self):
        pass


async def test_memory_worker_alternates_fresh_batches_and_replays(tmp_path):
    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)

    def enqueue(mid, *, replay=False):
        jid = engine.queue.enqueue(
            'memory', {'group_id': '123', 'messages': [{'id': str(mid), 'time': mid}]},
            dedupe_key=f'memory:{mid}', priority=2, source_time=mid,
        )
        if replay:
            with store.transaction() as db:
                db.execute('UPDATE jobs SET attempts=1 WHERE id=?', (jid,))
        return jid

    older, later = enqueue(1, replay=True), enqueue(2, replay=True)
    first, merged, second = enqueue(3), enqueue(4), enqueue(1000)
    processed = []

    async def process(job):
        processed.append(job['id'])
        engine.queue.finish(job['id'])
        if len(processed) == 4:
            engine._stopping = True

    engine.process = process
    try:
        await engine._worker(['memory'])
        assert processed == [first, older, second, later]
        assert engine.queue.get(merged)['payload']['merged_into'] == first
    finally:
        store.close()


async def test_v2_memory_worker_extracts_once_per_batch_with_feelings_enabled(tmp_path):
    import asyncio
    import json

    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    store.set_state('memory_schema_version', 2)
    calls = []
    ids = []
    for index in (1, 2):
        message = engine.ingest({'post_type': 'message', 'message_type': 'group',
                                 'group_id': 123, 'user_id': 22, 'self_id': 11,
                                 'message_id': index, 'time': now.timestamp(),
                                 'message': [{'type': 'text', 'data': {'text': str(index)}}]})
        ids.append(engine.queue.enqueue('memory', {'group_id': '123', 'messages': [vars(message)]},
                                        dedupe_key=f'test-memory:{index}', priority=2, source_time=index))

    async def call(role, payload, **kwargs):
        text = json.loads(payload[-1]['content'])['messages'][0]['text']
        calls.append((role, text))
        assert json.loads(payload[-1]['content'])['allow_feeling_proposals'] is True
        if (role, text) == ('memory', '2'):
            assert engine.queue.get(ids[0])['state'] == 'succeeded'
            engine._stopping = True
        return Completion('', engine.settings.primary_model, {'memories': []})

    models.call = call
    try:
        await asyncio.wait_for(engine._worker(['memory']), 2)
        assert calls == [('memory', '1'), ('memory', '2')]
        assert all(engine.queue.get(jid)['state'] == 'succeeded' for jid in ids)
    finally:
        store.close()


async def test_gateway_recovery_reuses_verified_lanes_until_they_fail(tmp_path, monkeypatch):
    import buwubot.engine as runtime

    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    calls, batches = [], []
    models.states = {lane: {'status':'available', 'failure_epoch':0}
                     for lane in ('primary', 'auxiliary', 'vision')}

    async def probe(role, *_args, **_kwargs):
        calls.append(role)
        return Completion('', 'fixture', {'ok':True})

    async def advance(_seconds):
        if len(batches) == 2:
            # A later ordinary request can succeed again before recovery polls.
            models.states['primary']['failure_epoch'] += 1
        if len(batches) == 3:
            engine._stopping = True

    models.call = probe
    monkeypatch.setattr(engine.queue, 'parked_gateway_kinds', lambda: {'memory'})
    monkeypatch.setattr(engine.queue, 'recover_gateway_jobs', lambda _now, **ready: batches.append(ready))
    monkeypatch.setattr(runtime.asyncio, 'sleep', advance)
    try:
        await engine._recover_gateway_jobs()
        assert calls == ['health', 'auxiliary', 'health']
        assert batches == [{'primary':True, 'auxiliary':True, 'vision':False}] * 3
    finally:
        store.close()


async def test_live_events_during_history_and_delayed_history_without_reconnect(tmp_path):
    import asyncio

    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    started, live, repeated = asyncio.Event(), asyncio.Event(), asyncio.Event()

    def record(n):
        return {"post_type": 'message', "message_type": 'group', "group_id": 123, "self_id": 11,
                    "user_id": 22, "message_id": n, "history_cursor": str(n), "time": now.timestamp()-300+n, "message": []}

    async def login():
        return {'user_id': 11}

    async def members(group):
        return []

    async def events():
        await started.wait()
        yield record(201)
        live.set()
        await asyncio.Event().wait()

    async def history(group, *, before=None):
        if group != '123':
            return []
        if not started.is_set():
            started.set()
            await live.wait()
            return [record(1)]
        if before is None:
            return [record(n) for n in range(102, 202)]
        repeated.set()
        return [record(n) for n in range(2, 102)] if before == '102' else [record(1)]

    qq.login_info, qq.members, qq.events, qq.history = login, members, events, history
    engine.history_poll_seconds = 0.01
    reader = asyncio.create_task(engine._receive())
    try:
        await asyncio.wait_for(live.wait(), 2)
        assert engine._qq_verified_adapter is qq
        assert engine.coordinator.send_allowed("123")
        engine.coordinator.qq = QQFixture()
        assert not engine.coordinator.send_allowed("123")
        engine.coordinator.qq = qq
        assert engine.memory.archive.get('123:id:201')
        await asyncio.wait_for(repeated.wait(), 2)
        assert len(store.rows('SELECT id FROM messages')) == 201
        assert not reader.done()
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        assert engine._qq_verified_adapter is None
        assert not engine.coordinator.send_allowed("123")
        store.close()


async def test_backfill_uses_plugin_history_cursor_instead_of_assuming_sequence(tmp_path):
    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    calls = []
    def message(n):
        return {'message_id': -n, 'message_seq': n + 10000, 'history_cursor': str(-n),
            'time': now.timestamp() - 300 + n, 'user_id': 22, 'group_id': 123,
            'sender': {'nickname': 'fixture'}, 'message': [{'type': 'text', 'data': {'text': 'hello'}}]}
    async def history(group_id, *, before=None):
        calls.append(before)
        if before is None:
            return [message(n) for n in range(100, 200)]
        assert before == '-100'
        return [message(99)]
    qq.history = history
    from buwubot.conversations import ConversationRef
    try:
        await engine._backfill_conversation(ConversationRef('group', '123'))
        assert calls == [None, '-100']
        assert len(store.rows('SELECT id FROM messages')) == 101
    finally:
        store.close()


def build(tmp_path, clock, *, capabilities=('vision', 'stickers')):
    store = Store(tmp_path / "bot.db")
    cfg = Settings(runtime_enabled=True, qq_enabled=True, group_id="123", self_id="11", persona="友善群友", workbuddy_key="fixture")
    _, revision = store.settings()
    store.save_settings(cfg, revision)
    qq = QQFixture()
    coordinator = Coordinator(store, qq, cfg)
    memory = MemoryService(store, cfg)
    media = MediaStore(store, tmp_path / "media")
    stickers = StickerService(store, cfg, media)
    models = ModelsFixture()
    tools = ToolRegistry()
    if capabilities:
        bind_media(tools.capabilities, *capabilities)
    engine = BotEngine(store, coordinator, memory, media, stickers, tools, tmp_path,
                       clock=clock, boot_time=datetime(2026, 10, 21, 6, tzinfo=ZoneInfo("Asia/Shanghai")))
    engine.qq, engine.models = qq, models
    memory.models = models
    return store, engine, qq, models


async def test_chat_hooks_enrich_context_and_finalize_only_valid_text(tmp_path):
    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, models = build(tmp_path, lambda: now)
    captured = []
    original = models.call

    async def call(role, payload, **kwargs):
        if role == "chat":
            captured.append(json.loads(payload[-1]["content"][0]["text"]))
        return await original(role, payload, **kwargs)

    models.call = call
    engine.hooks.register("inbound.enrich", lambda e: {"seen": e["messages"][0]["text"]}, owner="in")
    engine.hooks.register("reply.context", lambda e: {"hint": e["inbound_enrichments"][0]["seen"]}, owner="ctx")
    engine.hooks.register("reply.finalize", lambda e: {"text": e["text"] + "!"}, owner="out")
    engine.hooks.register("reply.finalize", lambda _: {"text": "x" * 6001}, owner="oversized")
    try:
        with store.transaction():
            engine.submit_local("hello")
        job = engine.queue.claim(now.timestamp(), kinds=["reply"])
        await engine.process(job)
        context, = captured
        assert context["inbound_enrichments"] == [{"seen": "hello"}]
        assert context["plugin_context"] == [{"hint": "hello"}]
        assert engine.queue.get(job["id"])["payload"]["segments"] == [
            {"type": "text", "data": {"text": "你好呀!"}}]
    finally:
        await engine.close()
        store.close()


@pytest.mark.parametrize("disabled", [False, True])
async def test_offline_uncertain_send_does_not_block_idle_work_after_restart(tmp_path, disabled):
    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    try:
        jid = engine.queue.enqueue("reply", {"group_id": "123", "persona_hash": engine.draft_fingerprint()},
                                   dedupe_key="ambiguous", priority=0, source_time=1)
        qq.send = AsyncMock(side_effect=SendUncertain("interrupted"))
        await engine.coordinator.send(jid, [{"type": "text", "data": {"text": "hello"}}], now=now.timestamp())
        assert engine.queue.get(jid)["state"] == "running"
        assert not engine.consolidation_allowed()
    finally:
        await engine.close()
        store.close()

    store, engine, qq, _ = build(tmp_path, lambda: now, capabilities=())
    try:
        qq.connected = disabled
        engine.settings.qq_enabled = not disabled
        engine.settings.learning_enabled = True
        engine.tools.handlers["video_read"] = AsyncMock()
        await engine.coordinator.recover()
        assert not engine.learning_allowed() and engine.consolidation_allowed()
        engine.activity_plugins = SimpleNamespace(is_active=lambda name: name in {"learning", "qq"})
        assert engine.learning_allowed()
        assert store.rows("SELECT status FROM outgoing WHERE job_id=?", (jid,))[0][0] == "uncertain"
        assert engine.queue.get(jid)["state"] == "running"

        qq.connected = engine.settings.qq_enabled = True
        assert not engine.consolidation_allowed()
        await engine.coordinator.recover()
        assert engine.queue.get(jid)["state"] == "skipped_uncertain"
        assert not qq.sent
    finally:
        await engine.close()
        store.close()


async def test_text_destination_filters_declared_and_legacy_media_tools(tmp_path):
    from test_skill_plugins import package

    from buwubot.skill_plugins import SkillPlugins

    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    qq.capabilities = {"images", "videos"}
    skills = SkillPlugins(store, engine.tools, tmp_path / "skills")
    spec = {"description": "test", "input": {"type": "object"}}
    media = ["generate_image", "generate_video", "render_chart"]
    data = package(tools=[spec | {"name": "generate_image"}, spec | {"name": "generate_video"},
                          spec | {"name": "render_chart", "required_delivery": "images"},
                          spec | {"name": "read_text"}])
    try:
        await engine.coordinator.commit(lambda: skills.install(data))
        await engine.coordinator.commit(lambda: skills.set_enabled("sample", True, expected_revision=1))
        assert {t["name"] for t in engine._chat_tools(WEB_CHAT)} == {"read_text", "search_chat_history"}
        assert set(media) <= {t["name"] for t in engine._chat_tools("123")}
        for name in media:
            result = await engine.tools.invoke(name, {}, destination=WEB_CHAT)
            assert result["state"] == "unavailable"
        jid = engine.queue.enqueue("tool", {"group_id": WEB_CHAT, "tool_name": "generate_image"},
                                   dedupe_key="queued-media", priority=0, source_time=1)
        await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)["state"] == "needs_attention"
        assert not (tmp_path / "skills/data/sample/invoked").exists()
    finally:
        await engine.close()
        store.close()


async def test_disconnected_qq_does_not_block_local_replies(tmp_path):
    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, models = build(tmp_path, lambda: now)
    qq.connected = False
    queue = engine.queue
    blocked = queue.enqueue("reply", {"group_id": "123", "messages": []},
                            dedupe_key="offline", priority=0, source_time=1)
    try:
        assert engine.consolidation_allowed()
        assert engine.local_chat_allowed() and not engine.coordinator.send_allowed("123")
        assert "qq_operation" in engine.tools.handlers
        assert [t["name"] for t in engine._chat_tools(WEB_CHAT)] == ["search_chat_history"]
        with store.transaction():
            message = engine.submit_local("hello")
        worker = asyncio.create_task(engine._worker(["scan", "reply"]))
        engine._workers.append(worker)
        async with asyncio.timeout(3):
            while not store.rows("SELECT 1 FROM outgoing WHERE group_id=? AND reply_id=? AND status='sent'",
                                 (WEB_CHAT, message.id)):
                await asyncio.sleep(0.01)
        assert not qq.sent and models.calls.count("chat") == 1
        assert queue.get(blocked)["state"] == "pending" and queue.get(blocked)["attempts"] == 0
        qq.connected = True
        async with asyncio.timeout(3):
            while queue.get(blocked)["state"] != "succeeded":
                await asyncio.sleep(0.01)
        assert len(qq.sent) == 1 and qq.sent[0][0] == "123"
    finally:
        await engine.close()
        store.close()


async def test_reconfigure_syncs_only_new_groups_on_live_qq(tmp_path):
    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    engine._reader = asyncio.create_task(asyncio.Event().wait())
    engine._qq_verified_adapter = qq
    qq.members = AsyncMock(return_value=[{"user_id": 33, "nickname": "安静"}])
    cfg, revision = store.settings()
    cfg.group_ids = ["456", "789"]
    store.save_settings(cfg, revision)
    try:
        await engine._configure()
        assert engine.qq is qq and not engine._reader.done()
        assert [call.args[0] for call in qq.members.await_args_list] == ["456", "789"]
        for group in cfg.group_ids:
            assert engine.memory.archive.members(group)[0]["user_id"] == "33"
    finally:
        await engine.close()
        store.close()


async def test_tool_stops_after_five_consecutive_pending_results(tmp_path):
    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    pending = AsyncMock(return_value={"state": "pending", "operation_id": "remote-1"})
    engine.tools.handlers["image_generate"] = pending
    jid = engine.queue.enqueue("tool", {"group_id":"123", "messages":[], "reply_id":"100",
        "persona_id":"assistant", "tool_name":"image_generate", "tool_args":{"prompt":"猫"}},
        dedupe_key="always-pending", priority=1, source_time=1)
    try:
        for count in range(1, 6):
            await engine.process(engine.queue.get(jid))
            job = engine.queue.get(jid)
            assert job["payload"]["tool_pending_retries"] == count
            if count < 5:
                assert job["state"] == "pending" and not qq.sent
        assert job["payload"]["tool_result"]["state"] == "failed"
        assert "停止等待" in job["payload"]["tool_result"]["message"]
        assert job["state"] == "succeeded" and len(qq.sent) == 1
        assert pending.await_count == 5
    finally:
        store.close()


@pytest.fixture
def command_engine(tmp_path):
    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    engine.skill_plugins = SimpleNamespace(run_command=AsyncMock())
    try:
        yield engine, qq
    finally:
        store.close()


def command_message(engine, mid=1, text=".rh", segments=None):
    return Message(f"123:id:{mid}", str(mid), "123", "22", "11", engine.clock().timestamp(),
                   "tester", "tester", text, segments or [])


@pytest.mark.parametrize('change', ['unrelated', 'removed', 'endpoint', 'disabled'])
async def test_direct_command_during_reconfiguration(command_engine, monkeypatch, change):
    import buwubot.engine as runtime

    engine, qq = command_engine
    engine.channels = runtime.ChannelRegistry()
    engine.channels.register('qq', lambda settings: QQFixture())
    monkeypatch.setattr(runtime, 'ModelClient', lambda *args, **kwargs: ModelsFixture())
    engine.skill_plugins.match_command = lambda text: {'command': None, 'plugin_id': 'image'}
    running, release = asyncio.Event(), asyncio.Event()

    async def generate(*args, **kwargs):
        running.set()
        await release.wait()
        return {'handled': True, 'reply': '生成完成'}

    engine.skill_plugins.run_command = generate
    try:
        engine.ingest(command_message(engine, text='.img cat'))
        task, = engine._direct_command_tasks
        await asyncio.wait_for(running.wait(), 1)
        cfg, revision = engine.store.settings()
        if change == 'removed':
            cfg.group_id = '456'
        elif change == 'endpoint':
            cfg.qq_url = 'http://127.0.0.1:9000'
        elif change == 'disabled':
            cfg.runtime_enabled = False
        else:
            cfg.persona = '新设定'
        engine.store.save_settings(cfg, revision)
        engine.configuration_changed.set()
        release.set()
        await asyncio.sleep(0)
        assert not qq.sent and not task.done()
        await engine._configure()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1)
        if change == 'unrelated':
            assert engine.qq is qq and task.result() is None
            assert [segments[0]['data']['text'] for _, segments, _ in qq.sent] == ['生成完成']
        else:
            assert task.cancelled() and not qq.sent
    finally:
        await engine.close()


@pytest.mark.parametrize("delivery", ["disabled", "failed", "unconfirmed", "sent"])
async def test_hidden_roll_checks_private_delivery_before_announcing(command_engine, delivery):
    engine, qq = command_engine
    if delivery != "disabled":
        engine.settings.private_ids = ["22"]
    engine.skill_plugins.run_command.return_value = {
        "handled": True, "reply": "已暗骰", "private_reply": "1d100 = 93",
    }
    attempts = []

    async def send(key, segments, reply_id=None):
        attempts.append(key)
        value = segments[0]["data"]["text"]
        if key == "private:22":
            assert value == "1d100 = 93"
            if delivery == "failed":
                raise ChannelError(value)
            if delivery == "unconfirmed":
                return ""
        else:
            assert reply_id == "1" and "93" not in value
            if delivery == "sent":
                assert value == "已暗骰"
            else:
                assert "私聊" in value and "已暗骰" not in value
        return "10"

    qq.send = send
    await engine._run_direct_command(command_message(engine), {"command": None, "plugin_id": "dice"})
    assert attempts == (["123"] if delivery == "disabled" else ["private:22", "123"])
    assert "1d100 = 93" not in str(engine.memory.archive.context(engine.settings))


@pytest.mark.parametrize("media", [False, True])
async def test_command_receipt_is_assistant_context_and_quote_target(command_engine, media):
    from test_stickers import image_bytes

    engine, qq = command_engine
    archive = engine.memory.archive
    source = archive.accept(command_message(engine, text=".img cat" if media else ".r"), engine.settings)
    result = {"images": [engine.media.save(image_bytes("red"))["hash"]]} if media else {"reply": "1d6 = 4"}
    engine.skill_plugins.run_command.return_value = {"handled": True, **result}
    await engine._run_direct_command(source, {"command": None, "plugin_id": "test"})
    context = archive.context(engine.settings)
    assert [item["role"] for item in context] == ["user", "assistant"]
    assert context[-1]["segments"] == qq.sent[0][1]
    assert context[-1]["reply_to"] == source.message_id
    followup = command_message(engine, 2, "?", [{"type": "reply", "data": {"id": "ack-1"}}])
    reply, original = archive.quoted([followup], settings=engine.settings)
    assert reply.user_id == engine.settings.self_id and original.id == source.id
    assert reply.text == context[-1]["text"] == ("[图片]" if media else "1d6 = 4")
    assert engine._directed(followup, engine.memory)
    assert archive.recent("123") == [source]
    if media:
        assert await engine._collect_command_reference_images(followup, qq) == result["images"]


@pytest.mark.parametrize("quoted", [False, True])
async def test_command_missing_reference_never_runs_generation(command_engine, quoted):
    engine, qq = command_engine
    images = [{"type": "image", "data": {"file": "unavailable"}}]
    if quoted:
        engine.memory.archive.accept(command_message(engine, segments=images), engine.settings)
        images = [{"type": "reply", "data": {"id": "1"}}]
    qq.fetch_image = AsyncMock(side_effect=ChannelError("download failed"))
    qq.delete_msg = AsyncMock()
    match = {"command": SimpleNamespace(ack_reply="生成中", uses_reference_images=True),
             "plugin_id": "media_gen", "args_text": "cat"}
    await engine._run_direct_command(command_message(engine, 2, ".img cat", images), match)
    engine.skill_plugins.run_command.assert_not_awaited()
    assert "参考图片获取失败" in qq.sent[-1][1][0]["data"]["text"]
    qq.delete_msg.assert_awaited_once_with("ack-1")


async def test_command_timeout_is_visible(command_engine):
    engine, qq = command_engine
    engine.skill_plugins.run_command.side_effect = TimeoutError("internal")
    await engine._run_direct_command(command_message(engine), {"command": None, "plugin_id": "test"})
    assert len(qq.sent) == 1 and qq.sent[0][2] == "1"
    assert "超时" in qq.sent[0][1][0]["data"]["text"]


async def test_full_chat_batch_rearms_planning_for_mention_without_clock_advance(command_engine):
    engine, _ = command_engine
    engine.skill_plugins = None
    engine.settings.group_ids = ["123", "456"]
    for mid in range(1, 102):
        message = command_message(engine, mid, "hello")
        message.called = mid == 101
        engine.ingest(message)
    await engine.plan_pending()
    assert engine.store.get_state("chat_cursor:123") == 100
    assert not engine.store.rows("SELECT 1 FROM jobs WHERE kind='reply'")
    await engine.plan_pending()
    rows = engine.store.rows("SELECT payload FROM jobs WHERE kind='reply'")
    assert len(rows) == 1 and "123:id:101" in rows[0]["payload"]
    assert not engine._force_scan


@pytest.mark.parametrize("transition", ["defer", "finish"])
async def test_worker_recovers_interrupted_claim(tmp_path, monkeypatch, transition):
    import sqlite3

    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, _ = build(tmp_path, lambda: now)
    queue = engine.queue
    jid = queue.enqueue("memory", {}, dedupe_key="interrupted", priority=0, source_time=1)
    attempts = []
    original = getattr(queue, transition)

    def fail_once(*args, **kwargs):
        monkeypatch.setattr(queue, transition, original)
        raise sqlite3.OperationalError("database is locked")

    async def process(job):
        attempts.append(job["id"])
        if transition == "defer" and len(attempts) == 1:
            raise ValueError("invalid result")
        queue.finish(job["id"])
        engine._stopping = True

    monkeypatch.setattr(queue, transition, fail_once)
    monkeypatch.setattr(engine, "process", process)
    try:
        await asyncio.wait_for(engine._worker(["memory"]), 3)
        assert attempts == [jid, jid]
        assert queue.get(jid)["state"] == "succeeded"
    finally:
        store.close()


async def test_worker_survives_transient_claim_failure(tmp_path, monkeypatch):
    import sqlite3

    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, _ = build(tmp_path, lambda: now)
    calls = []

    def claim(*args, **kwargs):
        calls.append(kwargs["kinds"])
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        raise asyncio.CancelledError

    monkeypatch.setattr(engine.queue, "claim", claim)
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(engine._worker(["memory"]), 3)
        assert calls == [["memory"], ["memory"]]
    finally:
        store.close()


@pytest.mark.parametrize("change", ["adapter", "conversation"])
async def test_direct_command_rechecks_destination_after_plugin(tmp_path, change):
    from types import SimpleNamespace

    now = datetime(2026, 10, 21, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    replacement = QQFixture()
    message = SimpleNamespace(group_id="123", text="roll", user_id="22", message_id="1",
                              display_name="user", segments=[], id="123:id:1")

    async def run(*args, **kwargs):
        if change == "adapter":
            engine.qq = replacement
        else:
            engine.settings.group_ids = ["456"]
            engine.settings.group_id = "456"
        return {"handled": True, "reply": "result"}

    engine.skill_plugins = SimpleNamespace(run_command=run)
    try:
        await engine._run_direct_command(message, {"command": SimpleNamespace(), "plugin_id": "test"})
        assert not qq.sent and not replacement.sent
    finally:
        store.close()


async def test_pending_tool_reopens_and_sends_once_through_coordinator(tmp_path):
    from io import BytesIO

    from PIL import Image

    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
    asset = engine.media.save(buffer.getvalue())
    calls = []
    async def pending(payload):
        calls.append(payload)
        return {"state":"pending", "operation_id":"remote-1"}
    engine.tools.handlers["image_generate"] = pending
    jid = engine.queue.enqueue("tool", {"group_id":"123", "messages":[], "reply_id":"100",
        "persona_id":"assistant", "tool_name":"image_generate", "tool_args":{"prompt":"猫"}},
        dedupe_key="tool-test", priority=1, source_time=1)
    await engine.process(engine.queue.get(jid))
    assert engine.queue.get(jid)["state"] == "pending"
    assert engine.queue.get(jid)["next_attempt"] == now.timestamp()+30
    assert engine.queue.get(jid)["payload"]["operation_id"] == "remote-1"
    assert not qq.sent
    store.close()
    store, engine, qq, models = build(tmp_path, lambda: now)
    async def succeeded(payload):
        calls.append(payload)
        return {"state":"succeeded", "message":"测试任务完成", "images":[asset["hash"]]}
    engine.tools.handlers["image_generate"] = succeeded
    await engine.process(engine.queue.get(jid))
    await engine.process(engine.queue.get(jid))
    assert calls[-1]["operation_id"] == "remote-1"
    assert "tool_pending_retries" not in engine.queue.get(jid)["payload"]
    assert calls[-1]["request_id"] == calls[0]["request_id"] == jid
    assert len(qq.sent) == 1
    assert qq.sent[0][2] == "100"
    assert qq.sent[0][1][1] == {"type":"image", "data":{"file":engine.media.path(asset["hash"]).as_uri()}}
    assert "chat" in models.calls
    assert engine.queue.get(jid)["state"] == "succeeded"
    store.close()


async def test_enabled_tool_is_delegated_and_failed_result_still_uses_primary(tmp_path):
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    called = []
    class Models(ModelsFixture):
        async def call(self, role, payload, **kwargs):
            if role == "chat":
                if isinstance(payload[-1]["content"], list):
                    return Completion("fixture", "ds", {"tool":"image_generate",
                        "tool_args":{"prompt":"猫"}})
                assert 'failed' in payload[-1]["content"]
                return Completion("fixture", "ds", {"text":"这次绘图失败了"})
            return await super().call(role, payload, **kwargs)
    async def handler(payload):
        called.append(payload)
        return {"state":"failed", "message":"明确的终止失败"}
    engine.models = Models()
    engine.memory.models = engine.models
    engine.tools.handlers["image_generate"] = handler
    jid = engine.queue.enqueue("reply", {"group_id":"123", "messages":[],
        "segments":[{"type":"text","data":{"text":"旧人格的草稿"}}], "persona_hash":"old"},
        dedupe_key="tool-routing", priority=0, source_time=1)
    await engine.process(engine.queue.get(jid))
    assert not called and not qq.sent
    tool = engine.queue.claim(now.timestamp(), kinds=["tool"])
    assert "segments" not in tool["payload"]
    await engine.process(tool)
    assert called[0]["prompt"] == "猫"
    assert qq.sent[0][1][0]["data"]["text"] == "这次绘图失败了"
    assert engine.queue.get(tool["id"])["state"] == "succeeded"
    store.close()


async def test_sent_commitment_survives_raw_retention_and_persona_switch(tmp_path):
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, _ = build(tmp_path, lambda: now)
    class Models(ModelsFixture):
        async def call(self, role, payload, **kwargs):
            import json
            if role in {"auxiliary", "memory"}:
                data = json.loads(payload[-1]["content"])
                return Completion("fixture", engine.settings.primary_model, {"memories":[{
                    "subject_id":"", "content":"AI助手承诺记住这个约定",
                    "source_message_ids":[data["messages"][-1]["id"]]}]})
            if role == "review":
                return Completion("fixture", "glm", {"approved":True})
            return await super().call(role, payload, **kwargs)
    engine.memory.models = Models()
    jid = engine.queue.enqueue("reply", {"group_id":"123", "messages":[],
        "persona_id":engine.settings.persona_id, "persona_hash":engine.draft_fingerprint(engine.settings)}, dedupe_key="promise", priority=0, source_time=1)
    await engine.coordinator.send(jid, [{"type":"text","data":{"text":"我会记住这个约定"}}], now=100)
    job = engine.queue.claim(now.timestamp(), kinds=["memory"])
    engine.settings = engine.settings.model_copy(update={"persona_id":"other"})
    await engine._memory_job(job)
    assert engine.queue.get(job["id"])["state"] == "retry_wait"
    assert not store.rows("SELECT id FROM memories")
    engine.settings = engine.memory.settings
    await engine._memory_job(engine.queue.get(job["id"]))
    engine.memory.cleanup(now=now.timestamp() + 8 * 86400)
    store.close()
    reopened = Store(tmp_path / "bot.db")
    row = reopened.rows("SELECT content,persona_id,source_ids FROM memories")[0]
    assert row["content"] == "AI助手承诺记住这个约定"
    assert row["persona_id"] == "assistant"
    assert "outgoing:" + jid in row["source_ids"]
    reopened.close()


async def test_received_call_bypasses_scan_and_uses_native_reply(tmp_path):
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _models = build(tmp_path, lambda: now)
    engine.ingest({"post_type": "message", "message_type": "group", "group_id": 123,
                   "self_id": 11, "user_id": 22, "message_id": 1, "time": now.timestamp(),
                   "sender": {"nickname": "甲"}, "message": [
                       {"type": "at", "data": {"qq": "11"}},
                       {"type": "text", "data": {"text": "你好"}}]})
    await engine.plan_pending()
    queue = JobQueue(store)
    scan = queue.claim(now.timestamp(), kinds=["scan"])
    assert scan is None
    reply = queue.claim(now.timestamp(), kinds=["reply"])
    assert reply["priority"] == 0
    await engine.process(reply)
    assert qq.sent == [("123", [{"type": "text", "data": {"text": "你好呀"}}], "1")]
    assert queue.get(reply["id"])["state"] == "succeeded"
    store.close()


async def test_mixed_batch_routes_each_live_source_once(tmp_path):
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, _ = build(tmp_path, lambda: now)
    cfg = engine.settings

    def incoming(mid, author, *, called=False, age=0):
        parts = [{'type':'at', 'data':{'qq':cfg.self_id}}] if called else []
        parts.append({'type':'text', 'data':{'text':'fixture'}})
        return engine.ingest({'post_type':'message', 'message_type':'group',
            'group_id':cfg.group_id, 'self_id':cfg.self_id, 'user_id':author,
            'message_id':mid, 'time':now.timestamp()-age, 'message':parts})

    try:
        incoming(1, 22, called=True, age=cfg.history_reply_hours*3600+1)
        first = incoming(2, 22, called=True)
        followup = incoming(3, 22)
        ambient = incoming(4, 33)
        recalled = incoming(5, 22, called=True)
        with store.transaction() as db:
            db.execute('UPDATE messages SET recalled=1 WHERE id=?', (recalled.id,))
        engine._enqueue_conversation(cfg.group_id)
        engine._enqueue_conversation(cfg.group_id)
        reply = engine.queue.claim(now.timestamp(), kinds=['reply'])
        payload = reply['payload']
        assert payload['source_message_ids'] == [first.id, followup.id]
        assert payload['reply_source_id'] == first.id and payload['reply_style'] == 'auto'
        assert not payload['ambient_participation'] and payload['observation_until'] == 0
        scan = engine.queue.claim(now.timestamp(), kinds=['scan'])
        assert [m['id'] for m in scan['payload']['messages']] == [ambient.id]
        assert engine.queue.claim(now.timestamp(), kinds=['scan','reply']) is None
        await engine.process(reply)
        batches = engine.memory.context_memory(now=now.timestamp())
        assert any(r['job_id'] == reply['id'] and r['send_status'] == 'sent'
                   for batch in batches for r in batch['replies'])
    finally:
        store.close()


async def test_explicit_recall_reply_uses_only_local_memory(tmp_path, monkeypatch):
    from buwubot.memory import MemoryProposal
    from buwubot.models import ModelUnavailable

    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, models = build(tmp_path, lambda: now)
    message = engine.ingest({"post_type":"message", "message_type":"group", "group_id":123,
        "self_id":11, "user_id":22, "message_id":1, "time":now.timestamp(),
        "message":[{"type":"text", "data":{"text":"还记得我喜欢喝茶吗"}}]})
    try:
        await engine.coordinator.commit(lambda: engine.memory.commit(MemoryProposal(
            group_id="123", subject_id="22", source_message_ids=[message.id], content="平时喜欢喝茶",
        )))
        original = models.call

        async def fail_optional_role(role, payload, **kwargs):
            if role == "retrieval":
                raise ModelUnavailable("gateway response deadline exceeded")
            return await original(role, payload, **kwargs)

        monkeypatch.setattr(models, "call", fail_optional_role)
        jid = engine.queue.enqueue("reply", {"group_id":"123", "messages":[vars(message)],
            "reply_id":message.message_id, "reply_style":"help"}, dedupe_key="recall-fallback",
            priority=0, source_time=message.time)
        await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)["state"] == "succeeded"
        assert "chat" in models.calls and qq.sent
        assert not store.rows("SELECT 1 FROM events WHERE summary='辅助回忆未完成，使用已取得的记忆'")
    finally:
        store.close()


async def test_confirmed_self_reply_survives_restart_and_api_change_in_next_context(tmp_path):
    import json
    now=datetime(2026,10,21,9,tzinfo=ZoneInfo("Asia/Shanghai"))
    store,engine,_qq,_models=build(tmp_path,lambda:now)
    async def reply(number,text):
        msg=engine.ingest({"post_type":"message","message_type":"group","group_id":123,
            "self_id":11,"user_id":22,"message_id":number,"time":now.timestamp(),
            "message":[{"type":"text","data":{"text":text}}]})
        jid=engine.queue.enqueue("reply",{"group_id":"123","messages":[vars(msg)],"reply_id":msg.message_id,
            "reply_source_id":msg.id,"source_message_ids":[msg.id]},dedupe_key=f"context:{number}",priority=0,source_time=now.timestamp())
        await engine.process(engine.queue.get(jid))
    class First:
        async def call(self,role,payload,**kwargs):
            return Completion("","cn:deepseek-v4.1-flash",{"text":"代号是松风","tool":None,"sticker_id":None} if role=="chat" else {"terms":[]})
    engine.models=First();engine.memory.models=engine.models
    await reply(1,"请给这次测试取个代号")
    store.close()
    now=now.replace(minute=1)
    store,engine,qq,_models=build(tmp_path,lambda:now)
    cfg,revision=store.settings()
    cfg=cfg.model_copy(update={"workbuddy_url":"http://127.0.0.1:9000/v1"})
    store.save_settings(cfg,revision);engine.settings=cfg
    class Second:
        async def call(self,role,payload,**kwargs):
            if role=="chat":
                context=json.loads(payload[1]["content"][0]["text"])["recent_chat"]
                assert any(x.get("role")=="assistant" and x.get("text")=="代号是松风" for x in context)
                return Completion("","cn:deepseek-v4.1-flash",{"text":"刚才是松风","tool":None,"sticker_id":None})
            return Completion("","cn:deepseek-v4.1-flash",{"terms":[]})
    engine.models=Second();engine.memory.models=engine.models
    try:
        await reply(2,"刚才取的代号是什么")
        assert qq.sent[0][1][0]["data"]["text"]=="刚才是松风"
    finally:store.close()


async def test_learning_yields_to_owner_call_and_resumes_only_when_idle(tmp_path):
    import asyncio

    from test_learning import URL, SourceFixture
    from test_learning import ModelsFixture as LearningModels

    from buwubot.coordinator import WorkPaused
    from buwubot.learning import LearningService

    now=datetime(2026,10,21,9,tzinfo=ZoneInfo("Asia/Shanghai"))
    store,engine,_qq,_models=build(tmp_path,lambda:now, capabilities=())
    cfg,revision=store.settings()
    cfg=cfg.model_copy(update={"learning_enabled":True,"owner_id":"10001","owner_private_enabled":True})
    store.save_settings(cfg,revision);engine.settings=cfg
    async def provider(_):
        return {'state':'succeeded','data':{}}
    for name in ('video_read','video_discover'):
        engine.tools.register(name,provider,description='fixture',input_schema={'type':'object'})
    models=LearningModels();models.release=asyncio.Event()
    service=LearningService(store,engine.coordinator,engine.memory,models,SourceFixture(),allowed=engine.learning_allowed)
    engine.activity_plugins = SimpleNamespace(is_active=lambda name: name in {"learning", "qq"})
    engine.background_activities["learning"] = service
    item=service.enqueue(URL)
    try:
        task=asyncio.create_task(service.step(item))
        await asyncio.wait_for(models.started.wait(), 2)
        engine.ingest({"post_type":"message","message_type":"private","self_id":11,
            "user_id":10001,"message_id":2,"time":now.timestamp(),
            "sender":{"nickname":"owner"},"message":[{"type":"text","data":{"text":"AI助手在吗"}}]})
        with pytest.raises(WorkPaused):await asyncio.wait_for(task,.5)
        assert service.get(item)["state"]=="paused"
        assert not engine.learning_allowed()
        now=now.replace(hour=10)
        assert engine.learning_allowed()
        job=engine.queue.claim(now.timestamp(),kinds=["learning"])
        models.release.set()
        await engine.process(job)
        assert service.get(item)["cursor_seconds"]==60
    finally:
        await service.close();store.close()


async def test_night_pause_rejects_reads_even_when_called_and_no_late_morning(tmp_path):
    now = datetime(2026, 10, 21, 23, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, models = build(tmp_path, lambda: now)
    engine.settings = engine.settings.model_copy(update={"routine_enabled": True})
    engine.ingest({"post_type": "message", "message_type": "group", "group_id": 123,
                   "self_id": 11, "user_id": 22, "message_id": 1, "time": now.timestamp(),
                   "message": [{"type": "at", "data": {"qq": "11"}}]})
    assert MessageArchive(store).recent("123") == []
    assert not engine.allowed() and not engine.qq_allowed()
    assert engine.status()["mode"] == "night_pause"
    assert engine.status()["qq_mode"] == "night_pause"
    now = datetime(2026, 10, 22, 13, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert JobQueue(store).claim(now.timestamp()) is None
    assert not qq.sent
    assert not models.calls
    store.close()


async def test_model_ignoring_called_message_cannot_silently_drop_it(tmp_path):
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _qq, _models = build(tmp_path, lambda: now)
    cfg = engine.settings
    m = engine.memory.archive.accept({"post_type": "message", "message_type": "group",
        "group_id": 123, "self_id": 11, "user_id": 22, "message_id": 1, "time": now.timestamp(),
        "sender": {"nickname": "甲"}, "message": [{"type": "at", "data": {"qq": "11"}}]}, cfg)
    replies = engine.validate_plan({"replies": []}, [m], now.timestamp())
    assert replies[0]["source_message_ids"] == ["123:id:1"]
    with pytest.raises(ValueError, match="source"):
        engine.validate_plan({"replies": [{"source_message_ids": ["invented"]}]}, [m], now.timestamp())
    store.close()


async def test_topic_rejection_records_exact_field_and_guides_next_attempt(tmp_path):
    import json

    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, models = build(tmp_path, lambda: now)
    source = engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'user_id':22, 'self_id':11, 'message_id':1, 'time':now.timestamp(),
        'message':[{'type':'text', 'data':{'text':'hello'}}]})
    jid = engine.queue.enqueue('scan', {'group_id':'123', 'messages':[vars(source)]},
                               dedupe_key='scan-feedback', priority=0, source_time=source.time)
    requests = []

    async def call(role, prompt, **kwargs):
        assert role == 'planning'
        requests.append(json.loads(prompt[-1]['content']))
        mid = 'unlisted-message' if len(requests) == 1 else source.id
        return Completion('', 'fixture', {'replies':[{'source_message_ids':[mid]}]})

    models.call = call
    try:
        await engine.process(engine.queue.get(jid))
        deferred = engine.queue.get(jid)
        assert deferred['state'] == 'pending'
        assert deferred['next_attempt'] <= now.timestamp() + 1
        assert 'replies 第 1 项的 source_message_ids' in deferred['last_error']
        assert deferred['payload']['failure_history'][-1]['stage'] == 'planning_validation'
        assert not store.rows("SELECT id FROM jobs WHERE kind='reply'")
        await engine.process(engine.queue.get(jid))
        assert 'source_message_ids' in requests[-1]['validation_feedback']
        assert engine.queue.get(jid)['state'] == 'succeeded'
        assert len(store.rows("SELECT id FROM jobs WHERE kind='reply'")) == 1
    finally:
        store.close()


async def test_core_memory_crossing_bedtime_keeps_proposal_until_wakeup(tmp_path):
    now = datetime(2026, 10, 21, 22, 29, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _qq, _models = build(tmp_path, lambda: now)
    engine.settings = engine.settings.model_copy(update={"routine_enabled": True})
    source = engine.ingest({"post_type": "message", "message_type": "group", "group_id": 123,
        "self_id": 11, "user_id": 22, "message_id": 1, "time": now.timestamp(),
        "sender": {"nickname": "甲"}, "message": [{"type": "text", "data": {"text": "我爱喝茶"}}]})

    async def delayed_proposal(messages,**kwargs):
        nonlocal now
        from buwubot.memory import MemoryProposal
        now = now.replace(hour=22, minute=31)
        return [MemoryProposal(group_id="123", subject_id="22", content="甲爱喝茶",
                               source_message_ids=[source.id])]

    engine.memory.propose = delayed_proposal
    jid = engine.queue.enqueue("memory", {"group_id": "123", "messages": [vars(source)]},
                               dedupe_key="cross-bedtime", priority=2, source_time=source.time)
    job = engine.queue.claim(now.timestamp())
    from buwubot.coordinator import WorkPaused
    with pytest.raises(WorkPaused):
        await engine.process(job)
    assert not engine.allowed() and not engine.qq_allowed()
    assert not store.rows("SELECT * FROM memories")
    assert engine.queue.get(jid)["payload"]["proposals"]
    now=now.replace(day=22,hour=8,minute=0)
    await engine.process(engine.queue.get(jid))
    assert len(store.rows("SELECT * FROM memories")) == 1
    assert engine.queue.get(jid)["state"] == "succeeded"
    assert not _qq.sent
    store.close()


@pytest.mark.parametrize('manual,partial,race,committed,nonoverlap',[
    (False,False,False,False,False),(True,False,False,False,False),
    (False,True,False,False,False),(False,False,True,False,False),
    (False,False,False,True,False),(True,False,False,False,True)])
async def test_stale_unapplied_ai_memory_replans_without_overwriting_newer_or_manual_record(
        tmp_path,manual,partial,race,committed,nonoverlap):
    from buwubot.memory import MemoryProposal
    from buwubot.store import Conflict

    now = datetime(2026,10,21,9,tzinfo=ZoneInfo('Asia/Shanghai'))
    store,engine,_,_ = build(tmp_path,lambda:now)
    message = engine.ingest({'post_type':'message','message_type':'group','group_id':123,
        'self_id':11,'user_id':22,'message_id':1,'time':now.timestamp(),
        'sender':{'nickname':'fixture'},'message':[{'type':'text','data':{'text':'我喜欢茶'}}]})
    original = MemoryProposal(group_id='123',subject_id='22',content='喜欢茶',tier='recent',
        source_message_ids=[message.id],snapshot_epoch=engine.memory.epoch())
    mid = await engine.coordinator.commit(lambda:engine.memory.commit(original))
    stale = original.model_copy(update={'memory_id':mid,'expected_revision':1,'content':'喜欢茶，也谈过咖啡'})
    if nonoverlap:
        other = engine.ingest({'post_type':'message','message_type':'group','group_id':123,
            'self_id':11,'user_id':22,'message_id':2,'time':now.timestamp(),
            'sender':{'nickname':'fixture'},'message':[{'type':'text','data':{'text':'也谈过咖啡'}}]})
        stale = stale.model_copy(update={'source_message_ids':[other.id]})
    if manual:
        await engine.coordinator.commit(lambda:engine.memory.edit(mid,expected_revision=1,content='人工修订'))
    else:
        newer = stale if committed else stale.model_copy(update={'content':'喜欢茶，当前已有更完整记录'})
        await engine.coordinator.commit(lambda:engine.memory.commit(newer,reviewed=True))
    before = engine.memory.get(mid)
    async def review(*args):
        return True,'supported'
    replans = []
    async def propose(sources,**kwargs):
        replans.append([m.id for m in sources])
        assert engine.memory.get(mid)['revision'] == 2
        if race:
            await engine.coordinator.commit(lambda:engine.memory.edit(
                mid,expected_revision=2,content='重新判断期间的人工修订'))
            return [stale.model_copy(update={'expected_revision':3,
                'snapshot_epoch':engine.memory.epoch()})]
        return []
    engine.memory.review,engine.memory.propose = review,propose
    jid = engine.queue.enqueue('memory',{'group_id':'123','messages':[vars(message)],
        'proposals':[stale.model_dump()] if not partial else [original.model_dump(),stale.model_dump()],
        'applied':[] if not partial else [0]},dedupe_key='stale-memory',priority=2,source_time=1)
    try:
        if committed:
            await engine.process(engine.queue.get(jid))
            assert engine.queue.get(jid)['state'] == 'succeeded' and not replans
        elif manual or partial:
            with pytest.raises(Conflict):
                await engine.process(engine.queue.get(jid))
            assert 'proposals' in engine.queue.get(jid)['payload'] and not replans
        else:
            await engine.process(engine.queue.get(jid))
            pending = engine.queue.get(jid)
            assert pending['state'] == 'pending' and 'proposals' not in pending['payload']
            if race:
                with pytest.raises(Conflict):
                    await engine.process(pending)
                assert engine.memory.get(mid)['content'] == '重新判断期间的人工修订'
            else:
                await engine.process(pending)
                assert engine.queue.get(jid)['state'] == 'succeeded'
            assert replans == [[message.id]]
        if not race:
            assert engine.memory.get(mid) == before
    finally:
        store.close()


async def test_invalid_memory_shape_keeps_original_task_in_correction_queue(tmp_path):
    import asyncio

    now = datetime(2026,10,21,9,tzinfo=ZoneInfo('Asia/Shanghai'))
    store,engine,_,models = build(tmp_path,lambda:now)
    message = engine.ingest({'post_type':'message','message_type':'group','group_id':123,
        'self_id':11,'user_id':22,'message_id':1,'time':now.timestamp(),
        'sender':{'nickname':'fixture'},'message':[{'type':'text','data':{'text':'我喜欢茶'}}]})
    data = {}
    async def call(*args,**kwargs):
        return Completion('',engine.settings.primary_model,data)
    models.call = call
    jid = engine.queue.enqueue('memory',{'group_id':'123','messages':[vars(message)]},
        dedupe_key='invalid-memory-shape',priority=2,source_time=1)
    worker = asyncio.create_task(engine._worker(['memory']))
    try:
        async with asyncio.timeout(3):
            while not engine.queue.get(jid)['last_error']:
                await asyncio.sleep(.01)
        waiting = engine.queue.get(jid)
        assert waiting['state'] == 'pending'
        assert waiting['payload']['messages'] == [vars(message)]
        assert 'proposals' not in waiting['payload']
        assert not store.rows('SELECT * FROM memories')
        worker.cancel()
        await asyncio.gather(worker,return_exceptions=True)
        data = {'memories':[]}
        now = datetime.fromtimestamp(waiting['next_attempt']+1,ZoneInfo('Asia/Shanghai'))
        await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)['state'] == 'succeeded'
    finally:
        worker.cancel()
        await asyncio.gather(worker,return_exceptions=True)
        store.close()


async def test_reconfigure_stops_old_workers_before_closing_clients_and_resizes_pool(tmp_path, monkeypatch):
    import asyncio

    import buwubot.engine as runtime

    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _qq, _models = build(tmp_path, lambda: now)
    entered, exited = asyncio.Event(), asyncio.Event()

    async def old_worker():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    class OldModels(ModelsFixture):
        async def close(self):
            assert exited.is_set(), "client closed while an old worker was still using it"

    engine.models = OldModels()
    worker = asyncio.create_task(old_worker())
    command = asyncio.create_task(asyncio.Event().wait())
    engine._direct_command_tasks[command] = '123'
    engine._workers = [worker]
    await entered.wait()
    cfg, revision = store.settings()
    cfg.persona = ""  # Remain in setup: no external calls in this lifecycle test.
    cfg.qq_enabled = False
    cfg.background_concurrency = 3
    store.save_settings(cfg, revision)
    engine.channels = runtime.ChannelRegistry()
    engine.channels.register("qq", lambda settings: QQFixture())
    monkeypatch.setattr(runtime, "ModelClient", lambda settings, **kwargs: ModelsFixture())
    engine.configuration_changed.set()
    await engine._configure()
    assert worker.cancelled()
    assert command.cancelled() and not engine._direct_command_tasks
    assert len(engine._workers) == 10
    assert any(task.get_name() == 'bot-gateway-recovery' for task in engine._workers)
    assert sum(task.get_name()=="bot-idle" for task in engine._workers)==1
    assert engine.learning is None and "learning" not in engine.status()
    assert not engine.configuration_changed.is_set()
    assert 'qq_operation' not in engine.tools.handlers
    assert all(t['name'] != 'qq_operation' for t in engine.tools.definitions())
    cfg, revision = store.settings()
    cfg.qq_enabled = True
    store.save_settings(cfg, revision)
    await engine._configure()
    assert next(t for t in engine.tools.definitions() if t['name'] == 'qq_operation')['enabled']
    await engine.close()
    assert all(task.done() for task in engine._workers)
    store.close()


async def test_unreadable_image_does_not_block_an_otherwise_valid_reply(tmp_path):
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _models = build(tmp_path, lambda: now)
    source=engine.ingest({"post_type":"message","message_type":"group","group_id":123,
        "self_id":11,"user_id":22,"message_id":1,"time":now.timestamp(),
        "message":[{"type":"at","data":{"qq":"11"}},
                   {"type":"image","data":{"url":"https://qpic.cn/broken"}}]})

    async def broken_image(*args):
        raise ValueError("invalid image file")

    engine.media.acquire=broken_image
    jid=engine.queue.enqueue("reply",{"group_id":"123","messages":[vars(source)],
        "reply_id":"1","reply_source_id":source.id,"source_message_ids":[source.id]},
        dedupe_key="unreadable-image",priority=0,source_time=now.timestamp())
    await engine.process(engine.queue.get(jid))
    assert len(qq.sent)==1
    assert engine.queue.get(jid)["state"]=="succeeded"
    store.close()


@pytest.mark.parametrize('missing_file', [False, True])
async def test_image_retry_after_restart_reuses_download_checkpoint(tmp_path, missing_file):
    from io import BytesIO

    from PIL import Image

    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    image = BytesIO()
    Image.new('RGB', (8, 8), 'red').save(image, format='PNG')
    asset = engine.media.save(image.getvalue())
    source = engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'self_id':11, 'user_id':22, 'message_id':1, 'time':now.timestamp(),
        'message':[{'type':'image', 'data':{'file':'fixture'}}]})
    jid = store.rows("SELECT id FROM jobs WHERE kind='image'")[0]['id']
    async def acquire(*args):
        return asset
    async def fail_analysis(*args, **kwargs):
        raise OSError('temporary vision failure')
    engine.media.acquire, engine.media.analyze = acquire, fail_analysis
    with pytest.raises(OSError, match='temporary vision failure'):
        await engine._image_job(engine.queue.get(jid))
    assert engine.queue.get(jid)['payload']['asset_hash'] == asset['hash']
    if missing_file:
        engine.media.path(asset['hash']).unlink()
    store.close()

    store, engine, qq, _ = build(tmp_path, lambda: now)
    downloads = []
    async def resume_acquire(*args):
        downloads.append(True)
        if not missing_file:
            raise OSError('original remote image no longer available')
        return engine.media.save(image.getvalue())
    async def analyze(digest, *args, **kwargs):
        assert engine.media.path(digest).is_file()
        return {'description':'red square', 'visible_text':''}
    engine.media.acquire, engine.media.analyze = resume_acquire, analyze
    try:
        await engine._image_job(engine.queue.get(jid))
        assert downloads == ([True] if missing_file else [])
        assert engine.queue.get(jid)['state'] == 'succeeded'
        assert store.rows("SELECT id FROM jobs WHERE dedupe_key=?",
            (f"image-memory:{source.id}:{asset['hash']}",))
        assert not qq.sent
    finally:
        store.close()


@pytest.mark.parametrize('kind,status,header,minimum', [
    ('image', 403, None, 21600), ('image', 404, None, 21600),
    ('image', 410, None, 21600), ('forward-images', 400, None, 21600),
    ('image', 408, None, 30), ('image', 429, '1200', 1200),
    ('image', 503, None, 30), ('reply', 403, None, 30),
])
async def test_http_worker_keeps_status_without_url_and_retains_image_retries(
        tmp_path, kind, status, header, minimum):
    import httpx

    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    jid = engine.queue.enqueue(kind, {'group_id':'123', 'checkpoint':'keep'},
        dedupe_key='http-failure', priority=1, source_time=now.timestamp())
    async def failed(job):
        engine._stopping = True
        request = httpx.Request('GET', 'https://qpic.cn/private?token=do-not-log')
        response = httpx.Response(status, request=request,
            headers={'Retry-After':header} if header else {})
        response.raise_for_status()
    engine.process = failed
    try:
        await engine._worker([kind])
        result = engine.queue.get(jid)
        assert result['state'] == 'retry_wait' and result['payload']['checkpoint'] == 'keep'
        assert str(status) in result['last_error']
        assert 'do-not-log' not in result['last_error'] and 'qpic.cn' not in result['last_error']
        assert minimum <= result['next_attempt'] - now.timestamp() <= minimum + 3
    finally:
        store.close()


async def test_qq_image_outage_shares_probe_and_prioritizes_foreground(tmp_path):
    import asyncio
    from datetime import timedelta

    import httpx

    from buwubot.engine import ImageDownloadDeferred

    now = datetime(2026, 11, 24, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    calls = []
    probe_started, complete_probe = asyncio.Event(), asyncio.Event()
    async def acquire(segment, channel):
        calls.append(segment)
        if len(calls) <= 2:
            raise httpx.PoolTimeout('request details must remain private')
        probe_started.set()
        await complete_probe.wait()
        return {'hash':'fixture'}

    engine.media.acquire = acquire
    image = {'data':{'url':'https://qpic.cn/image'}}
    try:
        for _ in range(2):
            with pytest.raises(ImageDownloadDeferred, match='PoolTimeout'):
                await engine._acquire_image(image)
        with pytest.raises(ImageDownloadDeferred):
            await engine._acquire_image(image)
        assert len(calls) == 2
        waiting = []
        for kind, payload in (
            ('image', {'segment':image}),
            ('forward-images', {'image_download_route':'qpic.cn'}),
            ('image', {'segment':{'data':{'url':'https://multimedia.nt.qq.com.cn/image'}}}),
        ):
            jid = engine.queue.enqueue(kind, payload, dedupe_key=f'image-probe-{len(waiting)}',
                                       priority=3, source_time=now.timestamp())
            engine.queue.defer(jid, 'QQ 图片下载暂不可用（PoolTimeout），等待同线路恢复',
                               now=now.timestamp(), retry_after=30, count_failure=False, shared_wait=True)
            waiting.append(jid)
        foreground = asyncio.create_task(engine._acquire_image(image, foreground=True))
        await probe_started.wait()
        with pytest.raises(ImageDownloadDeferred):
            await engine._acquire_image(image, foreground=True)
        complete_probe.set()
        assert await foreground == {'hash':'fixture'}
        assert [engine.queue.get(jid)['next_attempt'] - now.timestamp() for jid in waiting] == [0, 0, 30]
        now += timedelta(seconds=3)
        assert await engine._acquire_image(image) == {'hash':'fixture'}
        assert len(calls) == 4
    finally:
        store.close()


@pytest.mark.parametrize(('shared','prior_failures','state'), [
    (True, 8, 'retry_wait'), (False, 3, 'pending'), (False, 8, 'failed_review'),
])
async def test_gateway_retry_budget_is_separate_from_invalid_model_results(tmp_path, shared, prior_failures, state):
    from buwubot.models import ModelUnavailable

    now = datetime(2026, 11, 24, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    jid = engine.queue.enqueue('memory', {'failure_count':prior_failures}, dedupe_key='retry-budget',
                               priority=3, source_time=now.timestamp())
    async def fail(_job):
        engine._stopping = True
        error = ModelUnavailable('gateway HTTP 503' if shared else 'invalid model response',
                                 shared=shared)
        error.role = 'auxiliary'
        raise error
    engine.process = fail
    try:
        await engine._worker(['memory'])
        job = engine.queue.get(jid)
        assert job['state'] == state
        assert job['payload']['failure_count'] == prior_failures + (not shared)
        if state == 'pending':
            assert job['next_attempt'] <= now.timestamp() + 1
        assert job['payload']['failure_history'][-1]['stage'] == 'auxiliary'
    finally:
        store.close()


async def test_filtered_output_closes_job_without_spending_retry_budget(tmp_path):
    from buwubot.models import ModelContentFiltered

    now = datetime(2026, 11, 24, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    jid = engine.queue.enqueue('image', {}, dedupe_key='filtered-image', priority=3,
                               source_time=now.timestamp())

    async def filtered(job):
        engine._stopping = True
        raise ModelContentFiltered()

    engine.process = filtered
    try:
        await engine._worker(['image'])
        job = engine.queue.get(jid)
        assert job['state'] == 'skipped_ineligible'
        assert job['payload']['audit_closure'] == str(ModelContentFiltered())
        assert not job['payload'].get('failure_count')
    finally:
        store.close()


async def test_gateway_success_releases_only_matching_shared_waits(tmp_path):
    from buwubot.models import HealthModelClient, ModelUnavailable

    now = datetime(2026, 11, 24, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, client = build(tmp_path, lambda: now)
    client.prioritize = lambda role: None
    failing = True
    async def call(role, *_args, **_kwargs):
        if failing:
            raise ModelUnavailable('gateway HTTP 502', retry_after=120, protect_now=role == 'review')
        return Completion('', 'fixture', {'ok':True})

    client.call = call
    engine.models = HealthModelClient(client, on_recovered=engine._resume_gateway_lane)
    jobs = {}
    for role in ('auxiliary','vision','review'):
        jobs[role] = engine.queue.enqueue('memory', {'role':role}, dedupe_key=role,
                                          priority=3, source_time=now.timestamp())

    async def fail(job):
        engine._stopping = job['id'] == jobs['review']
        await engine.models.call(job['payload']['role'], [])

    engine.process = fail
    try:
        await engine._worker(['memory'])
        engine._stopping = False
        failing = False
        await engine.models.call('auxiliary', [])
        assert engine.queue.get(jobs['auxiliary'])['next_attempt'] == now.timestamp()
        assert engine.queue.get(jobs['vision'])['next_attempt'] > now.timestamp()
        await engine.models.call('vision', [])
        assert engine.queue.get(jobs['vision'])['next_attempt'] == now.timestamp()
        assert engine.queue.get(jobs['review'])['next_attempt'] > now.timestamp()
        assert engine.queue.get(jobs['auxiliary'])['payload']['failure_history'][-1]['reason'] == 'gateway HTTP 502'
    finally:
        store.close()


def test_gateway_migration_restores_only_memory_with_live_sources(tmp_path):
    now = datetime(2026, 11, 24, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    source = engine.ingest({'post_type':'message','message_type':'group','group_id':123,'self_id':11,
        'user_id':22,'message_id':1,'time':now.timestamp(),
        'message':[{'type':'text','data':{'text':'记忆来源'}}]})
    try:
        jobs = {}
        for name, kind, messages, reason in (
                ('restore','memory',[vars(source)],'gateway HTTP 503'),
                ('expired','memory',[vars(source) | {'id':'purged'}],'gateway HTTP 503'),
                ('schema','memory',[vars(source)],'模型输出无效'),
                ('reply','reply',[vars(source)],'gateway HTTP 503')):
            jid = engine.queue.enqueue(kind, {'group_id':'123','messages':messages},
                                       dedupe_key=name, priority=3, source_time=source.time)
            for _ in range(9):
                engine.queue.defer(jid, reason, now=now.timestamp(), stage='auxiliary')
            jobs[name] = jid
        engine._restore_gateway_stopped_memories()
        restored = engine.queue.get(jobs['restore'])
        assert restored['state'] == 'retry_wait'
        assert restored['payload']['failure_count'] == 0
        assert len(restored['payload']['failure_history']) == 9
        assert all(engine.queue.get(jobs[name])['state'] == 'failed_review'
                   for name in ('expired','schema','reply'))
    finally:
        store.close()


@pytest.mark.parametrize('missing', [False, True])
async def test_qq_image_worker_distinguishes_shared_wait_from_permanent_loss(tmp_path, missing):
    from buwubot.engine import ImageDownloadDeferred
    from buwubot.qq import QQImageMissing

    now = datetime(2026, 11, 24, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    engine.ingest({'post_type':'message','message_type':'group','group_id':123,'self_id':11,
                   'user_id':22,'message_id':1,'time':now.timestamp(),
                   'message':[{'type':'image','data':{'file':'reference'}}]})
    jid = store.rows("SELECT id FROM jobs WHERE kind='image'")[0]['id']
    store.connection.execute('UPDATE jobs SET attempts=5 WHERE id=?', (jid,))

    async def acquire(*_args, **_kwargs):
        engine._stopping = True
        if missing:
            raise QQImageMissing('刷新 QQ 图片链接后仍返回 HTTP 410')
        raise ImageDownloadDeferred('QQ 图片下载暂不可用（HTTP 502）', 10)

    engine._acquire_image = acquire
    try:
        await engine._worker(['image'])
        job = engine.queue.get(jid)
        assert not job['payload'].get('failure_count')
        if missing:
            assert job['state'] == 'skipped_expired'
            assert 'HTTP 410' in job['payload']['last_failure']
        else:
            assert job['state'] == 'retry_wait'
            assert job['next_attempt'] == now.timestamp() + 10
    finally:
        store.close()


async def test_image_reply_uses_auxiliary_description_then_primary_text_decision(tmp_path):
    import json
    from io import BytesIO

    from PIL import Image

    now=datetime(2026,10,21,9,tzinfo=ZoneInfo("Asia/Shanghai"))
    store,engine,qq,_models=build(tmp_path,lambda:now, capabilities=('vision',))
    buffer=BytesIO();Image.new("RGB",(16,16),"red").save(buffer,format="PNG")
    asset=engine.media.save(buffer.getvalue())
    async def acquire(*args):return asset
    engine.media.acquire=acquire
    calls=[]
    class VisionThenPrimary:
        async def call(self,role,payload,**kwargs):
            calls.append(role)
            if role=="vision":
                assert any(x.get("type")=="image_url" for x in payload[1]["content"])
                return Completion("","cn:glm-5.3-flash",{"description":"red square","visible_text":"test text",
                    "is_sticker":False,"meaning":"test image","category":"image","tags":[],"confidence":.95,"context_sensitive":False})
            if role=="retrieval":return Completion("","cn:deepseek-v4.1-flash",{"terms":[],"ids":[]})
            assert role=="chat"
            assert all(x.get("type")=="text" for x in payload[1]["content"])
            data=json.loads(payload[1]["content"][0]["text"])
            assert data["image_analyses"][0]["analysis"]["visible_text"]=="test text"
            assert data["image_analyses"][0]["asset_hash"]==asset["hash"]
            return Completion("","cn:deepseek-v4.1-flash",{"text":"red square","tool":None,"sticker_id":None})
    engine.models=VisionThenPrimary();engine.memory.models=engine.models
    msg=engine.ingest({"post_type":"message","message_type":"group","group_id":123,"self_id":11,
        "user_id":22,"message_id":90,"time":now.timestamp(),"message":[{"type":"image","data":{"file":"fixture"}}]})
    jid=engine.queue.enqueue("reply",{"group_id":"123","messages":[vars(msg)],"reply_id":msg.message_id,
        "reply_source_id":msg.id,"source_message_ids":[msg.id]},dedupe_key="vision-reply",priority=0,source_time=now.timestamp())
    await engine.process(engine.queue.get(jid))
    assert calls[0]=="vision" and calls[-1]=="chat"
    assert len(qq.sent)==1
    store.close()


async def test_memory_batches_overlap_at_boundary_without_rescanning_forever(tmp_path):
    now=datetime(2026,10,21,9,tzinfo=ZoneInfo("Asia/Shanghai"))
    store,engine,_qq,_models=build(tmp_path,lambda:now)
    for number in range(1,33):
        engine.ingest({"post_type":"message","message_type":"group","group_id":123,
            "self_id":11,"user_id":22,"message_id":number,"time":now.timestamp(),
            "message":[{"type":"text","data":{"text":f"片段{number}"}}]})
    first,cursor=engine._unprocessed("memory")
    assert len(first)==30
    store.set_state("memory_cursor:123",cursor)
    second,new_cursor=engine._unprocessed("memory")
    assert [m.message_id for m in second]==[str(n) for n in range(26,33)]
    store.set_state("memory_cursor:123",new_cursor)
    assert engine._unprocessed("memory")[0]==[]
    store.close()


async def test_repeated_memory_deadlines_split_focus_once_and_keep_context(tmp_path):
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, models = build(tmp_path, lambda: now)
    messages = [engine.ingest({"post_type":"message", "message_type":"group", "group_id":123,
        "self_id":11, "user_id":22, "message_id":number, "time":now.timestamp(),
        "message":[{"type":"text", "data":{"text":str(number)}}]}) for number in range(1, 76)]
    parent = engine.queue.enqueue('memory', {'group_id':'123', 'messages':[vars(m) for m in messages],
        'context_ids':[messages[0].id], 'replan_guard_epoch':0,
        'failure_history':[{'stage':'auxiliary', 'reason':'gateway response deadline exceeded', 'time':now.timestamp()}]*2},
        dedupe_key='old-large-batch', priority=2, source_time=now.timestamp())
    await engine.process(engine.queue.get(parent))
    await engine.process(engine.queue.get(parent))
    children = [engine.queue.get(row['id'])['payload'] for row in store.rows(
        "SELECT id FROM jobs WHERE dedupe_key LIKE 'memory-split:%' ORDER BY rowid")]
    assert [len(child['messages'])-len(child['context_ids']) for child in children] == [24,24,24,2]
    actual = [m['id'] for child in children for m in child['messages'] if m['id'] not in child['context_ids']]
    assert actual == [m.id for m in messages[1:]]
    assert all(child['replan_guard_epoch'] == 0 for child in children)
    assert not models.calls
    store.close()


async def test_history_reconnect_paginates_past_a_fully_known_latest_page(tmp_path):
    now=datetime(2026,10,21,9,tzinfo=ZoneInfo("Asia/Shanghai"))
    store,engine,_qq,_models=build(tmp_path,lambda:now)

    def record(number):
        return {"post_type":"message","message_type":"group","group_id":123,
            "self_id":11,"user_id":22,"message_id":number,"message_seq":number,
            "time":now.timestamp(),"message":[]}

    latest=[record(n) for n in range(101,201)]
    for item in latest:
        engine.ingest(item)

    class History:
        async def history(self,group_id,before=None):
            return latest if before is None else [record(100)]

    engine.qq=History()
    await engine._backfill()
    assert engine.memory.archive.get("123:seq:100") is not None
    store.close()


async def test_legacy_fixed_greeting_is_retired_even_when_ready(tmp_path):
    now=datetime(2026,10,21,9,tzinfo=ZoneInfo("Asia/Shanghai"))
    store,engine,qq,_models=build(tmp_path,lambda:now)
    jid=engine.queue.enqueue("greeting",{"group_id":"123","kind":"morning",
        "date":str(now.date()),"text":"legacy fixed greeting"},dedupe_key="legacy",priority=-1,source_time=1)
    await engine.process(engine.queue.get(jid))
    assert qq.sent==[]
    assert engine.queue.get(jid)["state"]=="skipped_expired"
    store.close()


async def test_partial_scan_replay_reuses_its_durable_plan_and_receipt_order(tmp_path):
    now=datetime(2026,10,21,9,tzinfo=ZoneInfo("Asia/Shanghai"))
    store,engine,_qq,models=build(tmp_path,lambda:now)
    for number in (1,2):
        engine.ingest({"post_type":"message","message_type":"group","group_id":123,
            "self_id":11,"user_id":22,"message_id":number,"time":now.timestamp(),
            "message":[{"type":"text","data":{"text":f"话题{number}"}}]})
    calls=0
    async def planning(*args,**kwargs):
        nonlocal calls
        calls+=1
        if calls>1:
            raise AssertionError("a persisted partial scan must not regenerate a different plan")
        return Completion("fixture","ds",{"replies":[{"source_message_ids":[f"123:id:{n}"]} for n in (2,1)]})

    models.call=planning
    await engine.plan_pending()
    scan=engine.queue.claim(now.timestamp(),kinds=["scan"])
    original=engine.queue.enqueue
    inserted=0
    def interrupted_enqueue(kind,*args,**kwargs):
        nonlocal inserted
        if kind=="reply":
            inserted+=1
            if inserted==2:
                raise OSError("simulated interrupted second enqueue")
        return original(kind,*args,**kwargs)

    engine.queue.enqueue=interrupted_enqueue
    with pytest.raises(OSError):
        await engine.process(scan)
    engine.queue.enqueue=original
    await engine.process(engine.queue.get(scan["id"]))
    replies=store.rows("SELECT payload FROM jobs WHERE kind='reply' ORDER BY priority,source_time,created_at")
    import json
    assert [json.loads(row[0])["reply_id"] for row in replies]==["1","2"]
    assert calls==1
    store.close()


async def test_auxiliary_sticker_suggestion_requires_primary_approval(tmp_path):
    from io import BytesIO

    from PIL import Image

    now=datetime(2026,10,21,10,tzinfo=ZoneInfo("Asia/Shanghai"))
    store,engine,_qq,_models=build(tmp_path,lambda:now)
    buffer=BytesIO()
    Image.new("RGB",(16,16),"red").save(buffer,format="PNG")
    asset=engine.media.save(buffer.getvalue())
    async def acquire(*args): return asset
    engine.media.acquire=acquire
    m=engine.ingest({"post_type":"message","message_type":"group","group_id":"123",
        "self_id":"11","user_id":"22","message_id":99,"time":now.timestamp(),
        "message":[{"type":"image","data":{"file":"fixture"}}]})
    q=JobQueue(store)
    job=q.claim(now.timestamp(),kinds=["image"])
    job["payload"]["analysis"]={"asset_hash":asset["hash"],"is_sticker":True,"category":"test",
        "meaning":"auxiliary guess","confidence":1,"context_sensitive":False,
        "description":"test","visible_text":""}
    q.payload(job["id"],job["payload"])
    calls=[]
    class RejectingPrimary:
        async def call(self,role,*args,**kwargs):
            calls.append(role)
            if role=='vision':
                return Completion('','aux',{'image_kind':'reaction','is_sticker':True,'category':'赞同',
                    'meaning':'认可','confidence':1,'context_sensitive':False,'tags':[]})
            if role=='memory':
                return Completion('',engine.settings.primary_model,{'memories':[]})
            assert all(part.get("type") == "text" for part in args[0][1]["content"])
            return Completion("",engine.settings.primary_model,{"action":"skip","reason":"暂不收藏"})
    engine.models=RejectingPrimary()
    try:
        await engine.process(job)
        assert not calls
        classifier=q.claim(now.timestamp(),kinds=['sticker'])
        await engine.process(classifier)
        assert calls==["vision","primary"]
        assert not engine.stickers.list()
        assert m is not None
    finally: store.close()


async def test_switching_persona_regenerates_unsent_draft_even_when_core_text_matches(tmp_path):
    now=datetime(2026,10,21,10,tzinfo=ZoneInfo("Asia/Shanghai"))
    store,engine,qq,_=build(tmp_path,lambda:now)
    msg=engine.ingest({"post_type":"message","message_type":"group","group_id":"123",
        "self_id":"11","user_id":"22","message_id":99,"time":now.timestamp(),
        "message":[{"type":"text","data":{"text":"hi"}}]})
    calls=[]
    class Models:
        async def call(self,role,*args,**kwargs):
            if role=="chat":
                calls.append(engine.settings.persona_id)
                return Completion("",engine.settings.primary_model,{"text":engine.settings.persona_id})
            return Completion("",engine.settings.primary_model,{"terms":[],"ids":[]})
    engine.models=Models()
    engine.memory.models=engine.models
    q=JobQueue(store)
    jid=q.enqueue("reply",{"group_id":"123","messages":[vars(msg)]},dedupe_key="draft",priority=0,source_time=1)
    try:
        engine.coordinator.allowed=lambda:False
        await engine.process(q.get(jid))
        assert not qq.sent and q.get(jid)["payload"]["segments"]
        engine.settings=engine.settings.model_copy(update={"persona_id":"another"})
        _, revision = store.settings()
        store.save_settings(engine.settings, revision)
        engine.coordinator.settings=engine.settings
        engine.coordinator.allowed=lambda:True
        await engine.process(q.get(jid))
        assert calls==["assistant","another"]
        assert qq.sent[0][1][0]["data"]["text"]=="another"
    finally:store.close()


async def test_reply_receives_local_current_and_message_times(tmp_path):
    import json
    now = datetime(2026, 10, 22, 12, 40, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _qq, _models = build(tmp_path, lambda: now)
    message = engine.ingest({"post_type":"message", "message_type":"group", "group_id":123,
        "self_id":11, "user_id":22, "message_id":1, "time":now.timestamp()-60,
        "message":[{"type":"text", "data":{"text":"早安"}}]})
    class Capture(ModelsFixture):
        async def call(self, role, payload, **kwargs):
            if role == "chat":
                data = json.loads(payload[1]["content"][0]["text"])
                assert data["current_time"] == "2026-10-22T12:40:00+08:00"
                assert data["timezone"] == "Asia/Shanghai"
                assert data["targets"][0]["local_time"] == "2026-10-22T12:39:00+08:00"
                assert data["recent_chat"][0]["local_time"] == "2026-10-22T12:39:00+08:00"
            return await super().call(role, payload, **kwargs)
    engine.models = Capture()
    jid = engine.queue.enqueue("reply", {"group_id":"123", "messages":[vars(message)],
        "reply_id":"1", "reply_source_id":message.id, "source_message_ids":[message.id]},
        dedupe_key="local-time", priority=0, source_time=message.time)
    await engine.process(engine.queue.get(jid))
    assert "local_time" not in vars(message)
    store.close()


async def test_text_followup_receives_recent_same_conversation_image_analysis(tmp_path):
    import json
    from io import BytesIO

    from PIL import Image
    now = datetime(2026,10,22,13,tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda:now)
    image = engine.ingest({"post_type":"message","message_type":"group","group_id":123,
        "self_id":11,"user_id":22,"message_id":1,"time":now.timestamp()-2,
        "message":[{"type":"image","data":{"file":"fixture"}}]})
    followup = engine.ingest({"post_type":"message","message_type":"group","group_id":123,
        "self_id":11,"user_id":22,"message_id":2,"time":now.timestamp(),
        "message":[{"type":"text","data":{"text":"AI助手，这张图写了什么"}}]})
    from buwubot.conversations import RecallEvent
    for number, scope, timestamp in [(3,"999",now.timestamp()-1),
                                     (4,"123",now.timestamp()+1), (5,"123",now.timestamp()-1)]:
        engine.memory.archive.accept({"post_type":"message","message_type":"group","group_id":int(scope),
            "self_id":11,"user_id":33,"message_id":number,"time":timestamp,
            "message":[{"type":"image","data":{"file":"excluded"}}]},
            engine.settings.model_copy(update={"group_id":scope}))
    engine.memory.archive.accept(RecallEvent("123","5"),engine.settings)
    output=BytesIO();Image.new("RGB",(8,8),"red").save(output,format="PNG")
    asset=engine.media.save(output.getvalue())
    acquired=[]
    async def acquire(segment,channel):
        acquired.append(segment["data"]["file"])
        return asset
    engine.media.acquire=acquire
    class Models(ModelsFixture):
        async def call(self,role,payload,**kwargs):
            if role=="vision":
                return Completion("","aux",{"description":"red","visible_text":"字幕测试",
                    "category":"image","meaning":"image","confidence":1,"is_sticker":False})
            if role=="chat":
                data=json.loads(payload[1]["content"][0]["text"])
                assert len(data["image_analyses"]) == 1
                assert data["image_analyses"][0]["source_id"]==image.id
                assert data["image_analyses"][0]["analysis"]["visible_text"]=="字幕测试"
                assert data["image_analyses"][0]["asset_hash"]==asset["hash"]
                assert data["targets"][0]["id"]==followup.id
            return await super().call(role,payload,**kwargs)
    engine.models=Models();engine.memory.models=engine.models
    image_job = store.rows("SELECT id FROM jobs WHERE kind='image'")[0]["id"]
    await engine.process(engine.queue.get(image_job))
    async def no_redownload(*args):
        raise AssertionError("text follow-up must reuse saved image analysis")
    engine.media.acquire = no_redownload
    jid=engine.queue.enqueue("reply",{"group_id":"123","messages":[vars(followup)],
        "reply_id":followup.message_id,"reply_source_id":followup.id,"source_message_ids":[followup.id]},
        dedupe_key="image-followup",priority=0,source_time=followup.time)
    await engine.process(engine.queue.get(jid))
    assert acquired==["fixture"]
    assert qq.sent[0][2]==followup.message_id
    store.close()


@pytest.mark.parametrize('reverse_history', [False, True])
async def test_old_quoted_image_and_next_three_are_internal_tool_candidates(tmp_path, reverse_history):
    import json
    from io import BytesIO

    from PIL import Image

    from buwubot.conversations import RecallEvent

    now = datetime(2026, 10, 25, 13, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    assets, expected = {}, []
    def picture(number, scope='123', offset=-100):
        stream = BytesIO()
        Image.new('RGB', (8, 8), (number % 255, 20, 30)).save(stream, format='PNG')
        assets[str(number)] = engine.media.save(stream.getvalue())
        event = {'post_type':'message', 'message_type':'group', 'group_id':int(scope),
                 'self_id':11, 'user_id':33, 'message_id':number, 'time':now.timestamp()+offset,
                 'message':[{'type':'image', 'data':{'file':str(number)}}]}
        return engine.memory.archive.accept(event, engine.settings.model_copy(update={'group_id':scope}))
    pictures = {}
    for number in ([104,105,100,103] if reverse_history else [100,103,104,105]):
        pictures[number] = picture(number, offset=-100 if number == 100 else -90+number-103)
    expected = [pictures[number].id for number in (100,103,104,105)]
    picture(101, '999')  # Same neighborhood in another group must not enter.
    picture(102)
    engine.memory.archive.accept(RecallEvent('123', '102'), engine.settings)
    for number in range(20):
        engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
            'self_id':11, 'user_id':22, 'message_id':200+number, 'time':now.timestamp()-40+number,
            'message':[{'type':'text','data':{'text':'普通聊天'}}]})
    picture(999, offset=10)  # Future picture must not enter either.
    msg = engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'self_id':11, 'user_id':22, 'message_id':500, 'time':now.timestamp(),
        'message':[{'type':'reply','data':{'id':'100'}},
                   {'type':'text','data':{'text':'AI助手，从这个和下面三个里选喜欢的当头像'}}]})
    acquired = []
    async def acquire(segment, channel):
        name = segment['data']['file']
        acquired.append(name)
        return assets[name]
    async def analyze(digest, *args, **kwargs):
        return {'description':'候选图片', 'visible_text':'', 'confidence':1}
    engine.media.acquire, engine.media.analyze = acquire, analyze
    class Models(ModelsFixture):
        async def call(self, role, payload, **kwargs):
            if role == 'retrieval':
                assert set(json.loads(payload[-1]['content'])['speaker_ids']) == {'22', '33'}
            if role == 'chat':
                first = isinstance(payload[1]['content'], list)
                data = json.loads(payload[1]['content'][0]['text'] if first else payload[1]['content'])
                images = data['image_analyses']
                assert [i['source_id'] for i in images] == expected
                assert [i['asset_hash'] for i in images] == [assets[str(n)]['hash'] for n in (100,103,104,105)]
                assert data['quoted_messages'][0]['id'] == pictures[100].id
                if first:
                    return Completion('', engine.settings.primary_model,
                        {'tool':'qq_operation','tool_args':{'operation':'get_self'}})
                return Completion('', engine.settings.primary_model,
                    {'tool':'qq_operation','tool_args':{'operation':'update_self',
                     'fields':{'avatar':images[3]['asset_hash']}}})
            return await super().call(role, payload, **kwargs)
    engine.models = Models()
    engine.memory.models = engine.models
    async def profile(args):
        assert args['operation'] == 'get_self'
        return {'state':'succeeded','data':{'user_id':'11'}}
    engine.tools.handlers['qq_operation'] = profile
    jid = engine.queue.enqueue('reply', {'group_id':'123','messages':[vars(msg)],
        'reply_id':msg.message_id,'reply_source_id':msg.id,'source_message_ids':[msg.id]},
        dedupe_key='old-quoted-picture',priority=0,source_time=msg.time)
    await engine.process(engine.queue.get(jid))
    assert acquired == ['100','103','104','105']
    tool_id = store.rows("SELECT id FROM jobs WHERE kind='tool'")[0]['id']
    engine._tool_pause_until = 0  # Advance past the ingestion interruption guard for this continuation.
    await engine.process(engine.queue.get(tool_id))
    tool = engine.queue.get(tool_id)
    assert tool['payload']['tool_args']['fields']['avatar'] == assets['105']['hash']
    assert not qq.sent  # Only inspect tool selection; never change a real avatar as QA.
    store.close()


async def test_reply_without_at_wakes_and_planner_sees_original_but_may_stay_silent(tmp_path):
    import json

    now = datetime(2026, 10, 25, 13, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    original = engine.memory.archive.accept({'post_type':'message','message_type':'group',
        'group_id':123,'self_id':11,'user_id':33,'message_id':1,'time':now.timestamp()-1000,
        'message':[{'type':'text','data':{'text':'感觉很有人味'}}]},engine.settings)
    store.set_state('last_spoke', now.timestamp()-3600)
    msg = engine.ingest({'post_type':'message','message_type':'group','group_id':123,
        'self_id':11,'user_id':22,'message_id':2,'time':now.timestamp(),
        'message':[{'type':'reply','data':{'id':'1'}},
                   {'type':'text','data':{'text':'这位是木弓，他在夸你呢'}}]})
    assert not msg.called and not msg.name_mentioned
    assert engine._force_scan
    assert store.get_state('last_spoke') == now.timestamp()
    class Models(ModelsFixture):
        async def call(self, role, payload, **kwargs):
            assert role == 'planning'
            data = json.loads(payload[1]['content'])
            assert data['quoted_messages'][0]['id'] == original.id
            assert data['quoted_messages'][0]['user_id'] == '33'
            return Completion('', engine.settings.primary_model, {'replies':[],'silence_reason':'介绍信息已看到'})
    engine.models = Models()
    jid = engine.queue.enqueue('scan',{'group_id':'123','messages':[vars(msg)]},
        dedupe_key='unmentioned-quote',priority=1,source_time=msg.time)
    await engine.process(engine.queue.get(jid))
    assert not store.rows("SELECT id FROM jobs WHERE kind='reply'") and not qq.sent
    store.close()


@pytest.mark.parametrize(('text', 'quoted_author', 'priority'), [
    ('可以帮我看一下吗？', None, 0),
    ('我要哭哭了', 11, 1),
    ('我要哭哭了', 33, 2),
])
async def test_chat_routing_uses_the_message_address_and_help_cue(tmp_path, text, quoted_author, priority):
    now = datetime(2026, 11, 23, 20, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, _ = build(tmp_path, lambda: now)
    def event(mid, author, segments):
        return {'post_type':'message','message_type':'group','group_id':123,'self_id':11,
                'user_id':author,'message_id':mid,'time':now.timestamp()+mid-3,'message':segments}
    segments = []
    if quoted_author == 11:
        sent = engine.queue.enqueue('reply', {'group_id':'123','messages':[],
            'persona_id':engine.settings.persona_id,'persona_hash':engine.draft_fingerprint()},
            dedupe_key='quote-sent', priority=1, source_time=now.timestamp()-2)
        await engine.coordinator.send(sent, [{'type':'text','data':{'text':'刚才那句'}}],
                                      now=now.timestamp()-2)
        segments.append({'type':'reply','data':{'id':'ack-1'}})
    elif quoted_author:
        engine.memory.archive.accept(event(1, quoted_author, [{'type':'text','data':{'text':'刚才那句'}}]),
                                     engine.settings)
        segments.append({'type':'reply','data':{'id':'1'}})
    engine.ingest(event(2, 22, [*segments, {'type':'text','data':{'text':text}}]))
    await engine.plan_pending()
    job = engine.queue.claim(now.timestamp(), kinds=['reply' if quoted_author == 11 else 'scan'])
    assert job['priority'] == priority
    store.close()


async def test_help_request_promotes_existing_quoted_forward_without_promoting_other_media(tmp_path):
    from buwubot.coordinator import WorkPaused

    now = datetime(2026, 11, 23, 20, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, _ = build(tmp_path, lambda: now)
    try:
        def receive(mid, author, segments):
            return engine.ingest({'post_type':'message','message_type':'group','group_id':123,'self_id':11,
                'user_id':author,'message_id':mid,'time':now.timestamp()+mid-4,'message':segments})

        receive(1, 22, [{'type':'forward','data':{'id':'unrelated'}}])
        relevant = receive(2, 22, [{'type':'forward','data':{'id':'relevant'}}])
        request = receive(3, 22, [{'type':'reply','data':{'id':'2'}},
                                 {'type':'text','data':{'text':'帮我判断这个'}}])
        with pytest.raises(WorkPaused, match='转发'):
            engine._forward_sources_ready([request], engine.memory, 0)
        first = engine.queue.claim(now.timestamp(), kinds=['forward','forward-images'])
        assert first['payload']['source_id'] == relevant.id and first['priority'] == 0
        assert engine.queue.claim(now.timestamp(), kinds=['forward'])['priority'] == 3
    finally:
        store.close()


@pytest.mark.parametrize('sent_image', [False, True])
async def test_recall_uses_nested_quote_topic_and_reports_internal_memory(tmp_path, sent_image):
    import json

    now = datetime(2026, 11, 6, 20, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    archive = engine.memory.archive
    def incoming(mid, text, reply=None):
        parts = [{'type':'text','data':{'text':text}}]
        if reply:
            parts.insert(0, {'type':'reply','data':{'id':reply}})
        return archive.accept({'post_type':'message','message_type':'group','group_id':123,
            'self_id':11,'user_id':22,'message_id':mid,'time':now.timestamp(),
            'message':parts}, engine.settings)
    incoming(1, '打多少兆帕', '10')
    outgoing = engine.queue.enqueue('reply', {'persona_id':engine.settings.persona_id},
        dedupe_key='sent-encouragement', priority=0, source_time=now.timestamp()-10)
    sent_parts = [{'type':'text','data':{'text':'给花妈打气'}}]
    if sent_image:
        sent_parts.append({'type':'image','data':{'file':'missing-fixture.png'}})
    async def missing_image(*args):
        raise FileNotFoundError('fixture image is no longer available')
    engine.media.acquire = missing_image
    with store.transaction() as db:
        db.execute('INSERT INTO outgoing VALUES(?,?,?,?,?,?,?)', (outgoing, '123', None,
            json.dumps(sent_parts), now.timestamp()-10, 'sent', '10'))
    target = incoming(2, '查询看看还能不能记起来', '1')
    queries = []
    async def retrieve(query, **kwargs):
        queries.append(query)
        return [{'id':'evidence','content':'给花妈打气'}]
    engine.memory.retrieve = retrieve
    class Models(ModelsFixture):
        async def call(self, role, payload, **kwargs):
            if role == 'chat':
                data = json.loads(payload[1]['content'][0]['text'])
                assert data['memory'][0]['id'] == 'evidence'
                assert [m['text'] for m in data['quoted_messages']] == ['打多少兆帕', '给花妈打气']
                return Completion('', engine.settings.primary_model, {'text':'接的是刚才给花妈打气'})
            return await super().call(role, payload, **kwargs)
    engine.models = Models()
    jid = engine.queue.enqueue('reply', {'group_id':'123','messages':[vars(target)],
        'reply_id':target.message_id,'reply_source_id':target.id,'source_message_ids':[target.id]},
        dedupe_key='recall-quote-topic',priority=0,source_time=target.time)
    try:
        await engine.process(engine.queue.get(jid))
        assert queries == [f'{target.text} 打多少兆帕 给花妈打气']
        assert len(qq.sent) == 1
    finally:
        store.close()


async def test_name_substring_allows_planner_silence(tmp_path):
    now = datetime(2026,10,22,13,tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path,lambda:now)
    engine._last_scan = now.timestamp()
    class Silent(ModelsFixture):
        async def call(self,role,payload,**kwargs):
            if role == "planning":
                return Completion("","cn:deepseek-v4.1-flash",{"replies":[],"silence_reason":"引用提到名字，无需参与"})
            return await super().call(role,payload,**kwargs)
    engine.models = Silent()
    message = engine.ingest({"post_type":"message","message_type":"group","group_id":123,
        "self_id":11,"user_id":22,"message_id":1,"time":now.timestamp(),
        "message":[{"type":"text","data":{"text":"转述：他说AI助手今天很安静"}}]})
    assert message.name_mentioned and not message.called
    assert engine.status()["mode"] == "active"
    await engine.plan_pending()
    scan = engine.queue.claim(now.timestamp(),kinds=["scan"])
    assert scan and scan['payload']['messages'][0]['id'] == message.id
    await engine.process(scan)
    assert engine.queue.claim(now.timestamp(), kinds=["reply"]) is None
    assert not qq.sent
    store.close()


@pytest.mark.parametrize("kind", ["reply", "tool"])
@pytest.mark.parametrize("change_during_generation", [False, True])
async def test_core_edit_invalidates_unsent_draft_without_repeating_tool(
        tmp_path, kind, change_during_generation):
    from buwubot.memory import MemoryProposal, core_scope
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    mid = await engine.coordinator.commit(lambda: engine.memory.commit(MemoryProposal(
        group_id=core_scope("assistant"), persona_id="assistant", tier="core",
        content="称呼旧习惯", source_message_ids=["manual:test"]), manual=True,
        source_snapshots=[{"id":"manual:test","group_id":core_scope("assistant"),"origin":"admin"}]))
    calls, tool_calls = [], []
    async def edit_core():
        await engine.coordinator.commit(lambda: engine.memory.edit(
            mid, content="称呼新习惯", expected_revision=1))
    class Models(ModelsFixture):
        async def call(self, role, payload, **kwargs):
            if role == "chat":
                calls.append(role)
                if change_during_generation and len(calls) == 1:
                    await edit_core()
                return Completion("fixture", "ds", {"text":f"表达版本{len(calls)}"})
            return await super().call(role, payload, **kwargs)
    engine.models = Models()
    engine.memory.models = engine.models
    async def tool(payload):
        tool_calls.append(payload)
        return {"state":"succeeded", "message":"真实工具结果"}
    engine.tools.handlers["image_generate"] = tool
    # Pause final sending once while preserving the generated draft.
    engine.coordinator.send_allowed = lambda key: False
    jid = engine.queue.enqueue(kind, {"group_id":"123", "messages":[],
        "persona_id":"assistant", "tool_name":"image_generate", "tool_args":{}},
        dedupe_key="core-draft", priority=1, source_time=1)
    await engine.process(engine.queue.get(jid))
    assert not qq.sent and len(calls) == 1
    if not change_during_generation:
        await edit_core()
    engine.coordinator.send_allowed = lambda key: True
    await engine.process(engine.queue.get(jid))
    assert len(calls) == 2
    assert qq.sent[0][1][0]["data"]["text"] == "表达版本2"
    assert len(tool_calls) == (1 if kind == "tool" else 0)
    store.close()


@pytest.mark.parametrize("kind", ["reply", "tool"])
async def test_core_change_during_generation_is_held_before_first_send(tmp_path, kind):
    from buwubot.memory import MemoryProposal, core_scope
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    class Models(ModelsFixture):
        async def call(self, role, payload, **kwargs):
            if role == "chat":
                await engine.coordinator.commit(lambda: engine.memory.commit(MemoryProposal(
                    group_id=core_scope("assistant"), persona_id="assistant", tier="core",
                    content="生成期间新增核心习惯", source_message_ids=["manual:concurrent"]), manual=True,
                    source_snapshots=[{"id":"manual:concurrent","group_id":core_scope("assistant"),"origin":"admin"}]))
                return Completion("fixture", "ds", {"text":"已经过期的草稿"})
            return await super().call(role, payload, **kwargs)
    engine.models = Models()
    engine.memory.models = engine.models
    jid = engine.queue.enqueue(kind, {"group_id":"123", "messages":[], "persona_id":"assistant",
        "tool_result":{"state":"succeeded","message":"已完成","images":[]}},
        dedupe_key="core-during", priority=1, source_time=1)
    await engine.process(engine.queue.get(jid))
    assert not qq.sent
    assert engine.queue.get(jid)["state"] == "pending"
    assert not store.rows("SELECT * FROM outgoing")
    store.close()


@pytest.mark.parametrize("kind", ["reply", "tool"])
async def test_core_delete_after_restart_refreshes_draft_and_keeps_completed_result(tmp_path, kind):
    from buwubot.memory import MemoryProposal, core_scope
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    mid = await engine.coordinator.commit(lambda: engine.memory.commit(MemoryProposal(
        group_id=core_scope("assistant"), persona_id="assistant", tier="core",
        content="稍后会删除的核心习惯", source_message_ids=["manual:restart"]), manual=True,
        source_snapshots=[{"id":"manual:restart","group_id":core_scope("assistant"),"origin":"admin"}]))
    engine.coordinator.send_allowed = lambda key: False
    jid = engine.queue.enqueue(kind, {"group_id":"123", "messages":[], "persona_id":"assistant",
        "tool_result":{"state":"succeeded","message":"真实工具结果","images":[]}},
        dedupe_key="core-restart", priority=1, source_time=1)
    await engine.process(engine.queue.get(jid))
    assert engine.queue.get(jid)["payload"]["segments"] and not qq.sent
    store.close()
    store, engine, qq, models = build(tmp_path, lambda: now)
    await engine.coordinator.commit(lambda: engine.memory.delete(mid, expected_revision=1))
    await engine.process(engine.queue.get(jid))
    assert "chat" in models.calls and len(qq.sent) == 1
    assert engine.queue.get(jid)["state"] == "succeeded"
    store.close()


async def test_authoritative_persona_change_during_generation_blocks_stale_send(tmp_path):
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    class Models(ModelsFixture):
        async def call(self, role, payload, **kwargs):
            if role == "chat":
                cfg, revision = store.settings()
                cfg.persona = "管理页已修改的角色设定"
                await engine.coordinator.commit(lambda: store.save_settings(cfg, revision))
                return Completion("fixture", "ds", {"text":"旧人设草稿"})
            return await super().call(role, payload, **kwargs)
    engine.models = Models()
    engine.memory.models = engine.models
    jid = engine.queue.enqueue("reply", {"group_id":"123","messages":[]},
        dedupe_key="persona-authority", priority=1, source_time=1)
    await engine.process(engine.queue.get(jid))
    assert not qq.sent and engine.queue.get(jid)["state"] == "pending"
    store.close()


async def test_uncertain_send_is_reconciled_before_stale_draft_guard(tmp_path):
    import json
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    parts = [{"type":"text","data":{"text":"此前可能已发送"}}]
    jid = engine.queue.enqueue("reply", {"group_id":"123", "messages":[],
        "persona_id":"assistant", "persona_hash":"stale"},
        dedupe_key="uncertain-before-guard", priority=1, source_time=1)
    with store.transaction() as db:
        db.execute("INSERT INTO outgoing VALUES(?,?,?,?,?,'uncertain',NULL)",
                   (jid,"123",None,json.dumps(parts),100))
    async def history(*args, **kwargs):
        return [{"user_id":"11","message_id":"confirmed-old","time":100,"message":parts}]
    qq.history = history
    await engine.coordinator.send(jid,[{"type":"text","data":{"text":"不能重发的新草稿"}}])
    assert not qq.sent and engine.queue.get(jid)["state"] == "succeeded"
    row = store.rows("SELECT * FROM outgoing WHERE job_id=?", (jid,))[0]
    assert row["qq_message_id"] == "confirmed-old" and json.loads(row["segments"]) == parts
    store.close()


async def test_reconnect_recovers_all_history_pages_inside_the_same_second(tmp_path):
    import json

    import httpx

    from buwubot.conversations import ConversationRef
    from buwubot.qq import QQAdapter
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, _ = build(tmp_path, lambda: now)
    cursors=[]
    async def handler(request):
        body=json.loads(request.content)
        before=int(body.get("message_seq",205))
        cursors.append(body.get("message_seq"))
        records=[{"message_seq":seq,"message_id":seq,"time":now.timestamp()-5,
            "user_id":22,"sender":{"nickname":"验收群友"},
            "message":[{"type":"text","data":{"text":str(seq)}}]}
            for seq in range(min(before,205),max(0,before-100),-1)]
        return httpx.Response(200,json={"data":{"messages":records}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        engine.qq=QQAdapter(engine.settings,client=client)
        await engine._backfill_conversation(ConversationRef("group","123"))
    assert [row["id"] for row in store.rows("SELECT id FROM messages ORDER BY received_order")] == (
        [f"123:seq:{i}" for i in range(106,206)] +
        [f"123:seq:{i}" for i in range(7,106)] +
        [f"123:seq:{i}" for i in range(1,7)])
    assert cursors == [None,"106","7"]
    assert [m.text for m in engine.memory.archive.recent("123",limit=10)] == [
        str(i) for i in range(196,206)]
    store.close()


async def test_skipped_duplicate_tool_is_terminal_without_repeating_side_effect(tmp_path):
    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    calls = []
    async def handler(payload):
        calls.append(payload)
        return {'state': 'succeeded', 'message': 'done'}
    engine.tools.handlers['image_generate'] = handler
    jid = engine.queue.enqueue('tool', {'group_id': '123', 'messages': [],
        'persona_id': 'assistant', 'tool_name': 'image_generate', 'tool_args': {}},
        dedupe_key='terminal-duplicate-tool', priority=1, source_time=1)
    engine.queue.finish(jid, 'skipped_duplicate')
    await engine.process(engine.queue.get(jid))
    assert calls == [] and not qq.sent
    assert engine.queue.get(jid)['state'] == 'skipped_duplicate'
    store.close()


async def test_memory_lane_runs_while_images_block_and_old_context_jobs_close(tmp_path, monkeypatch):
    import asyncio

    import buwubot.engine as runtime

    now = datetime(2026, 10, 21, 9, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    engine.channels = runtime.ChannelRegistry()
    engine.channels.register('qq', lambda settings: QQFixture())
    monkeypatch.setattr(runtime, 'ModelClient', lambda settings, **kwargs: ModelsFixture())
    image_started, memory_done = asyncio.Event(), asyncio.Event()
    release_image = asyncio.Event()
    async def process(job):
        if job['kind'] == 'image':
            image_started.set()
            await release_image.wait()
        elif job['kind'] == 'memory':
            memory_done.set()
        elif job['kind'] == 'context':
            raise AssertionError('legacy context job should be closed during startup')
        engine.queue.finish(job['id'])
    monkeypatch.setattr(engine, 'process', process)
    for i in range(8):
        engine.queue.enqueue('image', {}, dedupe_key=f'image-block-{i}', priority=1, source_time=i)
        engine.queue.enqueue('memory', {}, dedupe_key=f'memory-wait-{i}', priority=2, source_time=i)
    context_job = engine.queue.enqueue('context', {}, dedupe_key='context-wait', priority=3, source_time=1)
    try:
        await engine._configure()
        async with asyncio.timeout(3):
            await image_started.wait()
            await memory_done.wait()
        assert engine.queue.get(context_job)['state'] == 'skipped_expired'
        assert not release_image.is_set()
        assert any(task.get_name() == 'bot-memory' for task in engine._workers)
    finally:
        for task in engine._workers:
            task.cancel()
        await asyncio.gather(*engine._workers, return_exceptions=True)
        if engine.models:
            await engine.models.close()
        if engine.qq:
            await engine.qq.close()
        store.close()


@pytest.mark.parametrize('quoted_source', ['external', 'same_batch', 'missing'])
async def test_quoted_member_memory_requires_review_even_for_secondary_tier(tmp_path, quoted_source):
    now = datetime(2026, 10, 25, 13, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'self_id':11, 'user_id':44, 'message_id':3, 'time':now.timestamp()-20,
        'message':[{'type':'text','data':{'text':'another member'}}]})
    original = engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'self_id':11, 'user_id':33, 'message_id':1, 'time':now.timestamp()-10,
        'message':[{'type':'text','data':{'text':'hello'}}]})
    introduction = engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'self_id':11, 'user_id':22, 'message_id':2, 'time':now.timestamp(),
        'message':[{'type':'reply','data':{'id':'1'}},
                   {'type':'text','data':{'text':'This is Mugong'}}]})
    roles = []
    async def call(role, payload, **kwargs):
        roles.append(role)
        data = {'memories':[{'subject_id':'44', 'content':'Wrong member identity',
            'tier':'secondary', 'source_message_ids':[introduction.id]}]} if role in {'auxiliary', 'memory'} else {
            'approved':False, 'reason':'Quoted author does not match the candidate'}
        return Completion('fixture', engine.settings.primary_model, data)
    models.call = call
    sources = [vars(original), vars(introduction)] if quoted_source == 'same_batch' else [vars(introduction)]
    if quoted_source == 'missing':
        with store.transaction() as db:
            db.execute('UPDATE messages SET recalled=1 WHERE id=?', (original.id,))
    jid = engine.queue.enqueue('memory', {'group_id':'123', 'messages':sources,
        'review_feedback':{'reason':'One correction was already attempted'}},
        dedupe_key='quoted-member-review', priority=2, source_time=introduction.time)
    try:
        await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)['state'] == 'pending'
        assert roles == ['memory', 'review']
        assert not store.rows('SELECT id FROM memories')
    finally:
        store.close()


@pytest.mark.parametrize('approved', [True, False])
async def test_memory_review_uses_feedback_across_restart_until_approved_or_exhausted(tmp_path, approved):
    now = datetime(2026, 10, 25, 13, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    source = engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'self_id':11, 'user_id':22, 'message_id':1, 'time':now.timestamp(),
        'message':[{'type':'text','data':{'text':'Please test changing your avatar'}}]})
    async def first(role, payload, **kwargs):
        return Completion('fixture', engine.settings.primary_model, {'memories':[{'subject_id':'22',
            'tier':'important','content':'Avatar change completed','source_message_ids':[source.id]}]}
            if role in {'auxiliary', 'memory'} else {'approved':False,'reason':'Only a request, no completion evidence'})
    models.call = first
    jid = engine.queue.enqueue('memory',{'group_id':'123','messages':[vars(source)]},
        dedupe_key='review-once',priority=2,source_time=source.time)
    try:
        await engine.process(engine.queue.get(jid))
        held = engine.queue.get(jid)
        assert held['state'] == 'pending' and not store.rows('SELECT id FROM memories')
        assert held['payload']['content_feedback']['reason'] == 'Only a request, no completion evidence'
        assert len(held['payload']['proposals']) == 1
    finally:
        store.close()
    store, engine, _, models = build(tmp_path, lambda: now)
    roles = []
    async def corrected(role, payload, **kwargs):
        import json
        roles.append(role)
        if role in {'auxiliary', 'memory'}:
            data = json.loads(payload[-1]['content'])
            assert data['review_feedback']['reason'] in {'Only a request, no completion evidence', 'Evidence checked'}
            return Completion('fixture',engine.settings.primary_model,{'memories':[{'subject_id':'22', 'tier':'secondary',
                'content':'User requested an avatar change test', 'source_message_ids':[source.id]}]})
        return Completion('fixture','reviewer',{'approved':approved,'reason':'Evidence checked'})
    models.call = corrected
    try:
        if approved:
            await engine.process(engine.queue.get(jid))
            assert engine.queue.get(jid)['state'] == 'succeeded'
            assert len(store.rows('SELECT id FROM memories')) == 1
            await engine.process(engine.queue.get(jid))
        else:
            for _ in range(2):
                await engine.process(engine.queue.get(jid))
                assert engine.queue.get(jid)['state'] == 'pending'
            await engine.process(engine.queue.get(jid))
            finished = engine.queue.get(jid)
            assert finished['state'] == 'skipped_ineligible'
            assert finished['payload']['content_corrections'] == 3
            assert finished['payload']['last_failure'] == 'Evidence checked'
            assert not store.rows('SELECT id FROM memories')
        assert roles == ['memory', 'review'] * (1 if approved else 3)
    finally:
        store.close()


async def test_chat_mood_updates_before_its_historical_candidate_and_uses_one_source(tmp_path):
    from buwubot.memory import MemoryProposal

    now = datetime(2026, 11, 24, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, models = build(tmp_path, lambda: now)
    store.set_state('memory_schema_version', 2)
    source = engine.ingest({'post_type':'message','message_type':'group','group_id':123,'self_id':11,
        'user_id':22,'message_id':1,'time':now.timestamp(),
        'message':[{'type':'text','data':{'text':'谢谢你陪我把这件事做完'}}]})
    mood = {'source_message_ids':[source.id],'valence':.6,'intensity':.65,'reason':'对方明确表达感谢',
        'emotions':{'happy':.3},'arousal':.2,
        'history':{'content':'对方感谢我的陪伴，我感到开心。','significance':.7,'confidence':.9}}
    async def call(role, *_args, **_kwargs):
        data = {'approved':True} if role == 'review' else {'replies':[],'mood':mood}
        return Completion('', 'reviewer' if role == 'review' else engine.settings.primary_model, data)
    models.call = call
    jid = engine.queue.enqueue('scan', {'group_id':'123','messages':[vars(source)]},
        dedupe_key='mood-scan', priority=0, source_time=source.time)
    try:
        await engine.process(engine.queue.get(jid))
        assert not qq.sent and not store.rows('SELECT id FROM memories')
        assert engine.memory.mood.view(now=now.timestamp())['intensity'] == pytest.approx(.65)
        row = store.rows("SELECT id FROM jobs WHERE dedupe_key LIKE 'chat-feeling:%'")[0]
        job = engine.queue.get(row['id'])
        draft = MemoryProposal.model_validate(job['payload']['proposals'][0])
        assert draft.feeling_strength == mood['intensity'] and draft.feeling_emotions == mood['emotions']
        await engine.process(job)
        assert len(store.rows("SELECT id FROM memories WHERE tier='feeling'")) == 1
        await engine._capture_chat_mood(job, engine.memory, {'mood':mood}, [source], engine.settings.primary_model)
        assert len(store.rows('SELECT id FROM mood_events')) == 1
        with store.transaction() as db:
            db.execute('UPDATE messages SET recalled=1 WHERE id=?', (source.id,))
        assert not engine.memory.mood.view(now=now.timestamp())['intensity']
    finally:
        store.close()


async def test_deep_feeling_threshold_and_reply_history_after_scan_mood(tmp_path):
    now = datetime(2026, 11, 24, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    store.set_state('memory_schema_version', 2)
    source = engine.ingest({'post_type':'message','message_type':'group','group_id':123,'self_id':11,
        'user_id':22,'message_id':1,'time':now.timestamp(),
        'message':[{'type':'text','data':{'text':'谢谢你一直陪着我'}}]})
    scan_job = {'id':'scan-1','payload':{'group_id':'123','persona_id':engine.settings.persona_id}}
    reply_job = {'id':'reply-1','payload':{'group_id':'123','persona_id':engine.settings.persona_id}}
    try:
        # 1. Mild mood (intensity < 0.6) updates present mood only; does not enqueue feeling history.
        mild = {'source_message_ids':[source.id],'valence':.5,'intensity':.45,'reason':'日常开心',
                'history':{'content':'普通开心','significance':.8,'confidence':.9}}
        await engine._capture_chat_mood(scan_job, engine.memory, {'mood':mild}, [source], engine.settings.primary_model)
        assert engine.memory.mood.view(now=now.timestamp())['intensity'] == pytest.approx(.45)
        assert not store.rows("SELECT id FROM jobs WHERE dedupe_key LIKE 'chat-feeling:%'")
        # 2. Follow-up reply with deep feeling (intensity >= 0.6 & significance >= 0.7) is NOT blocked by scan mood dedupe.
        deep = {'source_message_ids':[source.id],'valence':.8,'intensity':.75,'reason':'非常感动',
                'history':{'content':'对方认真感谢我的陪伴，我深受触动。','significance':.8,'confidence':.9}}
        await engine._capture_chat_mood(reply_job, engine.memory, {'mood':deep}, [source], engine.settings.primary_model)
        assert len(store.rows("SELECT id FROM jobs WHERE dedupe_key LIKE 'chat-feeling:%'")) == 1
        assert len(store.rows('SELECT id FROM mood_events')) == 1
    finally:
        store.close()


@pytest.mark.parametrize('cached', [False, True])
async def test_v2_missing_significance_is_sent_to_both_memory_stages(tmp_path, cached):
    import json

    now = datetime(2026, 11, 24, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    store.set_state('memory_schema_version', 2)
    source = engine.ingest({'post_type':'message','message_type':'group','group_id':123,'self_id':11,
        'user_id':22,'message_id':1,'time':now.timestamp(),
        'message':[{'type':'text','data':{'text':'我通常喝绿茶'}}]})
    draft = {'subject_id':'22','tier':'recent','content':'通常喝绿茶','source_message_ids':[source.id]}
    feedback = []
    async def call(role, messages, **kwargs):
        packet = json.loads(messages[-1]['content'])
        if packet['review_feedback']:
            feedback.append(role)
            assert 'significance' in packet['review_feedback']['schema_error']
            return Completion('', engine.settings.primary_model, {'memories':[draft | {'significance':.5}]})
        return Completion('', engine.settings.primary_model, {'memories':[draft]})
    models.call = call
    payload = {'group_id':'123','messages':[vars(source)]}
    if cached:
        payload |= {'proposals':[draft | {'group_id':'123','memory_schema_version':2}], 'applied':[]}
    jid = engine.queue.enqueue('memory', payload, dedupe_key='significance-feedback',
                               priority=3, source_time=source.time)
    try:
        await engine.process(engine.queue.get(jid))
        waiting = engine.queue.get(jid)
        assert waiting['state'] == 'pending'
        assert waiting['next_attempt'] <= now.timestamp() + 1
        assert waiting['payload']['failure_history'][-1]['stage'] == 'memory_output_validation'
        await engine.process(waiting)
        assert feedback == ['memory']
        assert engine.queue.get(jid)['state'] == 'succeeded'
        assert len(store.rows('SELECT id FROM memories')) == 1
    finally:
        store.close()


@pytest.mark.parametrize('corrected', [True, False])
async def test_low_memory_confidence_sends_specific_feedback_and_preserves_other_candidates(tmp_path, corrected):
    import json

    now = datetime(2026, 10, 25, 13, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    source = engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'self_id':11, 'user_id':22, 'message_id':1, 'time':now.timestamp(),
        'message':[{'type':'text','data':{'text':'I use Firefox and plan to try another browser'}}]})
    requests = []
    draft = {'subject_id':'22','tier':'secondary','source_message_ids':[source.id]}
    supported = draft | {'content':'Uses Firefox'}
    weak = draft | {'content':'Switched browsers','confidence':.70}

    async def call(role, messages, **kwargs):
        if role == 'review':
            return Completion('', 'checker', {'approved':True})
        feedback = json.loads(messages[-1]['content'])['review_feedback']
        if feedback:
            requests.append(feedback)
            candidates = [draft | {'content':'Plans to try another browser'}] if corrected else [weak]
        else:
            candidates = [weak, supported]
        return Completion('', engine.settings.primary_model, {'memories':candidates})

    models.call = call
    jid = engine.queue.enqueue('memory', {'group_id':'123','messages':[vars(source)]},
        dedupe_key='confidence-retry', priority=2, source_time=source.time)
    try:
        for _ in range(2 if corrected else 4):
            await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)['state'] == 'succeeded'
        assert len(requests) == (1 if corrected else 3)
        assert all('0.7 低于 0.75' in item['reason'] for item in requests)
        saved = {row['content'] for row in store.rows('SELECT content FROM memories')}
        assert saved == ({'Uses Firefox','Plans to try another browser'} if corrected else {'Uses Firefox'})
    finally:
        store.close()


@pytest.mark.parametrize('corrected', [True, False])
async def test_memory_output_retry_includes_schema_error_and_stops_when_repeat_invalid(tmp_path, corrected):
    import json

    from buwubot.memory import ReviewRequired

    now = datetime(2026, 10, 25, 13, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    source = engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'self_id':11, 'user_id':22, 'message_id':1, 'time':now.timestamp(),
        'message':[{'type':'text','data':{'text':'A test message'}}]})
    requests = []

    async def call(role, messages, **kwargs):
        requests.append(json.loads(messages[-1]['content']))
        return Completion('', engine.settings.primary_model,
                          {'memories': []} if corrected and len(requests) > 1 else {'items': []})

    models.call = call
    jid = engine.queue.enqueue('memory', {'group_id':'123', 'messages':[vars(source)]},
        dedupe_key='schema-retry', priority=2, source_time=source.time)
    try:
        await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)['state'] == 'pending'
        if corrected:
            await engine.process(engine.queue.get(jid))
            assert engine.queue.get(jid)['state'] == 'succeeded'
        else:
            for _ in range(7):
                await engine.process(engine.queue.get(jid))
                assert engine.queue.get(jid)['state'] == 'pending'
            with pytest.raises(ReviewRequired, match='仍无效'):
                await engine.process(engine.queue.get(jid))
        assert 'memories array' in requests[1]['review_feedback']['schema_error']
    finally:
        store.close()


@pytest.mark.parametrize('protected', ['manual', 'partial'])
async def test_memory_candidate_correction_preserves_manual_edits_and_committed_siblings(tmp_path, protected):
    from buwubot.memory import MemoryProposal

    now = datetime(2026, 10, 25, 13, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    message = engine.ingest({'post_type':'message', 'message_type':'group', 'group_id':123,
        'self_id':11, 'user_id':22, 'message_id':1, 'time':now.timestamp(),
        'message':[{'type':'text','data':{'text':'Please test changing your avatar'}}]})
    saved = MemoryProposal(group_id='123',subject_id='22',content='Original retained fact',
        source_message_ids=[message.id],snapshot_epoch=engine.memory.epoch())
    rejected = saved.model_copy(update={'content':'Unsupported completion','tier':'important'})
    mid = await engine.coordinator.commit(lambda:engine.memory.commit(saved))
    if protected == 'manual':
        await engine.coordinator.commit(lambda:engine.memory.edit(mid,content='User edited fact',expected_revision=1))
    calls = []
    async def reject(role, payload, **kwargs):
        calls.append(role)
        if role == 'review':
            return Completion('fixture','reviewer',{'approved':False,'reason':'Unsupported'})
        return Completion('fixture',engine.settings.primary_model,{'memories': []})
    models.call = reject
    proposals = [saved.model_dump(),rejected.model_dump()] if protected == 'partial' else [rejected.model_dump()]
    jid = engine.queue.enqueue('memory',{'group_id':'123','messages':[vars(message)],
        'proposals':proposals,'applied':[0] if protected == 'partial' else []},
        dedupe_key='review-protected',priority=2,source_time=message.time)
    before = engine.memory.get(mid)
    try:
        await engine.process(engine.queue.get(jid))
        if protected == 'partial':
            assert engine.queue.get(jid)['state'] == 'pending'
            await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)['state'] == ('succeeded' if protected == 'partial' else 'skipped_ineligible')
        assert 'content_feedback' not in engine.queue.get(jid)['payload']
        assert engine.memory.get(mid) == before
        assert calls == (['review','memory'] if protected == 'partial' else ['review'])
    finally:
        store.close()


def test_direct_groups_split_at_time_gaps_and_target_changes(tmp_path):
    now = datetime(2026, 10, 22, 13, tzinfo=ZoneInfo("Asia/Shanghai"))
    store, engine, _, _ = build(tmp_path, lambda: now)
    try:
        messages = []
        for mid, (age, target) in enumerate([(650, 11), (649, None), (340, 11), (339, 33)], 1):
            segments = [{'type':'at','data':{'qq':target}}] if target else []
            messages.append(engine.memory.archive.accept({'post_type':'message','message_type':'group',
                'group_id':123,'self_id':11,'user_id':22,'message_id':mid,'time':now.timestamp()-age,
                'message':segments + [{'type':'text','data':{'text':'hello'}}]}, engine.settings))
        engine._schedule_chat(messages, engine.memory)
        jobs = [engine.queue.get(row['id']) for row in store.rows("SELECT id FROM jobs WHERE kind='reply'")]
        assert sorted(job['payload']['source_message_ids'] for job in jobs) == sorted([
            [messages[0].id, messages[1].id], [messages[2].id]])
        scan = engine.queue.claim(now.timestamp(), kinds=['scan'])
        assert [m['id'] for m in scan['payload']['messages']] == [messages[3].id]
    finally:
        store.close()


async def test_unsent_ambient_reply_keeps_its_task_after_three_minutes(tmp_path):
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    try:
        jid = engine.queue.enqueue('reply', {'ambient_participation':True,
                                             'observation_until':now.timestamp() + 1},
            dedupe_key='stale-ambient', priority=1, source_time=now.timestamp() - 181)
        await engine._reply(engine.queue.get(jid))
        assert engine.queue.get(jid)['state'] == 'pending'
        assert not qq.sent
    finally:
        store.close()


async def test_worker_yields_between_immediately_completed_jobs(tmp_path):
    store, engine, _, _ = build(tmp_path, lambda: datetime(2026, 11, 12, 18,
        tzinfo=ZoneInfo('Asia/Shanghai')))
    processed = []
    observed = []
    engine.queue.claim = lambda *args, **kwargs: {'id':'test', 'payload':{}, 'replay':False}
    async def process(job):
        processed.append(job['id'])
        if len(processed) == 10:
            engine._stopping = True
    async def observe():
        observed.append(len(processed))
    engine.process = process
    try:
        await asyncio.gather(engine._worker(['reply']), observe())
        assert observed[0] < 10
    finally:
        store.close()


@pytest.mark.parametrize('reject_second', [True, False])
async def test_memory_worker_reviews_multiple_candidates_once(tmp_path, reject_second):
    import json

    now = datetime(2026, 10, 25, 13, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    message = engine.ingest({'post_type': 'message', 'message_type': 'group', 'group_id': 123,
        'self_id': 11, 'user_id': 22, 'message_id': 1, 'time': now.timestamp(),
        'message': [{'type': 'text', 'data': {'text': '我喜欢茶，不喜欢咖啡'}}]})
    calls = []

    async def call(role, payload, **kwargs):
        calls.append(role)
        data = json.loads(payload[-1]['content'])
        if role == 'memory':
            assert 'prepared_candidates' not in data
            return Completion('', engine.settings.primary_model, {
                'member_names': [{'user_id': '22', 'preferred_name': '阿茶'}],
                'memories': [{'subject_id': '22', 'tier': 'important', 'content': content,
                 'source_message_ids': ['M1'], 'confidence': .95} for content in ('喜欢茶', '不喜欢咖啡')]})
        assert not engine.memory.archive.preferred_names('123', {'22'})
        assert role == 'review' and kwargs['exclude_model'] == engine.settings.primary_model
        assert [entry['index'] for entry in data['candidates']] == [0, 1]
        assert data['member_names'] == [{'index': 2, 'user_id': '22', 'preferred_name': '阿茶'}]
        assert len(data['sources']) == 1
        return Completion('', 'reviewer', {'reviews': [
            {'index': 2, 'approved': False, 'reason': '喜欢茶不能证明称呼是阿茶'},
            {'index': 1, 'approved': not reject_second, 'reason': '核对否定'},
            {'index': 0, 'approved': True, 'reason': '原文支持'}]})

    models.call = call
    jid = engine.queue.enqueue('memory', {'group_id': '123', 'messages': [vars(message)]},
        dedupe_key='batch-review', priority=2, source_time=message.time)
    try:
        await engine.process(engine.queue.get(jid))
        assert calls == ['memory', 'review']
        job = engine.queue.get(jid)
        assert job['payload']['applied'] == ([0] if reject_second else [0, 1])
        assert job['state'] == ('pending' if reject_second else 'succeeded')
        assert not engine.memory.archive.preferred_names('123', {'22'})
        if reject_second:
            assert job['payload']['content_feedback']['index'] == 1
    finally:
        store.close()


async def test_rejected_first_candidate_does_not_delay_or_repeat_approved_memory(tmp_path):
    now = datetime(2026, 10, 25, 13, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, models = build(tmp_path, lambda: now)
    source = engine.ingest(command_message(engine, text='叫我阿茶，我喜欢茶'))
    names = [{'user_id': '22', 'preferred_name': '阿茶'}]
    batch = [{'subject_id': '22', 'tier': 'important', 'content': text,
              'source_message_ids': ['M1']} for text in ('喜欢咖啡', '喜欢茶')]
    models.call = AsyncMock(side_effect=[
        Completion('', engine.settings.primary_model, {'memories': batch, 'member_names': names}),
        Completion('', 'reviewer', {'reviews': [
            {'index': 0, 'approved': False, 'reason': '没有提到咖啡'},
            {'index': 2, 'approved': True, 'reason': '明确自称'},
            {'index': 1, 'approved': True, 'reason': '原文支持'}]}),
        Completion('', engine.settings.primary_model, {'memories': [], 'member_names': names}),
        Completion('', engine.settings.primary_model, {'memories': [], 'member_names': names}),
        Completion('', 'reviewer', {'reviews': [{'index': 0, 'approved': True}]}),
    ])
    try:
        for key in ('mixed', 'name-only'):
            jid = engine.queue.enqueue('memory', {'group_id': '123', 'messages': [vars(source)]},
                dedupe_key=key, priority=2, source_time=source.time)
            await engine.process(engine.queue.get(jid))
            if key == 'mixed':
                pending = engine.queue.get(jid)
                assert pending['payload']['applied'] == [1]
                assert pending['payload']['content_feedback']['index'] == 0
                await engine.process(pending)
            assert engine.memory.archive.preferred_names('123', {'22'}) == {'22': '阿茶'}
            if key == 'mixed':
                engine.memory.archive.set_preferred_name('123', '22', '')
        assert [row[0] for row in store.rows('SELECT content FROM memories')] == ['喜欢茶']
        assert [call.args[0] for call in models.call.await_args_list] == [
            'memory', 'review', 'memory', 'memory', 'review']
    finally:
        store.close()
