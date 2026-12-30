"""Build deterministic packages containing only the files declared by each plugin."""

import sys
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def _package(root: Path, output: Path, kind: str) -> list[Path]:
    from buwubot.skill_plugins import ActivityManifest, Manifest, package_file

    model = ActivityManifest if kind == 'activities' else Manifest
    directory = root / 'plugins' / kind
    if any(p.is_symlink() or p.is_junction() for p in (directory.parent, directory)):
        raise ValueError(f'linked plugin directory: {directory}')
    if not directory.is_dir():
        return []
    packages = []
    for source in sorted(directory.iterdir()):
        if source.is_symlink() or source.is_junction():
            raise ValueError(f'linked plugin directory: {source}')
        if not source.is_dir():
            continue
        path = package_file(source, 'plugin.json')
        if path.stat().st_size > 65536:
            raise ValueError('oversized plugin manifest')
        manifest = model.model_validate_json(path.read_bytes())
        if kind == 'capabilities' and manifest.plugin_type != 'capability':
            raise ValueError('capability package must declare its plugin type')
        files = [*manifest.package_files, 'README.md']
        buffer = BytesIO()
        size = 0
        with ZipFile(buffer, 'w') as archive:
            for name in sorted(files):
                path = package_file(source, name)
                size += path.stat().st_size
                if size > 16 * 1024 * 1024 or len(files) > 128:
                    raise ValueError('expanded plugin package exceeds limits')
                info = ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
                info.create_system = 3
                archive.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)
        if buffer.tell() > 8 * 1024 * 1024:
            raise ValueError('plugin package exceeds 8 MiB')
        target = output / kind / f'{source.name}-{manifest.version}.zip'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(buffer.getvalue())
        packages.append(target)
    return packages


def package_skills(root: Path, output: Path) -> list[Path]:
    return _package(root, output, 'skills')


def package_activities(root: Path, output: Path) -> list[Path]:
    return _package(root, output, 'activities')


def package_capabilities(root: Path, output: Path) -> list[Path]:
    return _package(root, output, 'capabilities')


def package_all(root: Path, output: Path) -> list[Path]:
    return [*package_skills(root, output), *package_activities(root, output),
            *package_capabilities(root, output)]


if __name__ == '__main__':
    project = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project / 'src'))
    for package in package_all(project, project / 'dist'):
        print(package.relative_to(project / 'dist'))
