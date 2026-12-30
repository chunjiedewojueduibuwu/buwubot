"""Model tools run against a synthetic archive and the real plugin/configuration stores."""

import asyncio
from datetime import datetime

import pytest
from test_engine import build
from test_plugin_catalog import activity
from test_skill_plugins import package

from buwubot.config import WEB_CHAT
from buwubot.conversations import ConversationRef, Message, RecallEvent
from buwubot.schedule import SHANGHAI
from buwubot.skill_plugins import ActivityPlugins, SkillPlugins
from buwubot.store import Conflict


@pytest.fixture
async def bot(tmp_path):
    now = datetime(2026, 10, 21, 10, tzinfo=SHANGHAI)
    store, engine, _, _ = build(tmp_path, lambda: now, capabilities=())
    try:
        yield engine
    finally:
        await engine.close()
        store.close()


def visible(bot, destination):
    return {tool["name"] for tool in bot._chat_tools(destination)}


@pytest.fixture
async def learning(bot, tmp_path):
    cfg, revision = bot.store.settings()
    cfg.learning_enabled = True
    bot.store.save_settings(cfg, revision)
    bot.settings, bot.revision = bot.store.settings()
    bot._sync_channel_tools()
    assert "learning_schedule" not in bot.tools.handlers
    activities = bot.activity_plugins = ActivityPlugins(bot.store, tmp_path / "activities")
    manifest = activity(id="learning", channel_id="learning", name="自主学习")
    await bot.coordinator.commit(lambda: activities.install(
        manifest, known_channels=bot.channels.activity_names))
    bot._sync_channel_tools()
    return activities


async def test_learning_follows_activity_and_setting(bot, learning):
    bot._sync_channel_tools()
    for destination in (WEB_CHAT, "123", "private:22"):
        assert {"learning_schedule", "search_chat_history"} <= visible(bot, destination)

    bot.settings.learning_enabled = False
    bot._sync_channel_tools()
    assert "learning_schedule" not in bot.tools.handlers
    bot.settings.learning_enabled = True
    bot._sync_channel_tools()
    assert "learning_schedule" in bot.tools.handlers

    await bot.coordinator.commit(lambda: learning.set_enabled("learning", False, expected_revision=1))
    bot._sync_channel_tools()
    assert "learning_schedule" not in bot.tools.handlers
    await bot.coordinator.commit(lambda: learning.set_enabled("learning", True, expected_revision=2))
    bot._sync_channel_tools()
    assert "learning_schedule" in visible(bot, WEB_CHAT)
    await bot.coordinator.commit(lambda: learning.uninstall("learning", expected_revision=3))
    bot._sync_channel_tools()
    assert bot.store.settings()[0].learning_enabled
    assert "learning_schedule" not in {item["name"] for item in bot.tools.definitions()}
    assert "search_chat_history" in visible(bot, WEB_CHAT)


async def test_learning_schedule_normalizes_persists_and_wakes(bot, learning):
    invoke = bot.tools.invoke
    warning = "已加入学习计划，但当前尚未启用学习来源插件"
    for destination, args in [
        (WEB_CHAT, {"action": "enqueue_source", "url": "https://bilibili.com/video/BV1234567890"}),
        ("123", {"action": "add_topic", "topic": "  植物  "}),
    ]:
        bot.configuration_changed.clear()
        bot.store.set_state("learning_select_after", bot.clock().timestamp() + 300)
        result = await invoke("learning_schedule", args, destination=destination)
        assert result["state"] == "succeeded" and warning in result["message"]
        assert result["data"] == {"added": True, "ready": False}
        assert bot.configuration_changed.is_set()
        assert bot.store.get_state("learning_select_after") == 0

    cfg, revision = bot.store.settings()
    assert cfg.learning_topics == ["植物"]
    assert cfg.learning_sources == ["https://www.bilibili.com/video/BV1234567890/"]
    bot.configuration_changed.clear()
    for args in [{"action": "enqueue_source", "url": cfg.learning_sources[0]},
                 {"action": "add_topic", "topic": "植物"}]:
        duplicate = await invoke("learning_schedule", args, destination="private:22")
        assert not duplicate["data"]["added"]
    assert bot.store.settings()[1] == revision and not bot.configuration_changed.is_set()
    status = await invoke("learning_schedule", {"action": "status"}, destination=WEB_CHAT)
    assert status["data"] == {
        "topics": cfg.learning_topics, "sources": cfg.learning_sources,
        "topic_count": 1, "source_count": 1, "ready": False, "status": "waiting_for_source",
    }


async def test_learning_uses_live_source_capability(bot, learning, tmp_path):
    skills = SkillPlugins(bot.store, bot.tools, tmp_path / "skills")
    data = package(kind="capability", provides=[{"name": "learning.read", "handler": "sample_read"}])
    await bot.coordinator.commit(lambda: skills.install(data))
    await bot.coordinator.commit(lambda: skills.set_enabled("sample", True, expected_revision=1))
    result = await bot.tools.invoke("learning_schedule", {"action": "status"}, destination="123")
    assert result["data"]["ready"] and result["data"]["status"] == "idle"
    await bot.coordinator.commit(lambda: skills.set_enabled("sample", False, expected_revision=2))
    result = await bot.tools.invoke("learning_schedule", {"action": "status"}, destination="123")
    assert not result["data"]["ready"]


async def test_learning_validation_and_capacity(bot, learning):
    cfg, revision = bot.store.settings()
    for args in [
        {"action": "enqueue_source", "url": "http://example.org/"},
        {"action": "enqueue_source", "url": "https://127.0.0.1/test"},
        {"action": "enqueue_source", "url": "https://user@example.org/test"},
        {"action": "enqueue_source"}, {"action": "add_topic", "topic": "  "},
        {"action": "add_topic", "topic": "a" * 201}, {"action": "clear"},
        {"action": "status", "topic": "unexpected"},
    ]:
        assert (await bot.tools.invoke("learning_schedule", args))["state"] == "failed"
    assert bot.store.settings()[1] == revision
    cfg.learning_topics = [str(i) for i in range(12)]
    cfg.learning_sources = [f"https://example.org/{i}" for i in range(30)]
    full = bot.store.save_settings(cfg, revision)
    for args in [{"action": "enqueue_source", "url": "https://example.org/next"},
                 {"action": "add_topic", "topic": "new"}]:
        result = await bot.tools.invoke("learning_schedule", args)
        assert result["state"] == "failed" and "上限" in result["message"]
    assert bot.store.settings()[1] == full and not bot.configuration_changed.is_set()


async def test_learning_preserves_intervening_settings_and_rolls_back_conflict(bot, learning, monkeypatch):
    async with bot.coordinator.lock:
        task = asyncio.create_task(bot.tools.invoke("learning_schedule", {"action": "add_topic", "topic": "新方向"}))
        await asyncio.sleep(0)
        cfg, revision = bot.store.settings()
        cfg.learning_topics = ["已有方向"]
        cfg.retention_days = 19
        bot.store.save_settings(cfg, revision)
    assert (await task)["state"] == "succeeded"
    current, revision = bot.store.settings()
    assert current.retention_days == 19 and current.learning_topics == ["已有方向", "新方向"]

    def stale(*args):
        raise Conflict("stale")

    bot.configuration_changed.clear()
    bot.store.set_state("learning_select_after", 123)
    monkeypatch.setattr(bot.store, "save_settings", stale)
    result = await bot.tools.invoke("learning_schedule", {"action": "add_topic", "topic": "未保存"})
    assert result["state"] == "failed" and bot.store.settings()[1] == revision
    assert not bot.configuration_changed.is_set() and bot.store.get_state("learning_select_after") == 123


async def test_stale_schedule_request_cannot_write_after_disable(bot, learning):
    async with bot.coordinator.lock:
        task = asyncio.create_task(bot.tools.invoke(
            "learning_schedule", {"action": "add_topic", "topic": "晚到的请求"}))
        await asyncio.sleep(0)
        cfg, revision = bot.store.settings()
        cfg.learning_enabled = False
        bot.store.save_settings(cfg, revision)
    assert (await task)["state"] == "failed"
    assert not bot.store.settings()[0].learning_topics
    assert not bot.configuration_changed.is_set()


def archive_message(bot, mid, text, *, key="123", sender="22", age=0, order=None):
    cfg = bot.settings.model_copy(update={"private_ids": ["22"]})
    message = Message(id=f"{key}:id:{mid}", message_id=str(mid), group_id=key,
                      user_id=sender, self_id=cfg.self_id, time=bot.clock().timestamp() - age,
                      display_name="松树" if sender == "22" else "柏树", nickname="Pine" if sender == "22" else "Fir",
                      text=text, segments=[], source_order=order)
    assert bot.memory.archive.accept(message, cfg)


async def test_history_filters_and_recalled_messages(bot):
    archive_message(bot, 1, "旧的种子", age=2 * 86400)
    archive_message(bot, 2, "种子发芽", age=300)
    archive_message(bot, 3, "种子开花", sender="33", age=30)
    archive_message(bot, 4, "撤回的种子")
    bot.memory.archive.accept(RecallEvent("123", "4"), bot.settings)
    bot.memory.archive.set_preferred_name("123", "22", "园丁")
    bot.memory.archive.accept(bot.web.incoming("本地种子", bot.clock().timestamp()), bot.settings)
    before = bot.store.connection.total_changes
    history = await bot.tools.invoke("search_chat_history", {"query": "种子", "days": 1}, destination="123")
    assert history["data"]["conversation"] == "group:123"
    items = history["data"]["items"]
    assert [item["text"] for item in items] == ["种子开花", "种子发芽"]
    assert items[0]["time"] > items[1]["time"]
    assert items[1]["sender_id"] == "22" and items[1]["sender_name"] == "松树"
    for sender in ("22", "松树", "pine", "园丁"):
        result = await bot.tools.invoke("search_chat_history", {"sender": sender}, destination="group:123")
        assert [item["text"] for item in result["data"]["items"]] == ["种子发芽", "旧的种子"]
    missing = await bot.tools.invoke("search_chat_history", {"query": "开花", "sender": "22"}, destination="123")
    assert missing["data"]["items"] == []
    assert bot.store.connection.total_changes == before


async def test_history_uses_source_order_and_skips_transport_aliases(bot):
    archive_message(bot, 1, "记录乙", order=2)
    archive_message(bot, 2, "记录甲", order=1)
    archive_message(bot, 3, "记录乙", order=3)
    with bot.store.transaction() as db:
        db.execute("INSERT INTO message_aliases VALUES(?,?,?)", ("123:id:3", "123:id:1", "snowluma"))
    result = await bot.tools.invoke("search_chat_history", {"query": "记录"}, destination="123")
    assert [item["text"] for item in result["data"]["items"]] == ["记录乙", "记录甲"]


async def test_history_current_and_explicit_conversation(bot):
    archive_message(bot, 1, "群聊计划")
    archive_message(bot, 2, "私聊计划", key="private:22")
    bot.memory.archive.accept(bot.web.incoming("本地计划", bot.clock().timestamp()), bot.settings)
    for destination, target, expected in [
        (WEB_CHAT, " ", "本地计划"), ("private:22", "", "私聊计划"),
        (ConversationRef.from_key("123"), "", "群聊计划"),
        (WEB_CHAT, "123", "群聊计划"), (WEB_CHAT, "qq:group:123", "群聊计划"),
        ("123", "private:22", "私聊计划"), ("123", "web", "本地计划"),
    ]:
        result = await bot.tools.invoke("search_chat_history", {"query": "计划", "conversation": target},
                                        destination=destination)
        assert [item["text"] for item in result["data"]["items"]] == [expected]


async def test_history_limits_literal_substrings_and_validation(bot):
    for i in range(32):
        archive_message(bot, i, f"{i} " + "a" * 300 + "%_needle" + "b" * 500, age=i)
    for args, count in [({}, 12), ({"limit": 1}, 1), ({"limit": 30}, 30)]:
        result = await bot.tools.invoke("search_chat_history", {"query": "%_needle"} | args, destination="123")
        assert len(result["data"]["items"]) == count
        assert all("%_needle" in x["text"] and len(x["text"]) <= 240 for x in result["data"]["items"])
    result = await bot.tools.invoke("search_chat_history", {"query": "a__needle"}, destination="123")
    assert not result["data"]["items"]
    for args in [{}, {"sender": " ", "query": "  "}, {"days": 3}, {"query": "a", "days": 0},
                 {"query": "a", "days": 366}, {"query": "a", "limit": 0}, {"query": "a", "limit": 31},
                 {"query": "a", "limit": True}, {"query": "a", "conversation": "all"},
                 {"query": "a", "other": "invalid"}]:
        assert (await bot.tools.invoke("search_chat_history", args, destination="123"))["state"] == "failed"
