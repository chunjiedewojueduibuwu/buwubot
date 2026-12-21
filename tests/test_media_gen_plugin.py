import asyncio
import base64
import importlib.util
import io
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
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
    def __init__(self, png_bytes: bytes, mp4_bytes: bytes):
        self.png_b64 = base64.b64encode(png_bytes).decode('ascii')
        self.mp4_b64 = base64.b64encode(mp4_bytes).decode('ascii')
        self.requests: list[tuple[str, dict]] = []
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                gateway.requests.append((self.path, body))
                if self.path == '/v1/images/generations':
                    payload = {'data': [{'b64_json': gateway.png_b64}]}
                elif self.path == '/v1/chat/completions':
                    payload = {
                        'choices': [{
                            'message': {
                                'role': 'assistant',
                                'content': f'[video.mp4](data:video/mp4;base64,{gateway.mp4_b64})',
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

            def log_message(self, format, *args):
                return

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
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

            # 1. Direct command: .img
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
            assert any(s['type'] == 'image' and s['data']['file'].startswith('file://') for s in img_segs)

            # 2. Direct command: .video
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
            assert any(s['type'] == 'video' and s['data']['file'].startswith('file://') for s in vid_segs)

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
