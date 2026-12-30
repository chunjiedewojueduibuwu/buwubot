"""Regression tests for SQLite hot paths and bounded replay."""

from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_memory import proposal, setup_memory

from buwubot.app import create_app
from buwubot.embedding import EmbeddingIndex
from buwubot.memory_graph import MemoryGraph
from buwubot.memory_recall import MemoryRecall


@pytest.fixture
def services(tmp_path):
    store, memory, coordinator = setup_memory(tmp_path)
    try:
        yield store, memory, coordinator
    finally:
        store.close()


def test_hot_indexes(services):
    store, _, _ = services
    expected = {
        "messages": {("group_id", "received_order"), ("group_id", "message_id", "time")},
        "outgoing": {("group_id", "status", "started_at"), ("group_id", "qq_message_id"),
                     ("status",)},
        "memory_distillations": {("target_id", "target_revision")},
        "memory_merge_recalls": {("memory_id", "recalled_at")},
        "jobs": {("kind", "state", "next_attempt", "priority", "source_time", "created_at")},
    }
    for table, columns in expected.items():
        indexes = {}
        for row in store.rows("SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name=?",
                              (table,)):
            info = store.rows("SELECT name FROM pragma_index_info(?) ORDER BY seqno", (row["name"],))
            indexes[tuple(col[0] for col in info)] = row["sql"]
        assert columns <= indexes.keys()
        if table == "outgoing":
            assert "where status='sent'" in indexes["group_id", "qq_message_id"].lower()


def test_idle_claim_and_wakeup(services):
    store, _, coordinator = services
    queue = coordinator.queue
    changed = queue.changed
    jid = queue.enqueue("scan", {}, dedupe_key="scan", priority=0, source_time=1)
    assert changed.is_set()
    changed = queue.changed
    queue.finish(jid, "pending", ready_at=10)
    assert changed.is_set()
    statements = []
    store.connection.set_trace_callback(statements.append)
    assert queue.claim(9) is None
    assert queue.claim(10, kinds=["memory"]) is None
    assert all(sql.startswith("SELECT") for sql in statements)
    assert queue.claim(10, kinds=["scan"])["id"] == jid
    assert statements.count("BEGIN IMMEDIATE") == 1


def test_get_many_aliases_and_context_query_count(services):
    store, memory, coordinator = services
    canonical = "123:id:1"
    with store.transaction() as db:
        db.execute("INSERT INTO message_aliases VALUES('alias',?,'test')", (canonical,))
        db.execute("UPDATE messages SET recalled=1 WHERE id=?", (canonical,))
    original = memory.archive.get(canonical)
    statements = []
    store.connection.set_trace_callback(statements.append)
    keys = [canonical, "alias", "alias", *(str(i) for i in range(1100))]
    assert memory.archive.get_many(keys) == {canonical: original, "alias": original}
    assert memory.archive.get_many([]) == {}
    assert len(statements) == 1
    assert memory.archive.recalled_ids(keys) == {canonical, "alias"}

    scope = {"group_id": "123", "persona_id": memory.settings.persona_id}
    messages = [{"id": "alias"}, {"id": "missing", "time": 100, "text": "fallback"}]
    replies = []
    for i in range(3):
        batch = coordinator.queue.enqueue("scan", scope | {"messages": messages},
                                          dedupe_key=f"scan:{i}", priority=0, source_time=i)
        replies.append(coordinator.queue.enqueue("reply", scope | {"batch_id": batch},
                                                 dedupe_key=f"reply:{i}", priority=0, source_time=i))
    statements.clear()
    contexts = memory.context_memory(now=101)
    assert len(statements) == 3
    assert [item["replies"][0]["job_id"] for item in contexts] == replies
    assert contexts[0]["messages"][0]["recalled"]
    assert contexts[0]["messages"][1]["text"] == "fallback"


async def test_outbox_coalesces_only_selected_revisions(services, tmp_path):
    store, memory, coordinator = services
    mid = await coordinator.commit(lambda: memory.commit(proposal()))
    await coordinator.commit(lambda: memory.edit(mid, content="updated", expected_revision=1))
    index = EmbeddingIndex(store, memory.settings, tmp_path)
    index.memory = Mock()
    index.memory.get_all.return_value = {"results": []}

    def concurrent_edit(*args, **kwargs):
        with store.transaction() as db:
            db.execute("UPDATE memories SET revision=3, content='latest' WHERE id=?", (mid,))
            db.execute("INSERT INTO index_outbox(memory_id,revision,operation) VALUES(?,3,'upsert')",
                       (mid,))

    index.memory.add.side_effect = concurrent_edit
    assert index._sync(20) == 2
    index.memory.add.assert_called_once()
    assert index.memory.add.call_args.args == ("updated",)
    assert index.memory.add.call_args.kwargs["metadata"]["revision"] == 2
    assert [row[0] for row in store.rows("SELECT state FROM index_outbox ORDER BY id")] == [
        "done", "done", "pending"]
    index.memory.add.side_effect = None
    assert index._sync(20) == 1
    assert index.memory.add.call_args.args == ("latest",)
    assert index._sync(20) == 0
    index.fingerprint = "second-index"
    assert index._sync(20) == 3
    assert index.memory.add.call_count == 3


async def test_local_projection_stops_after_ten_valid_results(services, monkeypatch):
    store, memory, coordinator = services
    store.set_state("memory_schema_version", 2)
    monkeypatch.setattr("buwubot.memory.time.time", lambda: 100)
    for i in range(15):
        fact = proposal().model_copy(update={
            "content": f"茶叶品种 {i}", "tier": "recent", "significance": .5,
            "memory_schema_version": 2, "event_time": 100})
        await coordinator.commit(lambda f=fact: memory.commit(f))

    def annotate(self, items, **kwargs):
        return [item | {"recall_signals": {"triggered": True, "cue": 1}} for item in items]

    projected = []

    def project(self, item, **kwargs):
        projected.append(item["id"])
        return None if len(projected) == 1 else {"id": item["id"]}

    monkeypatch.setattr(MemoryRecall, "annotate", annotate)
    monkeypatch.setattr(MemoryRecall, "project", project)
    found = await memory.retrieve("茶叶品种", subjects=["22"])
    assert len(projected) == 11
    assert [item["id"] for item in found] == projected[1:]


def test_graph_cache_is_scoped_to_one_traversal(services, monkeypatch):
    store, memory, _ = services
    graph = MemoryGraph(memory)
    settings = Mock(wraps=store.settings)
    record = Mock(return_value={"revision": 1})
    monkeypatch.setattr(store, "settings", settings)
    monkeypatch.setattr(graph, "_record", record)
    with store.transaction() as db:
        db.executemany(
            "INSERT INTO memory_graph_edges VALUES(?, '123', ?, 'a', 'b', 'link', '', 1, 1, ?)",
            [(key, memory.settings.persona_id, '[["m",1]]') for key in ("one", "two")])
    path = {"steps": [{"edge_id": "one"}, {"edge_id": "two"}]}
    assert graph.entity_path_current(path)
    settings.assert_called_once()
    record.assert_called_once_with("m")
    record.return_value = {"revision": 2}
    assert not graph.entity_path_current(path)
    assert settings.call_count == record.call_count == 2


def test_sql_sticker_and_member_pages(tmp_path):
    from media_plugins import enable_media

    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        enable_media(client, "stickers")
        state = client.app.state
        cfg, _ = state.store.settings()
        with state.store.transaction() as db:
            for digest, category, collection in [
                ("a", "one", "auto"), ("b", "one", "auto"), ("c", "two", "curated")
            ]:
                db.execute("INSERT INTO media VALUES(?,?,'image/png',1,1,NULL)", (digest, digest))
                db.execute("INSERT INTO stickers VALUES(?,?,?,'meaning','[]',1,1,?,?)",
                           (digest, cfg.group_id, category, state.stickers.account_id, collection))
            db.execute("INSERT INTO stickers VALUES('a',?,'other','meaning','[]',1,1,?,'auto')",
                       (cfg.group_id, cfg.self_id + "9"))
            db.executemany("INSERT INTO members(group_id,user_id,display_name,aliases,updated_at) "
                           "VALUES('123',?,'name','[]',1)",
                           [(uid,) for uid in ("2", "10", "3")])
        statements = []
        state.store.connection.set_trace_callback(statements.append)
        page = client.get("/api/stickers?category=one&collection=auto&offset=1&limit=1").json()
        assert page == {"items": [state.stickers.get("b")], "total": 2,
                        "counts": {"curated": 1, "auto": 2},
                        "can_import": True, "import_reason": ""}
        assert client.get("/api/sticker-categories?collection=auto").json() == {
            "items": [{"name": "one", "count": 2}]}
        assert client.get("/api/stickers?offset=30").json()["items"] == []
        members = client.get("/api/members?conversation_id=group:123&offset=1&limit=1").json()
        assert members["total"] == 3
        assert [row["user_id"] for row in members["items"]] == ["2"]
        assert members["items"][0]["aliases"] == []
        for table in ("stickers", "members"):
            assert any(f"FROM {table} " in sql and "LIMIT 1 OFFSET 1" in sql for sql in statements)
            assert any(f"COUNT(*) FROM {table} " in sql for sql in statements)
        assert any("GROUP BY category" in sql for sql in statements)
