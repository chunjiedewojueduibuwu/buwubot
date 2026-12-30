import pytest
from fastapi.testclient import TestClient

from buwubot.app import create_app
from buwubot.channels import ChannelRegistry
from buwubot.config import WEB_CHAT
from buwubot.conversations import ConversationRef
from buwubot.runtime import InstanceLock


def test_unconfigured_service_runs_without_loading_ai_or_sending(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        response = client.get("/api/status")
        assert response.status_code == 200
        assert response.json()["mode"] == "setup"
        assert response.json()["embedding_loaded"] is False
        assert response.json()["pending_jobs"] == 0
        assert client.get("/api/chat/messages").json() == {"items": [], "can_send": False}
        assert client.post("/api/chat/messages", json={"text": "preview"}).status_code == 409


def test_fresh_start_with_empty_channel_registry(tmp_path):
    registry = ChannelRegistry()
    app = create_app(tmp_path, channels=registry)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        bot = app.state.bot
        assert bot.channels is app.state.coordinator.channels is registry
        assert registry.names == () and registry.active_channels() == ("web",)
        assert registry.resolve(ConversationRef.from_key(WEB_CHAT)) is bot.web
        assert bot.qq is None and bot._reader is None
        assert not bot.allowed() and not bot.qq_allowed()
        plugins = client.get("/api/plugins").json()
        assert plugins["items"] == []
        assert [item["name"] for item in plugins["available_tools"]] == ["search_chat_history"]
        assert client.get("/api/skill-plugins").json()["items"] == []
        assert client.post("/api/chat/messages", json={"text": "hello"}).status_code == 409
        assert not app.state.store.pending_count()
    assert not registry.active_channels()
    assert not bot.web.connected


def test_single_instance_lock_releases_after_exit(tmp_path):
    path = tmp_path / "bot.lock"
    with InstanceLock(path), pytest.raises(RuntimeError, match="already running"), InstanceLock(path):
        pass
    with InstanceLock(path):
        pass


def test_default_lifespan_starts_and_stops_the_engine_without_ai_configuration(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert app.state.bot is not None
        assert client.get("/api/status").json()["mode"] == "setup"
        assert app.state.bot.models.status == "unchecked"
    assert all(task.done() for task in app.state.bot._tasks + app.state.bot._workers)
