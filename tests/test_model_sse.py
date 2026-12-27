import json

import httpx
import pytest

from buwubot.config import Settings
from buwubot.models import ModelClient, ModelUnavailable, PartialStreamError, StreamCallbackError


def event(delta, finish=None):
    return 'data: ' + json.dumps({'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}) + '\n\n'


async def test_streaming_reads_visible_json_and_ignores_reasoning_and_keepalive():
    seen = []
    async def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        data = ': keepalive\n\n' + event({'reasoning_content': 'PRIVATE THOUGHT',
            'function_call': {'name': '', 'arguments': ''}, 'tool_calls': []})
        data += event({'content': '{"relations":'}) + event({'content': '[]}'}, 'stop') + 'data: [DONE]\n\n'
        return httpx.Response(200, text=data, headers={'content-type': 'text/event-stream; charset=utf-8'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelClient(Settings(runtime_enabled=True, qq_enabled=True, owner_private_enabled=True, owner_id='10001', persona_name='助手', aliases=['助手']), http=http)
        result = await client.call('auxiliary', [{'role': 'user', 'content': '整理材料'}], json_mode=True, streaming=True)
    assert result.data == {'relations': []} and 'PRIVATE' not in result.content
    assert len(seen) == 1 and seen[0]['stream'] is True
    assert seen[0]['response_format'] == {'type': 'json_object'}


@pytest.mark.parametrize('mode', ['reasoning_only', 'truncated', 'length', 'tool_call', 'legacy_call', 'malformed'])
async def test_streaming_never_accepts_reasoning_partial_or_unrequested_tools(mode):
    async def handler(request):
        if mode == 'reasoning_only':
            body = event({'reasoning_content': '{"approved":true}'}, 'stop')
        elif mode == 'truncated':
            body = event({'content': '{"approved":true}'})
        elif mode == 'length':
            body = event({'content': '{"approved":true}'}, 'length')
        elif mode == 'malformed':
            body = 'data: {"choices":"invalid"}\n\n'
        elif mode == 'legacy_call':
            body = event({'content': '{"approved":true}', 'function_call': {'name': 'unexpected', 'arguments': '{}'}}, 'function_call')
        else:
            body = event({'content': '{"approved":true}', 'tool_calls': [{'function': {'name': 'unexpected'}}]}, 'tool_calls')
        return httpx.Response(200, text=body, headers={'content-type': 'text/event-stream'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelClient(Settings(runtime_enabled=True, qq_enabled=True, owner_private_enabled=True, owner_id='10001', persona_name='助手', aliases=['助手']), http=http)
        with pytest.raises(ModelUnavailable):
            await client.call('auxiliary', [{'role': 'user', 'content': '材料'}], json_mode=True, streaming=True)


async def test_streaming_request_accepts_gateway_json_compatibility_response():
    async def handler(request):
        assert json.loads(request.content)['stream'] is True
        return httpx.Response(200, json={'choices': [{'message': {'content': '{"relations":[]}'}, 'finish_reason': 'stop'}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelClient(Settings(runtime_enabled=True, qq_enabled=True, owner_private_enabled=True, owner_id='10001', persona_name='助手', aliases=['助手']), http=http)
        assert (await client.call('memory', [{'role': 'user', 'content': '材料'}], json_mode=True)).data == {'relations': []}


@pytest.mark.parametrize('role,budget', [('auxiliary', 12000), ('memory', 12000), ('chat', 3000)])
async def test_request_output_budget_is_scoped_to_call(role, budget):
    async def handler(request):
        assert json.loads(request.content)['max_tokens'] == budget
        return httpx.Response(200, json={'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelClient(Settings(runtime_enabled=True, qq_enabled=True, owner_private_enabled=True, owner_id='10001', persona_name='助手', aliases=['助手']), http=http)
        kwargs = {'max_tokens': budget} if budget != 3000 else {}
        await client.call(role, [{'role': 'user', 'content': '材料'}], json_mode=True, **kwargs)


@pytest.mark.parametrize('asynchronous', [False, True])
async def test_default_stream_delivers_visible_deltas_before_next_chunk(asynchronous):
    seen = []

    async def collect(piece):
        seen.append(piece)

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event({'reasoning_content': 'hidden'}).encode()
            yield event({'content': 'first'}).encode()
            assert seen == ['first']
            yield event({'content': 'second'}, 'stop').encode()

    async def handler(request):
        assert json.loads(request.content)['stream'] is True
        return httpx.Response(200, stream=Stream(), headers={'content-type': 'text/event-stream'})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        result = await ModelClient(Settings(), http=http).call(
            'chat', [], on_delta=collect if asynchronous else seen.append)
    assert seen == ['first', 'second']
    assert result.content == 'firstsecond'


@pytest.mark.parametrize('status', [400, 422])
async def test_stream_rejection_retries_with_json(status):
    flags = []

    async def handler(request):
        flags.append(json.loads(request.content)['stream'])
        if flags[-1]:
            return httpx.Response(status, json={'error': 'stream unsupported'})
        if len(flags) == 2:
            return httpx.Response(200, json={'choices': [{'message': {}, 'finish_reason': 'length'}]})
        return httpx.Response(200, json={'choices': [{'message': {'content': 'ok'}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelClient(Settings(), http=http)
        for _ in range(2):
            assert (await client.call('chat', [])).content == 'ok'
    assert flags == [True, False, False, False]


@pytest.mark.parametrize('budget,expected', [(12000, 16384), (20000, 20000)])
async def test_truncation_never_reduces_large_budget(budget, expected):
    limits = []
    async def handler(request):
        limits.append(json.loads(request.content)['max_tokens'])
        return httpx.Response(200, json={'choices': [{'message': {'content': 'ok'},
            'finish_reason': 'length' if len(limits) == 1 else 'stop'}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await ModelClient(Settings(), http=http).call('memory', [], max_tokens=budget)
    assert limits == [budget, expected]


@pytest.mark.parametrize('mode', ['sync', 'async', 'partial', 'length'])
@pytest.mark.parametrize('role', ['chat', 'memory'])
async def test_visible_stream_never_replays_or_blames_gateway_for_callback_errors(mode, role):
    calls, seen = [], []
    async def handler(request):
        calls.append(request)
        body = event({'content':'visible'}, 'length' if mode == 'length' else None)
        return httpx.Response(200, text=body, headers={'content-type':'text/event-stream'})

    def consume(piece):
        seen.append(piece)
        if mode in {'sync', 'async'}:
            raise ValueError('consumer error')

    async def consume_async(piece):
        consume(piece)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelClient(Settings(chat_gateway_model='first,second'), http=http)
        error = StreamCallbackError if mode in {'sync', 'async'} else PartialStreamError
        with pytest.raises(error) as caught:
            await client.call(role, [], on_delta=consume_async if mode == 'async' else consume)
        if error is StreamCallbackError:
            assert isinstance(caught.value.__cause__, ValueError)
            assert not client._chat_probe_at
    assert len(calls) == 1 and seen == ['visible']


async def test_nonstreaming_retry_follows_call_but_cache_is_model_specific():
    attempts = []
    async def handler(request):
        body = json.loads(request.content)
        attempts.append((body['model'], body['stream']))
        if len(attempts) == 1:
            return httpx.Response(422, text='stream unsupported')
        if len(attempts) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={'choices': [{'message': {'content':'ok'}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelClient(Settings(chat_gateway_model='first,second'), http=http)
        await client.call('chat', [])
        await client.call('chat', [])
    assert attempts == [('first', True), ('first', False), ('second', False), ('second', True)]
