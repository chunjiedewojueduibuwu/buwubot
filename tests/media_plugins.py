"""Opt in explicitly, using the same v1 declarations as the installable ZIPs."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from buwubot.skill_plugins import Manifest

ROOT = Path(__file__).parents[1] / 'plugins' / 'capabilities'


def bind_media(registry, *names, configurations=None):
    manifests = [Manifest.model_validate_json((ROOT / name / 'plugin.json').read_bytes())
                 for name in names]
    registry.replace({m.key: m for m in manifests}, configurations=configurations)


def media_package(name):
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        for filename in ('plugin.json', 'README.md'):
            archive.write(ROOT / name / filename, filename)
    return stream.getvalue()


def enable_media(client, *names):
    for name in names:
        installed = client.post('/api/skill-plugins/install', content=media_package(name),
                                headers={'Content-Type': 'application/zip'})
        assert installed.status_code == 200 and not installed.json()['active']
        enabled = client.patch(f'/api/skill-plugins/{name}/enabled',
                               json={'revision': installed.json()['revision'], 'enabled': True})
        assert enabled.status_code == 200 and enabled.json()['active']
