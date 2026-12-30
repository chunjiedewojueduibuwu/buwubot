from fastapi.testclient import TestClient
from media_plugins import enable_media

from buwubot.app import create_app


def test_memory_search_filters_before_limit_and_uses_result_scope(tmp_path, monkeypatch):
    from buwubot.consolidation import MemoryConsolidation

    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        cfg = client.get("/api/config").json()
        client.patch("/api/config", json={"revision": cfg["revision"],
                                          "changes": {"group_id": "123", "group_ids": ["456"]}})
        store = client.app.state.store
        with store.transaction() as db:
            db.executemany(
                "INSERT INTO memories(id,group_id,subject_id,content,content_key,tier,tags,"
                "confidence,source_ids,created_at,updated_at,epoch) "
                "VALUES(?,'456',?,'needle 茶',?,?,'[]',1,'[]',1,?,1)",
                [(str(i), "22" if i % 2 else "33", str(i),
                  "important" if i % 2 == 0 else "secondary", i) for i in range(402)]
                + [("target", "22", "target", "important", 0)],
            )
        monkeypatch.setattr(MemoryConsolidation, "relations",
                            lambda self, mid: [self.memory.settings.group_id])
        statements = []
        store.connection.set_trace_callback(statements.append)
        for query in ("needle", "茶"):
            statements.clear()
            result = client.get("/api/memories", params={"query": query, "conversation_id": "all",
                                "tier": "important", "subject": "22"}).json()
            page_index = next(i for i, sql in enumerate(statements)
                              if sql.startswith("SELECT * FROM memories WHERE group_id IN"))
            count_index = next(i for i, sql in enumerate(statements)
                               if sql.startswith("SELECT count(*) n FROM memories WHERE group_id IN"))
            assert next(sql for sql in reversed(statements[:page_index])
                        if sql.startswith(("BEGIN", "COMMIT", "ROLLBACK"))).startswith("BEGIN")
            assert count_index > page_index
            assert "COMMIT" not in statements[page_index:count_index]
            assert any(s == "COMMIT" for s in statements[count_index + 1:])
            assert result["total"] == 1
            assert result["items"][0]["id"] == "target"
            assert result["items"][0]["relations"] == ["456"]
        store.connection.set_trace_callback(None)
        with store.transaction() as db:
            db.execute("UPDATE memories SET group_id='123' WHERE id='target'")
        page = client.get("/api/memories", params={"query": "needle 茶", "conversation_id": "all",
                          "tier": "important", "offset": 200, "limit": 2}).json()
        assert page["total"] == 202
        assert {item["id"] for item in page["items"]} == {"0", "target"}


def test_core_search_keeps_request_persona_after_query(tmp_path, monkeypatch):
    from buwubot.consolidation import MemoryConsolidation

    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        state = client.app.state
        settings, revision = state.store.settings()
        other = state.store.create_persona("other", "Other", "Another persona", ["Other"])
        record = client.post("/api/memories", json={
            "config_revision": revision, "content": "needle", "tier": "core"}).json()
        decode = state.memory.decode

        def switch_before_view(row):
            monkeypatch.setattr(state.memory, "decode", decode)
            state.memory.settings, _ = state.store.switch_persona("other", revision, other["revision"])
            return decode(row)

        monkeypatch.setattr(state.memory, "decode", switch_before_view)
        monkeypatch.setattr(MemoryConsolidation, "relations",
                            lambda self, mid: [self.memory.settings.persona_id])
        result = client.get("/api/memories", params={"tier": "core", "query": "needle"}).json()
        assert state.store.settings()[0].persona_id == "other"
        assert result["config_revision"] == revision
        assert result["items"][0]["id"] == record["id"]
        assert result["items"][0]["relations"] == [settings.persona_id]


def test_learning_management_is_persistent_paused_and_never_starts_network_in_setup(tmp_path):
    with TestClient(create_app(tmp_path),base_url="http://127.0.0.1:8765") as client:
        current=client.get("/api/config").json()
        assert not current["settings"]["learning_enabled"]
        assert "learning" not in client.get("/api/status").json()
        assert client.get("/api/learning").json()["status"] == "inactive"
        assert client.post("/api/learning", json={"url": "https://example.org/a"}).status_code == 409
        assert all(p["id"] != "learning" for p in client.get("/api/plugins").json()["items"])
        assert client.app.state.bot.learning is None
        assert not client.app.state.store.rows(
            "SELECT name FROM sqlite_master WHERE name IN ('learning_items','learning_notes')")
        from test_dice_and_activity_plugins import ROOT, _load_packager

        packages = _load_packager().package_activities(ROOT, tmp_path / "dist")
        package = next(p for p in packages if p.name.startswith("learning-"))
        installed = client.post("/api/activity-plugins/install", content=package.read_bytes(),
                                headers={"Content-Type": "application/zip"}).json()
        assert installed["category"] == "activity" and not installed["active"]
        assert client.get("/api/learning").json()["status"] == "inactive"
        entry, = client.get("/api/activity-plugins").json()["items"]
        assert entry["background"] and entry["page_id"] == "learning"
        assert {f["key"] for s in entry["settings_sections"] for f in s["fields"]} == {
            "learning_enabled", "learning_topics", "learning_sources", "learning_segment_seconds",
            "learning_extend_sleep", "learning_sleep_max_seconds"}
        endpoint = "/api/plugins/learning/settings"
        assert client.patch(endpoint, json={"revision": current["revision"],
                                           "changes": {"qq_enabled": True}}).status_code == 422
        changes = {"learning_enabled": True, "learning_topics": ["植物"],
                   "learning_sources": ["https://example.org/lesson"], "learning_segment_seconds": 90}
        saved = client.patch(endpoint, json={"revision": current["revision"], "changes": changes})
        assert saved.status_code == 200 and saved.json()["settings"]["learning_topics"] == ["植物"]
        status = client.get("/api/learning").json()
        assert status["active"] and status["status"] == "waiting_for_source"
        assert "learning.read" in status["message"] and not client.app.state.bot.learning_allowed()
        assert "learning" not in client.app.state.bot.channels.active_channels()
        response=client.post("/api/learning",json={"url":"https://www.bilibili.com/video/BV1234567890/","part":2})
        assert response.status_code==200
        item=response.json()
        assert item["part"]==2 and item["cursor_seconds"]==0
        assert client.post(f"/api/learning/{item['id']}/pause",json={}).status_code==200
        assert client.get("/api/learning").json()["items"][0]["state"]=="held"
        assert client.post(f"/api/learning/{item['id']}/resume",json={}).status_code==200
        assert client.get("/api/learning").json()["items"][0]["state"]=="queued"
        assert client.post("/api/learning",json={"url":"http://127.0.0.1/private"}).status_code==422
        assert client.get("/api/memories?conversation_id=knowledge:public").status_code==200
        enable_media(client, "stickers")
        assert client.get("/api/stickers?conversation_id=knowledge:public").status_code==422
        assert client.get("/api/status").json()["mode"]=="setup"
    with TestClient(create_app(tmp_path),base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/learning").json()["items"][0]["part"]==2
        activity, = client.get("/api/activity-plugins").json()["items"]
        disabled = client.patch("/api/activity-plugins/learning/enabled",
                                json={"revision": activity["revision"], "enabled": False}).json()
        assert not disabled["active"] and client.get("/api/learning").json()["status"] == "inactive"
        removed = client.request("DELETE", "/api/activity-plugins/learning?revision=" + str(disabled["revision"]), json={})
        assert removed.status_code == 200
        assert client.get("/api/activity-plugins").json()["items"] == []
        assert client.app.state.store.rows("SELECT part FROM learning_items")[0]["part"] == 2
        assert client.get("/api/config").json()["settings"]["learning_topics"] == ["植物"]


def test_config_changes_are_local_versioned_private_and_restart_persistent(tmp_path):
    base = "http://127.0.0.1:8765"
    with TestClient(create_app(tmp_path, run_bot=False), base_url=base) as client:
        initial = client.get("/api/config").json()
        response = client.patch("/api/config", json={"revision": initial["revision"], "changes": {
            "persona": "保持固定人设", "group_id": "123", "workbuddy_key": "never-return-this"}})
        assert response.status_code == 200
        assert "never-return-this" not in response.text
        assert response.json()["settings"]["workbuddy_key_set"]
        stale = client.patch("/api/config", json={"revision": initial["revision"],
                                                 "changes": {"persona": "错误覆盖"}})
        assert stale.status_code == 409
        cross_site = client.patch("/api/config", headers={"Origin": "https://evil.invalid"},
                                  json={"revision": 2, "changes": {"group_id": "999"}})
        assert cross_site.status_code == 403
        invalid = client.patch("/api/config", json={"revision": 2,
                                                    "changes": {"sticker_total": 0}})
        assert invalid.status_code == 422
    with TestClient(create_app(tmp_path, run_bot=False), base_url=base) as client:
        actual = client.get("/api/config").json()
        assert actual["settings"]["persona"] == "保持固定人设"
        assert actual["settings"]["group_id"] == "123"
        assert actual["revision"] == 2


def test_embedding_toggle_persists_without_loading_a_model_in_setup(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        current = client.get("/api/config").json()
        changed = client.put("/api/embedding/settings", json={"revision": current["revision"],
                              "changes": {"embedding_provider": "local"}})
        assert changed.status_code == 200
        assert client.get("/api/config").json()["settings"]["embedding_provider"] == "local"
        assert client.get("/api/status").json()["embedding_loaded"] is False
        assert client.get("/api/tools").json()["items"] == []
        assert client.get("/api/plugins").json()["available_tools"] == []


def test_management_routes_reject_external_host_and_serve_no_secret_to_html(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        assert client.get("/", headers={"Host": "evil.invalid"}).status_code == 403
        assert client.get("/").status_code == 200
        assert "workbuddy_key" not in client.get("/").text


def test_manual_retry_does_not_replay_finished_or_uncertain_sends(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        queue = client.app.state.coordinator.queue
        jid = queue.enqueue("memory", {}, dedupe_key="manual-retry", priority=2, source_time=1)
        queue.defer(jid, "需要检查", now=1, needs_attention=True)
        assert client.post(f"/api/jobs/{jid}/retry", json={}).status_code == 200
        assert queue.get(jid)["state"] == "pending"
        queue.finish(jid, "skipped_uncertain")
        assert client.post(f"/api/jobs/{jid}/retry", json={}).status_code == 409
        assert queue.get(jid)["state"] == "skipped_uncertain"
        assert client.get("/api/jobs?pending_only=true").json()["items"] == []


def test_retry_all_only_requeues_retryable_jobs(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        queue = client.app.state.coordinator.queue
        states = ("needs_attention", "retry_wait", "skipped_uncertain", "skipped_ineligible",
                  "succeeded", "running", "pending")
        jobs = {state: queue.enqueue("memory", {}, dedupe_key=state, priority=2, source_time=1)
                for state in states}
        for state, jid in jobs.items():
            queue.finish(jid, state)
        assert client.post("/api/jobs/retry-all", json={}).json() == {"requeued": 1}
        for state, jid in jobs.items():
            expected = "pending" if state == "retry_wait" else state
            assert queue.get(jid)["state"] == expected
        assert client.post("/api/jobs/retry-all", json={}).json() == {"requeued": 0}


def test_jobs_stopped_filter_and_summary_merge_attention(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        queue = client.app.state.coordinator.queue
        stopped_states = ("needs_attention", "failed_review", "skipped_uncertain", "abandoned")
        completed_states = ("succeeded", "skipped_ineligible", "skipped_expired", "skipped_silent",
                            "skipped_merged", "skipped_recalled")
        states = (*stopped_states, *completed_states, "retry_wait", "pending")
        for state in states:
            jid = queue.enqueue("memory", {}, dedupe_key=f"stop-{state}", priority=2, source_time=1)
            queue.finish(jid, state)
            if state in {"needs_attention", "failed_review", "retry_wait"}:
                with client.app.state.store.transaction() as db:
                    db.execute("UPDATE jobs SET last_error=? WHERE id=?", ("上游繁忙", jid))
        for group, expected in (("stopped", stopped_states), ("succeeded", completed_states)):
            page = client.get(f"/api/jobs?state={group}").json()
            assert {item["state"] for item in page["items"]} == set(expected)
            assert page["total"] == len(expected)
        summary = client.get("/api/jobs/summary").json()["items"]
        assert summary == [{"category": "上游繁忙", "retrying": 1, "stopped": 2}]


def test_capacity_confirmation_tracks_global_eviction_set_and_rolls_back_on_failure(tmp_path):
    from io import BytesIO

    from PIL import Image

    from buwubot.stickers import StickerCandidate
    with TestClient(create_app(tmp_path,run_bot=False),base_url="http://127.0.0.1:8765") as client:
        enable_media(client, "stickers")
        state=client.app.state
        def collect(color,when):
            buffer=BytesIO();Image.new("RGB",(16,16),color).save(buffer,format="PNG")
            asset=state.media.save(buffer.getvalue())
            client.portal.call(state.coordinator.commit,lambda:state.stickers.commit(StickerCandidate(
                asset_hash=asset["hash"],category="happy",meaning="clear",confidence=1,is_sticker=True),now=when))
        collect("red",1);collect("green",2)
        cfg=client.get("/api/config").json()
        body={"revision":cfg["revision"],"changes":{"sticker_total":1}}
        preview=client.patch("/api/config",json=body)
        assert preview.status_code==409
        first=preview.json()["detail"]["eviction_preview"]
        collect("blue",3)
        stale=client.patch("/api/config",json=body|{"confirm_evictions":True,"eviction_preview":first})
        assert stale.status_code==409
        assert client.get("/api/config").json()["revision"]==cfg["revision"]
        fresh=stale.json()["detail"]["eviction_preview"]
        state.store.connection.execute("CREATE TRIGGER fail_evict BEFORE DELETE ON stickers "
            "BEGIN SELECT RAISE(ABORT,'injected'); END")
        import sqlite3

        import pytest
        with pytest.raises(sqlite3.IntegrityError):
            client.patch("/api/config",json=body|{"confirm_evictions":True,"eviction_preview":fresh})
        assert client.get("/api/config").json()["revision"]==cfg["revision"]
        assert len(state.store.rows("SELECT * FROM stickers"))==3
        state.store.connection.execute("DROP TRIGGER fail_evict")
        saved=client.patch("/api/config",json=body|{"confirm_evictions":True,"eviction_preview":fresh})
        assert saved.status_code==200
        assert len(state.store.rows("SELECT DISTINCT id FROM stickers"))==1


def test_manual_memory_creation_has_honest_provenance_scope_and_version_guard(tmp_path):
    with TestClient(create_app(tmp_path,run_bot=False),base_url="http://127.0.0.1:8765") as client:
        cfg=client.get("/api/config").json()
        cfg=client.patch("/api/config",json={"revision":cfg["revision"],"changes":{"group_id":"123"}}).json()
        state=client.app.state
        state.memory.archive.accept({"post_type":"message","message_type":"group","group_id":123,
            "self_id":11,"user_id":22,"message_id":1,"time":1,"sender":{"nickname":"fixture"},
            "message":[{"type":"text","data":{"text":"hello"}}]},state.store.settings()[0])
        body={"config_revision":cfg["revision"],"content":"用户设定中的人物关系，不是共同经历",
              "subject_id":"22","role_memory":True,"tier":"important","tags":["初始设定"]}
        response=client.post("/api/memories?conversation_id=123",json=body)
        assert response.status_code==200
        memory=response.json()
        assert memory["group_id"]=="123" and memory["subject_id"]=="22"
        assert memory["tier"]=="important" and memory["persona_id"]==cfg["settings"]["persona_id"]
        assert all(s.startswith("manual:") for s in memory["source_message_ids"])
        assert state.store.rows("SELECT memory_id FROM memory_manual_guards WHERE memory_id=?",(memory["id"],))
        assert len(state.store.rows("SELECT id FROM messages"))==1
        again=client.post("/api/memories?conversation_id=123",json=body)
        assert again.status_code==200 and again.json()["id"]==memory["id"]
        assert client.post("/api/memories?conversation_id=999",json=body).status_code==422
        assert client.post("/api/memories?conversation_id=knowledge:public",json=body).status_code==422
        assert client.post("/api/memories?conversation_id=123",json=body|{"source_message_ids":["fake"]}).status_code==422
        client.patch("/api/config",json={"revision":cfg["revision"],"changes":{"persona":"changed"}})
        assert client.post("/api/memories?conversation_id=123",json=body|{"content":"stale"}).status_code==409
        assert len(state.store.rows("SELECT id FROM memories WHERE deleted=0"))==1
def test_memory_lineage_is_revision_bound_scoped_and_read_only(tmp_path):
    with TestClient(create_app(tmp_path,run_bot=False),base_url="http://127.0.0.1:8765") as client:
        cfg=client.get('/api/config').json()
        cfg=client.patch('/api/config',json={'revision':cfg['revision'],
            'changes':{'group_id':'123','group_ids':['456']}}).json()
        def create(scope,content,tier):
            return client.post('/api/memories?conversation_id='+scope,json={
                'config_revision':cfg['revision'],'content':content,'tier':tier}).json()['id']
        parent=create('123','近期原文','recent')
        target=create('123','精炼要点','secondary')
        foreign=create('456','其他群私有材料','secondary')
        store=client.app.state.store
        store.connection.executemany('INSERT INTO memory_distillations VALUES(?,?,?,?,?)',
            [(parent,1,target,1,100),(parent,1,foreign,1,100)])
        before=store.connection.total_changes
        items=client.get('/api/memories?conversation_id=123').json()['items']
        by_id={x['id']:x for x in items}
        assert by_id[target]['distillation_sources']==[{'memory_id':parent,'revision':1,
            'created_at':100,'current':True,'content':'近期原文','tier':'recent'}]
        assert by_id[parent]['distillation_targets'][0]['memory_id']==target
        assert foreign not in str(items) and '其他群私有材料' not in str(items)
        assert store.connection.total_changes==before
        changed=client.patch('/api/memories/'+parent,json={'revision':1,'content':'人工改过的原文'})
        assert changed.status_code==200
        items=client.get('/api/memories?conversation_id=123').json()['items']
        source=next(x for x in items if x['id']==target)['distillation_sources'][0]
        assert source['current'] is False and source['content'] is None


def test_members_paginate_after_combining_scopes(tmp_path):
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        revision = client.get("/api/config").json()["revision"]
        response = client.patch("/api/config", json={"revision": revision, "changes": {
            "group_id": "123", "group_ids": ["456"]}})
        assert response.status_code == 200
        state = client.app.state
        settings, _ = state.store.settings()
        state.memory.archive.sync_members([{"user_id": i} for i in range(100, 153)], settings)
        state.memory.archive.sync_members([{"user_id": 200}], settings.model_copy(update={"group_id": "456"}))
        first = client.get("/api/members?conversation_id=all").json()
        last = client.get("/api/members?conversation_id=all&offset=50&limit=4").json()
        assert first["total"] == last["total"] == 54
        assert len(first["items"]) == 50
        assert [row["user_id"] for row in last["items"]] == ["150", "151", "152", "200"]
        group = client.get("/api/members?conversation_id=group:123&offset=50&limit=2").json()
        assert group == {"total": 53, "items": last["items"][:2]}
        assert client.get("/api/members?offset=-1").status_code == 422
        assert client.get("/api/members?limit=201").status_code == 422


def test_sticker_import_checks_account_before_media_and_again_at_commit(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from buwubot.config import Settings

    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        state = client.app.state
        enable_media(client, "stickers", "vision")
        cfg = Settings(qq_enabled=True)
        state.store.save_settings(cfg, state.store.settings()[1])
        monkeypatch.setattr(state.activity_plugins, "is_enabled", lambda name: name == "qq")
        state.bot = SimpleNamespace(settings=cfg, models=object(), close=AsyncMock())
        save = Mock(return_value={"hash": "a" * 64})
        monkeypatch.setattr(state.media, "save", save)

        async def switch_account(*args, **kwargs):
            state.bot.settings.self_id = "22"
            return SimpleNamespace(category="happy", meaning="cat", tags=[])

        classify = AsyncMock(side_effect=switch_account)
        monkeypatch.setattr("buwubot.admin.classify", classify)
        body = {"content_base64": "Y2F0"}
        page = client.get("/api/stickers").json()
        assert not page["can_import"] and "QQ" in page["import_reason"]
        missing = client.post("/api/stickers/import", json=body)
        assert missing.status_code == 409
        assert missing.json()["detail"] == page["import_reason"]
        save.assert_not_called()
        classify.assert_not_called()

        state.bot.settings.self_id = "11"
        changed = client.post("/api/stickers/import", json=body)
        assert changed.status_code == 409
        save.assert_called_once_with(b"cat")
        classify.assert_awaited_once()
        assert not state.store.rows("SELECT id FROM stickers")


def test_core_pages_and_local_member_memory_without_plugins(tmp_path):
    from buwubot.config import WEB_CHAT
    from buwubot.web_chat import LocalWebChannel

    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1") as client:
        for endpoint in ("status", "config", "personas", "chat/messages", "memories?conversation_id=all",
                         "events", "jobs", "jobs/summary", "members",
                         "messages", "plugins", "skill-plugins", "activity-plugins"):
            assert client.get("/api/" + endpoint).status_code == 200, endpoint
        for endpoint in ("stickers", "sticker-categories"):
            assert client.get("/api/" + endpoint).status_code == 404, endpoint
        cfg = client.get("/api/config").json()
        saved = client.patch("/api/config", json={"revision": cfg["revision"],
                             "changes": {"mood_half_life_minutes": 120, "sticker_total": 42}})
        assert saved.status_code == 200
        state = client.app.state
        message = LocalWebChannel.incoming("hello", 1)
        state.memory.archive.accept(message, state.store.settings()[0])
        assert client.get("/api/messages").json()["items"][0]["user_id"] == message.user_id
        member = client.get("/api/members").json()["items"][0]
        assert member["user_id"] == message.user_id and member["group_id"] == WEB_CHAT
        assert client.patch("/api/members/" + message.user_id, json={
            "group_id": WEB_CHAT, "preferred_name": "朋友"}).status_code == 200
        body = {"config_revision": saved.json()["revision"], "tier": "recent",
                "subject_id": message.user_id, "content": "喜欢猫"}
        result = client.post("/api/memories", json=body)
        assert result.status_code == 200
        item = result.json()
        assert item["group_id"] == WEB_CHAT and item["subject_id"] == "web:local"
        assert client.patch("/api/memories/" + item["id"], json={
            "revision": item["revision"], "content": "喜欢小猫"}).status_code == 200
        invalid = client.post("/api/memories", json=body | {"subject_id": "web:unknown"})
        assert invalid.status_code == 422 and "QQ" not in invalid.text
