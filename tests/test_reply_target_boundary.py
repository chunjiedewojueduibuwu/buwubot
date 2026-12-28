import json

from test_reply_batches import setup_reply

from buwubot.models import Completion


def test_context_excludes_later_incoming_but_keeps_actual_self_replies():
    from buwubot.conversations import reply_context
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
    finally:store.close()
