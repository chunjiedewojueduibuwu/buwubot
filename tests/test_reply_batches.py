import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from test_engine import build

from buwubot.channels import ChannelError, SendUncertain
from buwubot.coordinator import MAX_JOB_RETRIES
from buwubot.models import Completion
from buwubot.qq_voice import QQVoice


def setup_reply(tmp_path):
    now = datetime(2026,10,24,13,tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path,lambda:now)
    async def send(group,segments,reply):
        qq.sent.append((group,segments,reply))
        return 'native-' + str(len(qq.sent))
    qq.send = send
    message = engine.memory.archive.accept({'post_type':'message','message_type':'group',
        'self_id':11,'group_id':123,'user_id':22,'message_id':100,'time':now.timestamp(),
        'sender':{'nickname':'fixture'},'message':[{'type':'text','data':{'text':'助手，聊会儿'}}]},engine.settings)
    jid = engine.queue.enqueue('reply',{'group_id':'123','persona_id':engine.settings.persona_id,
        'messages':[vars(message)],'source_message_ids':[message.id],'reply_id':'100',
        'reply_source_id':message.id},dedupe_key='batch',priority=0,source_time=now.timestamp())
    class Models:
        calls = 0
        async def call(self,role,payload,**kwargs):
            if role != 'chat':
                return Completion('',engine.settings.primary_model,{'terms':[],'ids':[]})
            self.calls += 1
            return Completion('',engine.settings.primary_model,
                              {'messages':[{'text':'来啦'},{'text':'想聊什么'}]})
    models = Models()
    engine.models = models
    engine.memory.models = models
    return store, engine, qq, jid, models


async def test_voice_cold_start_releases_chat_worker_and_preserves_batch(tmp_path):
    store, engine, qq, jid, _ = setup_reply(tmp_path)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_voice(text, config):
        started.set()
        await release.wait()
        raise TimeoutError

    engine.coordinator.qq_voice = QQVoice(
        lambda: {'tts_mode': 'openai'}, slow_voice, get_mode=lambda: 'auto', timeout=5)
    worker = asyncio.current_task()
    engine._workers.append(worker)
    try:
        job = engine.queue.claim(engine.clock().timestamp(), kinds=['reply'])
        async with asyncio.timeout(3):
            await engine.process(job)
            await started.wait()
            assert not qq.sent and not engine._job_allowed(job)
            assert await engine.coordinator.commit(lambda: True)
            delivery = next(task for task in engine._workers if task.get_name() == 'bot-qq-voice')
            release.set()
            await delivery
        assert len(qq.sent) == 1
        assert qq.sent[0][1] == [{'type': 'text', 'data': {'text': '来啦'}}]
        assert engine.queue.get(jid)['state'] == 'pending'
        assert not engine._voice_pending
    finally:
        engine._workers.remove(worker)
        release.set()
        await asyncio.gather(*engine._workers, return_exceptions=True)
        store.close()


async def test_exhausted_delivery_stops_parent_and_cannot_restart(tmp_path):
    store, engine, qq, jid, _ = setup_reply(tmp_path)
    attempts = []

    async def offline(*args):
        attempts.append(args)
        raise ChannelError("offline")

    qq.send = offline
    try:
        await engine.process(engine.queue.get(jid))
        parent = engine.queue.get(jid)
        cid = parent["payload"]["delivery_job_id"]
        child = engine.queue.get(cid)
        engine.queue.payload(cid, child["payload"] | {"failure_count": MAX_JOB_RETRIES})
        now = child["next_attempt"] + 1
        await engine.coordinator.continue_response(jid, now=now)
        assert engine.queue.get(cid)["state"] == "failed_review"
        assert engine.queue.get(jid)["state"] == "failed_review"
        await engine.coordinator.send(cid, child["payload"]["segments"], now=now)
        assert len(attempts) == 2
        assert engine.queue.get(cid)["state"] == "failed_review"
        # Simulate recovery after the child failed but before the root was updated.
        with store.transaction() as db:
            db.execute("UPDATE jobs SET state='pending' WHERE id=?", (jid,))
        await engine.coordinator.continue_response(jid, now=now)
        assert engine.queue.get(jid)["state"] == "failed_review"
        assert len(attempts) == 2
    finally:
        store.close()


@pytest.mark.parametrize("mode", ["auto", "on_request"])
@pytest.mark.parametrize("legacy_batches", [False, True])
async def test_tool_video_keeps_text_batch_without_synthesis(tmp_path, mode, legacy_batches):
    store, engine, qq, jid, _ = queued_ack(tmp_path)
    engine.media.path = lambda asset: tmp_path / asset
    synthesize = AsyncMock()
    engine.coordinator.qq_voice = QQVoice(
        lambda: {'tts_mode': 'openai'}, synthesize, get_mode=lambda: mode, timeout=1)
    try:
        text = [{'type': 'text', 'data': {'text': '当前设定的回应'}}]
        video = [{'type': 'video', 'data': {'file': (tmp_path / 'clip.mp4').as_uri()}}]
        payload = engine.queue.get(jid)['payload']
        payload.update(
            messages=[{'id': 'msg-100', 'message_id': '100', 'text': '请用语音回复我'}],
            tool_ack_done=True,
            tool_result={'state': 'succeeded', 'images': [], 'videos': ['clip.mp4']},
        )
        if legacy_batches:
            payload.update(segments=text, response_batches=[text, video],
                           persona_hash=engine.draft_fingerprint())
        engine.queue.payload(jid, payload)
        await engine.process(engine.queue.get(jid))
        if not legacy_batches:
            assert engine.queue.get(jid)['payload']['response_has_non_text'] is True
        await engine.process(engine.queue.get(jid))

        synthesize.assert_not_awaited()
        assert qq.sent == [('123', text, '100'), ('123', video, None)]
        assert engine.queue.get(jid)['state'] == 'succeeded'
        history = engine.coordinator.response_history(jid)
        assert len(history) == 2
        for entry in history:
            assert engine.queue.get(entry['job_id'])['payload']['response_has_non_text'] is True
    finally:
        store.close()


@pytest.mark.parametrize("kind", ["reply", "tool"])
async def test_video_retry_and_reconciliation_do_not_repeat_text(tmp_path, kind):
    factory = queued_ack if kind == "tool" else setup_reply
    store, engine, qq, jid, _ = factory(tmp_path)
    engine.media.path = lambda asset: tmp_path / asset
    body = [{"type": "text", "data": {"text": "当前设定的回应"}},
            {"type": "image", "data": {"file": (tmp_path / "a").as_uri()}}]
    first = {"type": "video", "data": {"file": (tmp_path / "b").as_uri()}}
    second = {"type": "video", "data": {"file": (tmp_path / "c").as_uri()}}

    async def send(group, parts, reply):
        qq.sent.append((parts, reply))
        if parts == [first] and len(qq.sent) == 2:
            raise ChannelError("offline")
        if parts == [second]:
            raise SendUncertain("lost receipt")
        return str(len(qq.sent))

    async def history(group):
        return [{"message_id": 42, "user_id": 11, "time": engine.clock().timestamp(),
                 "message": [second]}]

    qq.send, qq.history = send, history
    try:
        payload = engine.queue.get(jid)["payload"]
        if kind == "tool":
            payload.update(tool_ack_done=True, tool_result={
                "state": "succeeded", "images": ["a"], "videos": ["b", "c"]})
        else:
            payload.update(segments=[*body, first, second], persona_hash=engine.draft_fingerprint())
        engine.queue.payload(jid, payload)
        await engine.process(engine.queue.get(jid))
        await engine.process(engine.queue.get(jid))
        parent = engine.queue.get(jid)
        assert parent["state"] == "retry_wait"
        engine.clock = lambda: datetime.fromtimestamp(parent["next_attempt"] + 1, ZoneInfo("Asia/Shanghai"))
        for _ in range(3):
            await engine.process(engine.queue.get(jid))
        assert qq.sent == [(body, "100"), ([first], None), ([first], None), ([second], None)]
        assert engine.queue.get(jid)["state"] == "succeeded"
        rows = store.rows("SELECT qq_message_id FROM outgoing WHERE status='sent'")
        assert {row["qq_message_id"] for row in rows} == {"1", "3", "42"}
    finally:
        store.close()


async def test_qq_send_requires_matching_live_login(tmp_path):
    import asyncio

    store, engine, qq, jid, _ = setup_reply(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()

    async def login():
        entered.set()
        await release.wait()
        return {"user_id": 99}

    qq.login_info = login
    reader = asyncio.create_task(engine._receive())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await engine.process(engine.queue.get(jid))
        release.set()
        await reader
        assert engine._qq_attention and engine._qq_verified_adapter is None
        await engine.process(engine.queue.get(jid))
        assert not qq.sent and not store.rows("SELECT * FROM outgoing")
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        store.close()


async def test_two_short_messages_have_distinct_real_receipts_and_original_native_quote(tmp_path):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    try:
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent) == 1
        assert engine.queue.get(jid)['state'] == 'pending'
        await engine.process(engine.queue.get(jid))
        assert [row[1][0]['data']['text'] for row in qq.sent] == ['来啦','想聊什么']
        assert all(row[2] == '100' for row in qq.sent)
        assert engine.queue.get(jid)['state'] == 'succeeded' and _models.calls == 1
        assert len(store.rows("SELECT job_id FROM outgoing WHERE status='sent'")) == 2
        assert len({r['qq_message_id'] for r in store.rows('SELECT qq_message_id FROM outgoing')})==2
        assert len(store.rows("SELECT id FROM jobs WHERE kind='memory'")) == 2
        own = [r for r in engine.memory.archive.context(engine.settings) if r['role']=='assistant']
        assert [r['text'] for r in own] == ['来啦','想聊什么']
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent) == 2
    finally:
        store.close()


@pytest.mark.parametrize('field',['acknowledgement','text'])
async def test_model_acknowledgement_is_sent_once_before_tool_starts(tmp_path,field):
    store, engine, qq, jid, models = setup_reply(tmp_path)
    engine.settings.chat_gateway_model = 'first,chat-alternate'
    store.save_settings(engine.settings, store.settings()[1])
    calls = []
    async def read(arguments):
        calls.append(arguments)
        assert len(qq.sent) == 1 and qq.sent[0][1][0]['data']['text'] == '收到，我看看'
        return {'state':'succeeded','data':{'text':'actual content'}}
    engine.tools.register('read',read,description='read',input_schema={'type':'object','properties':{}})
    async def call(role,payload,**kwargs):
        if role != 'chat':
            return Completion('',engine.settings.auxiliary_model,{'terms':[],'ids':[]})
        if isinstance(payload[-1]['content'], list):
            return Completion('','chat-alternate',{'tool':'read','tool_args':{},
                field:'收到，我看看'})
        data = json.loads(payload[-1]['content'])
        assert data['already_sent_for_request'][0]['segments'][0]['data']['text'] == '收到，我看看'
        return Completion('',engine.settings.primary_model,{'text':'读完了，实际内容是……'})
    models.call = call
    try:
        await engine.process(engine.queue.get(jid))
        tool_id = store.rows("SELECT id FROM jobs WHERE kind='tool'")[0]['id']
        await engine.process(engine.queue.get(tool_id))
        assert len(qq.sent) == 1 and not calls
        assert engine.queue.get(tool_id)['state'] == 'pending'
        await engine.process(engine.queue.get(tool_id))
        assert len(calls) == 1 and len(qq.sent) == 2
        assert all(row[2] == '100' for row in qq.sent)
        assert engine.queue.get(tool_id)['state'] == 'succeeded'
        await engine.process(engine.queue.get(tool_id))
        assert len(calls) == 1 and len(qq.sent) == 2
    finally:
        store.close()


def attach_delivery(engine, jid, state, **fields):
    queue = engine.queue
    cid = queue.enqueue('delivery', {}, dedupe_key=f'delivery:{jid}:0', priority=0, source_time=1)
    queue.finish(cid, state)
    payload = queue.get(jid)['payload']
    payload.update(delivery_job_id=cid, **fields)
    queue.payload(jid, payload)
    return cid


@pytest.mark.parametrize('state', [
    'skipped_uncertain', 'skipped_ineligible', 'skipped_silent', 'failed_review',
])
async def test_ambient_refresh_preserves_terminal_child(tmp_path, state):
    store, engine, qq, jid, models = setup_reply(tmp_path)
    try:
        cid = attach_delivery(engine, jid, state, ambient_participation=True, ambient_order='old',
                              response_batches=[[{'type': 'text', 'data': {'text': 'old'}}]])
        await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)['state'] == engine.queue.get(cid)['state'] == state
        assert not qq.sent and not models.calls
    finally:
        store.close()


async def test_recover_confirmed_child_after_retention(tmp_path):
    store, engine, qq, jid, _ = setup_reply(tmp_path)
    try:
        video = [{'type': 'video', 'data': {'file': 'file:///clip'}}]
        remaining = [{'type': 'text', 'data': {'text': 'next'}}]
        attach_delivery(engine, jid, 'succeeded', response_batches=[video, remaining])
        await engine.coordinator.continue_response(jid, now=100)
        payload = engine.queue.get(jid)['payload']
        assert payload['confirmed_attachments'] == ['file:///clip']
        assert payload['response_batches'] == [remaining] and not qq.sent
    finally:
        store.close()


async def test_completed_ambient_delivery_precedes_refresh(tmp_path):
    store, engine, qq, jid, models = setup_reply(tmp_path)
    try:
        attach_delivery(engine, jid, 'succeeded', ambient_participation=True, ambient_order='old',
                        response_batches=[[{'type': 'text', 'data': {'text': 'sent'}}]])
        await engine.process(engine.queue.get(jid))
        root = engine.queue.get(jid)
        assert root['state'] == 'succeeded' and root['payload']['response_batches'] == []
        assert not qq.sent and not models.calls
    finally:
        store.close()


async def test_stale_reply_waits_for_a_new_claim(tmp_path):
    store, engine, qq, jid, models = setup_reply(tmp_path)
    try:
        attach_delivery(engine, jid, 'held', persona_hash='old', response_batches=[[]])
        now = engine.clock().timestamp()
        stale = engine.queue.claim(now, kinds=['reply'])
        await engine.process(stale)
        assert engine.queue.get(jid)['state'] == 'pending'
        assert not models.calls and not qq.sent
        fresh = engine.queue.claim(now, kinds=['reply'])
        assert fresh['claim_token'] and fresh['claim_token'] != stale['claim_token']
        await engine.process(fresh)
        assert models.calls == len(qq.sent) == 1
    finally:
        store.close()


async def test_persona_change_rolls_back_child_expiry_with_parent(tmp_path, monkeypatch):
    store, engine, _, jid, _ = setup_reply(tmp_path)
    try:
        cid = attach_delivery(engine, jid, 'held', persona_hash='stale', response_batches=[[]])
        before = engine.queue.get(jid)
        finish = engine.queue.finish

        def interrupt(key, *args, **kwargs):
            if key == jid:
                raise OSError('interrupted requeue')
            finish(key, *args, **kwargs)

        monkeypatch.setattr(engine.queue, 'finish', interrupt)
        with pytest.raises(OSError, match='interrupted requeue'):
            await engine.coordinator.continue_response(jid, now=100)
        assert engine.queue.get(cid)['state'] == 'held'
        assert engine.queue.get(jid) == before
    finally:
        store.close()


def queued_ack(tmp_path):
    now = datetime(2026,10,24,13,tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, models = build(tmp_path,lambda:now)
    async def send(group,segments,reply):
        qq.sent.append((group,segments,reply))
        return 'native-' + str(len(store.rows('SELECT job_id FROM outgoing')))
    qq.send = send
    calls = []
    async def read(arguments):
        calls.append(arguments)
        return {'state':'succeeded','data':{'text':'actual'}}
    engine.tools.register('read',read,description='read',input_schema={'type':'object','properties':{}})
    async def call(role,payload,**kwargs):
        return Completion('',engine.settings.primary_model,{'text':'当前设定的回应'})
    models.call = call
    jid = engine.queue.enqueue('tool',{'group_id':'123','persona_id':engine.settings.persona_id,
        'messages':[],'reply_id':'100','tool_name':'read','tool_args':{},
        'tool_ack':'收到，我看看','tool_ack_stamp':engine.draft_fingerprint()},
        dedupe_key='ack-tool',priority=0,source_time=engine.clock().timestamp())
    return store,engine,qq,jid,calls


async def test_ack_consumption_checkpoints_completion_before_requeue(tmp_path, monkeypatch):
    store, engine, qq, jid, calls = queued_ack(tmp_path)
    finish = engine.queue.finish

    def check_requeue(key, state='succeeded', **kwargs):
        if key == jid and state == 'pending':
            payload = engine.queue.get(jid)['payload']
            assert store.connection.in_transaction and payload['tool_ack_done']
            assert 'delivery_job_id' not in payload and 'response_batches' not in payload
        finish(key, state, **kwargs)

    try:
        monkeypatch.setattr(engine.queue, 'finish', check_requeue)
        await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)['payload']['tool_ack_done']
        assert len(qq.sent) == 1 and not calls
    finally:
        store.close()


@pytest.mark.parametrize('core_changed',[False,True])
async def test_ack_receipt_survives_crash_before_ack_done_checkpoint(tmp_path,core_changed):
    store, engine, qq, jid, calls = queued_ack(tmp_path)
    original = engine.queue.payload
    def interrupt(jid,payload):
        if payload.get('tool_ack_done'):
            raise OSError('simulated crash after receipt')
        original(jid,payload)
    engine.queue.payload = interrupt
    try:
        with pytest.raises(OSError,match='simulated crash'):
            await engine.process(engine.queue.get(jid))
        assert len(qq.sent) == 1 and not calls
        root = engine.queue.get(jid)
        assert root['state'] == 'pending'
        assert engine.queue.get(root['payload']['delivery_job_id'])['state'] == 'succeeded'
        store.connection.execute("UPDATE jobs SET updated_at=1 WHERE kind='delivery'")
        engine.memory.cleanup(now=engine.clock().timestamp())
    finally:
        store.close()
    store, engine, qq, same, calls = queued_ack(tmp_path)
    try:
        assert same == jid
        if core_changed:
            change_core(store,engine)
        await engine.process(engine.queue.get(jid))
        assert not qq.sent and not calls
        await engine.process(engine.queue.get(jid))
        assert len(calls) == 1 and len(qq.sent) == 1
        assert engine.queue.get(jid)['state'] == 'succeeded'
    finally:
        store.close()


async def test_ack_send_failure_waits_before_any_tool_invocation(tmp_path):
    store, engine, qq, jid, calls = queued_ack(tmp_path)
    send = qq.send
    async def fail(*args):
        raise ChannelError('offline')
    qq.send = fail
    try:
        await engine.process(engine.queue.get(jid))
        waiting = engine.queue.get(jid)
        assert waiting['state'] == 'retry_wait' and not calls and not qq.sent
        qq.send = send
        await engine.process(waiting)
        assert not qq.sent and not calls
        engine.clock = lambda:datetime.fromtimestamp(waiting['next_attempt']+1,ZoneInfo('Asia/Shanghai'))
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent) == 1 and not calls
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent) == 2 and len(calls) == 1
    finally:
        store.close()


async def test_unsent_ack_redecides_after_core_change_without_old_prefix(tmp_path):
    store, engine, qq, jid, calls = queued_ack(tmp_path)
    try:
        change_core(store,engine)
        await engine.process(engine.queue.get(jid))
        assert qq.sent[0][1][0]['data']['text'] == '当前设定的回应'
        assert not calls
    finally:
        store.close()


@pytest.mark.parametrize('confirmed',[False,True])
async def test_uncertain_ack_is_never_resent_and_does_not_discard_tool_work(tmp_path,confirmed):
    store, engine, qq, jid, calls = queued_ack(tmp_path)
    send = qq.send
    async def ambiguous(group,parts,reply):
        await send(group,parts,reply)
        raise SendUncertain('unknown receipt')
    async def history(*args,**kwargs):
        return [{'user_id':11,'time':engine.clock().timestamp(),'message_id':'native-1',
            'message':[{'type':'reply','data':{'id':'100'}},*qq.sent[0][1]]}] if confirmed else []
    qq.send, qq.history = ambiguous, history
    try:
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent) == 1 and not calls
        qq.send = send
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent) == 1 and not calls
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent) == 2 and len(calls) == 1
        assert engine.queue.get(jid)['state'] == 'succeeded'
    finally:
        store.close()


@pytest.mark.parametrize('messages', [[{'text':'ok'},{'text':''}],
    [{'text':'ok'},{'sticker_id':'invented'}],[{'text':7}], [{'text':'a'}]*4])
async def test_entire_batch_is_validated_before_any_send(tmp_path,messages):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    async def call(role,*args,**kwargs):
        return Completion('',engine.settings.primary_model,
                          {'messages':messages} if role=='chat' else {'terms':[],'ids':[]})
    engine.models.call = call
    try:
        with pytest.raises((ValueError,TypeError)):
            await engine.process(engine.queue.get(jid))
        assert not qq.sent
    finally:
        store.close()


@pytest.mark.parametrize('done', [False, True])
async def test_legacy_consumed_ack_does_not_own_result_batches(tmp_path, done):
    store, engine, qq, jid, _ = queued_ack(tmp_path)
    engine.media.path = lambda asset: tmp_path / asset
    try:
        checkpoint = {'tool_ack_done': True} if done else {'response_batches': []}
        cid = attach_delivery(engine, jid, 'skipped_uncertain', response_unconfirmed=True,
                              tool_result={'state': 'succeeded', 'images': [], 'videos': ['clip']},
                              **checkpoint)
        for _ in range(2 if done else 3):
            await engine.process(engine.queue.get(jid))
        assert engine.queue.get(cid)['state'] == 'skipped_uncertain'
        assert [parts[0]['type'] for _, parts, _ in qq.sent] == ['text', 'video']
        assert engine.queue.get(jid)['payload']['delivery_serial'] == 3
        assert engine.queue.get(jid)['state'] == 'succeeded'
    finally:
        store.close()


@pytest.mark.parametrize('state', ['skipped_uncertain', 'succeeded'])
async def test_legacy_ack_preserves_prepared_tool_batches(tmp_path, state):
    store, engine, qq, jid, calls = queued_ack(tmp_path)
    batches = [[{'type': 'text', 'data': {'text': 'ready'}}],
               [{'type': 'video', 'data': {'file': 'file:///clip'}}]]
    try:
        cid = attach_delivery(engine, jid, state, tool_ack_done=True, response_batches=batches,
                              persona_hash=engine.draft_fingerprint())
        engine.queue.payload(cid, {'delivery_parent': jid, 'segments': [
            {'type': 'text', 'data': {'text': engine.queue.get(jid)['payload']['tool_ack']}}]})
        for _ in batches:
            await engine.process(engine.queue.get(jid))
        assert not calls and [parts for _, parts, _ in qq.sent] == batches
        assert engine.queue.get(jid)['state'] == 'succeeded'
    finally:
        store.close()


@pytest.mark.parametrize('state', ['skipped_uncertain', 'succeeded'])
async def test_recovered_result_child_is_not_a_legacy_ack(tmp_path, state):
    store, engine, qq, jid, calls = queued_ack(tmp_path)
    try:
        result = [{'type': 'video', 'data': {'file': 'file:///clip'}}]
        cid = attach_delivery(engine, jid, state, tool_ack_done=True, response_batches=[result],
                              persona_hash=engine.draft_fingerprint())
        engine.queue.payload(cid, {'delivery_parent': jid, 'segments': result})
        await engine.process(engine.queue.get(jid))
        assert engine.queue.get(jid)['state'] == state
        assert not qq.sent and not calls
    finally:
        store.close()


def change_core(store,engine):
    cfg, rev = store.settings()
    cfg = cfg.model_copy(update={'persona':'新的核心设定'})
    store.save_settings(cfg,rev)
    engine.settings = engine.memory.settings = engine.coordinator.settings = cfg


async def test_unconfirmed_ack_does_not_consume_tool_video_response(tmp_path):
    store, engine, qq, jid, _ = queued_ack(tmp_path)
    engine.media.path = lambda asset: tmp_path / asset
    send = qq.send

    async def lose_ack(*args):
        raise SendUncertain("lost acknowledgement")

    try:
        qq.send = lose_ack
        await engine.process(engine.queue.get(jid))
        ack_id = engine.queue.get(jid)["payload"]["delivery_job_id"]
        await engine.process(engine.queue.get(jid))
        payload = engine.queue.get(jid)["payload"]
        assert engine.queue.get(ack_id)["state"] == "skipped_uncertain"
        assert payload["tool_ack_unconfirmed"] and "delivery_job_id" not in payload
        assert payload["delivery_serial"] == 1
        qq.send = send
        payload["tool_result"] = {"state": "succeeded", "images": [], "videos": ["clip"]}
        engine.queue.payload(jid, payload)
        for _ in range(2):
            await engine.process(engine.queue.get(jid))
        assert [parts[0]["type"] for _, parts, _ in qq.sent] == ["text", "video"]
        assert engine.queue.get(jid)["state"] == "succeeded"
    finally:
        store.close()


async def test_core_change_regenerates_only_unsent_tool_attachments(tmp_path):
    store, engine, qq, jid, _ = queued_ack(tmp_path)
    engine.media.path = lambda asset: tmp_path / asset
    payload = engine.queue.get(jid)["payload"]
    payload.update(tool_ack_done=True, tool_result={
        "state": "succeeded", "images": ["cover"], "videos": ["first", "second"]})
    engine.queue.payload(jid, payload)
    try:
        for _ in range(2):
            await engine.process(engine.queue.get(jid))
        # Simulate a pre-upgrade job with only the durable outgoing receipts.
        checkpoint = engine.queue.get(jid)["payload"]
        assert len(checkpoint.pop("confirmed_attachments")) == 2
        engine.queue.payload(jid, checkpoint)
        store.connection.execute("UPDATE jobs SET created_at=1,updated_at=1 WHERE kind='delivery'")
        engine.memory.cleanup(now=engine.clock().timestamp())
        old = engine.coordinator.response_history(jid)
        assert len(old) == 2 and all(entry['segments'] for entry in old)
        change_core(store, engine)
        for _ in range(3):
            await engine.process(engine.queue.get(jid))
        files = [part["data"]["file"] for _, parts, _ in qq.sent for part in parts
                 if part["type"] in {"image", "video"}]
        assert files == [(tmp_path / asset).as_uri() for asset in ("cover", "first", "second")]
        assert engine.queue.get(jid)["state"] == "succeeded"
        engine.memory.cleanup(now=engine.clock().timestamp())
        for entry in old:
            assert engine.queue.get(entry['job_id'])['payload'] == {}
            assert store.rows("SELECT segments FROM outgoing WHERE job_id=?",
                              (entry['job_id'],))[0]['segments'] == '[]'
    finally:
        store.close()


async def test_core_change_during_generation_requeues_claimed_parent(tmp_path):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    async def call(role,*args,**kwargs):
        if role=='chat':
            change_core(store,engine)
            return Completion('',engine.settings.primary_model,{'messages':[{'text':'old1'},{'text':'old2'}]})
        return Completion('',engine.settings.primary_model,{'terms':[],'ids':[]})
    engine.models.call = call
    try:
        claimed = engine.queue.claim(engine.clock().timestamp(),kinds=['reply'])
        await engine.process(claimed)
        assert not qq.sent
        assert engine.queue.get(jid)['state']=='pending'
    finally:
        store.close()


async def test_partial_core_change_regenerates_tail_with_confirmed_prefix(tmp_path):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    try:
        await engine.process(engine.queue.get(jid))
        change_core(store,engine)
        async def call(role,payload,**kwargs):
            if role=='chat':
                data = json.loads(payload[-1]['content'][0]['text'])
                assert data['already_sent_for_request'][0]['segments'][0]['data']['text']=='来啦'
                return Completion('',engine.settings.primary_model,{'messages':[{'text':'新设定的补充'}]})
            return Completion('',engine.settings.primary_model,{'terms':[],'ids':[]})
        engine.models.call = call
        await engine.process(engine.queue.get(jid))
        await engine.process(engine.queue.claim(engine.queue.get(jid)['next_attempt'], kinds=['reply']))
        assert [r[1][0]['data']['text'] for r in qq.sent]==['来啦','新设定的补充']
        assert engine.queue.get(jid)['state']=='succeeded'
    finally:
        store.close()


async def test_explicit_part_failure_keeps_backoff_then_retries_without_replaying_prefix(tmp_path):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    send = qq.send
    async def offline(*args):
        raise ChannelError('offline')
    try:
        await engine.process(engine.queue.get(jid))
        qq.send = offline
        await engine.process(engine.queue.get(jid))
        parent = engine.queue.get(jid)
        assert parent['state']=='retry_wait' and len(qq.sent)==1
        child = engine.queue.get(parent['payload']['delivery_job_id'])
        assert child['attempts']==1 and parent['next_attempt']==child['next_attempt']
        qq.send = send
        await engine.process(parent)
        assert len(qq.sent)==1, 'must respect retry due even if invoked early'
        engine.clock = lambda:datetime.fromtimestamp(child['next_attempt']+1,ZoneInfo('Asia/Shanghai'))
        await engine.process(engine.queue.get(jid))
        assert [r[1][0]['data']['text'] for r in qq.sent]==['来啦','想聊什么']
        assert engine.queue.get(jid)['state']=='succeeded'
    finally:
        store.close()


@pytest.mark.parametrize('confirmed',[True,False])
async def test_uncertain_first_part_is_checked_before_any_tail(tmp_path,confirmed):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    normal = qq.send
    async def uncertain(group,parts,reply):
        await normal(group,parts,reply)
        raise SendUncertain('ambiguous')
    async def history(*args,**kwargs):
        return [{'user_id':11,'time':engine.clock().timestamp(),'message_id':'native-1',
                 'message':[{'type':'reply','data':{'id':'100'}},*qq.sent[0][1]]}] if confirmed else []
    qq.send, qq.history = uncertain, history
    try:
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent)==1
        qq.send = normal
        await engine.coordinator.recover()
        await engine.process(engine.queue.get(jid))
        if confirmed:
            await engine.process(engine.queue.get(jid))
            assert len(qq.sent)==2 and engine.queue.get(jid)['state']=='succeeded'
        else:
            assert len(qq.sent)==1 and engine.queue.get(jid)['state']=='skipped_uncertain'
        assert _models.calls==1
    finally:
        store.close()


@pytest.mark.parametrize('control',['recalled','paused','disabled'])
async def test_each_later_part_rechecks_recall_pause_and_channel_permission(tmp_path,control):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    try:
        await engine.process(engine.queue.get(jid))
        if control=='recalled':
            store.connection.execute("UPDATE messages SET recalled=1 WHERE message_id='100'")
        elif control=='paused':
            engine.coordinator.allowed = lambda:False
        else:
            engine.coordinator.settings = engine.settings.model_copy(update={'group_id':'999','group_ids':[]})
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent)==1
        assert engine.queue.get(jid)['state']!='succeeded'
        if control=='disabled':
            assert engine.queue.get(jid)['state']=='needs_attention'
    finally:
        store.close()


async def test_restart_reuses_sent_child_without_model_or_prefix_replay(tmp_path):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    await engine.process(engine.queue.get(jid))
    assert len(qq.sent)==1
    store.close()
    store, restarted, qq, models = build(tmp_path,engine.clock)
    try:
        await restarted.coordinator.recover()
        await restarted.process(restarted.queue.get(jid))
        assert [r[1][0]['data']['text'] for r in qq.sent]==['想聊什么']
        assert not models.calls
        assert len(store.rows("SELECT job_id FROM outgoing WHERE status='sent'"))==2
        assert restarted.queue.get(jid)['state']=='succeeded'
    finally:
        store.close()


async def test_empty_continuation_only_finishes_after_confirmed_prefix(tmp_path):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    try:
        await engine.process(engine.queue.get(jid))
        change_core(store,engine)
        async def call(role,*args,**kwargs):
            return Completion('',engine.settings.primary_model,
                              {'messages':[]} if role=='chat' else {'terms':[],'ids':[]})
        engine.models.call = call
        await engine.process(engine.queue.get(jid))
        await engine.process(engine.queue.claim(engine.queue.get(jid)['next_attempt'], kinds=['reply']))
        assert len(qq.sent)==1 and engine.queue.get(jid)['state']=='succeeded'
        assert len(store.rows('SELECT job_id FROM outgoing'))==1
    finally:
        store.close()


async def test_dynamic_context_lists_each_confirmed_part(tmp_path):
    store, engine, _qq, jid, _models = setup_reply(tmp_path)
    try:
        payload = engine.queue.get(jid)['payload']
        bid = engine.queue.enqueue('scan',{'group_id':'123','persona_id':engine.settings.persona_id,
            'messages':payload['messages']},dedupe_key='context-batch',priority=0,source_time=1)
        engine.queue.finish(bid)
        payload['batch_id']=bid
        engine.queue.payload(jid,payload)
        await engine.process(engine.queue.get(jid))
        await engine.process(engine.queue.get(jid))
        context = engine.memory.context_memory(now=engine.clock().timestamp())
        sent=[r for r in context[0]['replies'] if r['send_status']=='sent']
        assert len(sent)==2
        assert [r['segments'][0]['data']['text'] for r in sent]==['来啦','想聊什么']
    finally:
        store.close()


async def test_transport_alias_does_not_suppress_later_part_of_same_response(tmp_path):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    try:
        await engine.process(engine.queue.get(jid))
        payload = engine.queue.get(jid)['payload']
        event={'post_type':'message','message_type':'group','self_id':11,'group_id':123,
            'user_id':22,'message_id':101,'time':engine.clock().timestamp(),
            'sender':{'nickname':'fixture'},'message':[{'type':'text','data':{'text':'助手，聊会儿'}}]}
        canonical = engine.memory.archive.accept(event,engine.settings)
        store.connection.execute('INSERT INTO message_aliases VALUES(?,?,?)',
                                 (payload['source_message_ids'][0],canonical.id,'other'))
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent)==2 and qq.sent[-1][2]=='101'
        assert engine.queue.get(jid)['state']=='succeeded'
    finally:
        store.close()

async def test_partial_reply_tool_handoff_preserves_prefix_across_transport_alias(tmp_path):
    store, engine, qq, jid, _models = setup_reply(tmp_path)
    async def lookup(arguments):
        return {'state':'succeeded','message':'检索材料'}
    engine.tools.handlers['lookup'] = lookup
    try:
        await engine.process(engine.queue.get(jid))
        original = engine.queue.get(jid)['payload']['source_message_ids'][0]
        canonical = engine.memory.archive.accept({'post_type':'message','message_type':'group',
            'self_id':11,'group_id':123,'user_id':22,'message_id':101,
            'time':engine.clock().timestamp(),'sender':{'nickname':'fixture'},
            'message':[{'type':'text','data':{'text':'助手，聊会儿'}}]},engine.settings)
        store.connection.execute('INSERT INTO message_aliases VALUES(?,?,?)',(original,canonical.id,'other'))
        change_core(store,engine)
        async def call(role,payload,**kwargs):
            if role!='chat':
                return Completion('',engine.settings.primary_model,{'terms':[],'ids':[]})
            raw=payload[-1]['content']
            data=json.loads(raw if isinstance(raw,str) else raw[0]['text'])
            if 'result' in data:
                assert data['already_sent_for_request'][0]['segments'][0]['data']['text']=='来啦'
                return Completion('',engine.settings.primary_model,{'text':'查到的补充'})
            return Completion('',engine.settings.primary_model,{'tool':'lookup','tool_args':{}})
        engine.models.call=call
        await engine.process(engine.queue.get(jid))
        await engine.process(engine.queue.claim(engine.queue.get(jid)['next_attempt'], kinds=['reply']))
        tool=engine.queue.get(store.rows("SELECT id FROM jobs WHERE kind='tool'")[0]['id'])
        await engine.process(tool)
        assert [r[1][0]['data']['text'] for r in qq.sent]==['来啦','查到的补充']
        assert qq.sent[-1][2]=='101'
        assert engine.queue.get(tool['id'])['state']=='succeeded'
    finally:
        store.close()


async def test_stale_tool_ack_can_be_regenerated_by_configured_chat_model(tmp_path):
    store, engine, qq, jid, calls = queued_ack(tmp_path)
    try:
        engine.settings.chat_gateway_model = 'first,chat-alternate'
        store.save_settings(engine.settings, store.settings()[1])
        async def call(*args, **kwargs):
            return Completion('', 'chat-alternate', {'text':'我去看看'})
        engine.models.call = call
        engine.queue.payload(jid, engine.queue.get(jid)['payload'] | {'tool_ack_stamp':'stale'})
        await engine.process(engine.queue.get(jid))
        assert qq.sent[0][1][0]['data']['text'] == '我去看看' and not calls
    finally:
        store.close()


async def test_alias_allows_multipart_tool_continuation_only_for_same_request(tmp_path):
    store, engine, qq, jid, _ = setup_reply(tmp_path)
    try:
        await engine.process(engine.queue.get(jid))
        payload = engine.queue.get(jid)['payload']
        engine.queue.finish(jid)
        source = payload['source_message_ids'][0]
        store.connection.execute('INSERT INTO message_aliases VALUES(?,?,?)', (source, 'new', 'other'))
        batches = [[{'type': 'text', 'data': {'text': 'result'}}],
                   [{'type': 'video', 'data': {'file': 'file:///clip'}}]]
        payload.update(delivery_parent=jid, response_batches=batches)
        tool = engine.queue.enqueue('tool', payload, dedupe_key='continuation', priority=0, source_time=1)
        for _ in batches:
            await engine.process(engine.queue.get(tool))
        assert engine.queue.get(tool)['state'] == 'succeeded'
        assert [entry['segments'] for entry in engine.coordinator.response_history(tool)] == batches
        assert len(engine.coordinator.response_history(jid)) == 1
        payload.pop('delivery_parent')
        other = engine.queue.enqueue('reply', payload, dedupe_key='other', priority=0, source_time=1)
        await engine.process(engine.queue.get(other))
        assert engine.queue.get(other)['state'] == 'skipped_duplicate'
        assert len(qq.sent) == 3
    finally:
        store.close()


async def test_long_casual_reply_is_sent_intact(tmp_path):
    store,engine,qq,jid,_=setup_reply(tmp_path)
    try:
        job=engine.queue.get(jid)
        job['payload'].update(reply_style='casual',persona_hash=engine.draft_fingerprint(),
                              segments=[{'type':'text','data':{'text':'闲聊内容'*20}}])
        engine.queue.payload(jid,job['payload'])
        await engine.process(engine.queue.get(jid))
        assert qq.sent[0][1] == job['payload']['segments']
    finally:store.close()
