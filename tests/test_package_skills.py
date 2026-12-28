import hashlib
import importlib.util
from pathlib import Path
from zipfile import ZipFile

from buwubot.skill_plugins import ActivityManifest, Manifest


def test_bundled_skill_build_is_repeatable_and_excludes_local_files(tmp_path):
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('package_skills', root / 'scripts/package_skills.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    skills = module.package_skills(root, tmp_path)
    activities = module.package_activities(root, tmp_path)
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
    before = {p.name: hashlib.sha256(p.read_bytes()).digest() for p in [*skills, *activities]}
    for package in skills:
        with ZipFile(package) as archive:
            manifest = Manifest.model_validate_json(archive.read('plugin.json'))
            skill_ids.append(manifest.id)
            expected = {'plugin.json', 'main.py', 'README.md'}
            if manifest.id == 'bilibili_video':
                expected.add('asr_worker.py')
            assert set(archive.namelist()) == expected
            assert manifest.entrypoint in expected
    assert sorted(skill_ids) == expected_skill_ids
    for package in activities:
        with ZipFile(package) as archive:
            manifest = ActivityManifest.model_validate_json(archive.read('plugin.json'))
            activity_ids.append(manifest.id)
            assert manifest.kind == 'activity'
            assert set(archive.namelist()) == {'plugin.json', 'README.md'}
    assert sorted(activity_ids) == expected_activity_ids
    again = module.package_all(root, tmp_path)
    assert before == {p.name: hashlib.sha256(p.read_bytes()).digest() for p in again}
