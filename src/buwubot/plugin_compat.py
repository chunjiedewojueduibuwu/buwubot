"""Read-only v1 compatibility for packages and embedders predating declarations."""

LEGACY_VIDEO = {'learning.read': 'video_read', 'learning.discover': 'video_discover'}
LEGACY_QQ_CAPABILITIES = ('message.private.send', 'message.forward.read')
LEGACY_DELIVERY = {'generate_image': 'images', 'generate_video': 'videos'}


def legacy_provider(name, version, tools):
    """Only standalone tool registries may infer a provider from a handler name."""
    handler = LEGACY_VIDEO.get(name)
    if version == 1 and tools and handler in tools.handlers:
        return 'skill:bilibili_video', handler
    return None


def legacy_capabilities(manifest):
    """Supply missing descriptors in memory, preserving stored JSON and revisions."""
    if manifest.provides:
        return {}
    if manifest.kind == 'skill' and manifest.id == 'bilibili_video':
        names = {tool.name for tool in manifest.tools}
        return {cap: name for cap, name in LEGACY_VIDEO.items() if name in names}
    if (manifest.kind == 'activity' and manifest.id == manifest.channel_id == 'qq'
            and manifest.version == '1.0.0' and 'provides' not in manifest.model_fields_set):
        return dict.fromkeys(LEGACY_QQ_CAPABILITIES)
    return {}
