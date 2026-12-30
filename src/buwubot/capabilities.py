"""Live capability bindings. A channel's capabilities follow the conversation destination."""

import asyncio
import inspect
import json
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, get_args

from .conversations import ConversationRef
from .plugin_compat import LEGACY_DELIVERY, LEGACY_QQ_CAPABILITIES, LEGACY_VIDEO, legacy_provider

__all__ = [
    'LEGACY_DELIVERY', 'LEGACY_QQ_CAPABILITIES', 'LEGACY_VIDEO', 'Binding', 'CapabilityRegistry',
    'HookHandler', 'HookName', 'HookRegistry', 'HookResult', 'tool_destination',
]

tool_destination = ContextVar('tool_destination', default=None)


HookName = Literal['inbound.enrich', 'reply.context', 'reply.finalize']
HookResult = dict | None
HookHandler = Callable[[dict], HookResult | Awaitable[HookResult]]


class HookRegistry:
    """Ordered, optional contributions. Each subscriber receives its own event snapshot."""

    def __init__(self):
        self._handlers: dict[HookName, dict[str, HookHandler]] = {}

    def register(self, name: HookName, handler: HookHandler, *, owner: str) -> None:
        if name not in get_args(HookName) or not owner or not callable(handler):
            raise ValueError('invalid lifecycle hook')
        self._handlers.setdefault(name, {})[owner] = handler

    def unregister(self, owner: str) -> None:
        for handlers in self._handlers.values():
            handlers.pop(owner, None)

    async def run(self, name: HookName, event: dict) -> list[dict]:
        handlers = self._handlers.get(name, {})
        results = []
        for owner, handler in tuple(handlers.items()):
            if handlers.get(owner) is not handler:
                continue
            try:
                async with asyncio.timeout(5):
                    snapshot = deepcopy(event)
                    if inspect.iscoroutinefunction(handler):
                        result = handler(snapshot)
                    else:
                        result = await asyncio.to_thread(handler, snapshot)
                    if inspect.isawaitable(result):
                        result = await result
                # Ignore stale results if the plugin changed while the hook was running.
                if result is None or handlers.get(owner) is not handler:
                    continue
                encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
                if not isinstance(result, dict) or len(encoded) > 16384:
                    raise ValueError('invalid hook result')
                results.append(json.loads(encoded))
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
            except Exception as exc:  # noqa: BLE001 -- optional enhancements must not stop chat
                logging.getLogger(__name__).warning('Hook %s from %s failed (%s)', name, owner,
                                                    type(exc).__name__)
        return results


@dataclass(frozen=True)
class Binding:
    provider: str
    handler: str | None
    channel_id: str | None


class CapabilityRegistry:
    def __init__(self, tools=None):
        self.tools = tools
        self.hooks = HookRegistry()
        self._bindings = None
        self._host = {}
        self._host_hooks = defaultdict(dict)

    def replace(self, active, *, configurations=None):
        bindings = defaultdict(list)
        host = {}
        for key, manifest in sorted(active.items()):
            channel = getattr(manifest, 'channel_id', None)
            for cap in manifest.provides:
                bindings[cap.name, cap.version].append(Binding(key, cap.handler, channel))
                if getattr(manifest, 'host_binding', False):
                    config = (configurations or {}).get(key, {})
                    host.setdefault((cap.name, cap.version), MappingProxyType(dict(config)))
        previous = self._host
        for spec in host.keys() - previous.keys():
            if activate := self._host_hooks['activate'].get(spec):
                activate()
        self._host = host
        self._bindings = dict(bindings)

    def host_config(self, name, version=1):
        """None means inactive. Host settings never enter a subprocess integration snapshot."""
        return self._host.get((name, version))

    def subscribe(self, event, name, handler, version=1):
        """Trusted in-process hooks can use live services, unlike the JSON plugin hooks."""
        self._host_hooks[event][name, version] = handler
        if event == 'activate' and (name, version) in self._host:
            handler()

    def emit(self, event, **kwargs):
        return [handler(**kwargs) for spec, handler in self._host_hooks[event].items()
                if spec in self._host]

    def providers(self, name, version=1, *, destination=None):
        """Return an ordered snapshot, optionally restricted to a ConversationRef or storage key."""
        if self._bindings is None:
            legacy = legacy_provider(name, version, self.tools)
            return [Binding(*legacy, None)] if legacy else []
        if isinstance(destination, str) and destination:
            try:
                destination = ConversationRef.from_key(destination)
            except ValueError:
                # Unknown destinations must not inherit a channel's capabilities.
                return [b for b in self.providers(name, version) if not b.channel_id]
        return [b for b in self._bindings.get((name, version), ())
                if (not b.channel_id or not destination or b.channel_id == destination.channel_id)
                and (b.channel_id or not b.handler or b.handler in self.tools.handlers)]

    def resolve(self, name, version=1, *, destination=None):
        """Resolve a skill handler deterministically. Activity descriptors cannot grant tool access."""
        return next((b.handler for b in self.providers(name, version, destination=destination)
                     if b.handler and not b.channel_id), None)
