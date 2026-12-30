import asyncio
import json
import sqlite3

import pytest

from buwubot.channels import ChannelRegistry
from buwubot.config import WEB_ASSISTANT, WEB_CHAT, Settings
from buwubot.coordinator import Coordinator, JobQueue
from buwubot.qq import MessageArchive, QQError, SendUncertain
from buwubot.store import Store
from buwubot.web_chat import LocalWebChannel, chat_history


@pytest.mark.parametrize("recovery_turn", [True, False])
def test_claim_skips_unavailable_destinations_without_charging_attempts(tmp_path, recovery_turn):
    store = Store(tmp_path / "bot.db")
    queue = JobQueue(store)
    try:
        first, second, local = [
            queue.enqueue("reply", {"group_id": key}, dedupe_key=key, priority=i, source_time=i)
            for i, key in enumerate(("123", "private:22", WEB_CHAT))
        ]
        result = queue.claim(100, kinds=["reply"], prefer_fresh=True, recovery_turn=recovery_turn,
                             accept=lambda job: job["payload"]["group_id"] == WEB_CHAT)
        assert result["id"] == local and not result["replay"]
        assert queue.claim(100, accept=lambda job: False) is None
        assert all(queue.get(jid)["attempts"] == 0 for jid in (first, second))
        assert queue.claim(100)["id"] == first
        assert queue.claim(100)["id"] == second
    finally:
        store.close()


async def test_local_receipt_recovery_does_not_need_external_history(tmp_path):
    store = Store(tmp_path / "bot.db")
    registry = ChannelRegistry()
    registry.bind("web", LocalWebChannel())
    cfg = Settings(runtime_enabled=True, group_id="123", self_id="11", qq_enabled=True)
    coordinator = Coordinator(store, None, cfg, channels=registry)
    try:
        for key in ("123", WEB_CHAT):
            jid = coordinator.queue.enqueue("reply", {"group_id": key, "persona_id": cfg.persona_id},
                                            dedupe_key=key, priority=0, source_time=1)
            with store.transaction() as db:
                db.execute("INSERT INTO outgoing(job_id,group_id,segments,started_at,status) "
                           "VALUES(?,?,?,100,'inflight')",
                           (jid, key, json.dumps([{"type": "text", "data": {"text": "ok"}}])))
        assert chat_history(store, 80) == []
        await coordinator.recover()
        await coordinator.recover()
        items = chat_history(store, 80)
        assert len(items) == 1 and items[0]["text"] == "ok"
        assert store.rows("SELECT status FROM outgoing WHERE group_id='123'")[0][0] == "inflight"
        rows = store.rows("SELECT payload FROM jobs WHERE kind='memory'")
        assert len(rows) == 1
        own = json.loads(rows[0][0])["messages"][-1]
        assert own["group_id"] == WEB_CHAT and own["user_id"] == own["self_id"] == WEB_ASSISTANT
        # Retention keeps the delivery record but clears its text.
        with store.transaction() as db:
            db.execute("UPDATE outgoing SET segments='[]' WHERE group_id=?", (WEB_CHAT,))
        assert chat_history(store, 80) == []
    finally:
        await registry.deactivate("web")
        store.close()


@pytest.mark.parametrize(("prefix", "limit"), [("memory:", 30), ("image-memory:", 8)])
def test_memory_claim_merges_only_fresh_same_scope_and_kind(tmp_path, prefix, limit):
    store = Store(tmp_path / "bot.db")
    queue = JobQueue(store)

    def enqueue(index, *, scope="123", key=prefix, context=()):
        messages = [{"id": str(i), "time": i} for i in (*context, index)]
        return queue.enqueue("memory", {"group_id": scope, "messages": messages,
                                        "context_ids": [str(i) for i in context]},
                             dedupe_key=key + str(index), priority=2, source_time=index)

    try:
        first = enqueue(1)
        foreign = enqueue(2, scope="456")
        other = enqueue(3, key="forward-memory:")
        retry = enqueue(4)
        with store.transaction() as db:
            db.execute("UPDATE jobs SET attempts=1 WHERE id=?", (retry,))
        same = [enqueue(i, context=(1,) if prefix == "memory:" else ())
                for i in range(5, limit + 5)]

        job = queue.claim(100, kinds=["memory"])

        assert job["id"] == first
        assert job["payload"]["context_ids"] == []
        assert [m["id"] for m in job["payload"]["messages"]] == ["1", *map(str, range(5, limit + 4))]
        assert all(queue.get(jid)["state"] == "skipped_merged" for jid in same[:-1])
        assert all(queue.get(jid)["state"] == "pending" for jid in (foreign, other, retry, same[-1]))
    finally:
        store.close()


def test_chat_claim_prefers_fresh_work_without_discarding_retry(tmp_path):
    store = Store(tmp_path / "bot.db")
    queue = JobQueue(store)
    try:
        old = queue.enqueue("reply", {}, dedupe_key="old", priority=1, source_time=100)
        queue.defer(old, "temporary", now=100, retry_after=30)
        assert queue.retry(old)
        legacy = queue.enqueue("scan", {}, dedupe_key="legacy", priority=0, source_time=150)
        with store.transaction() as db:
            db.execute("UPDATE jobs SET attempts=1 WHERE id=?", (legacy,))
        fresh = queue.enqueue("scan", {}, dedupe_key="fresh", priority=1, source_time=200)
        later = queue.enqueue("scan", {}, dedupe_key="later", priority=1, source_time=999)
        kinds = ["scan", "reply"]
        assert queue.claim(1000, kinds=kinds, prefer_fresh=True)["id"] == legacy
        assert queue.claim(1000, kinds=kinds, prefer_fresh=True)["id"] == fresh
        assert queue.claim(1000, kinds=kinds, prefer_fresh=True, recovery_turn=True)["id"] == old
        assert queue.claim(1000, kinds=kinds, prefer_fresh=True)["id"] == later
    finally:
        store.close()


def test_stopped_job_is_audit_only_and_repeated_success_is_recorded(tmp_path):
    store = Store(tmp_path / 'bot.db')
    queue = JobQueue(store)
    try:
        stopped = queue.enqueue('memory', {}, dedupe_key='stopped', priority=2, source_time=1)
        recovered = queue.enqueue('memory', {}, dedupe_key='recovered', priority=2, source_time=1)
        queue.defer(stopped, 'invalid output after corrections', now=1, review_only=True)
        assert queue.get(stopped)['state'] == 'failed_review'
        assert not queue.retry(stopped)
        for i in range(3):
            queue.defer(recovered, 'temporary fault', now=i)
        queue.finish(recovered)
        queue.finish(recovered)
        assert len(store.rows("SELECT id FROM events WHERE summary='任务经过多轮重试后完成'")) == 1
        assert queue.claim(1000) is None
    finally:
        store.close()


def test_gateway_recovery_requeues_only_healthy_lanes_and_real_gateway_failures(tmp_path):
    store = Store(tmp_path / "bot.db")
    queue = JobQueue(store)
    try:
        scan = queue.enqueue("scan", {}, dedupe_key="scan", priority=1, source_time=1)
        memory = queue.enqueue("memory", {}, dedupe_key="memory", priority=2, source_time=1)
        rejected = queue.enqueue("memory", {}, dedupe_key="rejected", priority=2, source_time=1)
        queue.defer(scan, "gateway HTTP 403", now=1, needs_attention=True)
        queue.defer(memory, "模型认证或配置需要修复", now=1, needs_attention=True)
        queue.defer(rejected, "记忆审核未通过：证据不足", now=1, needs_attention=True)
        assert queue.recover_gateway_jobs(60, primary=True, auxiliary=False) == 1
        assert queue.get(scan)["state"] == "pending"
        assert queue.get(memory)["state"] == "needs_attention"
        assert queue.recover_gateway_jobs(120, primary=True, auxiliary=True) == 1
        assert queue.get(memory)["state"] == "pending"
        assert queue.get(rejected)["state"] == "needs_attention"
    finally:
        store.close()


def test_queue_priority_deduplication_and_failure_survive_restart(tmp_path):
    path = tmp_path / "bot.db"
    store = Store(path)
    queue = JobQueue(store)
    ordinary = queue.enqueue("reply", {"text": "old"}, dedupe_key="a", priority=1, source_time=1)
    called = queue.enqueue("reply", {"text": "called"}, dedupe_key="b", priority=0, source_time=2)
    assert queue.enqueue("reply", {"text": "duplicate"}, dedupe_key="a", priority=1,
                         source_time=1) == ordinary
    assert queue.claim(100)["id"] == called
    queue.defer(called, "rate limited", now=100, retry_after=120)
    store.close()
    store = Store(path)
    queue = JobQueue(store)
    assert queue.claim(101)["id"] == ordinary
    queue.finish(ordinary)
    assert queue.claim(219) is None
    assert queue.claim(221)["id"] == called
    store.close()


def test_legacy_candidate_cleanup_preserves_other_proposals_and_faults(tmp_path):
    path = tmp_path / "bot.db"
    store = Store(path)
    queue = JobQueue(store)
    only_weak = {"proposals": [{"confidence": .5}], "applied": []}
    mixed = {"proposals": [{"confidence": .5}, {"confidence": .9}], "applied": []}
    weak = queue.enqueue("memory", only_weak, dedupe_key="weak", priority=2, source_time=1)
    valid = queue.enqueue("memory", mixed, dedupe_key="mixed", priority=2, source_time=1)
    fault = queue.enqueue("memory", only_weak, dedupe_key="fault", priority=2, source_time=1)
    for jid in (weak, valid):
        queue.defer(jid, "uncertain fact must remain a candidate", now=1, needs_attention=True)
    queue.defer(fault, "gateway HTTP 401", now=1, needs_attention=True)
    store.close()
    store = Store(path)
    queue = JobQueue(store)
    try:
        assert queue.get(weak)["state"] == "skipped_ineligible"
        assert queue.get(weak)["payload"]["proposals"] == only_weak["proposals"] and not queue.retry(weak)
        assert queue.get(valid)["state"] == "pending" and queue.get(valid)["payload"]["proposals"] == mixed["proposals"]
        assert queue.get(fault)["state"] == "needs_attention"
    finally:
        store.close()


@pytest.mark.parametrize('rejected', [True, False])
def test_retry_rebuilds_rejected_consolidation_but_preserves_transport_progress(tmp_path, rejected):
    store = Store(tmp_path/'retry.db')
    queue = JobQueue(store)
    feedback = {'stage':'semantic','reason':'wrong chronology','rejected':{'relations':[]}}
    payload = {'snapshot':{'fingerprint':'original'},'prepared_candidates':{'relations':[]},
               'result':{'relations':[]},'reviewed_batches':['checked-part']}
    if rejected:
        payload['last_rejection'] = feedback
    jid = queue.enqueue('consolidate',payload,dedupe_key='retry',priority=2,source_time=1)
    queue.defer(jid,'needs correction' if rejected else 'gateway HTTP 502',now=1,needs_attention=True)
    try:
        queue.retry(jid)
        saved = queue.get(jid)
        assert saved['state'] == 'pending' and saved['last_error'] is None
        assert saved['payload']['snapshot'] == payload['snapshot']
        if rejected:
            assert saved['payload']['review_feedback'] == feedback
            assert 'last_rejection' not in saved['payload']
            assert not {'result','prepared_candidates','reviewed_batches'} & saved['payload'].keys()
            resumed = saved['payload'] | {'result':{'relations':[]},'reviewed_batches':['fresh-check']}
            queue.payload(jid,resumed)
            queue.defer(jid,'gateway HTTP 502',now=2,needs_attention=True)
            queue.retry(jid)
            retry_payload = queue.get(jid)['payload']
            assert retry_payload.pop('failure_history')[-1] == {
                'time': 2, 'stage': 'consolidate', 'reason': 'gateway HTTP 502'}
            expected = resumed | {'failure_count': 2, 'last_failure': 'gateway HTTP 502'}
            expected.pop('failure_history')
            assert retry_payload == expected
        else:
            assert saved['payload'] == payload | {'failure_count': 1, 'last_failure': 'gateway HTTP 502',
                'failure_history': [{'time': 1, 'stage': 'consolidate', 'reason': 'gateway HTTP 502'}]}
    finally:
        store.close()


def test_stale_worker_cannot_release_a_new_claim(tmp_path):
    store = Store(tmp_path / "bot.db")
    Coordinator(store, QQFixture(), Settings())
    queue = JobQueue(store)
    try:
        jid = queue.enqueue("tool", {}, dedupe_key="tool", priority=0, source_time=1)
        first = queue.claim(100)
        queue.finish(jid, "pending")
        second = queue.claim(100)
        queue.payload(jid, {"tool_call_started": True})
        queue.release_claim(jid, claim_token=first["claim_token"])
        assert queue.claim(100) is None
        queue.release_claim(jid, claim_token=second["claim_token"])
        assert queue.get(jid)["state"] == "pending"
    finally:
        store.close()


class QQFixture:
    def __init__(self, result="ok", history=None):
        self.result = result
        self.sent = []
        self.records = history or []

    async def send(self, group_id, segments, reply_id=None):
        self.sent.append((group_id, segments, reply_id))
        if isinstance(self.result, Exception):
            raise self.result
        return "qq-88"

    async def history(self, *args, **kwargs):
        return self.records


def test_queue_can_wait_on_successive_loops(tmp_path):
    store = Store(tmp_path / "bot.db")
    queue = JobQueue(store)

    async def wait():
        # An idle timeout leaves the same event bound to the previous loop.
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0):
                await queue.changed.wait()

    try:
        asyncio.run(wait())
        asyncio.run(wait())
    finally:
        store.close()


def test_claim_read_failure_rolls_back(tmp_path, monkeypatch):
    store = Store(tmp_path / "bot.db")
    queue = JobQueue(store)
    jid = queue.enqueue("reply", {}, dedupe_key="claim", priority=0, source_time=1)
    get = queue.get

    def fail_read(key):
        assert get(key)["state"] == "running"
        raise sqlite3.OperationalError("read failed")

    try:
        monkeypatch.setattr(queue, "get", fail_read)
        with pytest.raises(sqlite3.OperationalError):
            queue.claim(10)
        assert get(jid)["state"] == "pending"
        assert get(jid)["attempts"] == 0
    finally:
        store.close()


@pytest.mark.parametrize("bookkeeping", ["event", "set_state"])
async def test_confirmed_receipt_survives_bookkeeping_failure(tmp_path, monkeypatch, bookkeeping):
    store = Store(tmp_path / "bot.db")
    qq = QQFixture()
    coordinator = Coordinator(store, qq, Settings(runtime_enabled=True, qq_enabled=True, group_id="123"))
    queue = coordinator.queue
    jid = queue.enqueue("reply", {}, dedupe_key="sent", priority=0, source_time=1)
    segments = [{"type": "text", "data": {"text": "hello"}}]

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("locked")

    try:
        monkeypatch.setattr(store, bookkeeping, fail)
        await coordinator.send(jid, segments, now=100)
        queue.defer(jid, "late failure", now=101)
        assert queue.get(jid)["state"] == "succeeded"
        with store.transaction() as db:
            db.execute("UPDATE jobs SET state='pending' WHERE id=?", (jid,))
        await coordinator.send(jid, segments, now=102)
        assert queue.get(jid)["state"] == "succeeded"
        assert len(qq.sent) == 1
    finally:
        store.close()


@pytest.mark.parametrize("matched", [True, False])
async def test_reconciliation_preserves_review_during_history(tmp_path, matched):
    store = Store(tmp_path / "bot.db")
    qq = QQFixture(SendUncertain("lost"))
    cfg = Settings(runtime_enabled=True, qq_enabled=True, group_id="123", self_id="11")
    coordinator = Coordinator(store, qq, cfg)
    queue = coordinator.queue
    jid = queue.enqueue("reply", {}, dedupe_key="lost", priority=0, source_time=1)
    segments = [{"type": "text", "data": {"text": "hello"}}]
    calls = []

    async def history(group):
        calls.append(group)
        queue.defer(jid, "manual review", now=101, review_only=True)
        return [{"user_id": 11, "time": 101, "message_id": 1, "message": segments}] if matched else []

    try:
        claim = queue.claim(100)
        await coordinator.send(jid, segments, now=100)
        queue.release_claim(jid, claim_token=claim["claim_token"])
        assert queue.get(jid)["state"] == "running"
        qq.history = history
        await coordinator.recover()
        await coordinator.recover()
        assert calls == ["123"]
        assert queue.get(jid)["state"] == "failed_review"
        assert store.rows("SELECT status FROM outgoing")[0][0] == "uncertain"
    finally:
        store.close()


async def test_confirmed_reply_atomically_preserves_one_persona_memory_task(tmp_path):
    store = Store(tmp_path / "bot.db")
    MessageArchive(store)
    cfg = Settings(runtime_enabled=True, qq_enabled=True, group_id="123", self_id="11")
    coordinator = Coordinator(store, QQFixture(), cfg)
    jid = coordinator.queue.enqueue("reply", {"group_id":"123", "persona_id":cfg.persona_id,
        "messages":[], "reply_id":"100"}, dedupe_key="commitment", priority=0, source_time=1)
    await coordinator.send(jid, [{"type":"text","data":{"text":"我会记住这个约定"}}], now=100)
    rows = store.rows("SELECT payload FROM jobs WHERE kind='memory'")
    assert len(rows) == 1
    payload = json.loads(rows[0][0])
    assert payload["persona_id"] == cfg.persona_id
    assert payload["messages"][-1]["id"] == "outgoing:" + jid
    assert payload["messages"][-1]["message_id"] == "qq-88"
    coordinator._sent(jid, "qq-88")
    assert len(store.rows("SELECT id FROM jobs WHERE kind='memory'")) == 1
    store.close()


async def test_memory_enqueue_failure_leaves_send_reconcilable(tmp_path, monkeypatch):
    store = Store(tmp_path / "bot.db")
    MessageArchive(store)
    cfg = Settings(runtime_enabled=True, qq_enabled=True, group_id="123", self_id="11")
    segments = [{"type":"text","data":{"text":"我会记住"}}]
    qq = QQFixture(history=[{"user_id":11,"time":101,"message_id":88,"message":segments}])
    coordinator = Coordinator(store, qq, cfg)
    jid = coordinator.queue.enqueue("reply", {"group_id":"123", "persona_id":cfg.persona_id,
        "messages":[]}, dedupe_key="fault", priority=0, source_time=1)
    enqueue = coordinator.queue.enqueue
    def fail(*args, **kwargs):
        raise OSError("simulated storage failure")
    monkeypatch.setattr(coordinator.queue, "enqueue", fail)
    with pytest.raises(OSError):
        await coordinator.send(jid, segments, now=100)
    assert store.rows("SELECT status FROM outgoing")[0][0] == "inflight"
    monkeypatch.setattr(coordinator.queue, "enqueue", enqueue)
    await coordinator.recover()
    assert len(qq.sent) == 1
    assert coordinator.queue.get(jid)["state"] == "succeeded"
    assert len(store.rows("SELECT id FROM jobs WHERE kind='memory'")) == 1
    store.close()


async def test_explicit_send_failure_remains_pending_then_succeeds(tmp_path):
    store = Store(tmp_path / "bot.db")
    MessageArchive(store)
    queue = JobQueue(store)
    jid = queue.enqueue("reply", {"group_id": "123", "reply_id": "100"}, dedupe_key="test",
                        priority=0, source_time=1)
    qq = QQFixture(QQError("offline"))
    coordinator = Coordinator(store, qq, Settings(runtime_enabled=True, qq_enabled=True, group_id="123", self_id="11"))
    await coordinator.send(jid, [{"type": "text", "data": {"text": "你好"}}], now=100)
    assert queue.get(jid)["state"] == "retry_wait"
    qq.result = "ok"
    await coordinator.send(jid, [{"type": "text", "data": {"text": "你好"}}], now=200)
    assert queue.get(jid)["state"] == "succeeded"
    # A duplicate completion must never send again.
    await coordinator.send(jid, [], now=201)
    assert len(qq.sent) == 2
    store.close()


async def test_uncertain_send_is_reconciled_without_duplicate(tmp_path):
    store = Store(tmp_path / "bot.db")
    MessageArchive(store)
    queue = JobQueue(store)
    jid = queue.enqueue("reply", {"group_id": "123", "reply_id": "100"}, dedupe_key="test",
                        priority=0, source_time=1)
    qq = QQFixture(SendUncertain("response lost"))
    coordinator = Coordinator(store, qq, Settings(runtime_enabled=True, qq_enabled=True, group_id="123", self_id="11"))
    await coordinator.send(jid, [{"type": "text", "data": {"text": "你好"}}], now=100)
    assert queue.get(jid)["state"] == "running"
    qq.records = [{"user_id": 11, "time": 101, "message_id": 88, "message": [
        {"type": "reply", "data": {"id": "100"}}, {"type": "text", "data": {"text": "你好"}}]}]
    await coordinator.recover()
    assert queue.get(jid)["state"] == "succeeded"
    assert len(qq.sent) == 1
    store.close()


async def test_unverifiable_send_is_skipped_but_unsent_running_job_recovers(tmp_path):
    store = Store(tmp_path / "bot.db")
    MessageArchive(store)
    queue = JobQueue(store)
    first = queue.enqueue("reply", {"group_id": "123"}, dedupe_key="uncertain", priority=0,
                          source_time=1)
    coordinator = Coordinator(store, QQFixture(SendUncertain("lost")), Settings(runtime_enabled=True, qq_enabled=True, group_id="123"))
    await coordinator.send(first, [{"type": "text", "data": {"text": "hello"}}], now=100)
    second = queue.enqueue("reply", {"group_id": "123"}, dedupe_key="not-sent", priority=0,
                           source_time=2)
    queue.claim(200)
    await coordinator.recover()
    assert queue.get(first)["state"] == "skipped_uncertain"
    assert queue.get(second)["state"] == "pending"
    events_before = store.connection.execute("SELECT count(*) FROM events").fetchone()[0]
    await coordinator.recover()
    assert store.connection.execute("SELECT count(*) FROM events").fetchone()[0] == events_before
    store.close()


async def test_reconnection_does_not_reset_a_live_background_job(tmp_path):
    store = Store(tmp_path / "bot.db")
    queue = JobQueue(store)
    jid = queue.enqueue("memory", {}, dedupe_key="live-memory", priority=1, source_time=1)
    queue.claim(200)
    coordinator = Coordinator(store, QQFixture(), Settings(runtime_enabled=True, qq_enabled=True, group_id="123"))
    await coordinator.recover(reset_running=False)
    assert queue.get(jid)["state"] == "running"
    store.close()


async def test_qq_reconnection_releases_unsent_child_and_parent(tmp_path):
    store = Store(tmp_path / "bot.db")
    qq = QQFixture(QQError("QQ connection unavailable"))
    coordinator = Coordinator(store, qq, Settings(runtime_enabled=True, qq_enabled=True, group_id="123"))
    queue = coordinator.queue
    segments = [{"type":"text", "data":{"text":"hello"}}]
    parent = queue.enqueue("reply", {"group_id":"123", "response_batches":[segments]},
                           dedupe_key="parent", priority=0, source_time=1)
    rejected = queue.enqueue("reply", {"group_id":"123"}, dedupe_key="rejected",
                             priority=0, source_time=2)
    try:
        await coordinator.continue_response(parent, now=100)
        child = queue.get(parent)['payload']['delivery_job_id']
        assert queue.get(child)['next_attempt'] > 101
        qq.result = QQError("QQ action rejected (1)")
        await coordinator.send(rejected, segments, now=100)
        assert coordinator.resume_qq_sends(now=101) == 2
        assert coordinator.resume_qq_sends(now=101) == 0
        assert queue.get(parent)['next_attempt'] == queue.get(child)['next_attempt'] == 101
        assert queue.get(rejected)['next_attempt'] > 101
        qq.result = "ok"
        await coordinator.continue_response(parent, now=101)
        assert queue.get(parent)['state'] == 'succeeded'
    finally:
        store.close()


async def test_recall_of_other_message_does_not_cancel_valid_reply_anchor(tmp_path):
    store = Store(tmp_path / "bot.db")
    archive = MessageArchive(store)
    cfg = Settings(runtime_enabled=True, qq_enabled=True, group_id="123", self_id="11")
    for number in (1, 2):
        archive.accept({"post_type":"message", "message_type":"group", "group_id":123,
                        "self_id":11, "user_id":22, "message_id":number,
                        "message":[{"type":"text","data":{"text":"同话题补充"}}]}, cfg)
    archive.accept({"notice_type":"group_recall", "group_id":123, "message_id":2}, cfg)
    qq = QQFixture()
    coordinator = Coordinator(store, qq, cfg)
    jid = coordinator.queue.enqueue("reply", {"group_id":"123", "reply_id":"1",
        "reply_source_id":"123:id:1", "source_message_ids":["123:id:1","123:id:2"]},
        dedupe_key="anchor", priority=0, source_time=1)
    await coordinator.send(jid, [{"type":"text","data":{"text":"回应同话题"}}])
    assert coordinator.queue.get(jid)["state"] == "succeeded"
    assert qq.sent[0][2] == "1"
    store.close()
