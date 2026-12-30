"""Management and scheduling policy for the bundled autonomous learning driver."""

import re
from typing import ClassVar
from urllib.parse import urlsplit

from .video_links import legacy_learning_video

WAITING_FOR_SOURCE = "等待学习来源，请启用提供 learning.read v1 的插件"

SETTINGS_SECTIONS = [
    {"title": "学习安排", "description": "聊天和记忆任务优先。空闲时按学习方向选择资料。",
     "fields": [
         {"key": "learning_enabled", "label": "启用自主学习", "type": "checkbox"},
         {"key": "learning_segment_seconds", "label": "每段时长（秒）", "type": "number", "bounds": [10, 300]},
         {"key": "learning_topics", "label": "学习方向", "type": "textarea", "hint": "每行一个方向，最多 12 个。"},
         {"key": "learning_sources", "label": "资料地址", "type": "textarea",
          "hint": "每行一个公开 HTTPS 地址，最多 30 个。可留空，由来源插件发现资料。"},
     ]},
    {"title": "休眠", "description": "学习期间可延长空闲轮询间隔，收到呼叫时恢复查看。",
     "fields": [
         {"key": "learning_extend_sleep", "label": "允许延长休眠", "type": "checkbox"},
         {"key": "learning_sleep_max_seconds", "label": "最长休眠时间（秒）", "type": "number", "bounds": [60, 14400]},
     ]},
]


def learning_source(value: str, *, settings=False) -> tuple[str, str | None]:
    """Validate a source identifier without fetching it. Only providers read the URL."""
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError("学习来源地址无效")
    url = value.strip()
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username is not None or parsed.port not in {None, 443}
            or parsed.fragment or re.search(r"[\s\\\x00-\x1f]", url)
            or not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}", host)
            or host.endswith((".local", ".localhost", ".internal"))):
        raise ValueError("学习来源需要公开的 HTTPS 地址")
    return legacy_learning_video(url, settings=settings) or (url, None)


class LearningActivity:
    plugin_id = "learning"
    management: ClassVar[dict] = {
        "name": "自主学习", "enabled_setting": "learning_enabled",
        "settings_sections": SETTINGS_SECTIONS,
    }
    configuration_fields = frozenset(
        field["key"] for section in SETTINGS_SECTIONS for field in section["fields"])

    @staticmethod
    def ready(settings, capabilities):
        return settings.learning_enabled and capabilities.resolve("learning.read") is not None

    @staticmethod
    def status_message(item):
        if not item["active"]:
            return "自主学习未运行"
        if not any(c["name"] == "learning.read" and c["version"] == 1 and c["handlers"]
                   for c in item["optional_capabilities"]):
            return WAITING_FOR_SOURCE
        return "学习来源已就绪，空闲时学习"

    @staticmethod
    def create(engine, allowed):
        from .learning import LearningService, PluginLearningSource
        return LearningService(engine.store, engine.coordinator, engine.memory, engine.models,
                               PluginLearningSource(engine.tools, media=engine.media), allowed=allowed,
                               capabilities=engine.tools.capabilities)
