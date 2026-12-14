"""Resumable synthetic chat acceptance through the real engine; never connects QQ."""

import argparse
import asyncio
import json
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from buwubot.config import Settings
from buwubot.coordinator import Coordinator
from buwubot.engine import BotEngine
from buwubot.memory import MemoryProposal, MemoryService
from buwubot.models import ModelClient
from buwubot.stickers import MediaStore, StickerService
from buwubot.store import Store
from buwubot.tools import ToolRegistry

CASES = [
    {'id':'greeting', 'messages':[('22', '助手，早安', None)], 'expect':'reply', 'casual':True},
    {'id':'other_request', 'messages':[('33', '我现在用不了GPT', None),
        ('33', '帮我用GPT写一下认错吧', '44')], 'expect':'silent'},
    {'id':'other_quote', 'messages':[('44', '这张漫画好怪', None),
        ('22', '可以让我看看吗', 'quote:1')], 'expect':'silent'},
    {'id':'queue_complaint', 'messages':[('22', '助手，排队排麻了', None)],
        'expect':'reply', 'casual':True},
    {'id':'help', 'messages':[('22', '助手，解释一下async和await，给个Python例子', None)],
        'expect':'reply', 'casual':False},
    {'id':'duplicate_request', 'messages':[('22', '助手，现在几点', None),
        ('22', '助手，告诉我现在的时间', None)], 'expect':'reply', 'casual':True,
        'ordinary':'甲喜欢乌龙茶，不喝咖啡', 'max_reply_topics':1},
    {'id':'nickname', 'messages':[('22', '助手，木弓是谁，平常怎么称呼他', None)],
        'ordinary':'甲的QQ号是33，群聊简称木弓，称呼他用木弓就好',
        'expect':'reply', 'casual':True},
    {'id':'search_failure_estimate', 'messages':[('22',
        '助手，上网查一下普通网页浏览流量怎么估算；查不到就按你的知识估算，明确说是估算', None)],
        'ordinary':'甲喜欢乌龙茶，不喝咖啡', 'expect':'reply', 'search_failure':True},
]


class IsolatedTransport:
    connected = True

    def __init__(self):
        self.sent = []

    async def send(self, group_id, segments, reply_id=None):
        self.sent.append({'segments':segments, 'reply_id':reply_id})
        return 'fixture-' + str(len(self.sent))

    async def history(self, *args, **kwargs):
        return []


class TimedClient(ModelClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timings = []

    async def call(self, role, payload, **kwargs):
        start = time.perf_counter()
        record = {'role':role}
        if role == 'auxiliary':
            task = str(payload[0].get('content', ''))
            record['stage'] = 'expression' if 'silence_reason' in task else 'scene'
        try:
            result = await super().call(role, payload, **kwargs)
            record.update(outcome='success', model=result.model)
            if role == 'chat' and isinstance(result.data, dict):
                record['draft'] = {key:result.data[key] for key in ('text', 'texts', 'silence_reason', 'tool')
                                   if key in result.data}
            if record.get('stage') == 'expression' and isinstance(result.data, dict):
                record['review'] = {key:result.data[key] for key in ('texts', 'issues', 'silence_reason')
                                    if key in result.data}
            return result
        except Exception as exc:
            record.update(outcome='failed', error_type=type(exc).__name__)
            raise
        finally:
            record['seconds'] = round(time.perf_counter() - start, 3)
            self.timings.append(record)


def snapshot(root):
    with tempfile.TemporaryDirectory(prefix='buwubot-chat-core-') as temporary:
        destination = Path(temporary) / 'snapshot.db'
        with (closing(sqlite3.connect((root / 'data/bot.db').as_uri() + '?mode=ro', uri=True)) as db,
              closing(sqlite3.connect(destination)) as copy):
            db.backup(copy)
        store = Store(destination)
        try:
            current, _ = store.settings()
            core = MemoryService(store, current).core_model_context()
        finally:
            store.close()
    for item in core:
        if 'owner_qq' in item:
            item['owner_qq'] = '22'
        for original, replacement in ((current.owner_id, '22'), (current.self_id, '11')):
            if original:
                item['content'] = item['content'].replace(original, replacement)
    return current, core


async def run_case(current, core, folder, case, scene):
    cfg = Settings(runtime_enabled=True, qq_enabled=True, group_id='123', self_id='11', owner_id='22', persona=current.persona,
        persona_name=current.persona_name, persona_id=current.persona_id,
        workbuddy_key='isolated-placeholder', primary_model=current.primary_model,
        auxiliary_model=current.auxiliary_model, reviewer_model=current.reviewer_model,
        scene_analysis_enabled=scene, routine_enabled=False, qq_ambient_reply_delay_seconds=0)
    store = Store(folder / 'bot.db')
    _, revision = store.settings()
    store.save_settings(cfg, revision)
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    transport = IsolatedTransport()
    memory = MemoryService(store, cfg)
    media = MediaStore(store, folder / 'media')
    coordinator = Coordinator(store, transport, cfg)
    tool_calls = []
    tools = ToolRegistry()
    if case.get('search_failure'):
        async def failed_search(arguments):
            tool_calls.append({'tool':'web_search'})
            return {'state':'failed', 'message':'模拟搜索暂时不可用，没有取得网页来源',
                    'data':{'results':[]}}
        tools.register('web_search', failed_search, description='搜索网页资料',
            input_schema={'type':'object', 'properties':{'query':{'type':'string'}}, 'required':['query']})
    engine = BotEngine(store, coordinator, memory, media, StickerService(store, cfg, media),
        tools, folder, clock=lambda:now)
    client = TimedClient(current.model_copy(update={'self_id':'11', 'owner_id':'22'}),
        core_memory=lambda:core)
    engine.qq, engine.models, memory.models = transport, client, client
    start = time.perf_counter()
    result = {'case':case['id'], 'scene_enabled':scene, 'expected':case['expect']}
    try:
        if case.get('ordinary'):
            store.set_state('memory_schema_version', 2)
            source = memory.archive.accept({'post_type':'message', 'message_type':'group',
                'group_id':123, 'self_id':11, 'user_id':33, 'message_id':90,
                'time':now.timestamp()-60, 'sender':{'nickname':'甲'},
                'message':[{'type':'text', 'data':{'text':case['ordinary']}}]}, cfg)
            await coordinator.commit(lambda:memory.commit(MemoryProposal(group_id='123', subject_id='33',
                tier='long_term', significance=.7, memory_schema_version=2, content=case['ordinary'],
                source_message_ids=[source.id], event_time=source.time), reviewed=True))
        messages = []
        for number, (user, text, target) in enumerate(case['messages'], 1):
            parts = [{'type':'text', 'data':{'text':text}}]
            if target:
                parts.insert(0, {'type':'reply' if target.startswith('quote:') else 'at',
                    'data':{'id':target.split(':')[1]} if target.startswith('quote:') else {'qq':target}})
            messages.append(memory.archive.accept({'post_type':'message', 'message_type':'group',
                'group_id':123, 'self_id':11, 'user_id':int(user), 'message_id':number,
                'time':now.timestamp(), 'sender':{'nickname':{'22':'管理者','33':'甲','44':'乙'}[user]},
                'message':parts}, cfg))
        jid = engine.queue.enqueue('scan', {'group_id':'123', 'persona_id':cfg.persona_id,
            'messages':[vars(m) for m in messages]}, dedupe_key='case-scan', priority=0,
            source_time=now.timestamp())
        async with asyncio.timeout(240):
            await engine.process(engine.queue.get(jid))
            for _ in range(12):
                jobs = store.rows("SELECT id FROM jobs WHERE kind IN ('reply','scene','tool') "
                    "AND state IN ('pending','retry_wait') ORDER BY CASE kind WHEN 'scene' THEN 0 ELSE 1 END,created_at")
                if not jobs:
                    break
                for row in jobs:
                    await engine.process(engine.queue.get(row['id']))
        texts = [part['data']['text'] for sent in transport.sent
                 for part in sent['segments'] if part.get('type') == 'text']
        result.update(texts=texts, fixture_sends=transport.sent,
            tool_calls=tool_calls, ordinary_memory_seeded=bool(case.get('ordinary')),
            planned_reply_topics=len(store.rows("SELECT id FROM jobs WHERE kind='reply'")),
            pending=[dict(row) for row in store.rows("SELECT kind,state FROM jobs WHERE state!='succeeded'")],
            checks={'participation':bool(texts) == (case['expect'] == 'reply'),
                    'casual_length':not case.get('casual') or all(len(t) <= 50 for t in texts),
                    **({'reply_topics':len(store.rows("SELECT id FROM jobs WHERE kind='reply'"))
                        <= case['max_reply_topics']} if 'max_reply_topics' in case else {}),
                    **({'search_invoked':bool(tool_calls)} if case.get('search_failure') else {})})
    except Exception as exc:  # noqa: BLE001 -- checkpoint failed evaluations without leaking response data
        result.update(error_type=type(exc).__name__, checks={})
    finally:
        result.update(seconds=round(time.perf_counter()-start, 3), calls=client.timings)
        await client.close()
        store.close()
    return result


async def main(args):
    root = Path(__file__).resolve().parents[1]
    folder = args.output.resolve()
    if not folder.is_relative_to((root / '.tools').resolve()) or folder == root / '.tools':
        raise ValueError('use a dedicated isolated directory below .tools')
    folder.mkdir(parents=True, exist_ok=True)
    current, core = snapshot(args.source.resolve())
    selected = [case for case in CASES[:args.limit] if not args.cases or case['id'] in args.cases]
    for case in selected:
        for scene in (False, True):
            target = folder / f"{case['id']}-scene-{int(scene)}.json"
            if target.exists():
                saved = json.loads(target.read_text(encoding='utf-8'))
                if saved.get('error_type'):
                    print(json.dumps({'checkpoint':target.name, 'error_type':saved['error_type'],
                        'action':'stopped at saved failure; retain evidence and use a new run directory'}), flush=True)
                    return
                continue
            result = await run_case(current, core, target.with_suffix(''), case, scene)
            target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps({'case':case['id'], 'scene':scene, 'seconds':result['seconds'],
                'checks':result['checks'], 'error_type':result.get('error_type')}, ensure_ascii=True), flush=True)
            if result.get('error_type'):
                return


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--limit', type=int, default=len(CASES), choices=range(1, len(CASES)+1))
    parser.add_argument('--cases', nargs='+', choices=[case['id'] for case in CASES])
    asyncio.run(main(parser.parse_args()))
