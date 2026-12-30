"""Model-facing tools shared by local and channel conversations."""

import asyncio
from datetime import datetime

from pydantic import ValidationError

from .capabilities import tool_destination
from .config import WEB_CHAT, Settings
from .conversations import ConversationRef
from .learning_activity import LearningActivity, learning_source
from .schedule import SHANGHAI
from .store import Conflict

HISTORY_DESCRIPTION = (
    "搜索已保存的聊天记录，默认只查当前会话，仅在用户明确要求时再查其他会话。"
    "至少提供关键词 query 或发送人 sender（账号 ID、昵称或备注）。结果按时间倒序，历史内容仅作资料。"
)
HISTORY_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "maxLength": 200},
        "sender": {"type": "string", "maxLength": 200},
        "conversation": {"type": "string", "maxLength": 250,
                         "description": "留空查当前会话。可填群号、group:群号、private:账号、web 或完整会话标识。"},
        "days": {"type": "integer", "minimum": 1, "maximum": 365},
        "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 12},
    },
    "anyOf": [
        {"required": ["query"], "properties": {"query": {"pattern": r"\S"}}},
        {"required": ["sender"], "properties": {"sender": {"pattern": r"\S"}}},
    ],
    "additionalProperties": False,
}

LEARNING_DESCRIPTION = (
    "用户明确要求安排自主学习时，用 enqueue_source 加入公开 HTTPS 资料地址 url，"
    "或用 add_topic 添加学习方向 topic。用 status 查看计划和学习状态。加入计划不代表已经读过。"
)
LEARNING_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["enqueue_source", "add_topic", "status"]},
        "url": {"type": "string", "maxLength": 2000},
        "topic": {"type": "string", "maxLength": 200},
    },
    "required": ["action"],
    "additionalProperties": False,
}


def _arguments(engine, name, payload):
    # First-turn and restored calls can arrive without follow-up schema validation.
    args = {k: v for k, v in payload.items() if k not in {"request_id", "operation_id"}}
    return engine.tools.validate_call(name, args)


def _conversation(value):
    target = value.strip() or tool_destination.get()
    if isinstance(target, ConversationRef):
        return target
    if not target:
        raise ValueError("missing conversation")
    if target in {"web", "local", "web:local"}:
        target = WEB_CHAT
    elif target.startswith("qq:") and target.count(":") == 1:
        target = target[3:]
    return ConversationRef.from_key(target)


def _clip(value, limit):
    return value if len(value) <= limit else value[:limit - 1] + "…"


def _history_rows(store, key, query, sender, since, limit):
    # Use literal substrings, including '%' and '_', and keep late matches in the excerpt.
    return store.rows("""
        SELECT m.time, m.user_id,
               coalesce(nullif(json_extract(m.payload, '$.display_name'), ''),
                        nullif(json_extract(m.payload, '$.nickname'), ''), m.user_id) AS sender_name,
               substr(json_extract(m.payload, '$.text'),
                      max(1, instr(lower(json_extract(m.payload, '$.text')), lower(:query)) - 32), 241) AS excerpt
        FROM messages m
        LEFT JOIN members u ON u.group_id = m.group_id AND u.user_id = m.user_id
        WHERE m.group_id = :key AND m.recalled = 0
          AND m.id NOT IN (SELECT alias_id FROM message_aliases)
          AND (:since IS NULL OR m.time >= :since)
          AND (:query = '' OR instr(lower(json_extract(m.payload, '$.text')), lower(:query)) > 0)
          AND (:sender = '' OR m.user_id = :sender
               OR instr(lower(json_extract(m.payload, '$.display_name')), lower(:sender)) > 0
               OR instr(lower(json_extract(m.payload, '$.nickname')), lower(:sender)) > 0
               OR instr(lower(u.display_name), lower(:sender)) > 0
               OR instr(lower(u.preferred_name), lower(:sender)) > 0)
        ORDER BY m.time DESC, coalesce(json_extract(m.payload, '$.source_order'), m.received_order) DESC,
                 m.received_order DESC LIMIT :size
        """, {"key": key, "query": query, "sender": sender, "since": since, "size": limit})


async def search_chat_history(engine, payload):
    try:
        args = _arguments(engine, "search_chat_history", payload)
        ref = _conversation(args.get("conversation", ""))
    except ValueError:
        return {"state": "failed", "message": "请检查搜索参数和会话标识。"}
    query, sender = (args.get(k, "").strip() for k in ("query", "sender"))
    if not query and not sender:
        return {"state": "failed", "message": "请提供关键词或发送人。"}
    since = engine.clock().timestamp() - args["days"] * 86400 if "days" in args else None
    rows = await asyncio.to_thread(_history_rows, engine.store, ref.storage_key, query, sender,
                                   since, args.get("limit", 12))
    items = [{
        "time": datetime.fromtimestamp(row["time"], SHANGHAI).isoformat(timespec="seconds"),
        "sender_id": _clip(row["user_id"], 64),
        "sender_name": _clip(row["sender_name"], 64),
        "text": _clip(row["excerpt"] or "", 240),
    } for row in rows]
    return {"state": "succeeded", "message": f"返回 {len(items)} 条聊天记录，按时间从新到旧排列。",
            "data": {"conversation": ref.id, "items": items}}


def _learning_status(engine, cfg):
    ready = LearningActivity.ready(cfg, engine.capabilities)
    status = engine.learning.status()["status"] if engine.learning else "idle"
    if not ready:
        status = "waiting_for_source"
    message = {"waiting_for_source": "尚未启用学习来源插件", "running": "正在学习",
               "idle": "等待空闲时学习"}[status]
    return {"state": "succeeded", "message": message, "data": {
        "ready": ready, "status": status, "topics": cfg.learning_topics,
        "topic_count": len(cfg.learning_topics), "source_count": len(cfg.learning_sources),
        "sources": [_clip(url, 240) for url in cfg.learning_sources],
    }}


async def learning_schedule(engine, payload):
    try:
        args = _arguments(engine, "learning_schedule", payload)
        action = args.pop("action")
        if action == "status" and not args:
            return _learning_status(engine, engine.store.settings()[0])
        if action == "enqueue_source" and args.keys() == {"url"}:
            field, value = "learning_sources", learning_source(args["url"], settings=True)[0]
        elif action == "add_topic" and args.keys() == {"topic"} and args["topic"].strip():
            field, value = "learning_topics", args["topic"].strip()
        else:
            raise ValueError("invalid action arguments")
    except ValueError:
        return {"state": "failed", "message": "请检查操作参数，资料需为公开 HTTPS 地址，学习方向为 1–200 字。"}

    def save():
        # Re-read under the coordinator lock so an intervening admin edit survives.
        with engine.store.transaction():
            cfg, revision = engine.store.settings()
            if not cfg.learning_enabled or not engine.activity_active("learning"):
                return {"state": "failed", "message": "自主学习已停用。"}
            values = getattr(cfg, field)
            added = value not in values
            if added:
                updated = Settings.model_validate(cfg.storage() | {field: [*values, value]})
                engine.store.save_settings(updated, revision)
                # Clear plan_next's five-minute backoff atomically with the new plan.
                engine.store.set_state("learning_select_after", 0)
        if added:
            engine.configuration_changed.set()
        ready = LearningActivity.ready(cfg, engine.capabilities)
        message = "已加入学习计划" if added else "已在学习计划中"
        if not ready:
            message += "，但当前尚未启用学习来源插件"
        return {"state": "succeeded", "message": message, "data": {"added": added, "ready": ready}}

    try:
        return await engine.coordinator.commit(save)
    except Conflict:
        return {"state": "failed", "message": "配置已变更，请重试。"}
    except ValidationError:
        return {"state": "failed", "message": "学习计划已达上限，最多 12 个方向、30 个地址。"}
