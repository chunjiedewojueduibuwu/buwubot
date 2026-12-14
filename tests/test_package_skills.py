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
    assert len(skills) == 3
    assert len(activities) == 1
    before = {p.name: hashlib.sha256(p.read_bytes()).digest() for p in [*skills, *activities]}
    for package in skills:
        with ZipFile(package) as archive:
            manifest = Manifest.model_validate_json(archive.read('plugin.json'))
            expected = {'plugin.json', 'main.py', 'README.md'}
            if manifest.id == 'bilibili_video':
                expected.add('asr_worker.py')
            assert set(archive.namelist()) == expected
            assert manifest.entrypoint in expected
    for package in activities:
        with ZipFile(package) as archive:
            manifest = ActivityManifest.model_validate_json(archive.read('plugin.json'))
            assert manifest.kind == 'activity'
            assert set(archive.namelist()) == {'plugin.json', 'README.md'}
    again = module.package_all(root, tmp_path)
    assert before == {p.name: hashlib.sha256(p.read_bytes()).digest() for p in again}
