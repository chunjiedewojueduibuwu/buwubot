import asyncio
import base64
import hashlib
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from media_plugins import enable_media
from PIL import Image

from buwubot.app import create_app
from buwubot.config import Settings
from buwubot.coordinator import Coordinator
from buwubot.stickers import LOCAL_STICKER_ACCOUNT, MediaStore, StickerCandidate, StickerService
from buwubot.store import Store


async def test_concurrent_analysis_shares_only_identical_work_and_survives_cancellation(tmp_path):
    store = Store(tmp_path / "bot.db")
    media = MediaStore(store, tmp_path / "media")
    digest = media.save(image_bytes("red"))["hash"]
    entered, release = asyncio.Event(), asyncio.Event()

    async def vision(*args, **kwargs):
        entered.set()
        await release.wait()
        return SimpleNamespace(data={"category": "other", "meaning": "red", "confidence": 1})

    models = SimpleNamespace(call=AsyncMock(side_effect=vision))

    def analyze(context="same", scope="123"):
        return asyncio.create_task(media.analyze(digest, context, models, scope_key=scope))

    first = analyze()
    try:
        await asyncio.wait_for(entered.wait(), 3)
        second, third = analyze(), analyze()
        other_context, other_scope = analyze("new"), analyze(scope="456")
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        results = await asyncio.gather(second, third, other_context, other_scope)
        assert results[0] == results[1]
        assert models.call.await_count == 3
        assert not media._analyses
    finally:
        release.set()
        store.close()


async def test_shared_analysis_failure_allows_retry(tmp_path):
    store = Store(tmp_path / "bot.db")
    media = MediaStore(store, tmp_path / "media")
    digest = media.save(image_bytes("blue"))["hash"]
    models = SimpleNamespace(call=AsyncMock(side_effect=[
        OSError("offline"),
        SimpleNamespace(data={"category": "other", "meaning": "blue", "confidence": 1}),
    ]))
    try:
        failed = await asyncio.gather(*(media.analyze(digest, "", models, scope_key="123")
                                        for _ in range(2)), return_exceptions=True)
        assert all(isinstance(item, OSError) for item in failed)
        assert models.call.await_count == 1
        assert (await media.analyze(digest, "", models, scope_key="123"))["meaning"] == "blue"
        assert models.call.await_count == 2
    finally:
        store.close()


def image_bytes(color):
    output = BytesIO()
    Image.new("RGB", (16, 16), color).save(output, format="PNG")
    return output.getvalue()


@pytest.mark.parametrize("video", [False, True])
def test_cleanup_cannot_unlink_during_media_refresh(tmp_path, monkeypatch, video):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    store = Store(tmp_path / "bot.db")
    media = MediaStore(store, tmp_path / "media")
    StickerService(store, Settings(), media)
    save = media.save_video if video else media.save
    content = b"0000ftypisom" if video else image_bytes("red")
    path = media.path(save(content)["hash"])
    store.connection.execute("UPDATE media SET last_seen=0")
    checked, release = Event(), Event()
    exists = Path.exists

    def pause_after_check(candidate):
        present = exists(candidate)
        if candidate == path:
            checked.set()
            assert release.wait(3)
        return present

    monkeypatch.setattr(Path, "exists", pause_after_check)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            saving = pool.submit(save, content)
            try:
                assert checked.wait(2)
                removing = pool.submit(media.cleanup, now=8 * 86400, retention_days=7)
                with pytest.raises(TimeoutError):
                    removing.result(timeout=0.1)
            finally:
                release.set()
            refreshed = saving.result(timeout=3)
            assert removing.result(timeout=3) == 0
        assert media.path(refreshed["hash"]).read_bytes() == content
    finally:
        store.close()


@pytest.mark.parametrize('state', ['present', 'missing', 'malformed', 'unregistered', 'escaped', 'none'])
def test_cached_asset_reuses_only_registered_files_inside_media_directory(tmp_path, state):
    store = Store(tmp_path / 'bot.db')
    media = MediaStore(store, tmp_path / 'media')
    asset = media.save(image_bytes('red'))
    digest = asset['hash']
    if state == 'missing':
        media.path(digest).unlink()
    elif state == 'malformed':
        digest = '../outside'
    elif state == 'unregistered':
        digest = 'f' * 64
    elif state == 'escaped':
        with store.transaction() as db:
            db.execute('UPDATE media SET filename=? WHERE hash=?', ('../outside.png', digest))
        (tmp_path / 'outside.png').write_bytes(image_bytes('red'))
    elif state == 'none':
        digest = None
    try:
        assert media.cached_asset(digest) == ({'hash':digest} if state == 'present' else None)
    finally:
        store.close()


@pytest.mark.parametrize('wrapped',[False,True])
async def test_image_analysis_cache_tracks_model_and_prompt_changes(tmp_path,monkeypatch,wrapped):
    from types import SimpleNamespace

    from buwubot import stickers as module
    from buwubot.models import Completion

    store = Store(tmp_path / 'bot.db')
    media = MediaStore(store,tmp_path / 'media')
    asset = media.save(image_bytes('red'))
    cfg = Settings(auxiliary_model='old-vision')
    class Models:
        calls = 0
        async def call(self,*args,**kwargs):
            self.calls += 1
            return Completion('',cfg.auxiliary_model,{'category':'other','meaning':'red',
                'confidence':1,'is_sticker':False,'description':str(self.calls)})
    models = Models()
    if wrapped:
        models.client = SimpleNamespace(settings=cfg)
    else:
        models.settings = cfg
    try:
        first = await media.analyze(asset['hash'],'same context',models,scope_key='123')
        assert await media.analyze(asset['hash'],'same context',models,scope_key='123') == first
        cfg.auxiliary_model = 'new-vision'
        second = await media.analyze(asset['hash'],'same context',models,scope_key='123')
        assert models.calls == 2 and second['description'] != first['description']
        monkeypatch.setattr(module,'VISION_PROMPT',module.VISION_PROMPT+'\nUpdated analysis rule.')
        await media.analyze(asset['hash'],'same context',models,scope_key='123')
        assert models.calls == 3
        getattr(models, 'client', models).vision_url = 'https://vision.test/v1'
        await media.analyze(asset['hash'],'same context',models,scope_key='123')
        assert models.calls == 4
    finally:
        store.close()


async def test_sticker_caps_replace_oldest_without_double_deletion(tmp_path):
    store = Store(tmp_path / "bot.db")
    settings = Settings(group_id="123", sticker_per_category=2, sticker_total=3)
    media = MediaStore(store, tmp_path / "media")
    stickers = StickerService(store, settings, media)
    coordinator = Coordinator(store, None, settings)
    collected = []
    for i, (color, category) in enumerate([("red", "开心"), ("green", "开心"),
                                           ("blue", "疑问"), ("yellow", "开心")]):
        asset = media.save(image_bytes(color))
        candidate = StickerCandidate(asset_hash=asset["hash"], category=category,
                                     meaning="明确表达开心或疑问", confidence=0.99,
                                     is_sticker=True, tags=[category])
        collected.append(await coordinator.commit(lambda c=candidate, n=i: stickers.commit(c, now=n)))
    actual = stickers.list()
    assert len(actual) == 3
    assert {item["id"] for item in actual} == set(collected[1:])
    assert len([item for item in actual if item["category"] == "开心"]) == 2
    store.close()


async def test_duplicates_do_not_refresh_age_and_ambiguous_images_are_not_collected(tmp_path):
    store = Store(tmp_path / "bot.db")
    settings = Settings(group_id="123")
    media = MediaStore(store, tmp_path / "media")
    service = StickerService(store, settings, media)
    coordinator = Coordinator(store, None, settings)
    asset = media.save(image_bytes("red"))
    candidate = StickerCandidate(asset_hash=asset["hash"], category="开心", meaning="开心",
                                 confidence=0.99, is_sticker=True)
    first = await coordinator.commit(lambda: service.commit(candidate, now=10))
    assert await coordinator.commit(lambda: service.commit(candidate, now=20)) == first
    assert service.list()[0]["collected_at"] == 10
    ambiguous = candidate.model_copy(update={"context_sensitive": True})
    assert await coordinator.commit(lambda: service.commit(ambiguous)) is None
    assert len(service.list()) == 1
    store.close()


def test_media_rejects_bad_images_and_preserves_hash_checked_original(tmp_path):
    store = Store(tmp_path / "bot.db")
    media = MediaStore(store, tmp_path / "media")
    with pytest.raises(ValueError, match="image"):
        media.save(b"<script>not an image</script>")
    content = image_bytes("blue")
    asset = media.save(content)
    assert asset["hash"] == hashlib.sha256(content).hexdigest()
    assert media.path(asset["hash"]).read_bytes() == content
    store.close()


def test_animated_sticker_samples_first_middle_last_without_changing_original(tmp_path):
    frames = [Image.new("RGB", (16, 16), color)
              for color in ("red", "yellow", "green", "cyan", "blue")]
    output = BytesIO()
    frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    content = output.getvalue()
    store = Store(tmp_path / "bot.db")
    try:
        media = MediaStore(store, tmp_path / "media")
        asset = media.save(content)
        parts = media.vision_parts(asset["hash"])
        colors = []
        for part in parts:
            encoded = part["image_url"]["url"].split(",", 1)[1]
            with Image.open(BytesIO(base64.b64decode(encoded))) as frame:
                colors.append(frame.convert("RGB").getpixel((0, 0)))
        assert colors == [(255, 0, 0), (0, 128, 0), (0, 0, 255)]
        path = media.path(asset["hash"])
        assert asset["mime"] == "image/gif" and path.read_bytes() == content
        with Image.open(path) as original:
            assert original.n_frames == 5 and original.info["loop"] == 0
    finally:
        store.close()


async def test_media_retention_pins_stickers_and_unfinished_job_snapshots(tmp_path):
    store = Store(tmp_path / "bot.db")
    cfg = Settings(group_id="123")
    media = MediaStore(store, tmp_path / "media")
    stickers = StickerService(store, cfg, media)
    coordinator = Coordinator(store, None, cfg)
    assets = [media.save(image_bytes(color))["hash"] for color in ("red","green","blue","yellow")]
    await coordinator.commit(lambda:stickers.commit(StickerCandidate(asset_hash=assets[0],
        category="开心",meaning="开心",confidence=1,is_sticker=True)))
    coordinator.queue.enqueue("image", {"asset_hash":assets[1]}, dedupe_key="unfinished-image",
                              priority=2,source_time=0)
    coordinator.queue.enqueue("reply", {"file":media.path(assets[3]).as_uri()},
                              dedupe_key="unfinished-reply", priority=1, source_time=0)
    done = coordinator.queue.enqueue("image", {"asset_hash":assets[2]}, dedupe_key="done-image",
                                     priority=2, source_time=0)
    coordinator.queue.finish(done)
    with store.transaction() as db:
        db.execute("UPDATE media SET last_seen=0")
    removable = media.path(assets[2])
    queries = []
    store.connection.set_trace_callback(queries.append)
    assert media.cleanup(now=8*86400, retention_days=7) == 1
    store.connection.set_trace_callback(None)
    job_queries = [query for query in queries if "from jobs" in query.lower()]
    assert len(job_queries) == 1 and "instr(" not in job_queries[0].lower()
    assert media.path(assets[3]).exists()
    assert not removable.exists()
    assert media.path(assets[0]).exists() and media.path(assets[1]).exists()
    store.close()


async def test_collection_and_fifo_eviction_are_one_atomic_commit(tmp_path):
    import sqlite3

    store=Store(tmp_path/"bot.db")
    cfg=Settings(group_id="123",sticker_per_category=1,sticker_total=1)
    media=MediaStore(store,tmp_path/"media")
    service=StickerService(store,cfg,media)
    coordinator=Coordinator(store,None,cfg)
    assets=[media.save(image_bytes(color))["hash"] for color in ("red","green")]
    def candidate(digest):
        return StickerCandidate(asset_hash=digest,category="开心",meaning="开心",is_sticker=True,confidence=1)

    await coordinator.commit(lambda:service.commit(candidate(assets[0]),now=1))
    store.connection.execute("CREATE TRIGGER injected_failure BEFORE DELETE ON stickers "
                             "BEGIN SELECT RAISE(ABORT,'injected eviction failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        await coordinator.commit(lambda:service.commit(candidate(assets[1]),now=2))
    assert [item["id"] for item in service.list()]==[assets[0]]
    store.close()


@pytest.mark.parametrize("legacy", [False, True])
async def test_account_stickers_are_shared_across_groups_with_original_source(tmp_path, legacy):
    store = Store(tmp_path / "bot.db")
    media = MediaStore(store, tmp_path / "media")
    if legacy:
        store.connection.execute("CREATE TABLE stickers(id TEXT PRIMARY KEY REFERENCES media(hash),"
            "group_id TEXT NOT NULL,category TEXT NOT NULL,meaning TEXT NOT NULL,tags TEXT NOT NULL,"
            "collected_at REAL NOT NULL,revision INTEGER NOT NULL DEFAULT 1)")
    cfg = Settings(group_id="123", self_id="11", qq_enabled=True)
    service = StickerService(store, cfg, media)
    coordinator = Coordinator(store, None, cfg)
    asset = media.save(image_bytes("blue"))["hash"]
    candidate = StickerCandidate(asset_hash=asset, category="开心", meaning="开心", is_sticker=True, confidence=1)
    await coordinator.commit(lambda: service.commit(candidate, now=1))
    service.settings = cfg.model_copy(update={"group_id":"456"})
    assert service.list()[0]["group_id"] == "123"
    await coordinator.commit(lambda: service.commit(candidate, now=2))
    assert len(service.list()) == 1 and service.list()[0]["collected_at"] == 1
    await coordinator.commit(lambda: service.edit(asset, {"meaning":"高兴"}, 1))
    service.settings = cfg
    assert service.list()[0]["meaning"] == "高兴"
    service.settings = cfg.model_copy(update={"self_id":"99"})
    assert service.list() == []
    await coordinator.commit(lambda: service.commit(candidate, now=3))
    await coordinator.commit(lambda: service.delete(asset, 1))
    service.settings = cfg
    assert service.list()[0]["meaning"] == "高兴"
    await coordinator.commit(lambda: service.delete(asset, 2))
    assert not service.list()
    store.close()


async def test_image_analysis_cache_does_not_carry_private_context_into_another_scope(tmp_path):
    from buwubot.models import Completion
    store=Store(tmp_path/"bot.db")
    media=MediaStore(store,tmp_path/"media")
    asset=media.save(image_bytes("blue"))
    calls=[]
    class Vision:
        async def call(self,role,payload,**kwargs):
            context=payload[1]["content"][0]["text"]
            calls.append(context)
            return Completion("", "auxiliary", {"is_sticker":False,"confidence":1,
                "category":"other","meaning":context,"description":context,"visible_text":""})
    models=Vision()
    try:
        private=await media.analyze(asset["hash"],"private context",models,scope_key="private:10001")
        public=await media.analyze(asset["hash"],"group context",models,scope_key="123")
        cached=await media.analyze(asset["hash"],"group context",models,scope_key="123")
        assert private["description"]=="private context"
        assert public["description"]==cached["description"]=="group context"
        assert calls==["private context","group context"]
    finally:store.close()


async def test_global_sticker_caps_count_unique_files_and_keep_age_across_scopes(tmp_path):
    from copy import copy
    store=Store(tmp_path/"bot.db")
    cfg=Settings(group_id="123",group_ids=["456"],sticker_per_category=2,sticker_total=3)
    media=MediaStore(store,tmp_path/"media")
    a=StickerService(store,cfg,media)
    b=copy(a);b.settings=cfg.scoped("456")
    c=Coordinator(store,None,cfg)
    assets=[media.save(image_bytes(color))["hash"] for color in ["red","green","blue","yellow"]]
    def item(digest,category="happy"):
        return StickerCandidate(asset_hash=digest,category=category,meaning="clear",confidence=1,is_sticker=True)
    try:
        await c.commit(lambda:a.commit(item(assets[0]),now=1))
        await c.commit(lambda:b.commit(item(assets[0]),now=20))
        assert b.list()[0]["collected_at"]==1
        await c.commit(lambda:b.commit(item(assets[1]),now=2))
        await c.commit(lambda:a.commit(item(assets[2],"question"),now=3))
        assert not a.eviction_ids()  # The two scope rows for one file consume one slot.
        await c.commit(lambda:b.commit(item(assets[3]),now=4))
        assert not store.rows("SELECT * FROM stickers WHERE id=?",(assets[0],))
        assert {r["id"] for r in store.rows("SELECT DISTINCT id FROM stickers")}==set(assets[1:])
        remove=a.eviction_ids(total=1)
        assert set(remove)==set(assets[1:3])
    finally:store.close()


async def test_existing_group_collections_migrate_once_preserving_first_meaning(tmp_path):
    store = Store(tmp_path / "bot.db")
    media = MediaStore(store, tmp_path / "media")
    asset = media.save(image_bytes("blue"))["hash"]
    store.connection.execute("CREATE TABLE stickers(id TEXT NOT NULL REFERENCES media(hash),"
        "group_id TEXT NOT NULL,category TEXT NOT NULL,meaning TEXT NOT NULL,tags TEXT NOT NULL,"
        "collected_at REAL NOT NULL,revision INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(group_id,id))")
    store.connection.executemany("INSERT INTO stickers VALUES(?,?,?,?,?,?,?)", [
        (asset,"456","开心","later","[]",2,1), (asset,"123","开心","first","[]",1,3)])
    cfg = Settings(group_id="456", self_id="11", qq_enabled=True)
    service = StickerService(store, cfg, media)
    assert len(service.list()) == 1
    assert service.list()[0]["meaning"] == "first"
    assert service.list()[0]["revision"] == 3
    assert service.list()[0]["collected_at"] == 1
    other = StickerService(store, cfg.model_copy(update={"self_id":"99"}), media)
    assert other.list() == []
    assert len(service.list()) == 1
    store.close()


async def test_curated_stickers_exempt_from_fifo_eviction_and_auto_reclassification(tmp_path):
    store = Store(tmp_path / "bot.db")
    cfg = Settings(group_id="123", self_id="11", sticker_per_category=1, sticker_total=1)
    media = MediaStore(store, tmp_path / "media")
    service = StickerService(store, cfg, media)
    coordinator = Coordinator(store, None, cfg)
    c1 = media.save(image_bytes("red"))["hash"]
    c2 = media.save(image_bytes("green"))["hash"]
    a1 = media.save(image_bytes("blue"))["hash"]
    a2 = media.save(image_bytes("yellow"))["hash"]
    try:
        # Import two curated stickers in the same category despite sticker_per_category=1, total=1.
        await coordinator.commit(lambda: service.import_curated(
            c1, category="开心", meaning="手动精选1", tags=["可爱"], now=1))
        await coordinator.commit(lambda: service.import_curated(
            c2, category="开心", meaning="手动精选2", tags=["猫"], now=2))
        assert len(service.list(collection="curated")) == 2
        assert service.eviction_ids() == []

        # Auto-collected stickers still have their own full cap (1) and never evict curated items.
        await coordinator.commit(lambda: service.commit(StickerCandidate(
            asset_hash=a1, category="开心", meaning="自动1", confidence=1, is_sticker=True), now=3))
        assert [x["id"] for x in service.list(collection="auto")] == [a1]
        await coordinator.commit(lambda: service.commit(StickerCandidate(
            asset_hash=a2, category="开心", meaning="自动2", confidence=1, is_sticker=True), now=4))
        assert [x["id"] for x in service.list(collection="auto")] == [a2]
        assert {x["id"] for x in service.list(collection="curated")} == {c1, c2}

        # Background policy reclassification cannot overwrite or remove a curated sticker.
        receipt = await coordinator.commit(lambda: service.apply_classification(
            StickerCandidate(asset_hash=c1, category="不收藏", meaning="非表情",
                             confidence=0.99, is_sticker=False),
            action="remove", expected_revision=1, started_at=100, operation_id="op-remove-curated"))
        assert receipt["outcome"] == "superseded"
        assert {x["id"] for x in service.list(collection="curated")} == {c1, c2}

        # Promoting an auto sticker protects it from future eviction; manual delete still works.
        promoted = await coordinator.commit(lambda: service.set_collection(a2, "curated", 1))
        assert promoted["collection"] == "curated"
        assert service.counts() == {"curated": 3, "auto": 0}
        await coordinator.commit(lambda: service.delete(c1, 1))
        assert service.counts() == {"curated": 2, "auto": 0}
    finally:
        store.close()


async def test_select_for_reply_ranks_by_relevance_diversity_and_curated_weight(tmp_path):
    store = Store(tmp_path / "bot.db")
    cfg = Settings(group_id="123", self_id="11", sticker_per_category=100, sticker_total=200)
    media = MediaStore(store, tmp_path / "media")
    service = StickerService(store, cfg, media)
    coordinator = Coordinator(store, None, cfg)
    try:
        # 12 auto stickers in one dominant category ("好笑") with newest timestamps.
        for i in range(12):
            digest = media.save(image_bytes((i * 17 % 255, 50, 80)))["hash"]
            await coordinator.commit(lambda d=digest, t=100 + i: service.commit(StickerCandidate(
                asset_hash=d, category="好笑", meaning=f"大笑{t}", tags=["搞笑"],
                confidence=1, is_sticker=True), now=t))
        # 1 older auto sticker in a context-matching category ("安慰").
        comfort_auto = media.save(image_bytes((10, 200, 10)))["hash"]
        await coordinator.commit(lambda: service.commit(StickerCandidate(
            asset_hash=comfort_auto, category="安慰", meaning="拍拍你别难过", tags=["抱抱"],
            confidence=1, is_sticker=True), now=1))
        # 4 older curated stickers including one matching "安慰".
        comfort_curated = media.save(image_bytes((10, 200, 200)))["hash"]
        await coordinator.commit(lambda: service.import_curated(
            comfort_curated, category="安慰", meaning="温柔抱抱别难过", tags=["安慰", "抱抱"], now=2))
        other_curated = []
        for idx, cat in enumerate(("赞同", "惊讶", "庆祝")):
            d = media.save(image_bytes((200, 10 + idx * 30, 10)))["hash"]
            other_curated.append(d)
            await coordinator.commit(lambda d=d, cat=cat, t=3 + idx: service.import_curated(
                d, category=cat, meaning=f"表达{cat}", tags=[cat], now=t))

        picked = service.select_for_reply(query_text="今天好难过，需要安慰和抱抱", limit=10, curated_weight=0.6)
        assert len(picked) == 10
        # Context-relevant stickers bubble to the very top, with curated ahead of equal auto.
        assert picked[0]["id"] == comfort_curated
        assert comfort_auto in {x["id"] for x in picked[:3]}
        # Curated stickers are all preserved despite being older than the 12 auto stickers.
        assert set(other_curated).issubset({x["id"] for x in picked})
        # Prompt payload is stripped to clean fields only.
        assert set(picked[0].keys()) == {"id", "category", "meaning", "tags"}
    finally:
        store.close()


async def test_admin_curated_sticker_import_and_collection_endpoints(tmp_path):
    from buwubot.models import Completion

    class VisionStub:
        async def call(self, role, payload, **kwargs):
            assert role == "vision"
            return Completion("", "vision", {
                "image_kind": "photo",
                "is_sticker": False,
                "category": "不收藏",
                "meaning": "歪头卖萌表示期待",
                "tags": ["猫咪", "卖萌"],
                "confidence": 0.95,
                "context_sensitive": False,
            })

    app = create_app(tmp_path, run_bot=False)
    headers = {"Origin": "http://127.0.0.1:8765"}
    raw_b64 = base64.b64encode(image_bytes("purple")).decode()
    async def _noop():
        return None

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        enable_media(client, "stickers", "vision")
        enable_qq(client)
        for scope in ("all", "web:private:local"):
            unavailable = client.get("/api/stickers", params={"conversation_id": scope}).json()
            assert not unavailable["can_import"] and unavailable["import_reason"]
        app.state.bot = SimpleNamespace(models=VisionStub(), close=_noop,
                                        settings=Settings(qq_enabled=True, self_id="11"))
        resp = client.post("/api/stickers/import", json={
            "filename": "cat.png", "content_base64": raw_b64,
        }, headers=headers)
        assert resp.status_code == 200
        item = resp.json()["item"]
        assert item["bot_id"] == "11"
        assert not app.state.store.settings()[0].self_id
        assert item["collection"] == "curated"
        assert item["category"] == "精选"  # "不收藏" falls back to "精选"
        assert item["meaning"] == "歪头卖萌表示期待"

        listed = client.get("/api/stickers?collection=curated").json()
        assert listed["can_import"] and not listed["import_reason"]
        assert listed["total"] == 1
        assert listed["counts"] == {"curated": 1, "auto": 0}
        cats = client.get("/api/sticker-categories?collection=curated").json()
        assert cats["items"] == [{"name": "精选", "count": 1}]

        moved = client.post(f"/api/stickers/{item['id']}/collection", json={
            "revision": item["revision"], "collection": "auto",
        }, headers=headers)
        assert moved.status_code == 200
        assert moved.json()["item"]["collection"] == "auto"
        assert client.get("/api/stickers?collection=curated").json()["total"] == 0
        assert client.get("/api/stickers?collection=auto").json()["total"] == 1


@pytest.mark.parametrize(("initial", "current", "status"), [
    ("11", "11", 200), ("", "11", 409), ("", "", 409), ("11", "22", 409), ("11", "", 409),
])
def test_sticker_import_rechecks_account_at_commit(tmp_path, monkeypatch, initial, current, status):
    async def classify(*args, **kwargs):
        return SimpleNamespace(category="happy", meaning="cat", tags=[])

    async def close():
        pass

    monkeypatch.setattr("buwubot.admin.classify", classify)
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1:8765") as client:
        enable_media(client, "stickers", "vision")
        enable_qq(client)
        state = client.app.state
        state.bot = SimpleNamespace(settings=Settings(qq_enabled=True, self_id=initial),
                                    models=object(), close=close)
        commit = state.coordinator.commit

        async def login_then_commit(operation):
            state.bot.settings.self_id = current
            return await commit(operation)

        monkeypatch.setattr(state.coordinator, "commit", login_then_commit)
        response = client.post("/api/stickers/import", json={
            "filename": "cat.png", "content_base64": base64.b64encode(image_bytes("red")).decode(),
        }, headers={"Origin": "http://127.0.0.1:8765"})
        assert response.status_code == status
        if status == 200:
            assert response.json()["item"]["bot_id"] == current
        else:
            assert not state.store.rows("SELECT id FROM stickers")


def enable_qq(client):
    package = BytesIO()
    with ZipFile(package, "w") as archive:
        archive.write(Path(__file__).parents[1] / "plugins/activities/qq/plugin.json", "plugin.json")
    result = client.post("/api/activity-plugins/install", content=package.getvalue(),
                         headers={"Content-Type": "application/zip"})
    assert result.status_code == 200
    enabled = client.patch("/api/activity-plugins/qq/enabled",
                           json={"revision": result.json()["revision"], "enabled": True})
    assert enabled.status_code == 200
    return enabled.json()["revision"]


def test_local_sticker_library_without_plugins_or_models(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        enable_media(client, "stickers")
        state = client.app.state
        assert client.get("/api/activity-plugins").json()["items"] == []
        for scope in ("all", "web:private:local"):
            page = client.get("/api/stickers", params={"conversation_id": scope}).json()
            assert page["can_import"] is True and page["import_reason"] == ""
        raw = image_bytes("red")
        result = client.post("/api/stickers/import", json={
            "filename": "cat.png", "content_base64": base64.b64encode(raw).decode()})
        assert result.status_code == 200
        item = result.json()["item"]
        assert item["bot_id"] == LOCAL_STICKER_ACCOUNT == "local"
        assert item["category"] == "精选" and item["meaning"] == "cat"
        assert not state.bot.settings.self_id and not state.store.settings()[0].self_id
        url = "/api/stickers/" + item["id"]
        assert client.get("/api/media/" + item["id"]).content == raw
        assert client.get("/api/stickers?collection=curated").json()["items"] == [item]
        edited = client.patch(url, json={"revision": item["revision"], "category": "开心",
                                         "meaning": "笑", "tags": ["猫"]})
        assert edited.status_code == 200
        assert client.get("/api/sticker-categories").json()["items"] == [{"name": "开心", "count": 1}]
        current = client.get("/api/stickers?category=开心").json()["items"][0]
        assert current["tags"] == ["猫"] and current["meaning"] == "笑"
        moved = client.post(url + "/collection", json={"revision": current["revision"], "collection": "auto"})
        assert moved.status_code == 200
        assert client.get("/api/stickers?collection=auto").json()["items"] == [moved.json()["item"]]
        _, library = state.bot.services_for("web:private:local")
        assert library.select_for_reply(query_text="开心")[0]["id"] == item["id"]
        deleted = client.request("DELETE", url, params={"revision": moved.json()["item"]["revision"]}, json={})
        assert deleted.status_code == 200
        assert client.get("/api/stickers").json()["total"] == 0
        assert not state.store.rows("SELECT id FROM stickers")


def test_qq_library_isolated_across_enable_disable_and_uninstall(tmp_path, monkeypatch):
    classify = AsyncMock(return_value=SimpleNamespace(category="开心", meaning="QQ", tags=[]))
    monkeypatch.setattr("buwubot.admin.classify", classify)
    body = {"filename": "cat.png", "content_base64": base64.b64encode(image_bytes("red")).decode()}
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1") as client:
        enable_media(client, "stickers", "vision")
        cfg = client.get("/api/config").json()
        assert client.patch("/api/config", json={"revision": cfg["revision"],
                            "changes": {"self_id": "11", "qq_enabled": True}}).status_code == 200
        local = client.post("/api/stickers/import", json=body).json()["item"]
        assert local["bot_id"] == LOCAL_STICKER_ACCOUNT
        revision = enable_qq(client)
        page = client.get("/api/stickers").json()
        assert page["can_import"] and not page["items"]
        qq = client.post("/api/stickers/import", json=body).json()["item"]
        assert qq["id"] == local["id"] and qq["bot_id"] == "11"
        assert client.app.state.stickers.select_for_reply(query_text="开心")[0]["meaning"] == "QQ"
        for enabled, expected in ((False, local), (True, qq)):
            toggle = client.patch("/api/activity-plugins/qq/enabled",
                                  json={"revision": revision, "enabled": enabled})
            revision = toggle.json()["revision"]
            page = client.get("/api/stickers").json()
            assert page["can_import"] and page["items"] == [expected]
        assert client.request("DELETE", "/api/activity-plugins/qq",
                              params={"revision": revision}, json={}).status_code == 200
        assert client.get("/api/stickers").json()["items"] == [local]
        classify.assert_awaited_once()


def test_disabling_qq_during_classification_does_not_write_to_local(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path, run_bot=False), base_url="http://127.0.0.1") as client:
        enable_media(client, "stickers", "vision")
        state = client.app.state
        revision = enable_qq(client)
        cfg = client.get("/api/config").json()
        assert client.patch("/api/config", json={
            "revision": cfg["revision"], "changes": {"self_id": "11"}}).status_code == 200

        async def disable_qq(*args, **kwargs):
            await state.coordinator.commit(lambda: state.activity_plugins.set_enabled(
                "qq", False, expected_revision=revision))
            return SimpleNamespace(category="开心", meaning="笑", tags=[])

        monkeypatch.setattr("buwubot.admin.classify", disable_qq)
        result = client.post("/api/stickers/import", json={
            "content_base64": base64.b64encode(image_bytes("blue")).decode()})
        assert result.status_code == 409 and "表情包库已变化" in result.json()["detail"]
        assert client.get("/api/stickers").json()["can_import"]
        assert not state.store.rows("SELECT id FROM stickers")
