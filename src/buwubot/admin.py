"""Same-origin, local administration endpoints; all formal mutations use Coordinator."""

import asyncio
import base64
import binascii
import hashlib
import json
import time
import uuid
import zipfile
from copy import copy
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .affect import EMOTIONS, AffectProfile, EmotionScores
from .config import WEB_CHAT, WEB_OWNER, Settings
from .consolidation import MemoryConsolidation
from .conversations import ConversationRef
from .coordinator import WorkPaused
from .media_capabilities import (
    VISION,
    sticker_limits,
    stickers_available,
    tts_available,
    tts_config,
    vision_available,
)
from .memory import KNOWLEDGE_SCOPE, MemoryProposal, core_scope
from .memory_dynamics import DynamicsPolicy
from .memory_maintenance import MaintenancePlan, MemoryMaintenance
from .memory_migration import MemoryMigration
from .models import ModelClient, ModelUnavailable
from .plugin_catalog import DependencyConflict
from .sticker_classification import classify
from .stickers import LOCAL_STICKER_ACCOUNT, StickerService
from .store import Conflict
from .voice_tts import TTSLocalOnly, TTSServiceError, TTSUnavailable, synthesize_with_mood
from .web_chat import chat_history, chat_voice_text


class ChatInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=6000)


class VoicePreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="你好呀，语音试听正常。", max_length=200)


class ConfigPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    changes: dict
    confirm_evictions: bool = False
    eviction_preview: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class MemberPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    preferred_name: str = Field(max_length=64, pattern=r"^[^\x00-\x1f\x7f]*$")
    group_id: str | None = Field(default=None, min_length=1)


class CoreEntry(BaseModel):
    model_config = ConfigDict(extra='forbid')
    content: str = Field(min_length=1,max_length=6000)
    tags: list[str] = Field(default_factory=list,max_length=20)


class CoreUnify(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    expected_core_versions: dict[str,int]
    persona: str = Field(min_length=1,max_length=6000)
    items: list[CoreEntry] = Field(min_length=1,max_length=100)


class SkillEnabled(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    enabled: bool


class PersonaCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")
    name: str = Field(min_length=1, max_length=40)
    persona: str = Field(min_length=1, max_length=6000)
    aliases: list[str] = Field(default_factory=list, max_length=20)


class PersonaSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    persona_revision: int = Field(ge=1)


class LearningAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(max_length=2000)
    part: int = Field(default=1, ge=1, le=10000)


class MemoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=6000)
    feeling_strength: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    feeling_valence: float | None = Field(default=None,ge=-1,le=1,allow_inf_nan=False,strict=True)
    feeling_emotions: EmotionScores | None = None
    feeling_arousal: float | None = Field(default=None,ge=0,le=1,allow_inf_nan=False,strict=True)
    significance: float | None = Field(default=None,ge=0,le=1,allow_inf_nan=False,strict=True)
    tier: str | None = Field(default=None, pattern=r"^(core|feeling|important|secondary|long_term|recent)$")
    tags: list[str] | None = None


class MoodPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    operation_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')
    reset: bool = False
    valence: float | None = Field(default=None,ge=-1,le=1,allow_inf_nan=False,strict=True)
    intensity: float | None = Field(default=None,ge=0,le=1,allow_inf_nan=False,strict=True)
    emotions: EmotionScores | None = None
    arousal: float | None = Field(default=None,ge=0,le=1,allow_inf_nan=False,strict=True)


class TeachingRecheck(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    memory_ids: list[str] = Field(min_length=1,max_length=24)


class MaintenanceApply(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm: Literal[True]


class MigrationPreview(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision: int = Field(ge=1)


class MigrationApply(BaseModel):
    model_config=ConfigDict(extra='forbid')
    token: str = Field(pattern=r'^[a-f0-9]{32}$')
    confirm: Literal[True]


class MemoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    config_revision: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=6000)
    subject_id: str = Field(default="", max_length=200)
    feeling_strength: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    feeling_valence: float | None = Field(default=None,ge=-1,le=1,allow_inf_nan=False,strict=True)
    feeling_emotions: EmotionScores | None = None
    feeling_arousal: float | None = Field(default=None,ge=0,le=1,allow_inf_nan=False,strict=True)
    significance: float | None = Field(default=None,ge=0,le=1,allow_inf_nan=False,strict=True)
    role_memory: bool = True
    tier: str = Field(default="important", pattern=r"^(core|feeling|important|secondary|long_term|recent)$")
    tags: list[str] = Field(default_factory=list, max_length=20)


class StickerPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    category: str = Field(min_length=1, max_length=30)
    meaning: str = Field(min_length=1, max_length=1000)
    tags: list[str] = Field(default_factory=list, max_length=20)


class StickerImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(default="", max_length=255)
    content_base64: str = Field(min_length=1, max_length=28_000_000)


class StickerCollectionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    collection: Literal["auto", "curated"]


def all_scopes(state, *, include_public=False):
    cfg, _ = state.store.settings()
    keys = list(cfg.chat_keys)
    if include_public:
        keys.append(KNOWLEDGE_SCOPE)
    return list(dict.fromkeys(keys))


def scope_key(state, conversation_id=None, *, allow_public=False, allow_core=False):
    cfg, _ = state.store.settings()
    if conversation_id == "all":
        conversation_id = None
    key = conversation_id or next(iter(cfg.conversation_keys), WEB_CHAT)
    if allow_public and key == KNOWLEDGE_SCOPE:
        return key
    if allow_core and key == core_scope(cfg.persona_id):
        return key
    try:
        return ConversationRef.from_key(key).storage_key
    except ValueError:
        raise HTTPException(422, "会话标识格式无效") from None


STICKER_ACCOUNT_REQUIRED = "尚未确认 QQ 账号，请登录后重试"


def configure_stickers(state, stickers: StickerService, cfg: Settings, *, changing_qq=False):
    # Config previews run before apply_settings updates the plugin catalog.
    plugins = state.activity_plugins
    enabled = plugins.is_installed("qq") if changing_qq else plugins.is_enabled("qq")
    bot = state.bot
    runtime = getattr(bot, "settings", None)
    discovered = (runtime.self_id if runtime and runtime.qq_enabled
                  and not getattr(bot, "_configured_self_id", "") else "")
    stickers.configure(cfg, qq_plugin_enabled=enabled, discovered_id=discovered)


def scoped_services(state, conversation_id=None, *, allow_public=False, allow_core=False):
    cfg, _ = state.store.settings()
    key = scope_key(state, conversation_id, allow_public=allow_public, allow_core=allow_core)
    cfg = cfg.model_copy(update={"group_id": key})
    memory, stickers = copy(state.memory), copy(state.stickers)
    memory.settings = cfg.model_copy(update={"self_id": cfg.bot_identity(key)})
    configure_stickers(state, stickers, cfg)
    return memory, stickers


def confirm_sticker_evictions(selected, body, **limits):
    evictions = selected.eviction_ids(**limits)
    if not evictions:
        return
    preview = hashlib.sha256(json.dumps([selected.account_id, sorted(evictions)]).encode()).hexdigest()
    if not body.confirm_evictions or body.eviction_preview != preview:
        raise HTTPException(409, detail={"eviction_count": len(evictions),
            "eviction_preview": preview, "message": "收藏淘汰清单需确认；若已变化请重新保存确认"})


def register_admin(app: FastAPI):
    async def skill_change(state,operation):
        try:
            return await state.coordinator.commit(operation)
        except DependencyConflict:
            raise
        except Conflict:
            raise HTTPException(409,'插件已安装或设置已更新，请刷新后核对') from None
        except KeyError:
            raise HTTPException(404,'插件不存在') from None
        except (ValueError,zipfile.BadZipFile):
            raise HTTPException(422,'插件包或设置无效，请核对清单、文件和参数') from None
        except OSError:
            raise HTTPException(503,'插件文件暂时无法访问，请稍后再试') from None

    @app.get("/api/chat/messages")
    def get_chat(request: Request, limit: int = Query(80, ge=1, le=200)):
        state = request.app.state
        # Read receipts and outstanding jobs from the same snapshot.
        with state.store.transaction():
            enabled = bool(tts_available(state.tools.capabilities))
            items = chat_history(state.store, limit, voice_enabled=enabled)
        return {"items": items, "can_send": bool(state.bot and state.bot.local_chat_allowed())}

    @app.post("/api/chat/messages", status_code=202)
    async def submit_chat(request: Request, body: ChatInput):
        state = request.app.state

        def submit():
            bot = state.bot
            if bot is None or not bot.local_chat_allowed():
                raise HTTPException(409, "请先配置人格和模型、启用运行，并确认当前允许聊天。")
            with state.store.transaction():
                message = bot.submit_local(body.text)
            return {"id": message.id, "time": message.time, "status": "pending"}

        try:
            return await state.coordinator.commit(submit)
        except WorkPaused as exc:
            raise HTTPException(409, str(exc)) from None

    def voice_config(state):
        config = tts_config(state.tools.capabilities)
        if config is None:
            raise HTTPException(404, '请先安装并启用语音合成插件。')
        return config

    async def voice_response(state, text, config):
        try:
            result = await synthesize_with_mood(state.voice_tts, text, config, state.memory)
        except TTSServiceError as exc:
            raise HTTPException(502, str(exc)) from None
        except TTSUnavailable as exc:
            raise HTTPException(400, str(exc)) from None
        except Exception:  # noqa: BLE001
            raise HTTPException(502, '语音合成失败，请稍后重试。') from None
        return Response(content=result.audio, media_type=result.mime_type)

    @app.post('/api/chat/messages/{message_id}/voice')
    async def chat_voice(request: Request, message_id: str):
        state = request.app.state
        config = voice_config(state)
        text = chat_voice_text(state.store, message_id)
        if text is None:
            raise HTTPException(404, '仅可播放本地聊天中已发送的助手回复。')
        if not text:
            raise HTTPException(400, '这条回复没有可朗读的文字。')
        return await voice_response(state, text, config)

    @app.post('/api/voice/preview')
    async def preview_voice(request: Request, body: VoicePreview | None = None):
        state = request.app.state
        payload = body if body is not None else VoicePreview()
        return await voice_response(state, payload.text, voice_config(state))

    @app.post('/api/voice/unload')
    async def unload_voice(request: Request):
        state = request.app.state
        config = tts_config(state.tools.capabilities)
        if config is None:
            raise HTTPException(404, '请先安装并启用语音合成插件。')
        try:
            await state.voice_tts.unload(config['tts_base_url'])
        except TTSLocalOnly as exc:
            raise HTTPException(403, str(exc)) from None
        except TTSServiceError as exc:
            raise HTTPException(502, str(exc)) from None
        except TTSUnavailable as exc:
            raise HTTPException(400, str(exc)) from None
        return {'message': '本机语音服务已接受释放显存请求。'}

    @app.get('/api/skill-plugins')
    async def skill_plugins(request: Request):
        return {'items':request.app.state.skill_plugins.list()}

    @app.post('/api/skill-plugins/install')
    async def install_skill(request: Request):
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > 8 * 1024 * 1024:
                raise HTTPException(413,'插件包不能超过 8 MiB')
            content.extend(chunk)
        state = request.app.state
        return await skill_change(state,lambda:state.skill_plugins.install(bytes(content)))

    @app.patch('/api/skill-plugins/{pid}/settings')
    async def skill_settings(pid: str, body: ConfigPatch, request: Request):
        state = request.app.state

        def apply_limits(config):
            selected = copy(state.stickers)
            cfg, _ = state.store.settings()
            configure_stickers(state, selected, cfg)
            limits = sticker_limits(cfg, config)
            args = {"total": limits['sticker_total'], "per_category": limits['sticker_per_category']}
            confirm_sticker_evictions(selected, body, **args)
            selected.enforce_limits(**args)

        return await skill_change(state, lambda: state.skill_plugins.configure(
            pid, body.changes, expected_revision=body.revision, apply_sticker_limits=apply_limits))

    @app.patch('/api/skill-plugins/{pid}/enabled')
    async def skill_enabled(pid: str,body: SkillEnabled,request: Request):
        state = request.app.state
        return await skill_change(state,lambda:state.skill_plugins.set_enabled(pid,body.enabled,
                                  expected_revision=body.revision))

    @app.delete('/api/skill-plugins/{pid}')
    async def uninstall_skill(pid: str,request: Request,revision: int = Query(ge=1)):
        state = request.app.state
        await skill_change(state,lambda:state.skill_plugins.uninstall(pid,expected_revision=revision))
        return {'removed':True}

    @app.get('/api/activity-plugins')
    async def activity_plugins(request: Request):
        state = request.app.state
        cfg, _ = state.store.settings()
        registry = (state.bot or state.coordinator).channels
        installed = state.activity_plugins.installed_map()
        items = [item for item in registry.manifests(cfg, installed=installed) if item['installed']]
        return {'items': items}

    @app.post('/api/activity-plugins/install')
    async def install_activity(request: Request):
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > 8 * 1024 * 1024:
                raise HTTPException(413, '插件包不能超过 8 MiB')
            content.extend(chunk)
        state = request.app.state
        registry = (state.bot or state.coordinator).channels
        installed = await skill_change(state, lambda: state.activity_plugins.install(
            bytes(content), known_channels=registry.activity_names))
        if state.bot:
            state.bot.configuration_changed.set()
        return installed

    @app.patch('/api/activity-plugins/{pid}/enabled')
    async def activity_enabled(pid: str, body: SkillEnabled, request: Request):
        state = request.app.state

        def toggle():
            item = state.activity_plugins.set_enabled(pid, body.enabled, expected_revision=body.revision)
            cfg, _ = state.store.settings()
            state.memory.settings = state.coordinator.settings = cfg
            configure_stickers(state, state.stickers, cfg)
            registry = (state.bot or state.coordinator).channels
            return next(p for p in registry.manifests(cfg, installed=state.activity_plugins.installed_map())
                        if p['installed'] and p['id'] == item['id'])

        result = await skill_change(state, toggle)
        if state.bot:
            state.bot.configuration_changed.set()
        return result

    @app.delete('/api/activity-plugins/{pid}')
    async def uninstall_activity(pid: str, request: Request, revision: int = Query(ge=1)):
        state = request.app.state

        def uninstall():
            state.activity_plugins.uninstall(pid, expected_revision=revision)
            configure_stickers(state, state.stickers, state.store.settings()[0])

        await skill_change(state, uninstall)
        if state.bot:
            state.bot.configuration_changed.set()
        return {'removed': True}

    @app.get("/api/plugins")
    async def plugins(request: Request):
        state = request.app.state
        cfg, _ = state.store.settings()
        registry = (state.bot or state.coordinator).channels
        installed = state.activity_plugins.installed_map() if getattr(state, 'activity_plugins', None) else None
        return {"items": [*registry.manifests(cfg, installed=installed), *state.skill_plugins.list()],
                "available_tools": state.tools.definitions()}

    @app.patch("/api/plugins/{plugin_id}/settings")
    async def plugin_settings(plugin_id: str, request: Request, body: ConfigPatch):
        state = request.app.state
        registry = (state.bot or state.coordinator).channels
        plugin_id = state.activity_plugins.resolve_channel(plugin_id)
        if (plugin_id not in registry.activity_names or
                plugin_id in registry.background and not state.activity_plugins.is_installed(plugin_id)):
            raise HTTPException(404, "活动范围插件不存在")
        if not set(body.changes) <= registry.configuration_fields(plugin_id):
            raise HTTPException(422, "只能修改此活动范围声明的设置，不能修改本体设置")
        return await patch_config(request, body)

    async def learning_service(state):
        if not state.activity_plugins.is_active("learning"):
            raise HTTPException(409, "请先安装并启用自主学习活动插件")
        if state.bot:
            try:
                async with asyncio.timeout(5):
                    await state.bot._wait_for_configuration()
            except TimeoutError:
                raise HTTPException(503, "学习配置正在应用，请稍后重试") from None
            if state.bot.learning and state.activity_plugins.is_active("learning"):
                return state.bot.learning
        raise HTTPException(503, "学习服务尚未启动")

    @app.get("/api/learning")
    async def learning_status(request: Request):
        state = request.app.state
        if not state.bot or not state.activity_plugins.is_active("learning"):
            return {"active": False, "items": [], "notes": [], "recommendations": [],
                    "active_item": None, "status": "inactive"}
        service = await learning_service(state)
        return service.listing() | service.status()

    @app.post("/api/learning")
    async def learning_add(request: Request, body: LearningAdd):
        state = request.app.state
        service = await learning_service(state)
        def add():
            try:
                return service.get(service.enqueue(body.url, body.part))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
        return await state.coordinator.commit(add)

    @app.post("/api/learning/{item_id}/{action}")
    async def learning_control(item_id: str, action: str, request: Request):
        state = request.app.state
        service = await learning_service(state)
        def change():
            try:
                return service.control(item_id, action)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
        return await state.coordinator.commit(change)

    @app.exception_handler(Conflict)
    async def conflict_handler(request, exc):
        return JSONResponse({"detail": exc.detail if isinstance(exc, DependencyConflict) else str(exc)},
                            status_code=409)

    @app.get("/api/config")
    def config(request: Request):
        settings, revision = request.app.state.store.settings()
        version=request.app.state.memory.schema_version()
        public=settings.public()
        public['memory_policies']=settings.memory_policies.for_schema(version)
        return {"revision": revision, "settings": public,'memory_schema_version':version,
                'memory_dynamics_defaults':asdict(DynamicsPolicy())}

    @app.get('/api/mood')
    def mood(request: Request):
        state=request.app.state
        memory=copy(state.memory)
        memory.settings,revision=state.store.settings()
        now=time.time()
        return memory.mood.view(now=now)|{'config_revision':revision,'changes':memory.mood.changes(now=now),
                                         'emotion_labels':EMOTIONS}

    @app.post('/api/mood')
    async def update_mood(request: Request,body: MoodPatch):
        state=request.app.state
        def update():
            memory=copy(state.memory)
            memory.settings,revision=state.store.settings()
            if revision!=body.revision:raise Conflict('配置已更新，请刷新后调整心情')
            if (body.reset and (body.valence is not None or body.intensity is not None or body.emotions is not None or body.arousal is not None)
                    or not body.reset and (body.valence is None or body.intensity is None)):
                raise HTTPException(422,'调整需填写方向和强度，重置不携带分数')
            if not body.reset:
                try:AffectProfile(emotions=body.emotions or {},arousal=body.arousal).within(body.intensity)
                except ValueError:raise HTTPException(422,'具体情绪分量不能超过整体感受强度') from None
            key='mood-command:'+memory.settings.persona_id+':'+body.operation_id
            command=body.model_dump(exclude={'revision'}|({'emotions'} if body.emotions is None else set())|
                                    ({'arousal'} if body.arousal is None else set()))
            existing=state.store.get_state(key)
            if existing is not None and existing!=command:raise Conflict('同一操作编号的内容已变化')
            if existing is None:
                with state.store.transaction():
                    now=time.time()
                    memory.mood.reset(now=now)
                    if not body.reset:memory.mood.adjust(valence=body.valence,intensity=body.intensity,
                        emotions=body.emotions,arousal=body.arousal,
                        operation_id='admin:'+body.operation_id,now=now)
                    state.store.set_state(key,command)
                    state.store.event('memory','管理页面重置心情' if body.reset else '管理页面调整心情',
                                      {'persona_id':memory.settings.persona_id})
            return memory.mood.view(now=time.time())|{'config_revision':revision}
        return await state.coordinator.commit(update)

    @app.patch("/api/config")
    async def patch_config(request: Request, body: ConfigPatch):
        state = request.app.state
        if "persona_id" in body.changes:
            raise HTTPException(422, "请通过人格切换入口选择已有角色")
        current, _ = state.store.settings()
        try:
            updated = Settings.model_validate(current.storage() | body.changes)
        except ValidationError as exc:
            raise HTTPException(422, detail=exc.errors(include_input=False, include_context=False)) from None
        def save():
            selected = copy(state.stickers)
            configure_stickers(state, selected, updated, changing_qq="qq_enabled" in body.changes)
            manage_library = stickers_available(state.tools.capabilities)
            with state.store.transaction() as db:
                if manage_library:
                    confirm_sticker_evictions(selected, body)
                revision = state.store.save_settings(updated, body.revision)
                state.plugin_catalog.apply_settings(db, updated, body.changes)
                if current.memory_policies!=updated.memory_policies:
                    state.memory.lifecycle.reconfigure(updated.memory_policies,now=time.time())
                    state.memory.feelings.reconfigure(updated.memory_policies.feeling,now=time.time())
                if current.mood_half_life_minutes!=updated.mood_half_life_minutes:
                    state.memory.mood.reconfigure(updated.mood_half_life_minutes,now=time.time())
                if manage_library:
                    selected.enforce_limits()
                model_fields={'workbuddy_url','workbuddy_key','primary_model','auxiliary_model','reviewer_model'}
                if any(getattr(current,key)!=getattr(updated,key) for key in set(body.changes) & model_fields):
                    db.execute("UPDATE jobs SET state='pending',next_attempt=0 WHERE state='needs_attention' "
                               "AND (last_error LIKE 'gateway HTTP %' OR last_error IN (?,?,?))",
                               ('模型认证或配置需要修复', '审核模型未配置', 'no independent reviewer configured'))
                state.store.event("config", "管理页面更新配置", {"fields": list(body.changes)})
            state.plugin_catalog.refresh()
            state.memory.settings = updated
            configure_stickers(state, state.stickers, updated)
            state.coordinator.settings = updated
            return revision

        revision = await state.coordinator.commit(save)
        if state.bot:
            state.bot.configuration_changed.set()
        version=state.memory.schema_version()
        public=updated.public();public['memory_policies']=updated.memory_policies.for_schema(version)
        return {"revision": revision, "settings": public,'memory_schema_version':version,
                'memory_dynamics_defaults':asdict(DynamicsPolicy())}

    @app.get("/api/personas")
    def personas(request: Request):
        store = request.app.state.store
        cfg, _ = store.settings()
        return {"items": store.personas(), "active_id": cfg.persona_id}

    @app.post('/api/persona-core/unify')
    async def unify_core(body: CoreUnify,request: Request):
        state=request.app.state
        def apply():
            with state.store.transaction():
                cfg,revision=state.store.settings()
                scope=core_scope(cfg.persona_id)
                current=state.store.rows("SELECT id,revision FROM memories WHERE group_id=? "
                    "AND persona_id=? AND tier='core' AND deleted=0",(scope,cfg.persona_id))
                if revision!=body.revision or {r['id']:r['revision'] for r in current}!=body.expected_core_versions:
                    raise Conflict('人格或核心记忆已变化，请重新核对')
                contents=[entry.content.strip() for entry in body.items]
                if (any(not content for content in contents) or len(set(contents))!=len(contents)
                        or sum(map(len,contents))>12000
                        or any(tag.startswith('persona_growth:') for item in body.items for tag in item.tags)):
                    raise HTTPException(422,'核心条目为空、重复、过长或包含保留标记')
                memory=copy(state.memory);memory.settings=cfg
                for row in current:
                    memory.delete(row['id'],expected_revision=row['revision'])
                for entry,content in zip(body.items,contents):
                    source='manual:'+uuid.uuid4().hex
                    memory.commit(MemoryProposal(group_id=scope,persona_id=cfg.persona_id,
                        tier='core',content=content,tags=entry.tags,source_message_ids=[source],
                        snapshot_epoch=memory.epoch(),origin_model='admin'),reviewed=True,manual=True,
                        source_snapshots=[{'id':source,'group_id':scope}])
                updated=cfg.model_copy(update={'persona':body.persona})
                saved=state.store.save_settings(updated,revision)
                state.store.event('persona','统合固定人设与可成长核心记忆',{'items':len(contents)})
            state.memory.settings=state.coordinator.settings=updated
            configure_stickers(state, state.stickers, updated)
            return {'revision':saved,'core_count':len(contents)}
        result=await state.coordinator.commit(apply)
        if state.bot:
            state.bot.configuration_changed.set()
        return result

    @app.post("/api/personas")
    async def create_persona(request: Request, body: PersonaCreate):
        try:
            checked = Settings(persona=body.persona, aliases=body.aliases)
        except ValidationError:
            raise HTTPException(422, "称呼格式无效") from None
        return await request.app.state.coordinator.commit(lambda: request.app.state.store.create_persona(
            body.id, body.name.strip(), checked.persona, checked.aliases))

    @app.post("/api/personas/{pid}/switch")
    async def switch_persona(pid: str, request: Request, body: PersonaSwitch):
        state = request.app.state
        def switch():
            with state.store.transaction():
                cfg, revision = state.store.switch_persona(pid, body.revision, body.persona_revision)
                state.store.event("persona", "切换全局当前人格", {"persona_id": pid})
            state.coordinator.settings = cfg
            state.memory.settings = cfg
            configure_stickers(state, state.stickers, cfg)
            return cfg, revision
        cfg, revision = await state.coordinator.commit(switch)
        if state.bot:
            state.bot.configuration_changed.set()
        return {"settings": cfg.public(), "revision": revision}

    @app.put("/api/embedding/settings")
    async def embedding_settings(request: Request, body: ConfigPatch):
        permitted = {"embedding_provider", "local_embedding_model", "embedding_url", "embedding_model",
                     "embedding_key", "embedding_dimensions", "embedding_download_allowed",
                     "local_threads", "local_batch_size"}
        if not set(body.changes) <= permitted:
            raise HTTPException(422, "只能在此修改语义检索相关设置")
        return await patch_config(request, body)

    @app.post("/api/embedding/reindex")
    async def reindex(request: Request):
        state = request.app.state
        if not state.bot or not state.bot.index or state.bot.settings.embedding_provider=="none":
            raise HTTPException(409, "请先配置并开启语义检索")

        def clear_progress():
            state.store.set_state("index_rebuild:"+state.bot.index.fingerprint,True)

        await state.coordinator.commit(clear_progress)
        state.bot.configuration_changed.set()
        return {"state": "queued"}

    @app.post("/api/jobs/{jid}/retry")
    async def retry_job(jid: str, request: Request):
        state = request.app.state

        def retry():
            job = state.coordinator.queue.get(jid)
            if not job:
                raise HTTPException(404, "任务不存在")
            if job["state"] not in {"needs_attention", "retry_wait"}:
                raise Conflict("只能重试等待恢复或需要检查的任务")
            state.coordinator.queue.retry(jid)
            state.store.event("job", "管理页面请求重试任务", {"job_id": jid})

        await state.coordinator.commit(retry)
        if state.bot and state.bot.models:
            state.bot.models.reset()
        return {"state": "pending"}

    @app.post("/api/jobs/retry-all")
    async def retry_all_jobs(request: Request):
        state = request.app.state

        def retry():
            with state.store.transaction() as db:
                jobs = db.execute("SELECT id FROM jobs WHERE state='retry_wait'").fetchall()
                count = sum(state.coordinator.queue.retry(job["id"]) for job in jobs)
                if count:
                    state.store.event("job", "管理页面请求批量重试任务", {"count": count})
                return count

        count = await state.coordinator.commit(retry)
        if count and state.bot and state.bot.models:
            state.bot.models.reset()
        return {"requeued": count}

    @app.get('/api/jobs/summary')
    def job_retry_summary(request: Request):
        rows = request.app.state.store.rows("""
            WITH failures AS (
                SELECT kind, state, coalesce(CASE WHEN state='retry_wait'
                    AND last_error<>'模型服务等待恢复探测' THEN last_error END,
                    json_extract(payload,'$.last_failure'),last_error,
                    json_extract(payload,'$.review_feedback.reason'),'') AS reason
                FROM jobs
                WHERE state IN ('retry_wait','needs_attention','failed_review')
            ), categories AS (
                SELECT state, CASE
                    WHEN reason LIKE '%额度或余额不足%' THEN '积分或额度不足'
                    WHEN reason LIKE '%上游繁忙%' THEN '上游繁忙'
                    WHEN reason LIKE 'QQ 图片下载暂不可用%' THEN 'QQ 图片下载'
                    WHEN kind IN ('image','forward-images') AND
                        (reason LIKE '依赖 HTTP 502%' OR reason LIKE '依赖暂不可用 (ConnectError)%') THEN 'QQ 图片下载'
                    WHEN reason LIKE '%PoolTimeout%' THEN '连接池超时'
                    WHEN reason LIKE '%图片%' AND reason LIKE '%HTTP%' THEN 'QQ 图片下载'
                    WHEN reason LIKE '%认证或配置%' OR reason LIKE 'gateway HTTP 401%'
                         OR reason LIKE 'gateway HTTP 403%' OR reason LIKE 'gateway HTTP 404%' THEN '网关认证或配置'
                    WHEN reason LIKE '%gateway%' AND (reason LIKE '%stream%' OR reason LIKE '%transport%'
                         OR reason LIKE '%envelope%'
                         OR reason LIKE '%deadline%' OR reason LIKE '%HTTP 5%' OR reason LIKE '%HTTP 408%'
                         OR reason LIKE '%HTTP 429%') THEN '网关中断、限流或上游故障'
                    WHEN reason='模型服务等待恢复探测' THEN '网关等待恢复探测'
                    WHEN reason LIKE '%model response%' OR reason LIKE '%token limit%'
                         OR reason LIKE '%格式%' OR reason LIKE '%模型输出%' THEN '模型输出或格式校验'
                    WHEN reason LIKE '%审核%' OR reason LIKE '%证据%' THEN '内容审核'
                    ELSE '其他或待诊断' END AS category
                FROM failures
            )
            SELECT category, sum(state='retry_wait') AS retrying,
                sum(state IN ('needs_attention','failed_review')) AS stopped
            FROM categories GROUP BY category ORDER BY count(*) DESC, category
        """)
        return {'items':[dict(row) for row in rows]}

    @app.post('/api/memory-maintenance/preview')
    async def preview_maintenance(body: MaintenancePlan, request: Request):
        try:
            return MemoryMaintenance(request.app.state.memory).preview(body.model_dump())
        except Conflict:
            raise
        except ValueError:
            raise HTTPException(422,'维护计划格式无效或没有实际变更') from None

    @app.post('/api/memory-maintenance/review')
    async def review_maintenance(body: MaintenancePlan, request: Request):
        state=request.app.state
        service=MemoryMaintenance(state.memory)
        cfg,revision=state.store.settings()
        def allowed():
            current,current_revision=state.store.settings()
            return not current.runtime_enabled and current_revision==revision
        # An explicit management review may use AI while normal bot activity stays paused.
        models=ModelClient(cfg,allowed=allowed)
        try:
            return await service.review(body.model_dump(),models,state.coordinator)
        except Conflict:
            raise
        except ModelUnavailable:
            raise HTTPException(503,'独立审核暂不可用，维护计划已保留，尚未修改记忆') from None
        except ValueError:
            raise HTTPException(422,'审核未完整覆盖计划或返回格式无效，尚未修改记忆') from None
        finally:
            await models.close()

    @app.get('/api/memory-maintenance/{token}')
    def get_maintenance(token: str, request: Request):
        try:
            result=MemoryMaintenance(request.app.state.memory).get(token)
        except ValueError:
            raise HTTPException(422,'维护计划编号无效') from None
        if not result:
            raise HTTPException(404,'维护计划不存在')
        return result

    @app.post('/api/memory-maintenance/apply')
    async def apply_maintenance(body: MaintenanceApply, request: Request):
        state=request.app.state
        try:
            return await state.coordinator.commit(lambda:MemoryMaintenance(state.memory).apply(body.token))
        except Conflict:
            raise
        except ValueError:
            raise HTTPException(422,'维护计划无法应用，未提交本批变更') from None

    @app.post('/api/memory-migration/preview')
    async def preview_memory_migration(body: MigrationPreview,request: Request):
        state=request.app.state
        def prepare():
            if state.store.settings()[1]!=body.revision:
                raise Conflict('配置已变化，请刷新后重新预览')
            return MemoryMigration(state.memory).preview(now=time.time())
        return await state.coordinator.commit(prepare)

    @app.post('/api/memory-migration/apply')
    async def apply_memory_migration(body: MigrationApply,request: Request):
        state=request.app.state
        return await state.coordinator.commit(lambda:MemoryMigration(state.memory).apply(body.token))

    @app.post('/api/memory-teaching/recheck')
    async def recheck_teaching(body: TeachingRecheck,request: Request,conversation_id: str | None = None):
        state=request.app.state
        def enqueue():
            _cfg,revision=state.store.settings()
            if revision!=body.revision:
                raise Conflict('配置已更新，请刷新后再重查教导')
            memory,_=scoped_services(state,scope_key(state,conversation_id))
            return MemoryConsolidation(memory).enqueue_teaching(state.coordinator.queue,body.memory_ids,
                mutation_since=state.store.get_state('memory_consolidation_mutation_since',0))
        try:
            jid=await state.coordinator.commit(enqueue)
            return {'state':'queued' if jid else 'no_change','job_id':jid}
        except Conflict:
            raise
        except ValueError:
            raise HTTPException(422,'只能重查当前会话中有主号原消息依据、未受人工保护的近期教导') from None

    @app.get("/api/memories")
    def memories(request: Request, query: str = "", tier: str | None = None,
                 subject: str | None = None, offset: int = Query(0, ge=0),
                 limit: int = Query(50, ge=1, le=200), conversation_id: str | None = None):
        state = request.app.state
        settings, revision = state.store.settings()
        is_all = conversation_id == "all" and tier != "core"
        scopes = all_scopes(state, include_public=True) if is_all else [
            core_scope(settings.persona_id) if tier == 'core' else
            scope_key(state, conversation_id, allow_public=True)
        ]
        if tier in {'context', 'recent_batches'}:
            target_scopes = all_scopes(state) if is_all else scopes
            keyword = query.casefold()
            items = []
            for scope in target_scopes:
                if not scope:
                    continue
                memory, _ = scoped_services(state, scope, allow_public=True)
                if tier == 'context':
                    items.extend({**{key: entry.get(key) for key in
                                     ('id', 'user_id', 'display_name', 'time', 'role', 'text', 'recalled')},
                                  'group_id': scope, 'tier': tier, 'read_only': True}
                                 for entry in memory.archive.context(memory.settings)
                                 if (not keyword or keyword in entry.get('text', '').casefold())
                                 and (not subject or entry['user_id'] == subject))
                else:
                    items.extend(item | {'group_id': scope, 'tier': tier} for item in memory.context_memory()
                                 if (not keyword or keyword in json.dumps(item, ensure_ascii=False).casefold())
                                 and (not subject or any(m['user_id'] == subject for m in item['messages'])))
            items.sort(key=lambda x: x.get('time') or x.get('created_at') or 0, reverse=True)
            return {'items':items[offset:offset + limit], 'total':len(items),
                    'core':settings.persona, 'config_revision':revision}
        services = {}

        def for_scope(scope):
            if scope not in services:
                # The query already restricted rows to this request's scopes.
                memory = copy(state.memory)
                memory.settings = settings.model_copy(update={
                    "group_id": scope, "self_id": settings.bot_identity(scope)})
                services[scope] = memory, MemoryConsolidation(memory)
            return services[scope]

        def view(item):
            memory, consolidation = for_scope(item["group_id"])
            reading=memory.with_reading_policy(item)
            return (reading | memory.lifecycle.observation(item,reading,memory.settings.memory_policies)
                    | {'relations': consolidation.relations(item['id'])}
                    | memory.lifecycle.lineage(memory, item))
        if query:
            scopes = [scope for scope in scopes if scope]
        if not scopes:
            return {"items": [], "total": 0, "core": settings.persona, "config_revision": revision}
        placeholders = ",".join("?" for _ in scopes)
        where, args = f"group_id IN ({placeholders}) AND deleted=0", [*scopes, settings.persona_id]
        if query:
            matches, terms = state.memory.text_filter(query)
            where += f" AND (persona_id IS NULL OR persona_id=?) AND ({matches})"
            args.extend(terms)
        else:
            where += " AND (tier!='feeling' OR persona_id=?)"
        for field, value in (("tier", tier), ("subject_id", subject)):
            if value:
                where += f" AND {field}=?"
                args.append(value)
        with state.store.transaction():
            rows = state.store.rows(f"SELECT * FROM memories WHERE {where} ORDER BY updated_at DESC, id "
                                    "LIMIT ? OFFSET ?", [*args, limit, offset])
            count = state.store.rows(f"SELECT count(*) n FROM memories WHERE {where}", args)[0]["n"]
        return {"items": [view(state.memory.decode(row)) for row in rows], "total": count,
                "core": settings.persona, "config_revision": revision}

    @app.post("/api/memories")
    async def create_memory(body: MemoryCreate, request: Request, conversation_id: str | None = None):
        state = request.app.state
        def create():
            cfg, revision = state.store.settings()
            if revision != body.config_revision:
                raise Conflict("配置已更新，请刷新页面后再新增记忆")
            selected = core_scope(cfg.persona_id) if body.tier == 'core' else scope_key(state, conversation_id)
            if body.tier == 'core' and (not body.role_memory or body.subject_id):
                raise HTTPException(422, "核心记忆属于当前角色，不关联某个聊天人物")
            if body.tier != 'core' and not cfg.allows_conversation(selected):
                raise HTTPException(422, "只能向已授权的聊天会话新增记忆")
            memory, _ = scoped_services(state, selected, allow_core=True)
            source = "manual:" + uuid.uuid4().hex
            proposal = MemoryProposal(group_id=selected, subject_id=body.subject_id,
                persona_id=cfg.persona_id if body.role_memory else None,
                content=body.content, tier=body.tier, tags=body.tags, confidence=1, feeling_strength=body.feeling_strength,
                memory_schema_version=memory.schema_version(),
                significance=body.significance,feeling_valence=body.feeling_valence,
                feeling_emotions=body.feeling_emotions,feeling_arousal=body.feeling_arousal,
                source_message_ids=[source], origin_model="admin", snapshot_epoch=memory.epoch())
            mid = memory.commit(proposal, reviewed=True, manual=True,
                source_snapshots=[{"id":source,"group_id":selected,"origin":"admin"}])
            state.store.event("memory", "人工新增记忆", {"memory_id":mid,"origin":"admin"})
            return memory.get(mid)
        try:
            return await state.coordinator.commit(create)
        except Conflict:
            raise
        except ValueError:
            raise HTTPException(422, "记忆无法保存，请核对内容和相关用户标识") from None

    @app.patch("/api/memories/{mid}")
    async def edit_memory(mid: str, body: MemoryPatch, request: Request):
        state = request.app.state
        current = state.memory.get(mid)
        if not current:
            raise HTTPException(404, "记忆不存在")
        memory, _ = scoped_services(state, current["group_id"], allow_public=True, allow_core=True)
        if (current['tier'] == 'core') != ((body.tier or current['tier']) == 'core'):
            raise HTTPException(422, "核心记忆与会话记忆的范围不同，请分别管理")
        try:
            await state.coordinator.commit(lambda: memory.edit(
                mid, content=body.content, expected_revision=body.revision, tier=body.tier, tags=body.tags,
                feeling_strength=body.feeling_strength,significance=body.significance,
                feeling_valence=body.feeling_valence,feeling_emotions=body.feeling_emotions,
                **({'feeling_arousal':body.feeling_arousal} if 'feeling_arousal' in body.model_fields_set else {})))
        except Conflict:
            raise
        except ValueError:
            raise HTTPException(422, "记忆无法保存，请核对内容与范围") from None
        return state.memory.get(mid)

    @app.delete("/api/memories/{mid}")
    async def delete_memory(mid: str, request: Request, revision: int = Query(ge=1)):
        state = request.app.state
        current = state.memory.get(mid)
        if not current:
            raise HTTPException(404, "记忆不存在")
        memory, _ = scoped_services(state, current["group_id"], allow_public=True, allow_core=True)
        await state.coordinator.commit(lambda: memory.delete(mid, expected_revision=revision))
        return {"deleted": True}

    def sticker_library(state, conversation_id):
        if not stickers_available(state.tools.capabilities):
            raise HTTPException(404, "表情包库未启用")
        return scoped_services(state, conversation_id)[1]

    @app.get("/api/stickers")
    def stickers(request: Request, category: str | None = None,
                 collection: Literal["auto", "curated"] | None = None,
                 offset: int = Query(0, ge=0),
                 limit: int = Query(50, ge=1, le=200), conversation_id: str | None = None):
        selected = sticker_library(request.app.state, conversation_id)
        total = selected.count(category=category, collection=collection)
        items = selected.list(category=category, collection=collection,
                              limit=limit, offset=min(offset, total))
        can_import = bool(selected.account_id)
        return {"items": items, "total": total, "counts": selected.counts(),
                "can_import": can_import, "import_reason": "" if can_import else STICKER_ACCOUNT_REQUIRED}

    @app.get("/api/sticker-categories")
    def categories(request: Request, collection: Literal["auto", "curated"] | None = None,
                   conversation_id: str | None = None):
        selected = sticker_library(request.app.state, conversation_id)
        values = selected.category_counts(collection=collection)
        return {"items": [{"name": name, "count": count} for name, count in sorted(values.items())]}

    @app.post("/api/stickers/import")
    async def import_sticker(request: Request, body: StickerImport,
                             conversation_id: str | None = None):
        state = request.app.state
        cfg, _ = state.store.settings()
        selected = sticker_library(state, conversation_id)
        account = selected.account_id
        if not account:
            raise HTTPException(409, STICKER_ACCOUNT_REQUIRED)
        raw_b64 = body.content_base64.strip()
        if "," in raw_b64 and raw_b64.startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            content = await asyncio.to_thread(base64.b64decode, raw_b64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, "图片数据编码无效") from None
        try:
            asset = await asyncio.to_thread(state.media.save, content)
        except ValueError as exc:
            raise HTTPException(422, f"图片校验失败：{exc}") from None
        # A fresh local installation can curate manually before configuring a model.
        category, tags = "精选", []
        meaning = Path(body.filename).stem.strip()[:40] or "手动精选表情包"
        assessment = None
        vision = state.tools.capabilities.host_config(VISION)
        if vision is not None and (account != LOCAL_STICKER_ACCOUNT or cfg.workbuddy_key.get_secret_value()
                                   or vision.get('vision_api_key', '').strip()):
            models = getattr(state.bot, "models", None)
            owned_client = ModelClient(cfg, capabilities=state.tools.capabilities) if models is None else None
            try:
                assessment = await classify(
                    asset["hash"], state.media, models or owned_client,
                    context="用户手动精选导入的表情包，请直接识别它适合表达的情绪或回应类别、适用含义与标签，不要输出“不收藏”。",
                    categories=selected.categories(),
                )
            except Exception as exc:  # noqa: BLE001 -- disabling vision restores manual import
                if vision_available(state.tools.capabilities):
                    if isinstance(exc, (ModelUnavailable, WorkPaused)):
                        raise HTTPException(503, f"识图模型暂不可用：{exc}") from None
                    raise HTTPException(502, f"识图识别失败：{exc}") from None
            finally:
                if owned_client is not None:
                    await owned_client.close()

        def save():
            current = sticker_library(state, selected.settings.group_id)
            if not current.account_id:
                raise HTTPException(409, STICKER_ACCOUNT_REQUIRED)
            if account != current.account_id:
                raise HTTPException(409, "表情包库已变化，请刷新后重试")
            if assessment is not None and vision_available(state.tools.capabilities):
                suggested = assessment.category.strip()
                return current.import_curated(asset["hash"],
                    category=suggested if suggested and suggested != "不收藏" else category,
                    meaning=assessment.meaning.strip() or meaning, tags=assessment.tags)
            return current.import_curated(
                asset["hash"], category=category, meaning=meaning, tags=tags)

        saved = await state.coordinator.commit(save)
        return {"item": saved}

    @app.post("/api/stickers/{digest}/collection")
    async def move_sticker_collection(digest: str, request: Request, body: StickerCollectionPatch,
                                      conversation_id: str | None = None):
        state = request.app.state
        try:
            updated = await state.coordinator.commit(
                lambda: sticker_library(state, conversation_id).set_collection(
                    digest, body.collection, body.revision))
        except Conflict:
            raise HTTPException(409, "表情包已变化，请刷新后重试") from None
        return {"updated": True, "item": updated}

    @app.patch("/api/stickers/{digest}")
    async def edit_sticker(digest: str, request: Request, body: StickerPatch,
                           conversation_id: str | None = None):
        state = request.app.state
        await state.coordinator.commit(lambda: sticker_library(state, conversation_id).edit(
            digest, body.model_dump(exclude={"revision"}), body.revision))
        return {"updated": True}

    @app.delete("/api/stickers/{digest}")
    async def delete_sticker(digest: str, request: Request, revision: int = Query(ge=1),
                             conversation_id: str | None = None):
        state = request.app.state
        await state.coordinator.commit(lambda: sticker_library(state, conversation_id).delete(digest, revision))
        return {"deleted": True}

    @app.get("/api/media/{digest}")
    def media(digest: str, request: Request):
        try:
            path = request.app.state.media.path(digest)
        except (ValueError, FileNotFoundError):
            raise HTTPException(404, "图片不存在") from None
        return FileResponse(path)

    @app.get("/api/tools")
    def tools(request: Request):
        return {"items": request.app.state.tools.definitions()}

    @app.get("/api/members")
    def members(request: Request, conversation_id: str | None = None,
                offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
        state = request.app.state
        cfg, _ = state.store.settings()
        owner_id = cfg.owner_id
        all_mode = conversation_id == "all"
        scopes = all_scopes(state) if all_mode else [scope_key(state, conversation_id)]
        where = "group_id IN (SELECT value FROM json_each(?))"
        keys = json.dumps(scopes)
        owner_name = ""
        if owner_id:
            found = state.store.rows(
                "SELECT preferred_name FROM members WHERE user_id IN (?,?) AND preferred_name!='' "
                "ORDER BY (user_id=?) DESC, updated_at DESC LIMIT 1",
                (WEB_OWNER, owner_id, WEB_OWNER))
            owner_name = found[0]["preferred_name"] if found else ""
        if all_mode:
            raw_rows = state.store.rows(
                f"SELECT * FROM members WHERE {where} "
                "ORDER BY (user_id=? OR (?!='' AND user_id=?)) DESC, (user_id=?) DESC, group_id, user_id",
                (keys, WEB_OWNER, owner_id, owner_id, WEB_OWNER))
            grouped: dict[str, dict] = {}
            for row in raw_rows:
                uid = row["user_id"]
                is_owner = uid == WEB_OWNER or (bool(owner_id) and uid == owner_id)
                person_key = WEB_OWNER if is_owner else uid
                aliases = [a for a in json.loads(row["aliases"]) if a and a != "我"]
                display = row["display_name"] or ""
                if person_key not in grouped:
                    grouped[person_key] = dict(row) | {
                        "user_id": WEB_OWNER if is_owner else uid,
                        "display_name": "" if (is_owner and display == "我") else display,
                        "preferred_name": owner_name if is_owner else row["preferred_name"],
                        "aliases": list(dict.fromkeys(aliases)),
                        "is_owner": is_owner,
                        "bound_owner": False,
                        "scopes": [row["group_id"]],
                    }
                else:
                    entry = grouped[person_key]
                    if not entry["display_name"] and display and not (is_owner and display == "我"):
                        entry["display_name"] = display
                    if not entry["preferred_name"] and row["preferred_name"]:
                        entry["preferred_name"] = row["preferred_name"]
                    entry["aliases"] = list(dict.fromkeys([*entry["aliases"], *aliases]))
                    if row["group_id"] not in entry["scopes"]:
                        entry["scopes"].append(row["group_id"])
            merged = list(grouped.values())
            for entry in merged:
                if not entry["display_name"]:
                    entry["display_name"] = "我" if entry["is_owner"] else entry["user_id"]
            total = len(merged)
            items = merged[min(offset, total):min(offset, total) + limit]
            return {"items": items, "total": total}
        total = state.store.rows(f"SELECT COUNT(*) FROM members WHERE {where}", (keys,))[0][0]
        rows = state.store.rows(
            f"SELECT * FROM members WHERE {where} "
            "ORDER BY (user_id=? OR (?!='' AND user_id=?)) DESC, (user_id=?) DESC, group_id, user_id "
            "LIMIT ? OFFSET ?",
            (keys, WEB_OWNER, owner_id, owner_id, WEB_OWNER, limit, min(offset, total)))
        items = []
        for row in rows:
            item = dict(row) | {"aliases": json.loads(row["aliases"])}
            is_local_owner = item["user_id"] == WEB_OWNER
            is_bound_owner = bool(owner_id) and item["user_id"] == owner_id
            if (is_local_owner or is_bound_owner) and not item.get("preferred_name") and owner_name:
                item["preferred_name"] = owner_name
            item["is_owner"] = is_local_owner or is_bound_owner
            item["bound_owner"] = is_bound_owner
            item["scopes"] = [item["group_id"]]
            items.append(item)
        return {"items": items, "total": total}

    @app.patch("/api/members/{user_id}")
    async def update_member(user_id: str, body: MemberPatch, request: Request):
        state = request.app.state
        cfg, _ = state.store.settings()
        owner_id = cfg.owner_id
        sync_owner = bool(owner_id) and user_id in (WEB_OWNER, owner_id) and (
            body.group_id is None or user_id == WEB_OWNER)
        where = "user_id=?"
        params = [body.preferred_name, user_id]
        if sync_owner:
            where = "user_id IN (?,?)"
            params = [body.preferred_name, WEB_OWNER, owner_id]
        elif body.group_id is not None:
            if body.group_id == "all":
                raise HTTPException(422, "请指定单个会话或省略 group_id")
            where += " AND group_id=?"
            params.append(scope_key(state, body.group_id))

        def save():
            with state.store.transaction() as db:
                count = db.execute(f"UPDATE members SET preferred_name=? WHERE {where}", params).rowcount
                if not count:
                    raise HTTPException(404, "成员不存在")
                return {"updated": count, "preferred_name": body.preferred_name}

        return await state.coordinator.commit(save)

    @app.get("/api/{resource}")
    def records(resource: str, request: Request, kind: str | None = None,
                state_filter: str | None = Query(None, alias="state"),
                pending_only: bool = False,
                user_id: str | None = None, since: float | None = None, until: float | None = None,
                conversation_id: str | None = None,
                offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
        if resource not in {"messages", "events", "jobs"}:
            raise HTTPException(404)
        state = request.app.state
        where, args = [], []
        time_column = "created_at" if resource == "jobs" else "time"
        if resource == "messages":
            if conversation_id == "all":
                scopes = all_scopes(state)
                if scopes:
                    where.append(f"group_id IN ({','.join('?' for _ in scopes)})")
                    args.extend(scopes)
                else:
                    where.append("1=0")
            else:
                where.append("group_id=?")
                args.append(scope_key(state, conversation_id))
            if user_id:
                where.append("user_id=?")
                args.append(user_id)
        if kind and resource != "messages":
            where.append("kind=?")
            args.append(kind)
        if state_filter and resource == "jobs":
            if state_filter == "stopped":
                where.append(
                    "state IN ('needs_attention','failed_review','skipped_uncertain','abandoned')"
                )
            elif state_filter == "succeeded":
                where.append(
                    "state IN ('succeeded','skipped_ineligible','skipped_expired','skipped_silent',"
                    "'skipped_merged','skipped_recalled')"
                )
            else:
                where.append("state=?")
                args.append(state_filter)
        if pending_only and resource == "jobs":
            where.append("state IN ('pending','running','retry_wait','needs_attention')")
        for operator, value in ((">=", since), ("<=", until)):
            if value is not None:
                where.append(f"{time_column}{operator}?")
                args.append(value)
        clause = " AND ".join(where) or "1=1"
        columns = ("id,dedupe_key,kind,priority,source_time,state,attempts,next_attempt,"
                   "coalesce(last_error,json_extract(payload,'$.audit_closure'),"
                   "CASE WHEN state='skipped_ineligible' THEN json_extract(payload,'$.last_failure') END) AS last_error,"
                   "created_at,updated_at,json_extract(payload,'$.failure_history') AS failure_history,"
                   "coalesce(json_extract(payload,'$.failure_count'),0)+"
                   "coalesce(json_extract(payload,'$.memory_review_corrections'),0)+"
                   "coalesce(json_extract(payload,'$.correction_attempts'),0) AS failed_rounds,"
                   "coalesce(json_extract(payload,'$.content_corrections'),0) AS content_corrections"
                   ) if resource == "jobs" else "*"
        rows = state.store.rows(f"SELECT {columns} FROM {resource} WHERE {clause} "
                                f"ORDER BY {time_column} DESC LIMIT ? OFFSET ?", [*args, limit, offset])
        total = state.store.rows(f"SELECT count(*) n FROM {resource} WHERE {clause}", args)[0]["n"]
        items = []
        for row in rows:
            item = dict(row)
            if resource == "messages":
                item["message"] = json.loads(item.pop("payload"))
            elif resource == "events":
                item["details"] = json.loads(item["details"])
            else:
                item["failure_history"] = json.loads(item["failure_history"] or '[]')
            items.append(item)
        return {"items": items, "total": total}
