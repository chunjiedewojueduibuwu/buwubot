import hashlib
import importlib.util
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from buwubot.skill_plugins import ActivityManifest, Manifest


def test_bundled_skill_build_is_repeatable_and_excludes_local_files(tmp_path):
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('package_skills', root / 'scripts/package_skills.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    skills = module.package_skills(root, tmp_path)
    activities = module.package_activities(root, tmp_path)
    capabilities = module.package_capabilities(root, tmp_path)
    assert (len(skills), len(capabilities), len(activities)) == (4, 4, 2)
    expected_skill_ids = sorted(
        Manifest.model_validate_json((d / 'plugin.json').read_text(encoding='utf-8')).id
        for d in (root / 'plugins' / 'skills').iterdir()
        if d.is_dir() and not d.is_symlink()
    )
    expected_activity_ids = sorted(
        ActivityManifest.model_validate_json((d / 'plugin.json').read_text(encoding='utf-8')).id
        for d in (root / 'plugins' / 'activities').iterdir()
        if d.is_dir() and not d.is_symlink()
    )
    assert expected_skill_ids
    assert expected_activity_ids
    skill_ids = []
    activity_ids = []
    capability_ids = []
    before = {p: hashlib.sha256(p.read_bytes()).digest() for p in [*skills, *activities, *capabilities]}
    for package in capabilities:
        with ZipFile(package) as archive:
            manifest = Manifest.model_validate_json(archive.read('plugin.json'))
            assert manifest.plugin_type == 'capability'
            capability_ids.append(manifest.id)
            if manifest.id == 'voice_tts':
                assert package == tmp_path / 'capabilities/voice_tts-1.0.0.zip'
                assert manifest.host_binding and manifest.name == '语音合成'
                raw = json.loads(archive.read('plugin.json'))
                assert all(field['name'] != 'qq_voice_mode' for field in raw['settings'])
                assert [(c.name, c.version) for c in manifest.provides] == [('audio.synthesize', 1)]
                assert set(archive.namelist()) == {'plugin.json', 'README.md'}
            if manifest.id == 'asr':
                assert package == tmp_path / 'capabilities/asr-1.0.0.zip'
                assert manifest.host_binding and manifest.name == '语音识别'
                assert [(c.name, c.version) for c in manifest.provides] == [('audio.transcribe', 1)]
                assert {f.name: (f.type, f.default, f.label) for f in manifest.settings} == {
                    'asr_python': ('string', '', '解释器路径'),
                    'asr_model_dir': ('string', '', '语音模型目录'),
                }
                assert set(archive.namelist()) == {'plugin.json', 'README.md'}
            if manifest.id == "stickers":
                assert {f.name: (f.type, f.default, f.label) for f in manifest.settings} == {
                    "sticker_total": ("integer", 200, "表情包上限"),
                    "sticker_per_category": ("integer", 20, "每类上限"),
                }
            assert set(archive.namelist()) == {*manifest.package_files, 'README.md'}
    assert set(capability_ids) == {'vision', 'stickers', 'asr', 'voice_tts'}
    assert sorted(capability_ids) == sorted(
        Manifest.model_validate_json(path.read_bytes()).id
        for path in (root / 'plugins/capabilities').glob('*/plugin.json'))
    for package in skills:
        with ZipFile(package) as archive:
            manifest = Manifest.model_validate_json(archive.read('plugin.json'))
            skill_ids.append(manifest.id)
            assert manifest.plugin_type == 'tool'
            expected = {'plugin.json', manifest.entrypoint, 'README.md', *manifest.files}
            if manifest.id == 'bilibili_video':
                assert manifest.version == '1.3.0' and 'asr_worker.py' not in archive.namelist()
                assert {(c.name, c.version) for c in manifest.optional_capabilities} == {
                    ('vision.understand', 1), ('audio.transcribe', 1)}
                assert {f.name: (f.type, f.default) for f in manifest.settings} == {
                    'allow_frames': ('boolean', True), 'allow_audio': ('boolean', True)}
                assert {c.name: c.handler for c in manifest.provides} == {
                    'learning.read': 'video_read', 'learning.discover': 'video_discover'}
            assert set(archive.namelist()) == expected
            assert manifest.entrypoint in expected
    assert 'bilibili_video' in skill_ids
    assert sorted(skill_ids) == expected_skill_ids
    for package in activities:
        with ZipFile(package) as archive:
            manifest = ActivityManifest.model_validate_json(archive.read('plugin.json'))
            activity_ids.append(manifest.id)
            assert manifest.kind == 'activity'
            if manifest.id == 'qq':
                assert not manifest.requires
                assert ('audio.synthesize', 1) in {
                    (c.name, c.version) for c in manifest.optional_capabilities}
            if manifest.id == 'learning':
                assert manifest.name == '自主学习' and not manifest.requires
                assert [(c.name, c.version) for c in manifest.optional_capabilities] == [
                    ('learning.read', 1), ('learning.discover', 1)]
            assert set(archive.namelist()) == {'plugin.json', 'README.md', *manifest.files}
    assert 'learning' in activity_ids and sorted(activity_ids) == expected_activity_ids
    again = module.package_all(root, tmp_path)
    assert before == {p: hashlib.sha256(p.read_bytes()).digest() for p in again}


@pytest.mark.parametrize('kind', ['skills', 'activities', 'capabilities'])
def test_declarative_package_files(tmp_path, kind):
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('package_skills', root / 'scripts/package_skills.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output = tmp_path / 'dist'
    assert module.package_all(tmp_path, output) == []
    source = tmp_path / 'plugins' / kind / 'demo'
    (source / 'data').mkdir(parents=True)
    sample = 'activities/qq' if kind == 'activities' else 'skills/dice'
    manifest = json.loads((root / 'plugins' / sample / 'plugin.json').read_text(encoding='utf-8'))
    manifest.update(id='demo', files=['data/help.txt'])
    names = ['README.md', 'data/help.txt']
    if kind == 'capabilities':
        manifest.update(kind='capability', plugin_type='capability', tools=[], commands=[],
                        hooks={'reply.context': 'add_context'})
    if kind != 'activities':
        manifest['entrypoint'] = 'custom.py'
        names.append('custom.py')
    (source / 'plugin.json').write_text(json.dumps(manifest), encoding='utf-8')
    for name in [*names, 'ignored.txt']:
        (source / name).write_text(name, encoding='utf-8')
    package, = module.package_all(tmp_path, output)
    assert package.parent == output / kind
    with ZipFile(package) as archive:
        assert archive.namelist() == sorted([*names, 'plugin.json'])
    (source / 'data' / 'help.txt').unlink()
    with pytest.raises(ValueError, match='missing'):
        module.package_all(tmp_path, output)


def test_packager_rejects_linked_parent(tmp_path):
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('package_skills', root / 'scripts/package_skills.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = tmp_path / 'plugins' / 'activities' / 'demo'
    source.mkdir(parents=True)
    manifest = json.loads((root / 'plugins/activities/qq/plugin.json').read_text(encoding='utf-8'))
    manifest['files'] = ['data/help.txt']
    (source / 'plugin.json').write_text(json.dumps(manifest), encoding='utf-8')
    (source / 'README.md').write_text('README')
    real = source / 'real'
    real.mkdir()
    (real / 'help.txt').write_text('text')
    try:
        (source / 'data').symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip('Directory symlinks unavailable')
    with pytest.raises(ValueError, match='linked'):
        module.package_all(tmp_path, tmp_path / 'dist')
