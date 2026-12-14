"""Build bundled skill and activity plugin packages without caches or credentials."""

import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

EXTRA_FILES = {
    'bilibili_video': ('asr_worker.py',),
}


def _pack_directory(source: Path, target: Path, files: list[str]) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(target, 'w', compression=ZIP_DEFLATED) as archive:
        for name in sorted(files):
            file = source / name
            if file.is_symlink() or not file.is_file():
                raise ValueError(f'Bundled source missing or linked: {file}')
            info = ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            archive.writestr(info, file.read_bytes())
    return target


def package_skills(root: Path, output: Path) -> list[Path]:
    skills_dir = root / 'plugins' / 'skills'
    out_dir = output / 'skills'
    packages = []
    for source in sorted(skills_dir.iterdir()):
        if not source.is_dir() or source.is_symlink():
            continue
        manifest = json.loads((source / 'plugin.json').read_text(encoding='utf-8'))
        names = ['plugin.json', 'main.py', 'README.md', *EXTRA_FILES.get(source.name, ())]
        target = out_dir / f'{source.name}-{manifest["version"]}.zip'
        packages.append(_pack_directory(source, target, names))
    return packages


def package_activities(root: Path, output: Path) -> list[Path]:
    activities_dir = root / 'plugins' / 'activities'
    if not activities_dir.is_dir():
        return []
    out_dir = output / 'activities'
    packages = []
    for source in sorted(activities_dir.iterdir()):
        if not source.is_dir() or source.is_symlink():
            continue
        manifest = json.loads((source / 'plugin.json').read_text(encoding='utf-8'))
        names = ['plugin.json', 'README.md']
        target = out_dir / f'{source.name}-{manifest["version"]}.zip'
        packages.append(_pack_directory(source, target, names))
    return packages


def package_all(root: Path, output: Path) -> list[Path]:
    return [*package_skills(root, output), *package_activities(root, output)]


if __name__ == '__main__':
    project = Path(__file__).resolve().parents[1]
    for package in package_all(project, project / 'dist'):
        print(package.relative_to(project / 'dist'))
