"""Verify unified owner identity alignment and cross-authorized member directory."""

import pytest

from buwubot.config import WEB_CHAT, WEB_OWNER, Settings
from buwubot.coordinator import Coordinator
from buwubot.memory import MemoryProposal, MemoryService
from buwubot.store import Store


def _setup(tmp_path, *, owner_id="20001", group_id="10001", group_ids=()):
    store = Store(tmp_path / "bot.db")
    cfg = Settings(
        persona="助手",
        group_id=group_id,
        group_ids=list(group_ids),
        owner_id=owner_id,
        self_id="90001" if owner_id else "",
    )
    coordinator = Coordinator(store, None, cfg)
    return store, coordinator, cfg


def test_owner_identity_alignment_with_and_without_qq_owner(tmp_path):
    store, _, cfg = _setup(tmp_path, owner_id="20001", group_id="10001")
    try:
        local = cfg.scoped(WEB_CHAT)
        qq_group = cfg.scoped("10001")
        assert local.owner_for(WEB_CHAT) == WEB_OWNER
        assert local.is_owner_user(WEB_OWNER) is True
        assert local.is_owner_user("30001") is False
        assert qq_group.is_owner_user("20001") is True
        assert qq_group.is_owner_user(WEB_OWNER) is False
        # Recall expands the real speaker's owner identity across local and QQ.
        assert local.recall_subjects([WEB_OWNER]) == {WEB_OWNER, "20001"}
        assert qq_group.recall_subjects(["20001"]) == {WEB_OWNER, "20001"}
        assert qq_group.recall_subjects(["30001"]) == {"30001"}

        pure_local = Settings(persona="助手").scoped(WEB_CHAT)
        assert pure_local.is_owner_user(WEB_OWNER) is True
        assert pure_local.recall_subjects([WEB_OWNER]) == {WEB_OWNER}
    finally:
        store.close()


def test_member_directory_unifies_authorized_groups_and_excludes_unbound_group(tmp_path):
    store, _, cfg = _setup(tmp_path, owner_id="20001", group_id="10001")
    try:
        memory = MemoryService(store, cfg.scoped(WEB_CHAT))
        archive = memory.archive
        # Owner in authorized group with a global preferred_name.
        archive.set_preferred_name("10001", "20001", "主人,小明")
        archive.set_preferred_name("10001", "30001", "小花")
        # Local chat user row without its own preferred_name.
        archive.set_preferred_name(WEB_CHAT, WEB_OWNER, "")
        # Member from an old unbound test group must NOT leak into active directory.
        archive.set_preferred_name("99999", "40001", "旧群路人")

        directory = memory.member_directory(participants=[WEB_OWNER], query="小花今天怎么了")
        by_id = {row["user_id"]: row for row in directory}

        assert WEB_OWNER in by_id
        assert by_id[WEB_OWNER]["global_alias"] == "主人,小明"
        assert "30001" in by_id
        assert by_id["30001"]["global_alias"] == "小花"
        assert "40001" not in by_id
    finally:
        store.close()


@pytest.mark.asyncio
async def test_local_chat_recalls_owner_relationship_memory_from_qq(tmp_path):
    store, coordinator, cfg = _setup(tmp_path, owner_id="20001", group_id="10001")
    try:
        qq_memory = MemoryService(store, cfg.scoped("10001"))
        qq_memory.archive.set_preferred_name("10001", "20001", "主人")
        await coordinator.commit(lambda: qq_memory.commit(
            MemoryProposal(
                tier="secondary",
                group_id="10001",
                subject_id="20001",
                content="主人喜欢晚上喝无糖乌龙茶。",
                source_message_ids=["m1"],
            ),
            source_snapshots=[{"id": "m1", "group_id": "10001"}],
        ))

        store.save_settings(cfg, expected_revision=store.settings()[1])
        local_memory = MemoryService(store, cfg.scoped(WEB_CHAT))
        hits = await local_memory.retrieve(
            "无糖乌龙茶",
            subjects=[WEB_OWNER],
            use_model=False,
        )
        assert any("无糖乌龙茶" in item["content"] for item in hits)
    finally:
        store.close()
