"""QQ speech policy and OneBot encoding, independent of a running bot or provider."""

import asyncio
import base64
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

try:
    from buwubot.qq_voice import QQVoice, record_digest
except ModuleNotFoundError as exc:
    if exc.name != 'buwubot':
        raise
    from src.buwubot.qq_voice import QQVoice, record_digest


class QQVoiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mode = 'off'
        self.config = {'tts_mode': 'openai'}
        self.synthesize = AsyncMock(return_value=SimpleNamespace(audio=b'ID3audio'))
        self.voice = QQVoice(lambda: self.config, self.synthesize, get_mode=lambda: self.mode,
                             timeout=1)
        self.payload = {'reply_source_id': 'target', 'messages': [
            {'id': 'other', 'text': '请发语音'},
            {'id': 'target', 'text': '你好'},
        ]}

    def request(self, mode, source='你好', text='收到'):
        self.mode = mode
        self.payload['messages'][1]['text'] = source
        return self.voice.request(self.payload, [{'type': 'text', 'data': {'text': text}}])

    def test_opt_in_and_anchor(self):
        for mode in ('off', 'unknown'):
            self.assertIsNone(self.request(mode, '请发语音'))
        for source in ('你好', '不要发语音', '我想了解语音识别', '他说“请发语音”', '发语音功能在哪'):
            self.assertIsNone(self.request('on_request', source), source)
        for source in ('请发语音', '发一条语音吧', '你能发个语音吗？', '请用语音回复我',
                       '语音回复', '我想听你的语音', '可以用语音回答我的问题吗'):
            self.assertIsNotNone(self.request('on_request', source), source)
        self.assertIsNone(self.request('auto', '不用语音，发文字就行'))

    def test_qq_policy_is_independent_of_tts_settings(self):
        self.config = None
        self.assertIsNone(self.request('auto'))
        self.assertIsNone(self.request('on_request', '请发语音'))
        self.config = {'tts_mode': 'openai', 'qq_voice_mode': 'auto'}
        self.assertIsNone(self.request('off', '请发语音'))
        self.assertIsNone(self.request('on_request', '你好'))
        self.config = {'tts_mode': 'openai', 'qq_voice_mode': 'off'}
        self.assertIsNotNone(self.request('auto'))

    def test_limits_and_preserving_non_speech_content(self):
        for mode, limit in (('auto', 80), ('on_request', 300)):
            self.assertIsNotNone(self.request(mode, '发语音', '好' * limit))
            for text in ('好' * (limit + 1), '  ', '链接 https://example.org', '~~~code~~~'):
                self.assertIsNone(self.request(mode, '发语音', text))
        self.assertIsNone(self.voice.request(self.payload, [
            {'type': 'text', 'data': {'text': '好'}}, {'type': 'image', 'data': {}},
        ]))

    def test_video_reply_text_batch_stays_text(self):
        text = [{'type': 'text', 'data': {'text': '视频做好了'}}]
        video = [{'type': 'video', 'data': {'file': 'clip.mp4'}}]
        self.payload['messages'][1]['text'] = '请用语音回复我'
        for mode in ('auto', 'on_request'):
            with self.subTest(mode=mode):
                self.mode = mode
                # Old text-only jobs have no response-wide flag.
                self.assertIsNotNone(self.voice.request(self.payload, text))
                mixed = self.payload | {'response_has_non_text': True}
                self.assertIsNone(self.voice.request(mixed, text))
                self.assertIsNone(self.voice.request(mixed, video))

    async def test_record_segment(self):
        record = await self.voice.record(*self.request('auto'))
        self.synthesize.assert_awaited_once_with('收到', self.config)
        file = 'base64://' + base64.b64encode(b'ID3audio').decode('ascii')
        self.assertEqual(record, {'type': 'record', 'data': {'file': file}})
        self.assertTrue(record_digest(record))
        self.assertIsNone(record_digest({'data': {'file': 'converted.amr'}}))

    async def test_errors_and_deadline_return_to_text(self):
        for failure in (ValueError(), TimeoutError(), RuntimeError(), asyncio.CancelledError()):
            self.synthesize.side_effect = failure
            self.assertIsNone(await self.voice.record(*self.request('auto')))
        self.synthesize.side_effect = None
        self.voice.synthesize = lambda *_: asyncio.Event().wait()
        self.voice.timeout = 0.01
        async with asyncio.timeout(1):
            self.assertIsNone(await self.voice.record(*self.request('auto')))

    async def test_fallback_log_omits_provider_details(self):
        self.synthesize.side_effect = RuntimeError('provider-detail-marker')
        with self.assertLogs(QQVoice.__module__, level='DEBUG') as logs:
            self.assertIsNone(await self.voice.record(*self.request('auto')))
        self.assertIn('RuntimeError', logs.output[0])
        self.assertNotIn('provider-detail-marker', logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)

    async def test_worker_cancellation_propagates(self):
        self.voice.synthesize = lambda *_: asyncio.Event().wait()
        task = asyncio.create_task(self.voice.record(*self.request('auto')))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
