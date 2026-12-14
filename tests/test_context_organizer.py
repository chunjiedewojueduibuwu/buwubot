from datetime import datetime
from zoneinfo import ZoneInfo

from test_context_memory import batch
from test_engine import build


async def test_legacy_context_job_uses_raw_messages_and_send_receipts(tmp_path):
    now = datetime.now(ZoneInfo("Asia/Shanghai")).replace(hour=12)
    store, engine, _, models = build(tmp_path, lambda: now)
    scan, message = batch(engine, 1)
    engine.queue.finish(scan)
    job_id = engine.queue.enqueue(
        "context", {"group_id": "123", "persona_id": "assistant", "batch_id": scan},
        dedupe_key="legacy-context", priority=2, source_time=message["time"],
    )

    async def unexpected_model(*args, **kwargs):
        raise AssertionError("dynamic context must not invoke a model")

    models.call = unexpected_model
    await engine.process(engine.queue.get(job_id))
    assert engine.queue.get(job_id)["state"] == "skipped_expired"
    reply = engine.queue.enqueue(
        "reply", {"group_id": "123", "persona_id": "assistant", "batch_id": scan,
                  "persona_hash": engine.draft_fingerprint(), "messages": [message],
                  "source_message_ids": [message["id"]]},
        dedupe_key="raw-context-reply", priority=0, source_time=message["time"],
    )
    await engine.coordinator.send(reply, [{"type": "text", "data": {"text": "现在两点"}}])
    context = engine.memory.context_memory()[0]
    assert context["messages"][0]["id"] == message["id"]
    assert context["replies"][0]["send_status"] == "sent"
    assert "summary" not in context
    store.close()
