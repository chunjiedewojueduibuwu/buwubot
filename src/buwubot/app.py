"""Local-only administration server. Unconfigured startup performs no AI work."""

import argparse
import faulthandler
import logging
import os
from contextlib import asynccontextmanager
from functools import partial
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .admin import register_admin
from .channels import ChannelRegistry
from .coordinator import Coordinator
from .engine import BotEngine
from .media_capabilities import tts_config
from .memory import MemoryService
from .plugin_catalog import PluginCatalog
from .qq_voice import QQVoice
from .runtime import InstanceLock
from .site_config import (
    load_local_env,
    load_site_config,
    owner_relation_tag_set,
    public_site_config,
    resolve_data_dir,
)
from .skill_plugins import ActivityPlugins, SkillPlugins
from .stickers import MediaStore, StickerService
from .store import Store
from .tools import ToolRegistry
from .voice_tts import TIMEOUT as VOICE_TIMEOUT
from .voice_tts import VoiceTTSService, synthesize_with_mood

logger = logging.getLogger(__name__)
# faulthandler keeps a file descriptor, not a Python reference. Keep it alive
# through interpreter shutdown; main() is called once by the CLI.
_fault_log = None


def create_app(data_dir: Path | None = None, *, run_bot: bool = True, port: int = 8765,
               channels: ChannelRegistry | None = None) -> FastAPI:
    load_local_env()
    directory = resolve_data_dir(data_dir)
    site_cfg = load_site_config(directory)
    owner_tags = owner_relation_tag_set(site_cfg)

    @asynccontextmanager
    async def lifespan(app):
        with InstanceLock(directory / "bot.lock",port=port):
            store = Store(directory / "bot.db")
            app.state.store = store
            app.state.bot = None
            app.state.site_config = site_cfg
            settings, _ = store.settings()
            app.state.coordinator = Coordinator(store, None, settings, channels=channels)
            app.state.memory = MemoryService(store, settings, owner_relation_tags=owner_tags)
            app.state.media = MediaStore(store, directory / "media")
            app.state.voice_tts = VoiceTTSService(directory)
            app.state.tools = ToolRegistry()
            catalog = app.state.plugin_catalog = PluginCatalog(store, app.state.coordinator.channels)
            app.state.skill_plugins = SkillPlugins(store, app.state.tools, directory / 'skills',
                                                   media=app.state.media, catalog=catalog)
            app.state.activity_plugins = ActivityPlugins(store, directory / 'activities', catalog=catalog)
            catalog.refresh()
            app.state.coordinator.qq_voice = QQVoice(
                partial(tts_config, app.state.tools.capabilities),
                partial(synthesize_with_mood, app.state.voice_tts, memory=app.state.memory),
                get_mode=lambda: app.state.coordinator.settings.qq_voice_mode,
                timeout=VOICE_TIMEOUT,
            )
            app.state.stickers = StickerService(
                store, settings, app.state.media,
                capabilities=catalog.capabilities,
                qq_plugin_enabled=app.state.activity_plugins.is_enabled("qq"))
            try:
                if run_bot:
                    app.state.bot = BotEngine(store, app.state.coordinator, app.state.memory,
                                             app.state.media, app.state.stickers, app.state.tools,
                                             directory, skill_plugins=app.state.skill_plugins,
                                             activity_plugins=app.state.activity_plugins)
                    catalog.on_activity_change = app.state.bot.configuration_changed.set
                    await app.state.bot.start()
                yield
            finally:
                if app.state.bot:
                    await app.state.bot.close()
                await app.state.voice_tts.aclose()
                store.close()

    app = FastAPI(title=site_cfg["app_title"], lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        host = request.headers.get("host", "").split(":")[0]
        if host not in {"127.0.0.1", "localhost"}:
            return JSONResponse({"detail": "仅限本机访问"}, status_code=403)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "不允许跨站写入请求"}, status_code=403)
            content_type = request.headers.get('content-type','').split(';')[0].strip()
            package_upload = (request.method == 'POST'
                              and request.url.path in {'/api/skill-plugins/install', '/api/activity-plugins/install'}
                              and content_type == 'application/zip')
            if content_type != 'application/json' and not package_upload:
                return JSONResponse({"detail": "需要 JSON 格式的请求体"}, status_code=415)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; style-src 'self'; "
            "script-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    @app.get("/api/site-config")
    def site_config_endpoint():
        return public_site_config(site_cfg)

    @app.get("/api/status")
    def status(request: Request):
        store = request.app.state.store
        settings, revision = store.settings()
        result = {
            "mode": "setup" if not settings.core_ready else "not_started",
            "configured": settings.core_ready,
            "preview_mode": not run_bot,
            "config_revision": revision,
            "embedding_loaded": False,
            "instance_pid": os.getpid(),
        }
        if request.app.state.bot:
            result.update(request.app.state.bot.status())
        else:
            result["pending_jobs"] = store.pending_count()
        return result

    web = Path(__file__).parent / "web"
    app.mount("/static", StaticFiles(directory=web), name="static")

    @app.get("/")
    def index():
        return FileResponse(web / "index.html")

    @app.post("/api/runtime/stop")
    async def shutdown():
        from fastapi import HTTPException

        callback = getattr(app.state,"shutdown",None)
        if not callback:
            raise HTTPException(409,"服务生命周期由外部管理")
        logger.info("event=management_stop_requested pid=%s", os.getpid())
        app.state.shutdown_requested = True
        callback()
        return {"state":"stopping"}

    register_admin(app)
    return app


def main():
    global _fault_log
    import uvicorn

    parser = argparse.ArgumentParser(description="BuwuBot local chat companion")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    load_local_env()
    data_dir = resolve_data_dir(args.data_dir)
    logs = data_dir/"logs"
    logs.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        handlers=[RotatingFileHandler(logs/"service.log",maxBytes=2*1024*1024,
                                                      backupCount=3,encoding="utf-8")])
    logging.getLogger("httpx").setLevel(logging.WARNING)  # Resource URLs can contain short-lived signatures.
    logger.info("event=service_start pid=%s port=%s", os.getpid(), args.port)
    try:
        # Preserve an existing handler (including pytest's) and its output target.
        if not faulthandler.is_enabled():
            _fault_log = (logs / "fault.log").open("a", encoding="utf-8")
            faulthandler.enable(file=_fault_log, all_threads=True)
        logger.info("event=fault_handler pid=%s target=%s", os.getpid(),
                    "fault.log" if _fault_log else "existing_handler")
        app = create_app(data_dir,port=args.port)
        server = uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=args.port,workers=1,
                                               log_config=None,access_log=False))
        app.state.shutdown_requested = False
        app.state.shutdown = lambda:setattr(server,"should_exit",True)
        server.run()
    except KeyboardInterrupt:
        logger.info("event=service_exit pid=%s reason=keyboard_interrupt", os.getpid())
        raise
    except SystemExit as exc:
        logger.info("event=service_exit pid=%s reason=system_exit code=%r", os.getpid(), exc.code)
        raise
    except BaseException:
        logger.exception("event=service_exit pid=%s reason=exception", os.getpid())
        raise
    else:
        logger.info("event=service_exit pid=%s reason=%s", os.getpid(),
                    "management_stop" if app.state.shutdown_requested else "server_returned")
        if not app.state.shutdown_requested:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
