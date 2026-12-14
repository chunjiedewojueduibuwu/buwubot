"""Live, synthetic memory evaluation using the production proposal/review/commit path."""

import argparse
import asyncio
import json
import time
from pathlib import Path

from buwubot.config import Settings
from buwubot.coordinator import Coordinator
from buwubot.memory import MemoryProposal, MemoryService
from buwubot.models import ModelClient
from buwubot.store import Store


async def evaluate(case,root,models,settings):
    directory=root/case["id"]
    store=Store(directory/"bot.db")
    calls=[]
    class Capture:
        async def call(self,*args,**kwargs):
            response=await models.call(*args,**kwargs)
            calls.append({"role":args[0],"model":response.model,"data":response.data})
            return response

    memory=MemoryService(store,settings,Capture())
    coordinator=Coordinator(store,None,settings)
    seed=None
    members=case.get("members",[["22","甲"],["33","乙"],["44","丙"]])
    memory.archive.sync_members([{"user_id":user,"nickname":name} for user,name in members],settings)
    messages=[]
    for number,(user,nickname,text) in enumerate(case["messages"],100):
        message=memory.archive.accept({"post_type":"message","message_type":"group","group_id":123,
            "self_id":11,"user_id":int(user),"message_id":number,"time":1792544400+number,
            "sender":{"nickname":nickname},"message":[{"type":"text","data":{"text":text}}]},settings)
        messages.append(message)
    if case.get("existing"):
        old=memory.archive.accept({"post_type":"message","message_type":"group","group_id":123,
            "self_id":11,"user_id":22,"message_id":1,"time":1792540000,
            "sender":{"nickname":"甲"},"message":[{"type":"text","data":{"text":case["existing"]}}]},settings)
        seed=await coordinator.commit(lambda:memory.commit(MemoryProposal(group_id="123",subject_id="22",
            content=case["existing"],source_message_ids=[old.id])))
    result={"id":case["id"],"proposals":[],"reviews":[]}
    started=time.perf_counter()
    try:
        proposals=await memory.propose(messages)
        result["proposals"]=[p.model_dump() for p in proposals]
        for proposal in proposals:
            reviewed=False
            if proposal.tier=="important" or proposal.memory_id:
                reviewed,reason=await memory.review(proposal,[vars(m) for m in messages])
                result["reviews"].append({"approved":reviewed,"reason":reason})
                if not reviewed:
                    continue
            await coordinator.commit(lambda p=proposal,r=reviewed:memory.commit(p,reviewed=r))
        facts=[memory.decode(row) for row in store.rows("SELECT * FROM memories WHERE deleted=0")]
        failures=[]
        for expected in case.get("expected",[]):
            if not any(fact["subject_id"]==expected["subject"] and all(
                any(word.casefold() in fact["content"].casefold() for word in alternatives)
                for alternatives in expected["terms"]) for fact in facts):
                failures.append("expected fact missing: "+str(expected))
        if case.get("no_memory") and facts:
            failures.append("unnecessary memory")
        if any(fact["subject_id"] in case.get("forbidden_subjects",[]) for fact in facts):
            failures.append("unverified or incorrect subject")
        if case.get("requires_update") and not any(p.memory_id==seed for p in proposals):
            failures.append("existing fact was not updated")
        if len(facts)>case.get("max_facts",999):
            failures.append("duplicate or superseded facts remain active")
        result.update(passed=not failures,failures=failures,
                      facts=[{"subject":f["subject_id"],"content":f["content"],"tier":f["tier"]} for f in facts])
    except Exception as exc:  # noqa: BLE001 -- a failed case must not discard completed evaluation results
        result.update(passed=False,error_type=type(exc).__name__,error=str(exc)[:2000])
    finally:
        store.close()
    result["seconds"]=round(time.perf_counter()-started,2)
    result["calls"]=calls
    return result


async def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--gateway-config",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True,help="A new directory; never reuse a case database")
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    key=json.loads(args.gateway_config.read_text(encoding="utf-8"))["api_key"]
    cfg=Settings(group_id="123",self_id="11",workbuddy_key=key,persona="固定人设，友善群友")
    cases=json.loads((Path(__file__).parents[1]/"tests/fixtures/memory_cases.json").read_text(encoding="utf-8"))
    models=ModelClient(cfg)
    limit=asyncio.Semaphore(2)
    completed=[]

    async def run_case(case):
        async with limit:
            result=await evaluate(case,args.output,models,cfg)
            completed.append(result)
            with (args.output/"results.jsonl").open("a",encoding="utf-8") as output:
                output.write(json.dumps(result,ensure_ascii=False)+"\n")
            print(json.dumps({"completed":len(completed),"id":result["id"],"passed":result["passed"],
                              "error_type":result.get("error_type")}),flush=True)
    try:
        await asyncio.gather(*(run_case(case) for case in cases))
    finally:
        await models.close()
    summary={"cases":len(cases),"passed":sum(case["passed"] for case in completed),
             "primary":cfg.primary_model,"reviewer":cfg.reviewer_model,
             "note":"Synthetic keyword checks plus independent review; inspect raw results for semantic accuracy."}
    (args.output/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__=="__main__":
    asyncio.run(main())
