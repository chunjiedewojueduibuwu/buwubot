"""External channel drivers and active conversation transports."""

import re
from collections.abc import AsyncIterator, Callable
from copy import deepcopy
from typing import TYPE_CHECKING, Protocol

from .config import Settings

if TYPE_CHECKING:
    from .conversations import ConversationRef, Message, RecallEvent


class ImageMissing(FileNotFoundError):
    """The channel confirmed this image is gone."""


class ChannelError(RuntimeError):
    pass


class SendUncertain(ChannelError):
    """The transport may have accepted a send; reconcile before retrying."""


class ChatChannel(Protocol):
    plugin_id: str
    capabilities: frozenset[str]
    connected: bool

    @staticmethod
    def normalize_event(event: dict, settings: Settings) -> "Message | RecallEvent | None": ...

    async def close(self) -> None: ...
    async def login_info(self) -> dict: ...
    async def send(self, conversation_id: str, segments: list[dict], reply_id: str | None = None) -> str: ...
    async def history(self, conversation_id: str, *, count: int = 100,
                      before: str | None = None) -> list[dict]: ...
    async def members(self, conversation_id: str) -> list[dict]: ...
    async def fetch_image(self, segment: dict, *, max_bytes: int) -> bytes: ...
    def events(self) -> AsyncIterator[dict]: ...


class ChannelRegistry:
    def __init__(self):
        self._factories: dict[str, Callable[[Settings], ChatChannel]] = {}
        self._decoders = {}
        self._instances = {}
        self._descriptors = {}
        self.background = {}

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._factories)

    @property
    def activity_names(self) -> tuple[str, ...]:
        """All registered activity drivers, including those without a chat transport."""
        return tuple(self._descriptors)

    def register_background(self, driver):
        name = driver.plugin_id
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name) or name in self._descriptors or name == "web":
            raise ValueError("invalid or duplicate background activity")
        self.background[name] = driver
        self._descriptors[name] = lambda: driver

    def register(self, name: str, factory: Callable[[Settings], ChatChannel], *, decoder=None,
                 describe=None):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name) or name in self._descriptors or name == "web":
            raise ValueError("invalid or duplicate channel plugin")
        self._factories[name] = factory
        self._decoders[name] = decoder or getattr(factory, "normalize_event", None)
        self._descriptors[name] = describe or (lambda: factory)

    def unregister(self, name: str):
        if name in self._instances:
            raise ChannelError("deactivate the channel before unregistering it")
        self.background.pop(name, None)
        self._factories.pop(name, None)
        self._decoders.pop(name, None)
        del self._descriptors[name]

    def bind(self, name: str, instance):
        """Bind an already owned transport, including the built-in local inbox."""
        if instance is None:
            self._instances.pop(name, None)
        else:
            self._instances[name] = instance

    def activate(self, name: str, settings: Settings):
        if name not in self._instances:
            self.create(name, settings)
        return self._instances[name]

    async def deactivate(self, name: str):
        instance = self._instances.pop(name, None)
        if instance is not None:
            await instance.close()

    def resolve(self, ref: "ConversationRef"):
        return self._instances.get(ref.channel_id)

    def active_channels(self) -> tuple[str, ...]:
        return tuple(self._instances)

    def supports(self, ref: "ConversationRef", capability: str) -> bool:
        return capability in getattr(self.resolve(ref), "capabilities", ())

    def enabled_setting(self, name: str) -> str:
        return getattr(self._descriptors[name](), "management", {}).get("enabled_setting", "")

    def instance(self, name: str):
        return self._instances.get(name)

    def create(self, name: str, settings: Settings) -> ChatChannel:
        if name not in self._factories:
            raise ValueError("channel plugin is not registered")
        instance = self._factories[name](settings)
        self._instances[name] = instance
        return instance

    def manifests(self, settings: Settings, *, installed: dict[str, dict] | None = None) -> list[dict]:
        items = []
        for name, describe in self._descriptors.items():
            if name in self.background and name not in (installed or {}):
                continue
            factory = describe()
            manifest = getattr(factory, "management", {})
            instance = self._instances.get(name)
            enabled = getattr(settings, manifest.get("enabled_setting", ""), False)
            meta = installed.get(name) if installed is not None else None
            is_installed = True if installed is None else (meta is not None)
            entry = {"id": name, "channel_id": name, "key": "activity:" + name,
                "name": manifest.get("name", name), "kind": "activity",
                "category": "activity", "plugin_type": "activity",
                "page_id": name, "description": manifest.get("description", ""),
                "installed": is_installed, "enabled": (enabled is True) and is_installed,
                "connected": bool(instance and instance.connected and is_installed),
                "capabilities": sorted(getattr(factory, "capabilities", ())),
                "settings_sections": deepcopy(manifest.get("settings_sections", [])),
                "enabled_setting": manifest.get("enabled_setting", ""),
                "active": enabled is True and is_installed, "requires": [], "optional_requires": [],
                "provides": [], "optional_capabilities": [], "required_by": [], "blocked_by": [],
                "can_enable": is_installed, "can_disable": is_installed, "can_uninstall": is_installed}
            if meta is not None:
                entry.update(meta)
            if name in self.background:
                entry["background"] = True
                entry["status_message"] = factory.status_message(entry)
            items.append(entry)
        for channel, meta in (installed or {}).items():
            if channel not in self._descriptors:
                items.append(meta | {"page_id": channel, "connected": False, "capabilities": [], "settings_sections": []})
        return items

    def configuration_fields(self, name: str) -> frozenset[str]:
        return frozenset(getattr(self._descriptors[name](), "configuration_fields", ()))

    def normalize(self, name: str, event: dict, settings: Settings):
        if name not in self._factories:
            raise ValueError("channel plugin is not registered")
        decoder = self._decoders[name]
        if decoder is None:
            raise ChannelError("channel plugin has no native event decoder")
        return decoder(event, settings)


def builtin_channels() -> ChannelRegistry:
    from .learning_activity import LearningActivity

    def describe():
        from .qq_activity import QQActivity
        return QQActivity

    def create(settings):
        from .qq import QQAdapter
        return QQAdapter(settings)

    def decode(event, settings):
        from .qq import normalize_event
        return normalize_event(event, settings)

    registry = ChannelRegistry()
    registry.register("qq", create, decoder=decode, describe=describe)
    registry.register_background(LearningActivity)
    return registry
