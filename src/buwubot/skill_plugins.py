"""Local skill packages: static installation, durable settings, isolated invocation."""

import asyncio
import base64
import binascii
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
import zipfile
from contextlib import asynccontextmanager, contextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Literal, NamedTuple

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .capabilities import HookName, tool_destination
from .channels import builtin_channels
from .config import Settings
from .coordinator import require_coordinator
from .media_capabilities import (
    ASR,
    HOST_CAPABILITIES,
    STICKERS,
    TTS,
    VISION,
    normalize_tts_config,
    sticker_limits,
    validate_sticker_limits,
    vision_api_key,
    vision_base_url,
)
from .plugin_catalog import PluginCatalog
from .plugin_compat import legacy_capabilities
from .process_tree import contain_process
from .store import Conflict
from .tools import ToolRegistry, ToolResult

BUILTIN_TOOLS = frozenset({'qq_operation', 'learning_schedule', 'search_chat_history'})
RESERVED = {'con', 'prn', 'aux', 'nul', *(f'com{n}' for n in range(1,10)),
            *(f'lpt{n}' for n in range(1,10))}


class Setting(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(pattern=r'^[a-z][a-z0-9_]{0,63}$')
    label: str = Field(min_length=1,max_length=80)
    type: Literal['string','integer','boolean']
    default: str | int | bool | None = None
    secret: bool = False

    def value(self, value):
        expected = {'string':str,'integer':int,'boolean':bool}[self.type]
        if type(value) is not expected or (isinstance(value,str) and len(value) > 6000):
            raise ValueError('invalid plugin setting value')
        return value

    @model_validator(mode='after')
    def check_default(self):
        if self.secret and (self.type != 'string' or self.default not in (None,'')):
            raise ValueError('secret settings cannot contain packaged defaults')
        if self.default is None:
            self.default = {'string':'','integer':0,'boolean':False}[self.type]
        self.value(self.default)
        return self


class SkillTool(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(pattern=r'^[a-z][a-z0-9_]{0,63}$')
    description: str = Field(min_length=1,max_length=1000)
    input: dict
    continuation: bool = Field(default=False, strict=True)
    timeout: int = Field(default=25, ge=5, le=900)
    interruptible: bool = Field(default=True, strict=True)
    required_delivery: Literal['images', 'videos'] | None = None


class SkillCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(pattern=r'^[a-z][a-z0-9_]{0,63}$')
    prefixes: list[str] = Field(min_length=1, max_length=16)
    description: str = Field(min_length=1, max_length=300)
    direct_reply: bool = Field(default=True, strict=True)
    uses_reference_images: bool = Field(default=False, strict=True)
    timeout: int = Field(default=8, ge=3, le=900)
    ack_reply: str = Field(default='', max_length=200)

    @model_validator(mode='after')
    def check_prefixes(self):
        cleaned = []
        for item in self.prefixes:
            prefix = item.strip()
            if not prefix or len(prefix) > 32 or any(ch.isspace() for ch in prefix):
                raise ValueError('invalid command prefix')
            cleaned.append(prefix)
        self.prefixes = list(dict.fromkeys(cleaned))
        return self


PluginKind = Literal['skill', 'tool', 'capability', 'activity']


def plugin_key(kind: PluginKind, pid: str) -> str:
    # Tools and capabilities share the v1 table, dependency namespace and route.
    return ('activity:' if kind == 'activity' else 'skill:') + pid


class PluginRef(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: PluginKind
    id: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,39}$')
    version: str = Field(default='', max_length=128)

    @property
    def key(self):
        return plugin_key(self.kind, self.id)

    @model_validator(mode='after')
    def check_reference(self):
        if self.id in RESERVED:
            raise ValueError('reserved plugin ID')
        if self.version:
            if any(not part.strip() for part in self.version.split(',')):
                raise ValueError('empty version constraint')
            SpecifierSet(self.version)
        return self

    def accepts(self, version):
        if not self.version:
            return True
        try:
            return Version(version) in SpecifierSet(self.version)
        except InvalidVersion:
            return False


class CapabilitySpec(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(pattern=r'^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$', max_length=100)
    version: int = Field(default=1, strict=True, ge=1, le=65535)
    handler: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9_]{0,63}$')


def _validate_path(name: str):
    if (any(c in name for c in '\\:<>"|?*') or any(ord(c) < 32 for c in name)
            or any(p in {'', '.', '..'} or p.endswith(('.', ' '))
                   or p.split('.')[0].casefold() in RESERVED for p in name.split('/'))):
        raise ValueError('unsafe plugin archive path')


def package_file(root: Path, name: str) -> Path:
    """Check each component before following it, including directory links on Windows."""
    _validate_path(name)
    path = root
    for part in name.split('/'):
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f'linked plugin file: {name}')
    if not path.is_file():
        raise ValueError(f'missing plugin file: {name}')
    return path


class PluginManifest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    plugin_type: Literal['activity', 'tool', 'capability']
    format_version: Literal[1]
    id: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,39}$')
    name: str = Field(min_length=1,max_length=80)
    version: str = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9._+-]{0,63}$')
    description: str = Field(min_length=1,max_length=1000)
    requires: list[PluginRef] = Field(default_factory=list, max_length=32)
    optional_requires: list[PluginRef] = Field(default_factory=list, max_length=32)
    provides: list[CapabilitySpec] = Field(default_factory=list, max_length=32)
    optional_capabilities: list[CapabilitySpec] = Field(default_factory=list, max_length=32)
    files: list[str] = Field(default_factory=list, max_length=125)

    @property
    def key(self):
        return plugin_key(self.kind, self.id)

    @model_validator(mode='before')
    @classmethod
    def classify(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        kind = data.get('kind', 'skill')
        category = data.pop('category', None)
        declared = data.get('plugin_type', category or kind)
        if declared == 'skill':
            declared = 'tool'
        if category and category != declared:
            raise ValueError('conflicting plugin categories')
        if 'kind' not in data and declared == 'activity':
            data['kind'] = kind = 'activity'
        if kind != declared and not (kind == 'skill' and declared in ('tool', 'capability')):
            raise ValueError('inconsistent plugin kind and type')
        data['plugin_type'] = declared
        return data

    @property
    def package_files(self):
        entrypoint = getattr(self, 'entrypoint', None)
        return ['plugin.json', *([entrypoint] if entrypoint else []), *self.files]

    @field_validator('files')
    @classmethod
    def check_files(cls, files):
        for name in files:
            if len(name) > 240:
                raise ValueError('plugin file path too long')
            _validate_path(name)
        return files

    @model_validator(mode='after')
    def check_declarations(self):
        if self.id in RESERVED:
            raise ValueError('reserved plugin ID')
        refs = [ref.key for ref in self.requires + self.optional_requires]
        if self.key in refs or len(set(refs)) != len(refs):
            raise ValueError('self reference or duplicate plugin dependency')
        caps = [(c.name, c.version) for c in self.provides + self.optional_capabilities]
        if len(set(caps)) != len(caps):
            raise ValueError('duplicate capability')
        paths = [name.casefold() for name in [*self.package_files, 'README.md']]
        if len(set(paths)) != len(paths):
            raise ValueError('duplicate plugin file')
        for name in paths:
            _validate_path(name)
        return self


class Manifest(PluginManifest):
    kind: Literal['skill', 'tool', 'capability'] = 'skill'
    entrypoint: str | None = Field(default=None, pattern=r'^[a-zA-Z_][a-zA-Z0-9_]*\.py$')
    tools: list[SkillTool] = Field(default_factory=list, max_length=16)
    hooks: dict[HookName, str] = Field(default_factory=dict)
    commands: list[SkillCommand] = Field(default_factory=list, max_length=8)
    settings: list[Setting] = Field(default_factory=list,max_length=32)

    @property
    def host_binding(self):
        return self.entrypoint is None

    @property
    def sticker_settings(self):
        return self.host_binding and self.provides[0].name == STICKERS and bool(self.settings)

    def validate_host_config(self, config):
        if not self.host_binding:
            return
        if self.provides[0].name == TTS:
            config.update(normalize_tts_config({
                f.name: f.value(config.get(f.name, f.default)) for f in self.settings
            }))
            return
        for field in self.settings:
            value = field.value(config.get(field.name, field.default))
            if self.provides[0].name == ASR:
                if not value.isprintable():
                    raise ValueError('invalid speech runtime path')
                config[field.name] = value.strip()
            elif field.name == 'vision_base_url':
                config[field.name] = vision_base_url(value)
            elif field.name == 'vision_api_key':
                config[field.name] = vision_api_key(value)
        if self.sticker_settings:
            validate_sticker_limits(config)

    @model_validator(mode='after')
    def check_names(self):
        if self.host_binding:
            # Declarative packages select an existing driver. Never import code from a ZIP.
            if (self.plugin_type != 'capability' or self.tools or self.commands or self.hooks
                    or len(self.provides) != 1 or self.provides[0].handler):
                raise ValueError('invalid host capability declaration')
            cap = self.provides[0]
            fields = HOST_CAPABILITIES.get((cap.name, cap.version))
            if cap.name == STICKERS and not self.settings and fields is not None:
                return self  # Installed v1 packages predating capacity settings.
            if cap.name == VISION and fields is not None and len(self.settings) == 1:
                fields = {'vision_model': 'string'}  # Installed v1 packages without gateway settings.
            if cap.name == TTS and fields and not any(f.name == 'qq_voice_mode' for f in self.settings):
                # Existing v1 installations can opt in without reinstalling or losing settings.
                self.settings.append(Setting(name='qq_voice_mode', label='QQ语音策略',
                                             type='string', default='off'))
            if (fields is None or len(self.settings) != len(fields)
                    or {f.name: f.type for f in self.settings} != fields
                    or any(f.secret != (f.name in {'vision_api_key', 'tts_api_key'})
                           for f in self.settings)):
                raise ValueError('unknown host capability or invalid settings')
            # A package must never choose where to send the user's inherited gateway key.
            if any(f.name == 'vision_base_url' and f.default for f in self.settings):
                raise ValueError('vision gateway must be configured by the user')
            if cap.name == ASR and any(f.default for f in self.settings):
                raise ValueError('speech runtime paths must be configured by the user')
            if cap.name == TTS:
                defaults = normalize_tts_config({f.name: f.default for f in self.settings})
                if defaults['tts_base_url']:
                    raise ValueError('speech synthesis URL must be configured by the user')
                if defaults['qq_voice_mode'] != 'off':
                    raise ValueError('QQ voice delivery must be enabled by the user')
                for field in self.settings:
                    field.default = defaults[field.name]
            if cap.name == STICKERS:
                validate_sticker_limits({f.name: f.default for f in self.settings})
            return self
        if self.hooks and self.plugin_type != 'capability':
            raise ValueError('only capability plugins may subscribe to hooks')
        if any(not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', name) for name in self.hooks.values()):
            raise ValueError('invalid hook handler')
        if not self.tools and not self.hooks and not self.commands:
            raise ValueError('plugin requires a tool, command or lifecycle hook')
        names = {tool.name for tool in self.tools}
        if any(cap.handler and cap.handler not in names for cap in self.provides):
            raise ValueError('capability handler must be a declared tool')
        for values in (self.tools,self.commands,self.settings):
            if len({item.name for item in values}) != len(values):
                raise ValueError('duplicate plugin field name')
        # Validate tool declarations without executing supplied code.
        probe = ToolRegistry()
        for tool in self.tools:
            probe.register(tool.name,lambda _:None,description=tool.description,input_schema=tool.input,
                           continuation=tool.continuation,timeout=min(1800, max(30, tool.timeout)),
                           interruptible=tool.interruptible)
        return self


class ActivityManifest(PluginManifest):
    kind: Literal['activity']
    channel_id: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,39}$')

    @model_validator(mode='after')
    def check_id(self):
        if self.channel_id in RESERVED:
            raise ValueError('reserved plugin ID')
        return self


class UnreadableManifest(PluginManifest):
    """Display-only metadata for a damaged database row. Never accepted from a ZIP."""
    kind: Literal['skill', 'activity']
    channel_id: str | None = None
    tools: list[SkillTool] = Field(default_factory=list)
    settings: list[Setting] = Field(default_factory=list)


def _validate_archive_entries(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    entries = archive.infolist()
    if len(entries) > 128 or sum(entry.file_size for entry in entries) > 16 * 1024 * 1024:
        raise ValueError('expanded plugin package exceeds limits')
    seen = set()
    for entry in entries:
        name = entry.orig_filename.removesuffix('/')
        _validate_path(name)
        if (name.casefold() in seen or
                stat.S_IFMT(entry.external_attr >> 16) not in {0,stat.S_IFREG,stat.S_IFDIR}):
            raise ValueError('unsafe or duplicate plugin archive path')
        seen.add(name.casefold())
    if 'plugin.json' not in archive.namelist() or archive.getinfo('plugin.json').file_size > 65536:
        raise ValueError('missing or oversized plugin manifest')
    return entries


class InstalledPlugins:
    def _register(self, kind, catalog):
        # Standalone managers sharing a Store also share dependency checks.
        self.catalog = catalog or getattr(self.store, 'plugin_catalog', None) or PluginCatalog(self.store)
        self.store.plugin_catalog = self.catalog
        self.kind = kind
        self.catalog.register(kind, self)
        if catalog is None:
            self.catalog.refresh()

    def load_manifest(self, row):
        try:
            manifest = self.manifest_type.model_validate_json(row['manifest'])
            if manifest.id != row['id']:
                raise ValueError('inconsistent installed plugin id')
        except ValueError:
            # Keep damaged rows visible and removable, without exposing any saved configuration.
            manifest = UnreadableManifest(format_version=1, kind=self.kind, id=row['id'],
                channel_id=row['id'] if self.kind == 'activity' else None,
                version='unknown', name=row['id'], description='插件清单损坏')
            return manifest, '已安装插件清单损坏，请检查数据库或重新安装'
        if inferred := legacy_capabilities(manifest):
            manifest.provides = [CapabilitySpec(name=name, handler=handler)
                                 for name, handler in inferred.items()]
        return manifest, None

    def check_files(self, digest, manifest):
        folder = self._package_path(digest)
        for name in manifest.package_files:
            path = package_file(folder, name)
            if name == 'plugin.json':
                if path.stat().st_size > 65536:
                    raise ValueError('oversized installed manifest')
                original = self.manifest_type.model_validate_json(path.read_bytes())
                if (original.key != manifest.key or original.version != manifest.version
                        or original.plugin_type != manifest.plugin_type):
                    raise ValueError('installed manifest mismatch')

    @contextmanager
    def _installation(self, package):
        """Validate both kinds before publishing files. Roll back newly staged objects on failure."""
        require_coordinator()
        if len(package) > 8 * 1024 * 1024:
            raise ValueError('plugin package exceeds 8 MiB')
        try:
            archive = zipfile.ZipFile(io.BytesIO(package))
        except zipfile.BadZipFile:
            raise ValueError('invalid plugin ZIP package') from None
        with archive:
            entries = _validate_archive_entries(archive)
            manifest = self.manifest_type.model_validate_json(archive.read('plugin.json'))
            if not set(manifest.package_files) <= set(archive.namelist()):
                raise ValueError('declared plugin file is missing')
            digest = hashlib.sha256(package).hexdigest()
            folder = self._package_path(digest)
            created = False
            try:
                with self.store.transaction() as db:
                    self.catalog.guard_install(manifest)
                    yield db, manifest, digest
                    if not folder.exists():
                        with tempfile.TemporaryDirectory(prefix='.stage-', dir=self.directory) as stage:
                            for entry in entries:
                                target = Path(stage) / entry.filename
                                if entry.is_dir():
                                    target.mkdir(parents=True, exist_ok=True)
                                else:
                                    target.parent.mkdir(parents=True, exist_ok=True)
                                    target.write_bytes(archive.read(entry))
                            Path(stage).replace(folder)
                            created = True
                    self.check_files(digest, manifest)
            except BaseException:
                if created:
                    self._safe_remove(folder)
                raise
        self.catalog.refresh()

    def _package_path(self, digest: str) -> Path:
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('invalid package digest')
        path = self.objects / digest
        if path.is_symlink() or path.is_junction() or path.resolve().parent != self.objects.resolve():
            raise ValueError('package path escapes the plugin directory')
        return path

    def _safe_remove(self, path: Path):
        path = path.resolve()
        if path.parent != self.objects.resolve() or not re.fullmatch(r'[0-9a-f]{64}', path.name):
            raise ValueError('refusing deletion outside the plugin workspace')
        if path.exists():
            shutil.rmtree(path)


class _Registration(NamedTuple):
    digest: str
    revision: int
    enabled: bool
    manifest: Manifest


class SkillPlugins(InstalledPlugins):
    manifest_type = Manifest

    def __init__(self,store,tools: ToolRegistry,directory: Path, *, media=None, catalog=None):
        self.store,self.tools = store,tools
        self.media = media
        self.directory = Path(directory).resolve()
        self.objects = self.directory / 'objects'
        self.objects.mkdir(parents=True,exist_ok=True)
        self.active_calls = {}
        self.call_timeout = 25
        self._owned,self._commands,self._attached,self._retired = {},{},{},set()
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        with store.transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS skill_plugins('
                'id TEXT PRIMARY KEY,manifest TEXT NOT NULL,digest TEXT NOT NULL,'
                'config TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 0,revision INTEGER NOT NULL DEFAULT 1)')
        self._register('skill', catalog)

    def _record(self,pid,expected_revision=None):
        rows = self.store.rows('SELECT * FROM skill_plugins WHERE id=?',(pid,))
        if not rows:
            raise KeyError(pid)
        row = dict(rows[0])
        if expected_revision is not None and row['revision'] != expected_revision:
            raise Conflict('plugin configuration changed; refresh before editing')
        return row

    def _public(self,row):
        manifest = self.catalog.nodes['skill:' + row['id']].manifest
        try:
            config = json.loads(row['config'])
        except ValueError:
            config = {}
        if not isinstance(config, dict):
            config = {}
        if isinstance(manifest, Manifest) and manifest.sticker_settings:
            config = sticker_limits(self.store.settings()[0], config)
        secrets = {field.name for field in manifest.settings if field.secret}
        return manifest.model_dump() | self.catalog.describe(manifest.key) | {
            'installed':True, 'revision':row['revision'],
            'config':{f.name: config[f.name] for f in manifest.settings if not f.secret and f.name in config},
            'secret_fields_set':sorted(k for k in secrets if config.get(k))}

    def list(self):
        return [self._public(dict(row)) for row in self.store.rows('SELECT * FROM skill_plugins ORDER BY id')]

    def _detach(self,pid):
        self.catalog.hooks.unregister(plugin_key('skill', pid))
        self._attached.pop(pid, None)
        for name in self._owned.pop(pid,[]):
            self.tools.unregister(name)
        self._commands.pop(pid, None)
        self._semaphores.pop(pid, None)

    def _attach(self,row,manifest):
        stamp = _Registration(row['digest'], row['revision'], row['enabled'], manifest)
        if self._attached.get(row['id']) == stamp:
            return None
        self._detach(row['id'])
        try:
            if any(tool.name in BUILTIN_TOOLS for tool in manifest.tools):
                raise ValueError('tool name belongs to a built-in tool')
            config = json.loads(row['config'])
            if not isinstance(config, dict):
                raise TypeError('invalid plugin config')
            manifest.validate_host_config(config)
            if isinstance(config.get('max_concurrency'), int) and type(config.get('max_concurrency')) is int:
                limit = max(1, min(10, config['max_concurrency']))
                self._semaphores[row['id']] = asyncio.Semaphore(limit)
            has_limit = row['id'] in self._semaphores
            self._owned[row['id']] = []
            for tool in manifest.tools:
                handler = partial(self._run,row['digest'],manifest,config,tool.name)
                reg_timeout = min(1800, max(30, tool.timeout * (3 if has_limit else 1)))
                self.tools.register(tool.name,handler,description=tool.description,input_schema=tool.input,
                                    continuation=tool.continuation,timeout=reg_timeout,
                                    internal=manifest.plugin_type == 'capability',
                                    interruptible=tool.interruptible, required_delivery=tool.required_delivery)
                self._owned[row['id']].append(tool.name)
                if not row['enabled']:
                    self.tools.disable(tool.name)
            if row['enabled'] and manifest.commands:
                self._commands[row['id']] = [
                    (row['digest'], manifest, config, cmd)
                    for cmd in manifest.commands
                ]
            if row['enabled']:
                for hook, name in manifest.hooks.items():
                    handler = partial(self._run_hook, row['digest'], manifest, config, hook, name)
                    self.catalog.hooks.register(hook, handler, owner=manifest.key)
            self._attached[row['id']] = stamp
        except (ValueError, TypeError, OSError, KeyError):
            self._detach(row['id'])
            return '插件文件或声明无法载入，请检查后重新安装'

    def match_command(self, text: str):
        raw = (text or '').lstrip()
        if not raw:
            return None
        candidates = []
        for pid, entries in self._commands.items():
            for digest, manifest, config, cmd in entries:
                if not cmd.direct_reply:
                    continue
                for prefix in cmd.prefixes:
                    candidates.append((len(prefix), prefix, pid, digest, manifest, config, cmd))
        candidates.sort(key=lambda item: item[0], reverse=True)
        lowered = raw.lower()
        for length, prefix, pid, digest, manifest, config, cmd in candidates:
            if not lowered.startswith(prefix.lower()):
                continue
            rest = raw[length:]
            # Avoid matching ASCII words like ".readme" against ".r"
            if rest and rest[0].isascii() and rest[0].isalpha():
                continue
            return {
                'plugin_id': pid,
                'digest': digest,
                'manifest': manifest,
                'config': config,
                'command': cmd,
                'prefix': raw[:length],
                'args_text': rest.strip(),
            }
        return None

    @asynccontextmanager
    async def _plugin_slot(self, pid: str):
        sem = self._semaphores.get(pid)
        if sem is None:
            yield
            return
        async with sem:
            yield

    @asynccontextmanager
    async def _stage_reference_images(self, work: Path, hashes):
        if not hashes:
            yield []
            return
        if not isinstance(hashes, list) or len(hashes) > 4:
            raise ValueError('invalid reference_images')
        if self.media is None:
            raise ValueError('media store unavailable for reference images')
        in_dir = work / 'inputs'
        in_dir.mkdir(parents=True, exist_ok=True)
        rel_paths: list[str] = []
        created: list[Path] = []
        try:
            for h in hashes:
                if not isinstance(h, str) or not re.fullmatch(r'[0-9a-f]{64}', h):
                    raise ValueError('invalid reference image hash')
                src = self.media.path(h)
                if not src.is_file():
                    raise ValueError('reference image file missing')
                dst = in_dir / f'{uuid.uuid4().hex}{src.suffix}'
                created.append(dst)
                copy = asyncio.create_task(asyncio.to_thread(shutil.copyfile, src, dst))
                try:
                    await asyncio.shield(copy)
                except asyncio.CancelledError:
                    # A cancelled await cannot stop the thread. Close the file before unlinking.
                    await asyncio.gather(copy, return_exceptions=True)
                    raise
                rel_paths.append(dst.relative_to(work).as_posix())
            yield rel_paths
        finally:
            for path in created:
                with suppress(OSError):
                    path.unlink(missing_ok=True)

    async def run_command(self, match: dict, *, text: str, sender_name: str = '',
                          user_id: str = '', group_id: str = '', is_group: bool = True,
                          reference_images=None) -> dict:
        cmd = match['command']
        work = (self.directory / 'data' / match['manifest'].id).resolve()
        work.mkdir(parents=True, exist_ok=True)
        request_obj = {
            'protocol_version': 1,
            'command': cmd.name,
            'prefix': match['prefix'],
            'args_text': match['args_text'],
            'raw_text': text,
            'sender_name': sender_name,
            'user_id': user_id,
            'group_id': group_id,
            'is_group': is_group,
            'config': match['config'],
        }
        async with (self._plugin_slot(match['manifest'].id),
                    self._stage_reference_images(work, reference_images) as rel_refs):
            request_obj['reference_images'] = rel_refs
            result = await self._exec_process(
                match['digest'], match['manifest'], request_obj, timeout=cmd.timeout)
        if not isinstance(result, dict):
            raise TypeError('plugin command result must be an object')
        handled = bool(result.get('handled'))
        reply = str(result.get('reply') or '').strip()[:2000]
        private_reply = str(result.get('private_reply') or '').strip()[:2000]
        images: list[str] = []
        videos: list[str] = []
        if handled and result.get('result_files'):
            images, videos = await asyncio.to_thread(
                self._import_result_files, work, result.get('result_files'))
        return {
            'handled': handled,
            'reply': reply,
            'private_reply': private_reply,
            'images': images,
            'videos': videos,
        }

    def install(self, package: bytes):
        with self._installation(package) as (db, manifest, digest):
            if any(tool.name in BUILTIN_TOOLS for tool in manifest.tools):
                raise ValueError('tool name belongs to a built-in tool')
            existing = {tool['name'] for tool in self.tools.definitions()}
            for node in self.catalog.nodes.values():
                if node.manifest.plugin_type != 'activity':
                    existing.update(tool.name for tool in node.manifest.tools)
            if any(tool.name in existing for tool in manifest.tools):
                raise ValueError('plugin tool name conflicts with an installed tool')
            # New sticker installations inherit legacy limits until explicitly configured.
            config = {} if manifest.sticker_settings else {field.name: field.default for field in manifest.settings}
            db.execute('INSERT INTO skill_plugins(id,manifest,digest,config) VALUES(?,?,?,?)',
                       (manifest.id, manifest.model_dump_json(), digest, json.dumps(config, ensure_ascii=False)))
        return self._public(self._record(manifest.id))

    def configure(self, pid, changes: dict, *, expected_revision: int, apply_sticker_limits=None):
        require_coordinator()
        row = self._record(pid,expected_revision)
        manifest = Manifest.model_validate_json(row['manifest'])
        fields = {field.name: field for field in manifest.settings}
        if set(changes) - fields.keys():
            raise ValueError('unknown plugin setting')
        config = json.loads(row['config']) | {key:fields[key].value(value) for key,value in changes.items()}
        manifest.validate_host_config(config)
        with self.store.transaction() as db:
            if manifest.sticker_settings and apply_sticker_limits and self.catalog.nodes[manifest.key].active:
                apply_sticker_limits(config)
            db.execute('UPDATE skill_plugins SET config=?,revision=revision+1 WHERE id=?',
                (json.dumps(config,ensure_ascii=False),pid))
        self.catalog.refresh()
        return self._public(self._record(pid))

    def set_enabled(self,pid,enabled: bool,*,expected_revision: int):
        require_coordinator()
        with self.store.transaction() as db:
            self._record(pid,expected_revision)
            self.catalog.guard('skill:' + pid, 'enable' if enabled else 'disable')
            db.execute('UPDATE skill_plugins SET enabled=?,revision=revision+1 WHERE id=?',(int(enabled),pid))
        self.catalog.refresh()
        return self._public(self._record(pid))

    def resume_jobs(self, plugin_ids):
        """Only retry calls parked specifically for unavailable handlers."""
        with self.store.transaction() as db:
            for pid in plugin_ids:
                for name in self._owned[pid]:
                    db.execute("UPDATE jobs SET state='pending',next_attempt=0,last_error=NULL "
                        "WHERE kind='tool' AND state='needs_attention' AND last_error=? "
                        "AND json_extract(payload,'$.tool_name')=?",
                        ('工具处理器未加载，请检查配置',name))

    def uninstall(self,pid,*,expected_revision: int):
        require_coordinator()
        with self.store.transaction() as db:
            row = self._record(pid,expected_revision)
            self.catalog.guard('skill:' + pid, 'uninstall')
            db.execute('DELETE FROM skill_plugins WHERE id=?',(pid,))
        self.catalog.refresh()
        if self.active_calls.get(row['digest']):
            self._retired.add(row['digest'])
        else:
            self._safe_remove(self._package_path(row['digest']))
        # Per-plugin operation data is retained for reinstall/resume, never mixed with persona memory.

    def _current_registration(self, digest, manifest):
        # Unrelated catalog refreshes retain the registration. Even a reinstall of
        # the same ZIP must not inherit calls waiting on the previous semaphore.
        current = self._attached.get(manifest.id)
        node = self.catalog.nodes.get(manifest.key)
        return (node is not None and node.active and current is not None and current.enabled
                and current.digest == digest and current.manifest is manifest)

    async def _exec_process(self, digest, manifest, request_obj, *, timeout=None):
        # Both command and tool callers hold their slot and have finished staging inputs.
        if not self._current_registration(digest, manifest):
            message = '技能已停用或配置已更改，未执行排队请求'
            if 'command' in request_obj:
                return {'handled': True, 'reply': message}
            return {'state': 'failed', 'message': message}
        request_obj['context'] = self.catalog.integrations(
            manifest, destination=request_obj.get('group_id') or tool_destination.get(),
            for_subprocess=True)
        request = json.dumps(request_obj, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if len(request) > 128 * 1024:
            raise ValueError('plugin request exceeds 128 KiB')
        folder = self._package_path(digest)
        work = self.directory / 'data' / manifest.id
        work.mkdir(parents=True,exist_ok=True)
        env = {key:value for key,value in os.environ.items() if key.upper() in
               {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP'}}
        launcher = ("import sys,runpy;assert sys.stdin.buffer.read(1)==b'\\n';"
                    "sys.path.insert(0,sys.argv[3]);sys.path.insert(0,sys.argv[1]);"
                    "runpy.run_path(sys.argv[2],run_name='__main__')")
        process = None
        close_tree = None
        self.active_calls[digest] = self.active_calls.get(digest,0) + 1
        try:
            async with asyncio.timeout(self.call_timeout if timeout is None else timeout):
                process = await asyncio.create_subprocess_exec(sys.executable,'-I','-X','utf8','-c',launcher,
                    str(folder),str(folder / manifest.entrypoint),str(Path(__file__).resolve().parent.parent),
                    cwd=work,env=env,
                    stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    start_new_session=os.name != 'nt',
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                close_tree = contain_process(process.pid)
                process.stdin.write(b'\n' + request)
                await process.stdin.drain()
                process.stdin.close()
                output = bytearray()
                while chunk := await process.stdout.read(8192):
                    output.extend(chunk)
                    if len(output) > 128 * 1024:
                        raise ValueError('plugin output exceeds 128 KiB')
                await process.wait()
                if process.returncode:
                    raise ValueError('plugin process failed')
                return json.loads(output)
        finally:
            if close_tree:
                close_tree()
            if process and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            self.active_calls[digest] -= 1
            if not self.active_calls[digest]:
                del self.active_calls[digest]
                if digest in self._retired:
                    self._retired.remove(digest)
                    if not self.store.rows('SELECT id FROM skill_plugins WHERE digest=?',(digest,)):
                        self._safe_remove(folder)

    async def _run_hook(self, digest, manifest, config, hook, name, event):
        request = {'protocol_version': 1, 'hook': hook, 'handler': name, 'arguments': event,
                   'group_id': event.get('group_id'), 'config': config}
        async with self._plugin_slot(manifest.id):
            return await self._exec_process(digest, manifest, request)

    async def _run(self,digest,manifest,config,name,arguments):
        declaration = next(tool for tool in manifest.tools if tool.name == name)
        work = (self.directory / 'data' / manifest.id).resolve()
        work.mkdir(parents=True, exist_ok=True)
        raw_refs = arguments.get('reference_images') if isinstance(arguments, dict) else None
        request_obj = {'protocol_version':1,'tool':name,'arguments':arguments,'config':config}
        async with (self._plugin_slot(manifest.id),
                    self._stage_reference_images(work, raw_refs) as rel_refs):
            if rel_refs:
                request_obj['reference_images'] = rel_refs
            result = await self._exec_process(
                digest, manifest, request_obj, timeout=declaration.timeout)
        if (isinstance(result,dict) and result.get('next_arguments') is not None
                and not declaration.continuation):
            raise ValueError('tool has no continuation permission')
        if isinstance(result, dict) and (result.get('assets') or result.get('result_files')):
            return await asyncio.to_thread(self._import_assets, result, work=work)
        return self._import_assets(result, work=work)

    def _import_result_files(self, work: Path, items):
        if not isinstance(items, list) or len(items) > 10:
            raise ValueError('invalid plugin result_files')
        if items and self.media is None:
            raise ValueError('media registration unavailable')
        images: list[str] = []
        videos: list[str] = []
        staged: list[tuple[str, bytes, Path]] = []
        for entry in items:
            if not isinstance(entry, dict) or set(entry) != {'kind', 'path'}:
                raise ValueError('invalid plugin result file entry')
            kind = entry['kind']
            rel = entry['path']
            if kind not in {'image', 'video'} or not isinstance(rel, str) or not rel or rel.startswith(('/', '\\')):
                raise ValueError('invalid plugin result file descriptor')
            candidate = (work / rel).resolve()
            if not candidate.is_relative_to(work) or candidate.is_symlink() or not candidate.is_file():
                raise ValueError('plugin result file path is invalid')
            content = candidate.read_bytes()
            if kind == 'image':
                self.media.inspect(content)
            else:
                self.media.inspect_video(content)
            staged.append((kind, content, candidate))
        for kind, content, candidate in staged:
            if kind == 'image':
                saved = self.media.save(content)
                if saved['hash'] not in images:
                    images.append(saved['hash'])
            else:
                saved = self.media.save_video(content)
                if saved['hash'] not in videos:
                    videos.append(saved['hash'])
            with suppress(OSError):
                candidate.unlink()
        return images, videos

    def _import_assets(self, result, *, work: Path | None = None):
        if not isinstance(result, dict):
            raise TypeError('plugin result must be an object')
        result = dict(result)
        assets = result.pop('assets', [])
        result_files = result.pop('result_files', [])
        if not isinstance(assets, list) or len(assets) > 10:
            raise ValueError('invalid plugin assets')
        if assets and (self.media is None or result.get('state') != 'succeeded'):
            raise ValueError('image registration unavailable or unfinished')
        if result_files and (self.media is None or work is None or result.get('state') != 'succeeded'):
            raise ValueError('result media registration unavailable or unfinished')
        decoded = {}
        for asset in assets:
            if (not isinstance(asset, dict) or set(asset) != {'hash', 'base64'}
                    or not isinstance(asset['hash'], str) or not isinstance(asset['base64'], str)
                    or len(asset['base64']) > 120000):
                raise ValueError('invalid inline image')
            try:
                content = base64.b64decode(asset['base64'], validate=True)
            except (ValueError, binascii.Error):
                raise ValueError('invalid image encoding') from None
            if hashlib.sha256(content).hexdigest() != asset['hash']:
                raise ValueError('image hash mismatch')
            self.media.inspect(content)
            decoded[asset['hash']] = content
        images = result.get('evidence_images', [])
        if not isinstance(images, list):
            raise TypeError('invalid image references')
        if any(not isinstance(image,str) for image in images):
            raise ValueError('invalid image reference')
        result['evidence_images'] = list(dict.fromkeys(images + list(decoded)))
        imported_images, imported_videos = (
            self._import_result_files(work, result_files) if result_files else ([], [])
        )
        if imported_images:
            existing_images = result.get('images', [])
            if not isinstance(existing_images, list):
                raise TypeError('invalid image references')
            result['images'] = list(dict.fromkeys([*existing_images, *imported_images]))
        if imported_videos:
            existing_videos = result.get('videos', [])
            if not isinstance(existing_videos, list):
                raise TypeError('invalid video references')
            result['videos'] = list(dict.fromkeys([*existing_videos, *imported_videos]))
        validated = ToolResult.model_validate(result).model_dump()
        # Validate the complete payload before registering any new image.
        for content in decoded.values():
            self.media.save(content)
        return validated



class ActivityPlugins(InstalledPlugins):
    manifest_type = ActivityManifest

    def __init__(self, store, directory: Path, *, catalog=None):
        self.store = store
        self.directory = Path(directory).resolve()
        self.objects = self.directory / 'objects'
        self.objects.mkdir(parents=True, exist_ok=True)
        with store.transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS activity_plugins('
                'id TEXT PRIMARY KEY,manifest TEXT NOT NULL,digest TEXT NOT NULL,'
                'revision INTEGER NOT NULL DEFAULT 1,enabled INTEGER NOT NULL DEFAULT 0)')
            if 'enabled' not in {row['name'] for row in db.execute('PRAGMA table_info(activity_plugins)')}:
                db.execute('ALTER TABLE activity_plugins ADD COLUMN enabled INTEGER NOT NULL DEFAULT 0')
                if store.settings()[0].qq_enabled:
                    db.execute("UPDATE activity_plugins SET enabled=1 "
                               "WHERE json_valid(manifest) AND json_extract(manifest,'$.channel_id')='qq'")
        self._register('activity', catalog)

    def resolve_channel(self, pid):
        node = self.catalog.nodes.get('activity:' + pid)
        return node.manifest.channel_id if node else pid

    def _record(self, pid, expected_revision=None):
        if 'activity:' + pid not in self.catalog.nodes and pid in self.catalog.activities:
            pid = self.catalog.activities[pid].manifest.id
        rows = self.store.rows('SELECT * FROM activity_plugins WHERE id=?', (pid,))
        if not rows:
            raise KeyError(pid)
        row = dict(rows[0])
        if expected_revision is not None and row['revision'] != expected_revision:
            raise Conflict('plugin configuration changed; refresh before editing')
        return row

    def _public(self, row):
        manifest = self.catalog.nodes['activity:' + row['id']].manifest
        return manifest.model_dump() | self.catalog.describe(manifest.key) | {
            'installed': True, 'revision': row['revision']}

    def list(self) -> list[dict]:
        return [self._public(dict(row)) for row in self.store.rows('SELECT * FROM activity_plugins ORDER BY id')]

    def installed_map(self) -> dict[str, dict]:
        return {item['channel_id']: item for item in self.list()}

    def is_installed(self, channel_id: str) -> bool:
        return channel_id in self.catalog.activities

    def is_enabled(self, channel_id: str) -> bool:
        node = self.catalog.activities.get(channel_id)
        return node is not None and node.enabled

    def is_active(self, channel_id: str) -> bool:
        node = self.catalog.activities.get(channel_id)
        return node is not None and node.active

    def set_enabled(self, pid, enabled: bool, *, expected_revision: int):
        require_coordinator()
        with self.store.transaction() as db:
            row = self._record(pid, expected_revision)
            channel = self.resolve_channel(row['id'])
            self.catalog.set_activity_enabled(db, row['id'], enabled)
            registry = self.catalog.channels or builtin_channels()
            field = registry.enabled_setting(channel) if channel in registry.activity_names else ''
            if field:
                settings, revision = self.store.settings()
                updated = Settings.model_validate(settings.storage() | {field: enabled})
                self.store.save_settings(updated, revision)
                self.store.event('config', '管理页面更新配置', {'fields': [field]})
        self.catalog.refresh()
        return self._public(self._record(row['id']))

    def install(self, package: bytes, *, known_channels: tuple[str, ...] | set[str]) -> dict:
        with self._installation(package) as (db, manifest, digest):
            if manifest.channel_id not in known_channels:
                raise ValueError('unsupported activity channel plugin')
            if self.is_installed(manifest.channel_id):
                raise Conflict('activity channel already installed')
            registry = self.catalog.channels or builtin_channels()
            # A legacy autonomous schedule can resume only after explicit installation.
            enabled = False
            if manifest.channel_id in registry.background and manifest.id == manifest.channel_id:
                field = registry.enabled_setting(manifest.channel_id)
                enabled = bool(field and getattr(self.store.settings()[0], field, False))
            db.execute('INSERT INTO activity_plugins(id,manifest,digest,enabled) VALUES(?,?,?,?)',
                       (manifest.id, manifest.model_dump_json(), digest, int(enabled)))
        return self._public(self._record(manifest.id))

    def uninstall(self, pid: str, *, expected_revision: int) -> dict:
        require_coordinator()
        with self.store.transaction() as db:
            row = self._record(pid, expected_revision)
            self.catalog.guard('activity:' + row['id'], 'uninstall')
            removed = self._public(row)
            db.execute('DELETE FROM activity_plugins WHERE id=?', (row['id'],))
        self.catalog.refresh()
        if not self.store.rows('SELECT id FROM activity_plugins WHERE digest=?', (row['digest'],)):
            self._safe_remove(self._package_path(row['digest']))
        return removed
