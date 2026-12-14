"""Compare production retrieval paths using synthetic facts and the configured DS API."""

import argparse
import asyncio
import json
import sqlite3
import time
from pathlib import Path

from buwubot.config import Settings
from buwubot.coordinator import Coordinator
from buwubot.embedding import EmbeddingIndex, LocalEncoder
from buwubot.memory import MemoryProposal, MemoryService
from buwubot.models import Completion, ModelClient
from buwubot.qq import MessageArchive
from buwubot.store import Store


class SharedExpansion:
    def __init__(self, client):
        self.client = client
        self.expansions = {}
        self.candidates = []

    async def call(self, role, payload, **kwargs):
        content = payload[-1]["content"]
        expansion = payload[0]["content"].startswith("为QQ群记忆检索")
        if expansion and content in self.expansions:
            return Completion("", self.client.settings.primary_model, self.expansions[content])
        if not expansion:
            self.candidates = [item["id"] for item in json.loads(content)["candidates"]]
        result = await self.client.call(role, payload, **kwargs)
        if expansion:
            self.expansions[content] = result.data
        return result


def metrics(expected, found):
    expected, found = set(expected), set(found)
    return {"true_positive":len(expected & found), "false_positive":len(found - expected),
            "false_negative":len(expected - found), "exact":expected == found}


async def run(args):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    # Read credentials into memory only. The synthetic database keeps default settings.
    with sqlite3.connect(args.config_db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        cfg = Settings.model_validate_json(db.execute("SELECT value FROM settings WHERE id=1").fetchone()[0])
    cfg = cfg.model_copy(update={"group_id":"123", "group_ids":["123", "999"],
        "embedding_provider":"local", "embedding_download_allowed":False})
    corpus = json.loads(args.cases.read_text(encoding="utf-8"))
    store = Store(output / "bot.db")
    client = ModelClient(cfg)
    wrapper = SharedExpansion(client)
    service = MemoryService(store, cfg, wrapper)
    coordinator = Coordinator(store, None, cfg)
    archive = MessageArchive(store)
    encoder = LocalEncoder(cfg, args.model_cache.resolve())
    index = EmbeddingIndex(store, cfg, output, encoder=encoder)
    names, scopes = {}, {}
    report = {"model":cfg.primary_model, "embedding_model":cfg.local_embedding_model,
              "documents":len(corpus["documents"]), "cases":[],
              "method":"shared DS query expansion; separate DS reranking; alternating arm order"}
    try:
        for document in corpus["documents"]:
            scope = document.get("scope", "123")
            subject = document["subject"]
            if subject:
                private = scope.startswith("private:")
                archive.accept({"post_type":"message", "message_type":"private" if private else "group",
                    "group_id":scope, "user_id":subject, "self_id":cfg.self_id,
                    "message_id":document["id"], "message":[], "time":time.time()}, cfg)
            target = MemoryService(store, cfg.model_copy(update={"group_id":scope}))
            proposal = MemoryProposal(group_id=scope, subject_id=subject, content=document["content"],
                source_message_ids=["fixture:" + document["id"]])
            snapshots = [{"id":"fixture:" + document["id"], "group_id":scope}]
            mid = await coordinator.commit(lambda target=target, proposal=proposal, snapshots=snapshots:
                                           target.commit(proposal, source_snapshots=snapshots))
            names[mid], scopes[document["id"]] = document["id"], scope
        print("Loading cached CPU encoder", flush=True)
        await asyncio.to_thread(encoder.start)
        await index.start()
        if index.status["state"] != "ready":
            raise RuntimeError("benchmark semantic index unavailable")
        report["encoder"] = encoder.details
        report["indexed_records"] = await index.sync_pending(limit=len(names))
        if report["indexed_records"] != len(names):
            raise RuntimeError("benchmark index did not contain every fixture document")
        for number, case in enumerate(corpus["queries"][:args.limit]):
            row = {"id":case["id"], "query":case["query"], "subjects":case["subjects"],
                   "expected":case["expected"], "arms":{}}
            for arm in (["text", "hybrid"] if number % 2 == 0 else ["hybrid", "text"]):
                service.index = index if arm == "hybrid" else None
                wrapper.candidates = []
                started = time.perf_counter()
                found = await service.retrieve(case["query"], subjects=case["subjects"])
                if store.rows("SELECT id FROM events WHERE kind='index'"):
                    raise RuntimeError("hybrid benchmark experienced an index fallback")
                selected = [names[item["id"]] for item in found]
                candidates = [names[mid] for mid in wrapper.candidates]
                row["arms"][arm] = metrics(case["expected"], selected) | {
                    "selected":selected, "candidates":candidates,
                    "seconds":round(time.perf_counter() - started, 3),
                    "candidate_expected":len(set(case["expected"]) & set(candidates)),
                    "candidate_scope_leaks":[mid for mid in candidates if scopes[mid] not in {"123", "knowledge:public"}],
                    "scope_leaks":[mid for mid in selected if scopes[mid] not in {"123", "knowledge:public"}]}
            report["cases"].append(row)
            (output / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Case {case['id']}: text={row['arms']['text']['selected']} hybrid={row['arms']['hybrid']['selected']}", flush=True)
        report["summary"] = {}
        for arm in ("text", "hybrid"):
            rows = [case["arms"][arm] for case in report["cases"]]
            totals = {key:sum(row[key] for row in rows) for key in ("true_positive", "false_positive", "false_negative", "exact")}
            tp, fp, fn = (totals[key] for key in ("true_positive", "false_positive", "false_negative"))
            report["summary"][arm] = totals | {"precision":tp / max(1, tp + fp),
                "recall":tp / max(1, tp + fn), "scope_leaks":sum(len(row["scope_leaks"]) for row in rows),
                "candidate_scope_leaks":sum(len(row["candidate_scope_leaks"]) for row in rows),
                "mean_seconds":sum(row["seconds"] for row in rows) / max(1, len(rows))}
        (output / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report["summary"], ensure_ascii=False), flush=True)
    finally:
        await index.close()
        encoder.close()
        await client.close()
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-db", type=Path, default=Path("data/bot.db"))
    parser.add_argument("--model-cache", type=Path, default=Path("data/models"))
    parser.add_argument("--cases", type=Path, default=Path("tests/fixtures/retrieval_cases.json"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=30)
    asyncio.run(run(parser.parse_args()))
