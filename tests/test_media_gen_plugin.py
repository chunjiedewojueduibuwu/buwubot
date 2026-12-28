import asyncio
import base64
import importlib.util
import io
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from PIL import Image
from test_engine import build

from buwubot.config import Settings
from buwubot.conversations import ConversationRef
from buwubot.qq import QQAdapter
from buwubot.skill_plugins import SkillPlugins

ROOT = Path(__file__).resolve().parents[1]


def test_video_prefers_video_links_and_skips_invalid_downloads(monkeypatch):
    spec = importlib.util.spec_from_file_location('media_gen', ROOT / 'plugins/skills/media_gen/main.py')
    media = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(media)
    tried = []
    video = b'\x1a\x45\xdf\xa3webm'

    def download(url, **kwargs):
        tried.append(url)
        return video if url.endswith('clip.webm') else _sample_png_bytes()

    monkeypatch.setattr(media, '_download_media', download)
    text = '![封面](https://example.com/a.jpg) [视频](https://example.com/bad.mp4?part=1)'
    data = {'choices': [{'message': {'content': text}}],
            'data': [{'url': 'https://example.com/clip.webm'}]}
    assert media._extract_video_bytes(data, timeout=1, api_key='') == video
    assert tried == ['https://example.com/bad.mp4?part=1', 'https://example.com/clip.webm']


def test_image_timeouts_cover_retry_backoff_and_download():
    manifest = json.loads((ROOT / 'plugins/skills/media_gen/plugin.json').read_text(encoding='utf-8'))
    for section, name in [('tools', 'generate_image'), ('commands', 'image_command')]:
        entry = next(item for item in manifest[section] if item['name'] == name)
        assert entry['timeout'] > 2 * 300 + 2 + 45


@pytest.mark.parametrize('status', [502, 503, 504])
@pytest.mark.parametrize('recovered', [True, False])
def test_image_gateway_retries_once_after_backoff(monkeypatch, status, recovered):
    spec = importlib.util.spec_from_file_location('media_gen', ROOT / 'plugins/skills/media_gen/main.py')
    media = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(media)
    attempts, sleeps = [], []

    def post(client, url, **kwargs):
        attempts.append(client.timeout.read)
        code = 200 if recovered and len(attempts) == 2 else status
        return media.httpx.Response(code, json={'ok':code == 200})

    monkeypatch.setattr(media.httpx.Client, 'post', post)
    monkeypatch.setattr(media.time, 'sleep', sleeps.append)
    kwargs = {'headers': {}, 'body': {}, 'timeout': 300, 'label': '生图'}
    if recovered:
        assert media._post_with_retry('https://example.com/', **kwargs) == {'ok':True}
    else:
        with pytest.raises(ValueError, match=str(status)):
            media._post_with_retry('https://example.com/', **kwargs)
    assert attempts == [300, 300] and sleeps == [2.0]


def _load_packager():
    spec = importlib.util.spec_from_file_location('package_skills', ROOT / 'scripts/package_skills.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sample_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (16, 16), (255, 128, 0)).save(buf, format='PNG')
    return buf.getvalue()


def _sample_mp4_bytes() -> bytes:
    # Minimal ISO Base Media File Format header (ftyp box)
    return b'\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom\x00\x00\x00\x08free'


class _MockMediaGateway:
    def __init__(self, png_bytes: bytes, mp4_bytes: bytes, *, delay: float = 0.0):
        self.png_b64 = base64.b64encode(png_bytes).decode('ascii')
        self.mp4_b64 = base64.b64encode(mp4_bytes).decode('ascii')
        self.delay = delay
        self.requests: list[tuple[str, dict]] = []
        self._lock = threading.Lock()
        self.active = 0
        self.peak_active = 0
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                import time as _time
                length = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                with gateway._lock:
                    gateway.active += 1
                    gateway.peak_active = max(gateway.peak_active, gateway.active)
                    gateway.requests.append((self.path, body))
                try:
                    if gateway.delay:
                        _time.sleep(gateway.delay)
                    if self.path == '/v1/images/generations':
                        payload = {'data': [{'b64_json': gateway.png_b64}]}
                    elif self.path == '/v1/chat/completions':
                        model_name = str(body.get('model') or '')
                        if 'image' in model_name:
                            content = f'![img](data:image/png;base64,{gateway.png_b64})'
                        else:
                            content = f'[video.mp4](data:video/mp4;base64,{gateway.mp4_b64})'
                        payload = {
                            'choices': [{
                                'message': {
                                    'role': 'assistant',
                                    'content': content,
                                }
                            }]
                        }
                    else:
                        self.send_response(404)
                        self.end_headers()
                        return
                    raw = json.dumps(payload).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                finally:
                    with gateway._lock:
                        gateway.active -= 1

            def log_message(self, format, *args):
                return

        server_cls = ThreadingHTTPServer if delay else HTTPServer
        self.server = server_cls(('127.0.0.1', 0), Handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f'http://127.0.0.1:{self.port}/v1'

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def test_media_store_save_video_and_rejects_invalid(tmp_path):
    now = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    try:
        mp4 = _sample_mp4_bytes()
        saved = engine.media.save_video(mp4)
        assert saved['mime'] == 'video/mp4'
        assert saved['filename'].endswith('.mp4')
        assert engine.media.path(saved['hash']).read_bytes() == mp4

        with pytest.raises(ValueError, match='unsupported video format'):
            engine.media.save_video(b'not a video')
    finally:
        store.close()


async def test_qq_adapter_splits_video_segments_when_mixed_with_text():
    adapter = QQAdapter(Settings())
    calls: list[tuple[str, dict]] = []

    async def fake_call(action: str, payload: dict | None = None) -> dict:
        calls.append((action, payload or {}))
        return {'message_id': str(100 + len(calls))}

    adapter.call = fake_call
    try:
        msg_id = await adapter.send_to(
            ConversationRef('group', '12345'),
            [
                {'type': 'text', 'data': {'text': '视频来啦'}},
                {'type': 'video', 'data': {'file': 'file:///tmp/demo.mp4'}},
            ],
            reply_id='99',
        )
        assert msg_id == '101'
        assert len(calls) == 2
        assert calls[0][0] == 'send_group_msg'
        assert calls[0][1]['message'] == [
            {'type': 'reply', 'data': {'id': '99'}},
            {'type': 'text', 'data': {'text': '视频来啦'}},
        ]
        assert calls[1][0] == 'send_group_msg'
        assert calls[1][1]['message'] == [
            {'type': 'video', 'data': {'file': 'file:///tmp/demo.mp4'}},
        ]
    finally:
        await adapter.close()


async def test_media_gen_direct_commands_and_tools_end_to_end(tmp_path):
    packager = _load_packager()
    media_zip = next(
        p for p in packager.package_skills(ROOT, tmp_path / 'dist')
        if p.name.startswith('media_gen-')
    )
    png = _sample_png_bytes()
    mp4 = _sample_mp4_bytes()
    now = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    plugins = SkillPlugins(store, engine.tools, tmp_path / 'skills', media=engine.media)
    engine.skill_plugins = plugins
    recalled: list[str] = []

    async def fake_delete_msg(msg_id: str) -> None:
        recalled.append(msg_id)

    qq.delete_msg = fake_delete_msg
    try:
        with _MockMediaGateway(png, mp4) as gw:
            installed = await engine.coordinator.commit(lambda: plugins.install(media_zip.read_bytes()))
            configured = await engine.coordinator.commit(lambda: plugins.configure(
                'media_gen',
                {'api_base_url': gw.base_url, 'api_key': 'test-key'},
                expected_revision=installed['revision'],
            ))
            await engine.coordinator.commit(lambda: plugins.set_enabled(
                'media_gen', True, expected_revision=configured['revision'],
            ))

            # 1. Direct command: .img (recalls ack, sends image without extra status text)
            engine.ingest({
                'post_type': 'message', 'message_type': 'group', 'group_id': 123,
                'self_id': 11, 'user_id': 22, 'message_id': 20, 'time': now.timestamp(),
                'message': [{'type': 'text', 'data': {'text': '.img 宇航员橘猫'}}],
            })
            if engine._direct_command_tasks:
                await asyncio.gather(*list(engine._direct_command_tasks))
            assert len(qq.sent) == 2
            assert '正在生成图片' in qq.sent[0][1][0]['data']['text']
            img_segs = qq.sent[1][1]
            assert len(img_segs) == 1 and img_segs[0]['type'] == 'image'
            assert img_segs[0]['data']['file'].startswith('file://')
            assert len(recalled) == 1

            # 2. Direct command: .video (recalls ack, sends video without extra status text)
            qq.sent.clear()
            engine.ingest({
                'post_type': 'message', 'message_type': 'group', 'group_id': 123,
                'self_id': 11, 'user_id': 22, 'message_id': 21, 'time': now.timestamp(),
                'message': [{'type': 'text', 'data': {'text': '.video 橘猫在月球漫步'}}],
            })
            if engine._direct_command_tasks:
                await asyncio.gather(*list(engine._direct_command_tasks))
            assert len(qq.sent) == 2
            assert '正在生成视频' in qq.sent[0][1][0]['data']['text']
            vid_segs = qq.sent[1][1]
            assert len(vid_segs) == 1 and vid_segs[0]['type'] == 'video'
            assert vid_segs[0]['data']['file'].startswith('file://')
            assert len(recalled) == 2

            # 3. Natural language tools: generate_image & generate_video
            img_res = await engine.tools.invoke('generate_image', {'prompt': '一只晒太阳的猫'})
            assert img_res['state'] == 'succeeded'
            assert len(img_res['images']) == 1
            assert engine.media.path(img_res['images'][0]).read_bytes() == png

            vid_res = await engine.tools.invoke('generate_video', {'prompt': '海浪拍打沙滩'})
            assert vid_res['state'] == 'succeeded'
            assert len(vid_res['videos']) == 1
            assert engine.media.path(vid_res['videos'][0]).read_bytes() == mp4

            # Temp output files inside plugin work dir should be cleaned up
            work_out = tmp_path / 'skills' / 'data' / 'media_gen' / 'output'
            assert not list(work_out.glob('*'))
    finally:
        await engine.close()
        store.close()


async def test_media_gen_shared_concurrency_limit_serial_and_parallel(tmp_path):
    packager = _load_packager()
    media_zip = next(
        p for p in packager.package_skills(ROOT, tmp_path / 'dist')
        if p.name.startswith('media_gen-')
    )
    png = _sample_png_bytes()
    mp4 = _sample_mp4_bytes()
    now = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    plugins = SkillPlugins(store, engine.tools, tmp_path / 'skills', media=engine.media)
    engine.skill_plugins = plugins
    try:
        with _MockMediaGateway(png, mp4, delay=0.25) as gw:
            installed = await engine.coordinator.commit(lambda: plugins.install(media_zip.read_bytes()))
            assert installed['config']['max_concurrency'] == 1
            configured = await engine.coordinator.commit(lambda: plugins.configure(
                'media_gen',
                {'api_base_url': gw.base_url, 'api_key': 'test-key'},
                expected_revision=installed['revision'],
            ))
            enabled = await engine.coordinator.commit(lambda: plugins.set_enabled(
                'media_gen', True, expected_revision=configured['revision'],
            ))

            # 1. Default max_concurrency=1: image command + video command + image tool must run strictly serially
            match_img = plugins.match_command('.img 猫')
            match_vid = plugins.match_command('.video 猫')
            r1, r2, r3 = await asyncio.gather(
                plugins.run_command(match_img, text='.img 猫'),
                plugins.run_command(match_vid, text='.video 猫'),
                engine.tools.invoke('generate_image', {'prompt': '狗'}),
            )
            assert r1['images'] and r2['videos'] and r3['state'] == 'succeeded'
            assert gw.peak_active == 1

            # 2. Increase max_concurrency=2: image + video can run in parallel up to 2
            gw.peak_active = 0
            await engine.coordinator.commit(lambda: plugins.configure(
                'media_gen',
                {'max_concurrency': 2},
                expected_revision=enabled['revision'],
            ))
            match_img2 = plugins.match_command('.img 猫2')
            match_vid2 = plugins.match_command('.video 猫2')
            p1, p2 = await asyncio.gather(
                plugins.run_command(match_img2, text='.img 猫2'),
                plugins.run_command(match_vid2, text='.video 猫2'),
            )
            assert p1['images'] and p2['videos']
            assert gw.peak_active == 2
    finally:
        await engine.close()
        store.close()


async def test_media_gen_reference_images_command_and_tool(tmp_path):
    packager = _load_packager()
    media_zip = next(
        p for p in packager.package_skills(ROOT, tmp_path / 'dist')
        if p.name.startswith('media_gen-')
    )
    png = _sample_png_bytes()
    mp4 = _sample_mp4_bytes()
    now = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, qq, _ = build(tmp_path, lambda: now)
    plugins = SkillPlugins(store, engine.tools, tmp_path / 'skills', media=engine.media)
    engine.skill_plugins = plugins

    async def fake_fetch_image(segment, *, max_bytes):
        return png

    qq.fetch_image = fake_fetch_image
    try:
        with _MockMediaGateway(png, mp4) as gw:
            installed = await engine.coordinator.commit(lambda: plugins.install(media_zip.read_bytes()))
            configured = await engine.coordinator.commit(lambda: plugins.configure(
                'media_gen',
                {'api_base_url': gw.base_url, 'api_key': 'test-key', 'image_endpoint': '/chat/completions'},
                expected_revision=installed['revision'],
            ))
            await engine.coordinator.commit(lambda: plugins.set_enabled(
                'media_gen', True, expected_revision=configured['revision'],
            ))

            # 1. Direct command with attached image in the same message
            engine.ingest({
                'post_type': 'message', 'message_type': 'group', 'group_id': 123,
                'self_id': 11, 'user_id': 22, 'message_id': 30, 'time': now.timestamp(),
                'message': [
                    {'type': 'image', 'data': {'url': 'https://multimedia.nt.qq.com.cn/demo.png'}},
                    {'type': 'text', 'data': {'text': '.img 改成赛博朋克风格'}},
                ],
            })
            if engine._direct_command_tasks:
                await asyncio.gather(*list(engine._direct_command_tasks))
            assert len(gw.requests) == 1
            req_content = gw.requests[0][1]['messages'][0]['content']
            assert isinstance(req_content, list)
            assert any(p.get('type') == 'image_url' and p['image_url']['url'].startswith('data:image/png;base64,')
                       for p in req_content)
            assert len(qq.sent[-1][1]) == 1 and qq.sent[-1][1][0]['type'] == 'image'

            # 2. Direct command quoting an earlier image message
            engine.ingest({
                'post_type': 'message', 'message_type': 'group', 'group_id': 123,
                'self_id': 11, 'user_id': 22, 'message_id': 31, 'time': now.timestamp(),
                'message': [{'type': 'image', 'data': {'url': 'https://multimedia.nt.qq.com.cn/ref2.png'}}],
            })
            engine.ingest({
                'post_type': 'message', 'message_type': 'group', 'group_id': 123,
                'self_id': 11, 'user_id': 22, 'message_id': 32, 'time': now.timestamp(),
                'message': [
                    {'type': 'reply', 'data': {'id': '31'}},
                    {'type': 'text', 'data': {'text': '.video 让画面里的猫动起来'}},
                ],
            })
            if engine._direct_command_tasks:
                await asyncio.gather(*list(engine._direct_command_tasks))
            assert len(gw.requests) == 2
            vid_content = gw.requests[1][1]['messages'][0]['content']
            assert isinstance(vid_content, list)
            assert any(p.get('type') == 'image_url' for p in vid_content)

            # 3. Natural language tool with reference_images=[asset_hash]
            saved = engine.media.save(png)
            tool_res = await engine.tools.invoke('generate_image', {
                'prompt': '把猫换成戴墨镜',
                'reference_images': [saved['hash']],
            })
            assert tool_res['state'] == 'succeeded'
            assert tool_res['data']['reference_count'] == 1
            assert isinstance(gw.requests[2][1]['messages'][0]['content'], list)

            # Staged inputs should be cleaned up
            work_in = tmp_path / 'skills' / 'data' / 'media_gen' / 'inputs'
            assert not list(work_in.glob('*'))
    finally:
        await engine.close()
        store.close()


async def test_pause_tools_does_not_cancel_non_interruptible_media_tool(tmp_path):
    packager = _load_packager()
    media_zip = next(
        p for p in packager.package_skills(ROOT, tmp_path / 'dist')
        if p.name.startswith('media_gen-')
    )
    png = _sample_png_bytes()
    mp4 = _sample_mp4_bytes()
    now = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    store, engine, _, _ = build(tmp_path, lambda: now)
    plugins = SkillPlugins(store, engine.tools, tmp_path / 'skills', media=engine.media)
    engine.skill_plugins = plugins
    try:
        with _MockMediaGateway(png, mp4, delay=0.3) as gw:
            installed = await engine.coordinator.commit(lambda: plugins.install(media_zip.read_bytes()))
            configured = await engine.coordinator.commit(lambda: plugins.configure(
                'media_gen',
                {'api_base_url': gw.base_url, 'api_key': 'test-key'},
                expected_revision=installed['revision'],
            ))
            await engine.coordinator.commit(lambda: plugins.set_enabled(
                'media_gen', True, expected_revision=configured['revision'],
            ))
            assert engine.tools.is_interruptible('generate_video') is False
            assert engine.tools.is_interruptible('generate_image') is False

            phase_task = asyncio.create_task(engine._tool_phase(
                engine.tools.invoke('generate_video', {'prompt': '一只猫'}),
                '123',
                pausable=engine.tools.is_interruptible('generate_video'),
            ))
            await asyncio.sleep(0.05)
            # Simulate incoming group @mention calling pause_tools() mid-generation
            engine.pause_tools()
            result = await phase_task
            assert result['state'] == 'succeeded'
            assert len(result['videos']) == 1
    finally:
        await engine.close()
        store.close()
