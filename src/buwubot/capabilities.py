"""Live capability bindings. A channel's capabilities follow the conversation destination."""

from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass

from .conversations import ConversationRef

# Standalone ToolRegistry embedders predate manifests. A managed registry never
# infers capabilities from arbitrary plugin tool names.
LEGACY_VIDEO = {'learning.read': 'video_read', 'learning.discover': 'video_discover'}
LEGACY_QQ_CAPABILITIES = ('message.private.send', 'message.forward.read')
LEGACY_DELIVERY = {'generate_image': 'images', 'generate_video': 'videos'}
tool_destination = ContextVar('tool_destination', default=None)


@dataclass(frozen=True)
class Binding:
    provider: str
    handler: str | None
    channel_id: str | None


class CapabilityRegistry:
    def __init__(self, tools=None):
        self.tools = tools
        self._bindings = None

    def replace(self, active):
        bindings = defaultdict(list)
        for key, manifest in sorted(active.items()):
            channel = getattr(manifest, 'channel_id', None)
            for cap in manifest.provides:
                bindings[cap.name, cap.version].append(Binding(key, cap.handler, channel))
        self._bindings = dict(bindings)

    def providers(self, name, version=1, *, destination=None):
        """Return an ordered snapshot, optionally restricted to a ConversationRef or storage key."""
        if self._bindings is None:
            handler = LEGACY_VIDEO.get(name)
            if version == 1 and self.tools and handler in self.tools.handlers:
                return [Binding('skill:bilibili_video', handler, None)]
            return []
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
