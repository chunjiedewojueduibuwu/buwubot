import asyncio
import base64
import hashlib
import io
import json
import shutil
import threading
from types import SimpleNamespace

import pytest
from PIL import Image
from test_skill_plugins import package, setup

from buwubot.skill_plugins import SkillPlugins
from buwubot.stickers import MediaStore


def sample():
    stream = io.BytesIO()
    Image.new('RGB', (16, 16), 'red').save(stream, 'JPEG')
    raw = stream.getvalue()
    digest = hashlib.sha256(raw).hexdigest()
    return raw, {'hash': digest, 'base64': base64.b64encode(raw).decode()}


@pytest.mark.parametrize('command', [False, True])
async def test_references_wait_for_slot_copy_off_loop_and_clean_invalid_batch(tmp_path, monkeypatch, command):
    store, _, _, manager = setup(tmp_path)
    src = tmp_path / 'image.jpg'
    src.write_bytes(sample()[0])
    manager.media = SimpleNamespace(path=lambda digest: src)
    declaration = SimpleNamespace(name='sample_read', timeout=15)
    manifest = SimpleNamespace(id='sample', tools=[declaration])
    slot = manager._semaphores['sample'] = asyncio.Semaphore(0)
    threads = []
    copy = shutil.copyfile

    def record_copy(source, target):
        threads.append(threading.get_ident())
        return copy(source, target)

    monkeypatch.setattr(shutil, 'copyfile', record_copy)
    refs = ['a' * 64, 'invalid']
    if command:
        match = {'command': declaration, 'manifest': manifest, 'prefix': '.img', 'args_text': '', 'config': {}, 'digest': ''}
        call = manager.run_command(match, text='.img', reference_images=refs)
    else:
        call = manager._run('', manifest, {}, declaration.name, {'reference_images':refs})
    try:
        task = asyncio.create_task(call)
        await asyncio.sleep(0)
        assert not threads and not task.done()
        slot.release()
        with pytest.raises(ValueError, match='invalid reference image hash'):
            await task
        assert len(threads) == 1 and threads[0] != threading.get_ident()
        assert not list((manager.directory / 'data/sample/inputs').iterdir())
        assert not slot.locked()
    finally:
        store.close()


async def test_reference_copy_failure_removes_partial_file(tmp_path, monkeypatch):
    store, _, _, manager = setup(tmp_path)
    src = tmp_path / 'image.jpg'
    src.write_bytes(sample()[0])
    manager.media = SimpleNamespace(path=lambda digest: src)

    def fail_copy(source, target):
        target.write_bytes(b'partial')
        raise OSError('copy interrupted')

    monkeypatch.setattr(shutil, 'copyfile', fail_copy)
    try:
        with pytest.raises(OSError, match='copy interrupted'):
            async with manager._stage_reference_images(tmp_path, ['a' * 64]):
                pytest.fail('incomplete reference must not reach the plugin')
        assert not list((tmp_path / 'inputs').iterdir())
    finally:
        store.close()


async def test_cancelled_reference_copy_finishes_before_cleanup(tmp_path, monkeypatch):
    store, _, _, manager = setup(tmp_path)
    src = tmp_path / 'image.jpg'
    src.write_bytes(sample()[0])
    manager.media = SimpleNamespace(path=lambda digest: src)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()

    def delayed_copy(source, target):
        loop.call_soon_threadsafe(started.set)
        release.wait(timeout=5)
        target.write_bytes(source.read_bytes())

    async def stage():
        async with manager._stage_reference_images(tmp_path, ['a' * 64]):
            pytest.fail('cancelled staging must not launch the plugin')

    monkeypatch.setattr(shutil, 'copyfile', delayed_copy)
    task = asyncio.create_task(stage())
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not list((tmp_path / 'inputs').iterdir())
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        store.close()


async def invoke(tmp_path, result):
    store, coordinator, tools, _ = setup(tmp_path)
    media = MediaStore(store, tmp_path / 'media')
    manager = SkillPlugins(store, tools, tmp_path / 'image-skills', media=media)
    script = 'import json\nprint(' + repr(json.dumps(result)) + ')\n'
    item = await coordinator.commit(lambda: manager.install(package(script)))
    await coordinator.commit(lambda: manager.set_enabled('sample', True, expected_revision=item['revision']))
    return store, media, tools


async def test_subprocess_images_registered_and_encoded_bytes_not_exposed(tmp_path):
    raw, asset = sample()
    result = {'state': 'succeeded', 'data': {'coverage': 'sampled_frames',
        'frames': [{'asset_hash': asset['hash'], 'timestamp': 10}]}, 'assets': [asset]}
    store, media, tools = await invoke(tmp_path, result)
    actual = await tools.invoke('sample_read', {})
    assert actual['images'] == []
    assert actual['evidence_images'] == [asset['hash']]
    assert actual['data'] == result['data']
    assert 'base64' not in json.dumps(actual) and 'assets' not in actual
    assert media.path(asset['hash']).read_bytes() == raw
    store.close()


@pytest.mark.parametrize('change', ['hash', 'bytes', 'encoding', 'unfinished', 'shape', 'many', 'data', 'continuation'])
async def test_invalid_image_result_rejected_before_registration(tmp_path, change):
    _, asset = sample()
    result = {'state': 'succeeded', 'data': {}, 'assets': [asset]}
    if change == 'hash':
        asset['hash'] = '0' * 64
    elif change == 'bytes':
        asset['base64'] = base64.b64encode(b'not an image').decode()
        asset['hash'] = hashlib.sha256(b'not an image').hexdigest()
    elif change == 'encoding':
        asset['base64'] = 'not base64!'
    elif change == 'unfinished':
        result.update(state='pending', operation_id='saved')
    elif change == 'shape':
        asset['path'] = 'file:///private'
    elif change == 'many':
        result['assets'] = [asset] * 11
    elif change == 'data':
        result['data'] = {'text': '\0' * 12000}
    elif change == 'continuation':
        result['next_arguments'] = {'page': 2}
    store, _, tools = await invoke(tmp_path, result)
    with pytest.raises(ValueError):
        await tools.invoke('sample_read', {})
    assert not store.rows('SELECT hash FROM media')
    store.close()
