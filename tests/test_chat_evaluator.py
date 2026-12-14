import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from buwubot.config import Settings
from buwubot.models import Completion
from buwubot.store import Store

SPEC = importlib.util.spec_from_file_location('evaluate_chat',
    Path(__file__).parents[1] / 'scripts/evaluate_chat.py')
evaluator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluator)


@pytest.mark.parametrize('failed', [False, True])
@pytest.mark.parametrize('seed', [False, True])
async def test_chat_evaluation_uses_only_synthetic_store_and_transport(tmp_path, monkeypatch, failed, seed):
    class Models:
        def __init__(self, *args, **kwargs):
            self.timings = []
        async def call(self, role, *args, **kwargs):
            assert role == 'planning'
            if failed:
                raise RuntimeError('secret-response-do-not-save')
            return Completion('', 'cn:deepseek-v4.1-flash', {'replies':[], 'already_answered':[]})
        async def close(self):
            pass
    monkeypatch.setattr(evaluator, 'TimedClient', Models)
    current = Settings(persona='fixture', workbuddy_key='secret-actual-key', qq_token='secret-qq-token')
    case = evaluator.CASES[1] if not seed else evaluator.CASES[-2] | {'expect':'silent'}
    result = await evaluator.run_case(current, [], tmp_path / 'isolated', case, True)
    assert result.get('error_type') == ('RuntimeError' if failed else None)
    if not failed:
        assert result['checks']['participation'] and not result['fixture_sends']
    store = Store(tmp_path / 'isolated/bot.db')
    try:
        encoded = store.connection.execute('SELECT value FROM settings WHERE id=1').fetchone()[0]
        assert len(store.rows('SELECT id FROM memories')) == int(seed)
    finally:
        store.close()
    assert all(secret not in encoded + json.dumps(result) for secret in
               ('secret-actual-key', 'secret-qq-token', 'secret-response-do-not-save'))


def test_core_snapshot_only_initializes_the_temporary_copy(tmp_path):
    store = Store(tmp_path / 'data/bot.db')
    cfg, revision = store.settings()
    store.save_settings(cfg.model_copy(update={'persona':'fixture'}), revision)
    store.close()
    before = hashlib.sha256((tmp_path / 'data/bot.db').read_bytes()).hexdigest()
    settings, core = evaluator.snapshot(tmp_path)
    assert settings.persona == 'fixture' and core == []
    assert hashlib.sha256((tmp_path / 'data/bot.db').read_bytes()).hexdigest() == before
