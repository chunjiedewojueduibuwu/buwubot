import json

from test_reply_batches import setup_reply

from buwubot.chat_prompts import REPLY_PROMPT
from buwubot.conversations import later_chat_context, reply_context
from buwubot.models import Completion


def test_reply_prompt_explains_multiple_member_names():
    assert all(phrase in REPLY_PROMPT for phrase in ('逗号或斜杠', '优先用第一个', '别把分隔符念出来'))


async def test_busy_group_keeps_first_four_and_latest_eight(tmp_path):
    store, engine, _, jid, _ = setup_reply(tmp_path)
    try:
        targets = engine.queue.get(jid)['payload']['messages']
        for i in range(1, 65):
            engine.memory.archive.accept({'post_type': 'message', 'message_type': 'group',
                'self_id': 11, 'group_id': 123, 'user_id': 22 if i == 1 else 33,
                'message_id': 100 + i, 'time': targets[0]['time'] + i,
                'message': [{'type': 'text', 'data': {'text': str(i)}}]}, engine.settings)
        context = await engine._build_reply_context(engine.memory, engine.stickers, targets=targets)
        assert [int(row['text']) for row in context['later_chat']] == [1, 2, 3, 4, *range(57, 65)]
    finally:
        store.close()


def test_later_chat_keeps_followups_and_latest_only():
    target = {"id": "target", "time": 10, "source_order": 3}
    first = {"id": "clarification", "time": 10, "source_order": 4}
    later = [first, *({"id": str(i), "time": i} for i in range(11, 30))]
    before = [{"id": "before", "time": 8}, target, {"id": "ambiguous", "time": 10}]
    sent = {"id": "sent", "time": 31, "role": "assistant"}
    chat = [*before, *later, sent]
    targets = [target, before[0]]
    assert reply_context(chat, targets) == [*before, sent]
    assert later_chat_context(chat, targets, 30) == later
    assert later_chat_context(chat, targets) == later[:4] + later[-8:]
    assert later_chat_context(chat, targets, 1) == later[-1:]
    assert later_chat_context(chat, targets, 0) == []
    assert later_chat_context(chat, []) == []


def test_context_excludes_later_incoming_but_keeps_actual_self_replies():
    target={'id':'old','time':10,'source_order':5,'user_id':'22'}
    context=[target,{'id':'later','time':10,'source_order':6,'user_id':'22'},
             {'id':'own','time':12,'role':'assistant','user_id':'11','text':'已实际回复别的话题'}]
    assert [x['id'] for x in reply_context(context,[target])]==['old','own']


async def test_old_reply_generation_does_not_receive_later_call_as_context(tmp_path):
    store,engine,_,jid,models=setup_reply(tmp_path)
    future=engine.memory.archive.accept({'post_type':'message','message_type':'group',
        'self_id':11,'group_id':123,'user_id':22,'message_id':101,
        'time':engine.clock().timestamp()+7,'message':[{'type':'text','data':{'text':'助手，吃吃助手'}}]},engine.settings)
    original=models.call;seen=[]
    async def call(role,messages,**kwargs):
        if role=='chat':
            seen.append(json.loads(messages[-1]['content'][0]['text']))
            return Completion('',engine.settings.primary_model,{'text':'关于原话'})
        return await original(role,messages,**kwargs)
    models.call=call
    try:
        await engine.process(engine.queue.get(jid))
        assert seen and future.id not in {m['id'] for m in seen[0]['recent_chat']}
        assert [m['id'] for m in seen[0]['later_chat']] == [future.id]
        assert 'member_names' not in seen[0]
        assert seen[0]['targets'][0]['id']!=future.id
    finally:store.close()


async def test_started_ambient_reply_stays_pending_after_new_message(tmp_path):
    store,engine,qq,jid,_=setup_reply(tmp_path)
    job=engine.queue.get(jid);engine.queue.payload(jid,job['payload']|{'ambient_participation':True})
    try:
        await engine.process(engine.queue.get(jid))
        assert len(qq.sent)==1 and len(engine.coordinator.response_history(jid))==1
        engine.memory.archive.accept({'post_type':'message','message_type':'group','self_id':11,
            'group_id':123,'user_id':33,'message_id':102,'time':engine.clock().timestamp()+1,
            'message':[{'type':'text','data':{'text':'旁边的新话题'}}]},engine.settings)
        assert engine.coordinator.refresh_ambient(engine.queue.get(jid))
        assert engine.queue.get(jid)['state']=='pending' and len(qq.sent)==1
        assert engine.queue.get(jid)['payload']['ambient_refreshes'] == 1
    finally:store.close()


async def test_multipart_ambient_stops_at_shared_refresh_cap(tmp_path):
    store, engine, qq, jid, models = setup_reply(tmp_path)
    try:
        payload = engine.queue.get(jid)['payload']
        engine.queue.payload(jid, payload | {'ambient_participation': True, 'ambient_refreshes': 2})
        await engine.process(engine.queue.get(jid))
        engine.memory.archive.accept({'post_type': 'message', 'message_type': 'group', 'self_id': 11,
            'group_id': 123, 'user_id': 33, 'message_id': 102, 'time': engine.clock().timestamp() + 1,
            'message': [{'type': 'text', 'data': {'text': '新话题'}}]}, engine.settings)
        await engine.process(engine.queue.get(jid))
        job = engine.queue.get(jid)
        assert job['state'] == 'skipped_silent' and job['payload']['ambient_refreshes'] == 3
        assert 'response_batches' not in job['payload']
        assert len(qq.sent) == len(engine.coordinator.response_history(jid)) == models.calls == 1
    finally:
        store.close()
