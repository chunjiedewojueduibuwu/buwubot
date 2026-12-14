import json
import time
from copy import copy

import httpx
import pytest
from test_memory import setup_memory

from buwubot.consolidation import MemoryConsolidation
from buwubot.coordinator import Coordinator
from buwubot.memory import MemoryProposal, MemoryService, core_scope
from buwubot.models import ModelClient
from buwubot.store import Conflict, Store


async def add_core(memory,coordinator,content='普通聊天自然回应',tags=None):
    return await coordinator.commit(lambda:memory.commit(MemoryProposal(group_id=core_scope('assistant'),
        persona_id='assistant',tier='core',content=content,tags=tags or ['日常说话'],
        source_message_ids=['manual:core']),manual=True,reviewed=True,
        source_snapshots=[{'id':'manual:core','group_id':core_scope('assistant')}]))


async def test_core_model_projection_has_topics_and_owner_scope_without_changing_plain_context(tmp_path):
    store,memory,coordinator=setup_memory(tmp_path)
    try:
        mid=await add_core(memory,coordinator)
        owner_mid=await add_core(memory,coordinator,'摸头时可以摸摸主人',['与管理者相处'])
        items=memory.core_model_context()
        by_id={item['id']:item for item in items}
        assert by_id[mid]['topics']==['日常说话']
        assert by_id[mid]['applicability']=='general_expression'
        assert by_id[owner_mid]['applicability']=='owner_relationship'
        assert by_id[owner_mid]['owner_qq']==memory.settings.owner_id
        assert [x['content'] for x in items]==memory.core_context()
        other=copy(memory);other.settings=memory.settings.model_copy(update={'persona_id':'other'})
        assert other.core_model_context()==[]
        seen=[]
        async def handler(request):
            seen.append(json.loads(request.content)['messages'][0]['content'])
            return httpx.Response(200,json={'choices':[{'message':{'content':'{}'}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client=ModelClient(memory.settings,http=http,core_memory=memory.core_model_context)
            await client.call('chat',[{'role':'user','content':'摸摸AI助手'}],json_mode=True)
        assert '日常说话' in seen[0] and 'owner_relationship' in seen[0] and '摸头时可以摸摸主人' in seen[0]
    finally:store.close()


async def test_core_topic_edit_invalidates_unsent_fingerprint(tmp_path):
    from test_reply_batches import setup_reply
    store,engine,_,_,_=setup_reply(tmp_path)
    try:
        mid=await add_core(engine.memory,engine.coordinator)
        before=engine.draft_fingerprint()
        await engine.coordinator.commit(lambda:engine.memory.edit(mid,content='普通聊天自然回应',
            tags=['与管理者相处'],expected_revision=1))
        assert engine.draft_fingerprint()!=before
    finally:store.close()


async def teaching_source(tmp_path,*,author='22'):
    store,memory,coordinator=setup_memory(tmp_path)
    memory.settings=memory.settings.model_copy(update={'owner_id':'22'})
    store.save_settings(memory.settings,store.settings()[1]);coordinator.settings=memory.settings
    event=memory.archive.accept({'post_type':'message','message_type':'group','self_id':11,
        'group_id':123,'user_id':int(author),'message_id':90,'time':time.time(),
        'message':[{'type':'text','data':{'text':'AI助手，我摸摸你时，你也可以摸摸主人，不是让你说摸摸我'}}]},memory.settings)
    mid=await coordinator.commit(lambda:memory.commit(MemoryProposal(group_id='123',subject_id=author,
        content='主号明确教AI助手在被摸头时可以回摸，而不是只说摸摸我。',tier='recent',
        tags=['表达偏好'],source_message_ids=[event.id],event_time=event.time),reviewed=True))
    service=MemoryConsolidation(memory);snapshot=service.snapshot(mutation_since=0)
    draft={'source_memory_ids':[mid],'content':'与管理者亲近时，被摸头可以自然回摸主人，不必每次重复同一句。',
        'tier':'secondary','tags':['与管理者相处'],'confidence':.95,'growth_kind':'habit',
        'teaching_scope':'owner','teaching_source_ids':[event.id]}
    return store,memory,coordinator,mid,event,snapshot,{'relations':[],'distillations':[draft]}


async def test_explicit_owner_teaching_persists_after_restart_without_natural_growth_cooldown(tmp_path):
    store,memory,coordinator,mid,_event,snapshot,output=await teaching_source(tmp_path)
    before=memory.get(mid)
    try:
        service=MemoryConsolidation(memory);service.validate_plan(snapshot,output)
        await coordinator.commit(lambda:service.commit(snapshot,output,reviewed=True))
        await coordinator.commit(lambda:service.commit(snapshot,output,reviewed=True))
        core=memory.core_model_context();assert len(core)==1
        assert core[0]['applicability']=='owner_relationship' and core[0]['owner_qq']=='22'
        assert memory.get(mid)==before and 'habit' not in memory.growth_cooldowns()
        assert len(store.rows('SELECT * FROM memory_distillations'))==1
        fixed=store.settings()[0].persona
    finally:store.close()
    reopened=Store(tmp_path/'bot.db')
    try:
        restored=MemoryService(reopened,reopened.settings()[0]);assert restored.core_model_context()==core
        assert reopened.settings()[0].persona==fixed
        await Coordinator(reopened,None,restored.settings).commit(lambda:restored.edit(mid,
            content='更正：该建议没有生效',expected_revision=1))
        assert restored.core_model_context()==[]
    finally:reopened.close()


@pytest.mark.parametrize('fault',['not_owner','recalled','unrelated_source','no_teaching','identity_kind','reserved_tag','wrong_owner'])
async def test_teaching_cannot_bypass_source_identity_or_persona_boundaries(tmp_path,fault):
    store,memory,_coordinator,_mid,event,snapshot,output=await teaching_source(tmp_path,
        author='33' if fault=='not_owner' else '22')
    draft=output['distillations'][0]
    try:
        if fault=='recalled':store.connection.execute('UPDATE messages SET recalled=1 WHERE id=?',(event.id,))
        if fault=='unrelated_source':draft['teaching_source_ids']=['123:id:1']
        if fault=='no_teaching':draft.pop('teaching_scope');draft.pop('teaching_source_ids')
        if fault=='identity_kind':draft['growth_kind']='view'
        if fault=='reserved_tag':draft['tags']=['与管理者相处','owner_teaching:owner']
        if fault=='wrong_owner':
            cfg,rev=store.settings();store.save_settings(cfg.model_copy(update={'owner_id':'44'}),rev)
        with pytest.raises((ValueError,Conflict)):
            MemoryConsolidation(memory).validate_plan(snapshot,output)
        assert memory.core_context()==[]
    finally:store.close()


async def test_recheck_can_focus_seen_teaching_without_replaying_chat_or_ordinary_growth(tmp_path):
    store,memory,coordinator,mid,event,snapshot,output=await teaching_source(tmp_path)
    try:
        service=MemoryConsolidation(memory)
        await coordinator.commit(lambda:service.commit(snapshot,{'relations':[]},reviewed=True))
        assert service.snapshot(mutation_since=0) is None
        retry=service.snapshot(mutation_since=0,teaching_ids=[mid])
        assert retry['focus_ids']==[mid] and retry['teaching_only'] is True
        assert retry['owner_teaching_messages'][0]['text']==event.text
        service.validate_plan(retry,output)
        ordinary={'relations':[],'distillations':[{
            k:v for k,v in output['distillations'][0].items() if k not in {'growth_kind','teaching_scope','teaching_source_ids'}}]}
        with pytest.raises(ValueError,match='teaching'):
            service.validate_plan(retry,ordinary)
        assert not store.rows('SELECT * FROM outgoing')
    finally:store.close()


async def test_teaching_recheck_admin_only_enqueues_review_and_is_idempotent(tmp_path):
    from fastapi.testclient import TestClient

    from buwubot.app import create_app
    store,_,_,mid,_,_,_=await teaching_source(tmp_path);store.close()
    with TestClient(create_app(tmp_path,run_bot=False),base_url='http://127.0.0.1:8765') as client:
        revision=client.get('/api/config').json()['revision']
        body={'revision':revision,'memory_ids':[mid]}
        r=client.post('/api/memory-teaching/recheck?conversation_id=123',json=body)
        assert r.status_code==200
        assert r.json()['state']=='queued'
        assert client.post('/api/memory-teaching/recheck?conversation_id=123',json=body).json()['job_id']==r.json()['job_id']
        assert client.post('/api/memory-teaching/recheck?conversation_id=123',json=body|{'revision':revision-1}).status_code==409
        state=client.app.state
        assert state.memory.core_context()==[] and not state.store.rows('SELECT * FROM outgoing')
        assert len(state.store.rows("SELECT * FROM jobs WHERE kind='consolidate'"))==1


async def test_new_owner_expression_feedback_automatically_queues_teaching_review_without_sending(tmp_path):
    from test_reply_batches import setup_reply
    store,engine,qq,reply_id,_=setup_reply(tmp_path)
    cfg=engine.settings.model_copy(update={'owner_id':'22'})
    store.save_settings(cfg,store.settings()[1]);engine.settings=cfg;engine.memory.settings=cfg
    message=engine.queue.get(reply_id)['payload']['messages'][0]
    async def propose(*args,**kwargs):
        return [MemoryProposal(group_id='123',subject_id='22',tier='recent',tags=['表达偏好'],
            content='主号明确教AI助手以后用自然的短句回应',source_message_ids=[message['id']],
            snapshot_epoch=engine.memory.epoch())]
    engine.memory.propose=propose
    jid=engine.queue.enqueue('memory',{'group_id':'123','messages':[message]},dedupe_key='teach-memory',
        priority=2,source_time=message['time'])
    try:
        await engine.process(engine.queue.get(jid))
        jobs=store.rows("SELECT payload FROM jobs WHERE kind='consolidate'")
        assert len(jobs)==1 and json.loads(jobs[0]['payload'])['snapshot']['teaching_only'] is True
        assert qq.sent==[] and engine.memory.core_context()==[]
    finally:store.close()


async def test_repeated_extraction_of_same_teaching_message_does_not_create_new_habit(tmp_path):
    store,memory,coordinator,_mid,event,snapshot,output=await teaching_source(tmp_path)
    try:
        service=MemoryConsolidation(memory)
        await coordinator.commit(lambda:service.commit(snapshot,output,reviewed=True))
        again=await coordinator.commit(lambda:memory.commit(MemoryProposal(group_id='123',subject_id='22',
            content='主号又一次的整理转述：摸摸时也可以摸回主人',tier='recent',tags=['表达偏好'],
            source_message_ids=[event.id],event_time=event.time),reviewed=True))
        later=service.snapshot(mutation_since=0,teaching_ids=[again])
        replay={'relations':[],'distillations':[output['distillations'][0]|{
            'source_memory_ids':[again],'content':'主人喜欢AI助手在摸头时也亲昵地摸回去。'}]}
        with pytest.raises(ValueError,match='already'):
            service.validate_plan(later,replay)
        assert service.enqueue_teaching(coordinator.queue,[again],mutation_since=0) is None
        assert len(memory.core_context())==1
    finally:store.close()


async def test_corrected_teaching_keeps_old_message_consumed_in_history(tmp_path):
    store,memory,coordinator,mid,event,snapshot,output=await teaching_source(tmp_path)
    try:
        service=MemoryConsolidation(memory)
        await coordinator.commit(lambda:service.commit(snapshot,output,reviewed=True))
        target=memory.core_model_context()[0]['id']
        correction=memory.archive.accept(event.__class__(**(vars(event)|{'id':'123:id:91','message_id':'91',
            'time':event.time+1,'text':'AI助手，刚才的要求取消，以后别每次摸回来了'})),memory.settings)
        next_id=await coordinator.commit(lambda:memory.commit(MemoryProposal(group_id='123',subject_id='22',
            content='主号撤回之前的摸回要求，今后自然反应，不必每次回摸。',tier='recent',tags=['表达偏好'],
            source_message_ids=[correction.id],event_time=correction.time),reviewed=True))
        current=service.snapshot(mutation_since=0,teaching_ids=[next_id])
        revised={'relations':[],'distillations':[output['distillations'][0]|{'source_memory_ids':[next_id],
            'teaching_source_ids':[correction.id],'target_core_id':target,'content':'与管理者亲近时自然回应，不必每次回摸。'}]}
        await coordinator.commit(lambda:service.commit(current,revised,reviewed=True))
        assert memory.teaching_message_used(event.id)
        assert service.enqueue_teaching(coordinator.queue,[mid],mutation_since=0) is None
        assert len(memory.core_model_context())==1 and memory.get(target)['revision']==2
    finally:store.close()


async def test_teaching_requires_owner_feedback_record_not_self_reported_personal_experience(tmp_path):
    store,memory,_,mid,_,_,output=await teaching_source(tmp_path)
    try:
        # Fixture emulates the older self-experience identity; this is not a formal database write.
        store.connection.execute("UPDATE memories SET subject_id='',persona_id='assistant' WHERE id=?",(mid,))
        snapshot=MemoryConsolidation(memory).snapshot(mutation_since=0,teaching_ids=[mid])
        with pytest.raises(ValueError,match='teaching'):
            MemoryConsolidation(memory).validate_plan(snapshot,output)
    finally:store.close()


async def test_owner_change_does_not_retarget_private_teaching_to_new_account(tmp_path):
    store,memory,coordinator,_,_,snapshot,output=await teaching_source(tmp_path)
    try:
        await coordinator.commit(lambda:MemoryConsolidation(memory).commit(snapshot,output,reviewed=True))
        assert len(memory.core_model_context())==1
        cfg,rev=store.settings();cfg=cfg.model_copy(update={'owner_id':'44'});store.save_settings(cfg,rev)
        memory.settings=cfg
        assert memory.core_model_context()==[]
    finally:store.close()
