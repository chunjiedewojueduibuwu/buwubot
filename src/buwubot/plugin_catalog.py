"""Shared dependency graph for activities, tools and capability packages."""

import json
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING

from .capabilities import CapabilityRegistry, HookRegistry
from .coordinator import require_coordinator
from .media_capabilities import ASR, asr_config
from .store import Conflict

if TYPE_CHECKING:
    from .skill_plugins import ActivityManifest, Manifest, UnreadableManifest


class DependencyConflict(Conflict):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.detail = dict(code=code, message=message, **details)


@dataclass
class PluginState:
    manifest: 'Manifest | ActivityManifest | UnreadableManifest'
    enabled: bool
    active: bool = False
    error: str | None = None
    blocked_by: list = field(default_factory=list)
    required_by: list = field(default_factory=list)


def _problem(ref, provider, *, installing=False):
    if provider is None:
        reason = 'missing'
    elif ref.kind != 'skill' and ref.kind != provider.manifest.plugin_type or not ref.accepts(provider.manifest.version):
        reason = 'incompatible'
    elif installing or provider.active:
        return None
    elif provider.error:
        reason = 'broken'
    elif not provider.enabled:
        reason = 'disabled'
    else:
        reason = 'blocked'
    return {'key': ref.key, 'reason': reason, 'version': ref.version,
                'installed_version': provider.manifest.version if provider else None}


class PluginCatalog:
    def __init__(self, store, channels=None):
        self.store = store
        self.channels = channels
        self.managers = {}
        self.nodes = {}
        self.activities = {}
        self.on_activity_change = None
        self.capabilities = CapabilityRegistry()

    def register(self, kind, manager):
        self.managers[kind] = manager
        if kind == 'skill':
            self.capabilities = manager.tools.capabilities

    @property
    def hooks(self) -> HookRegistry:
        return self.capabilities.hooks

    @staticmethod
    def _graph(nodes):
        return {key: [ref.key for ref in node.manifest.requires] for key, node in nodes.items()}

    def refresh(self):
        """Reconcile the persisted intent with loadable files, without changing revisions."""
        rows, nodes = {}, {}
        for kind, manager in self.managers.items():
            for row in self.store.rows(f'SELECT * FROM {kind}_plugins ORDER BY id'):
                manifest, error = manager.load_manifest(row)
                key = manifest.key
                rows[key] = dict(row)
                nodes[key] = node = PluginState(manifest, bool(row['enabled']), error=error)
                if error:
                    continue
                try:
                    manager.check_files(row['digest'], manifest)
                    if (kind == 'activity' and self.channels is not None
                            and manifest.channel_id not in self.channels.activity_names):
                        raise ValueError('unregistered activity')
                except (OSError, ValueError):
                    node.error = '插件文件或活动驱动无法载入，请检查安装目录'

        graph = self._graph(nodes)
        for key in self.nodes.keys() - nodes.keys():
            old = self.nodes[key].manifest
            if old.plugin_type != 'activity':
                self.managers['skill']._detach(old.id)
        for key, refs in graph.items():
            for provider in refs:
                if provider in nodes:
                    nodes[provider].required_by.append(key)
        order = TopologicalSorter(graph)
        try:
            order.prepare()
        except CycleError:
            # A damaged graph must not prevent unrelated components from loading.
            pass
        processed = set()
        while order.is_active():
            ready = order.get_ready()
            for key in ready:
                if key in nodes:
                    self._activate(nodes, key, rows[key])
                    processed.add(key)
            order.done(*ready)
        for key in nodes.keys() - processed:
            self._activate(nodes, key, rows[key], cyclic=True)

        previous = self.active_channels
        recovered = [n.manifest.id for key, n in nodes.items()
                     if n.active and n.manifest.plugin_type != 'activity'
                     and (key not in self.nodes or not self.nodes[key].active)]
        self.nodes = nodes
        self.activities = {n.manifest.channel_id: n for n in nodes.values()
                           if n.manifest.kind == 'activity'}
        active = {k: n.manifest for k, n in nodes.items() if n.active}
        self.capabilities.replace(active, configurations={
            k: json.loads(rows[k]['config']) for k, manifest in active.items()
            if getattr(manifest, 'host_binding', False)})
        if recovered:
            self.managers['skill'].resume_jobs(recovered)
        if self.on_activity_change and previous != self.active_channels:
            self.on_activity_change()

    @property
    def active_channels(self):
        return {channel for channel, node in self.activities.items() if node.active}

    def _activate(self, nodes, key, row, *, cyclic=False):
        node = nodes[key]
        for ref in node.manifest.requires:
            problem = _problem(ref, nodes.get(ref.key))
            if problem:
                if cyclic and problem['reason'] == 'blocked':
                    problem['reason'] = 'cycle'
                node.blocked_by.append(problem)
        if node.manifest.plugin_type != 'activity':
            skills = self.managers['skill']
            if node.error:
                skills._detach(node.manifest.id)
            else:
                row['enabled'] = node.enabled and not node.blocked_by and not cyclic
                node.error = skills._attach(row, node.manifest)
        if node.error:
            node.blocked_by.append({'key': key, 'reason': 'broken'})
        node.active = node.enabled and not node.blocked_by and not cyclic

    def guard_install(self, manifest):
        require_coordinator()
        self.refresh()
        if manifest.key in self.nodes:
            raise Conflict('plugin already installed; remove it before installing another version')
        graph = self._graph(self.nodes)
        graph[manifest.key] = [ref.key for ref in manifest.requires]
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            cycle = exc.args[1]
            raise DependencyConflict('dependency_cycle', '插件存在循环依赖：' + ' → '.join(cycle),
                                     cycle=cycle) from None
        problems = [p for ref in manifest.requires
                    if (p := _problem(ref, self.nodes.get(ref.key), installing=True))]
        if problems:
            raise DependencyConflict('unsatisfied_dependencies',
                '缺少依赖或版本不兼容：' + '、'.join(p['key'] + ' ' + p['version'] for p in problems),
                blocked_by=problems, missing=[p for p in problems if p['reason'] == 'missing'],
                incompatible=[p for p in problems if p['reason'] == 'incompatible'])

    def dependents(self, key, *, enabled_only=False):
        return sorted(k for k in self.nodes[key].required_by
                      if not enabled_only or self.nodes[k].enabled)

    def guard(self, key, action):
        require_coordinator()
        self.refresh()
        node = self.nodes[key]
        if action == 'enable':
            if node.blocked_by:
                raise DependencyConflict('plugin_blocked',
                    '无法启用，请检查：' + '、'.join(p['key'] for p in node.blocked_by),
                    blocked_by=node.blocked_by)
            return
        dependents = self.dependents(key, enabled_only=action == 'disable')
        if dependents:
            message = '请先停用依赖方：' if action == 'disable' else '请先移除依赖方：'
            raise DependencyConflict('plugin_in_use', message + '、'.join(dependents),
                                     dependents=dependents)

    def set_activity_enabled(self, db, pid, enabled):
        """Called inside the same transaction as any corresponding Settings update."""
        self.guard('activity:' + pid, 'enable' if enabled else 'disable')
        db.execute('UPDATE activity_plugins SET enabled=?,revision=revision+1 WHERE id=?',
                   (int(enabled), pid))

    def apply_settings(self, db, settings, changes):
        for channel, node in self.activities.items():
            if channel not in self.channels.activity_names:
                continue
            field = self.channels.enabled_setting(channel)
            if field and field in changes:
                enabled = getattr(settings, field)
                if enabled != node.enabled:
                    self.set_activity_enabled(db, node.manifest.id, enabled)
                elif enabled and not node.active:
                    self.guard(node.manifest.key, 'enable')

    def integrations(self, manifest, *, destination=None, for_subprocess=False):
        refs, capabilities = [], []
        for ref in manifest.optional_requires:
            node = self.nodes.get(ref.key)
            available = _problem(ref, node) is None
            if available or not for_subprocess:
                refs.append(ref.model_dump() | {'key': ref.key, 'available': available,
                    'installed_version': node.manifest.version if node else None})
        for cap in manifest.optional_capabilities:
            bindings = self.capabilities.providers(cap.name, cap.version, destination=destination)
            speech = (cap.name, cap.version) == (ASR, 1)
            if not bindings and for_subprocess and not speech:
                continue
            item = cap.model_dump() | {'available': bool(bindings),
                'providers': [b.provider for b in bindings],
                'handlers': {b.provider: b.handler for b in bindings if b.handler}}
            if speech and for_subprocess:
                # Only a live host binding can supply the local runtime, never a tool alias.
                config = asr_config(self.capabilities)
                item['available'] = config is not None
                if config is not None:
                    item['config'] = config
            capabilities.append(item)
        return {'optional_requires': refs, 'optional_capabilities': capabilities}

    def describe(self, key):
        node = self.nodes[key]
        manifest = node.manifest
        enabled_dependents = self.dependents(key, enabled_only=True)
        return self.integrations(manifest) | {
            'category': manifest.plugin_type, 'plugin_type': manifest.plugin_type,
            'key': key, 'enabled': node.enabled, 'active': node.active, 'error': node.error,
            'requires': [ref.model_dump() | {'key': ref.key,
                      'available': _problem(ref, self.nodes.get(ref.key)) is None}
                      for ref in manifest.requires],
            'provides': [cap.model_dump() for cap in manifest.provides],
            'required_by': self.dependents(key), 'enabled_dependents': enabled_dependents,
            'blocked_by': node.blocked_by, 'can_enable': not node.blocked_by,
            'can_disable': not enabled_dependents, 'can_uninstall': not node.required_by}
