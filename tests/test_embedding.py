import sys

import pytest

from buwubot.config import Settings
from buwubot.embedding import EmbeddingIndex, LocalEncoder
from buwubot.store import Store


def test_local_encoder_discards_late_vector_after_timeout(tmp_path):
    from unittest.mock import Mock

    encoder = LocalEncoder(Settings(), tmp_path)
    encoder.process = Mock()
    encoder.pipe = Mock()
    encoder.pipe.poll.side_effect = [False, True, True]
    encoder.pipe.recv.side_effect = [
        {"request_id": 1, "vector": [1.0, 0.0]},
        {"request_id": 2, "vector": [0.0, 1.0]},
    ]
    with pytest.raises(TimeoutError):
        encoder.embed("A")
    assert encoder.embed("B") == [0.0, 1.0]
    assert [call.args[0] for call in encoder.pipe.send.call_args_list] == [(1, "A"), (2, "B")]


async def test_disabled_embedding_never_loads_model_or_calls_provider(tmp_path):
    store = Store(tmp_path / "bot.db")
    index = EmbeddingIndex(store, Settings(runtime_enabled=True, qq_enabled=True, owner_private_enabled=True, owner_id='10001', persona_name='助手', aliases=['助手']), tmp_path)
    await index.start()
    assert index.status["state"] == "disabled"
    assert not index.status["loaded"]
    assert await index.search("茶", "123") == []
    assert "sentence_transformers" not in sys.modules
    await index.close()
    store.close()
async def test_cancellation_waits_for_index_thread_before_releasing_resources():
    import asyncio
    import threading

    from buwubot.embedding import _in_thread

    started, release = threading.Event(), threading.Event()

    def operation():
        started.set()
        release.wait(3)

    task = asyncio.create_task(_in_thread(operation))
    try:
        assert await asyncio.to_thread(started.wait, 1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
