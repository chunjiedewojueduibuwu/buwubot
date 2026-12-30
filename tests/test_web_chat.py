"""Exercise the local inbox through the ASGI app and real queue workers."""

import asyncio
import json
from io import BytesIO

import httpx
import pytest
from media_plugins import media_package
from PIL import Image

from buwubot.app import create_app
from buwubot.channels import ChannelRegistry
from buwubot.config import WEB_ASSISTANT, WEB_CHAT, Settings
from buwubot.models import Completion, ModelClient
from buwubot.store import Store


@pytest.mark.parametrize("saved_qq", [False, True])
async def test_local_chat_without_installed_plugins(tmp_path, monkeypatch, saved_qq):
    cfg = Settings(persona="本地助手", workbuddy_key="fixture", runtime_enabled=True,
                   qq_enabled=saved_qq, group_id="123" if saved_qq else "",
                   self_id="11" if saved_qq else "")
    assert cfg.core_ready and cfg.ready == saved_qq
    store = Store(tmp_path / "bot.db")
    store.save_settings(cfg, store.settings()[1])
    store.close()

    prompts = []
    sticker_id = None
    started, release = asyncio.Event(), asyncio.Event()

    async def complete(self, role, payload, **kwargs):
        assert role != "vision"
        if role == "chat":
            assert ("sticker_id" in payload[0]["content"]) == bool(sticker_id)
            prompts.append(json.loads(payload[-1]["content"][0]["text"]))
            started.set()
            await release.wait()
            data = {"text": "你好，收到啦！"}
            if sticker_id:
                data["sticker_id"] = sticker_id
        elif role in {"memory", "auxiliary"}:
            data = {"memories": []}
        else:
            data = {"terms": [], "ids": []}
        return Completion("", cfg.primary_model, data)

    monkeypatch.setattr(ModelClient, "call", complete)
    app = create_app(tmp_path, channels=None if saved_qq else ChannelRegistry())
    endpoint = "/api/chat/messages"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        bot = app.state.bot
        assert not any(worker.get_name() == 'bot-stickers' for worker in bot._workers)
        assert bot.allowed() and not bot.qq_allowed() and bot.qq is None
        assert bot.channels.active_channels() == ("web",)
        assert (await client.get("/api/status")).json()["configured"]
        assert (await client.get(endpoint)).json() == {"can_send": True, "items": []}
        if saved_qq:
            plugins = app.state.skill_plugins
            await bot.coordinator.commit(lambda: plugins.install(media_package('stickers')))
            await bot.coordinator.commit(lambda: plugins.set_enabled('stickers', True, expected_revision=1))
            blocked = bot.queue.enqueue("reply", {"group_id": "123", "messages": []},
                                        dedupe_key="old-qq", priority=0, source_time=1)
            # Stale QQ settings must not route local chat to the QQ library.
            image = BytesIO()
            Image.new("RGB", (8, 8), "red").save(image, format="PNG")
            sticker_id = bot.media.save(image.getvalue())["hash"]
            sticker = await bot.coordinator.commit(lambda: bot.stickers.import_curated(
                sticker_id, category="开心", meaning="打招呼"))
            assert sticker["bot_id"] == "local"
        for invalid in ({"text": "   "}, {"text": "x" * 6001}, {"text": "hi", "group_id": "123"}):
            assert (await client.post(endpoint, json=invalid)).status_code == 422
        response = await client.post(endpoint, json={"text": "  你好\n<hello>  "})
        assert response.status_code == 202
        mid = response.json()["id"]
        assert mid.startswith("web:")
        await asyncio.wait_for(started.wait(), 5)
        pending = (await client.get(endpoint)).json()["items"]
        assert len(pending) == 1 and pending[0]["status"] == "running"
        assert pending[0]["id"] == mid and pending[0]["text"] == "你好\n<hello>"
        release.set()
        async with asyncio.timeout(5):
            while len(items := (await client.get(endpoint)).json()["items"]) < 2:
                await asyncio.sleep(0.01)
        assert [item["role"] for item in items] == ["user", "assistant"]
        assert items[1]["text"] == "你好，收到啦！" and items[1]["reply_to"] == mid
        assert items[1]["status"] == "sent"
        fields = {"id", "role", "time", "text", "status", "reply_to"}
        assert set(items[0]) == fields
        assert set(items[1]) == fields | ({"sticker_id"} if sticker_id else set())
        assert items[1].get("sticker_id") == sticker_id
        assert (await client.get(endpoint, params={"limit": 1})).json()["items"] == items[1:]
        assert (await client.get(endpoint, params={"limit": 201})).status_code == 422
        assert len(prompts) == 1 and prompts[0]["reply_destination"] == WEB_CHAT
        assert [tool["name"] for tool in prompts[0]["tools"]] == ["search_chat_history"]
        if sticker_id:
            assert [s["id"] for s in prompts[0]["stickers"]] == [sticker_id]
        else:
            assert "stickers" not in prompts[0] and "image_analyses" not in prompts[0]
        memory, _ = bot.services_for(WEB_CHAT)
        assert memory.settings.self_id == WEB_ASSISTANT
        assert memory.archive.context(memory.settings)[-1]["user_id"] == WEB_ASSISTANT
        context = await client.get("/api/memories", params={"tier": "context", "conversation_id": WEB_CHAT})
        assert {entry["user_id"] for entry in context.json()["items"]} == {"web:local", WEB_ASSISTANT}
        if saved_qq:
            assert bot.queue.get(blocked)["attempts"] == 0
            assert bot.settings.self_id == "11"

    # Preview can read the committed transcript after a restart, but cannot enqueue.
    preview = create_app(tmp_path, run_bot=False)
    async with (
        preview.router.lifespan_context(preview),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=preview), base_url="http://127.0.0.1") as client,
    ):
        assert (await client.get(endpoint)).json() == {"items": items, "can_send": False}
        assert (await client.post(endpoint, json={"text": "again"})).status_code == 409
