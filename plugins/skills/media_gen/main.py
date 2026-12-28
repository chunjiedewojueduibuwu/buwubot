"""Image & video generation skill plugin: direct commands and natural-language tools."""

from __future__ import annotations

import base64
import binascii
import json
import re
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import httpx

DATA_IMAGE_RE = re.compile(
    r'data:image/(png|jpeg|jpg|webp|gif);base64,([A-Za-z0-9+/=\s]+)',
    re.IGNORECASE,
)
DATA_VIDEO_RE = re.compile(
    r'data:video/(mp4|webm);base64,([A-Za-z0-9+/=\s]+)',
    re.IGNORECASE,
)
MARKDOWN_LINK_RE = re.compile(r'!?\[[^\]]*\]\((https?://[^)\s]+)\)')
RAW_MEDIA_URL_RE = re.compile(r'https?://[^\s)"\'>]+\.(?:png|jpe?g|webp|gif|mp4|webm)(?:\?[^\s)"\'>]*)?', re.IGNORECASE)

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_VIDEO_BYTES = 50 * 1024 * 1024


def _is_local_host(url: str) -> bool:
    host = (urlparse(url).hostname or '').lower()
    return host in {'127.0.0.1', 'localhost', '::1'}


def _client_for(url: str, timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, trust_env=not _is_local_host(url), follow_redirects=True)


def _headers(api_key: str) -> dict[str, str]:
    headers = {'Content-Type': 'application/json'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    return headers


def _endpoint_url(base_url: str, endpoint: str) -> str:
    base = base_url.strip().rstrip('/')
    path = '/' + endpoint.strip().lstrip('/')
    if base.endswith('/v1') and path.startswith('/v1/'):
        path = path[3:]
    return base + path


def _clamp(value, low: int, high: int, default: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _decode_b64(raw: str) -> bytes:
    cleaned = re.sub(r'\s+', '', raw or '')
    if not cleaned:
        raise ValueError('空的 base64 数据')
    try:
        return base64.b64decode(cleaned)
    except (ValueError, binascii.Error) as exc:
        raise ValueError('媒体 base64 解码失败') from exc


def _detect_image_ext(content: bytes) -> str:
    if content.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if content.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if content.startswith(b'RIFF') and content[8:12] == b'WEBP':
        return 'webp'
    if content.startswith((b'GIF87a', b'GIF89a')):
        return 'gif'
    raise ValueError('返回内容不是受支持的图片格式')


def _detect_video_ext(content: bytes) -> str:
    if len(content) >= 12 and content[4:8] == b'ftyp':
        return 'mp4'
    if len(content) >= 4 and content[:4] == b'\x1a\x45\xdf\xa3':
        return 'webm'
    raise ValueError('返回内容不是受支持的视频格式（MP4/WebM）')


def _save_output(content: bytes, ext: str) -> str:
    out_dir = Path('output')
    out_dir.mkdir(parents=True, exist_ok=True)
    rel = Path('output') / f'{uuid.uuid4().hex}.{ext}'
    rel.write_bytes(content)
    return rel.as_posix()


def _download_media(url: str, *, max_bytes: int, timeout: float, api_key: str = '') -> bytes:
    headers = {'Authorization': f'Bearer {api_key}'} if (api_key and _is_local_host(url)) else {}
    with _client_for(url, timeout) as client, client.stream('GET', url, headers=headers) as resp:
        resp.raise_for_status()
        buf = bytearray()
        for chunk in resp.iter_bytes():
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ValueError('下载的媒体文件超过大小限制')
        return bytes(buf)


def _flatten_content(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if isinstance(item.get('text'), str):
                    parts.append(item['text'])
                image_url = item.get('image_url')
                if isinstance(image_url, dict) and isinstance(image_url.get('url'), str):
                    parts.append(image_url['url'])
                elif isinstance(image_url, str):
                    parts.append(image_url)
                if isinstance(item.get('url'), str):
                    parts.append(item['url'])
        return '\n'.join(parts)
    return ''


def _extract_image_bytes(data: dict, *, timeout: float, api_key: str) -> bytes:
    # 1. Standard OpenAI /v1/images/generations response
    items = data.get('data')
    if isinstance(items, list):
        for entry in items:
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get('b64_json'), str) and entry['b64_json'].strip():
                return _decode_b64(entry['b64_json'])
            url = entry.get('url')
            if isinstance(url, str) and url.strip():
                m = DATA_IMAGE_RE.search(url)
                if m:
                    return _decode_b64(m.group(2))
                if url.startswith(('http://', 'https://')):
                    return _download_media(url, max_bytes=MAX_IMAGE_BYTES, timeout=timeout, api_key=api_key)

    # 2. Chat completions style response
    choices = data.get('choices')
    if isinstance(choices, list) and choices:
        msg = (choices[0] or {}).get('message') or {}
        text = _flatten_content(msg.get('content'))
        m = DATA_IMAGE_RE.search(text)
        if m:
            return _decode_b64(m.group(2))
        for link in [*MARKDOWN_LINK_RE.findall(text), *RAW_MEDIA_URL_RE.findall(text)]:
            if link.startswith(('http://', 'https://')):
                return _download_media(link, max_bytes=MAX_IMAGE_BYTES, timeout=timeout, api_key=api_key)
    raise ValueError('接口已返回但未找到生成的图片数据')


def _extract_video_bytes(data: dict, *, timeout: float, api_key: str) -> bytes:
    links, encoded, video_links = [], [], set()
    entries = []
    for choice in data.get('choices') or []:
        if not isinstance(choice, dict):
            continue
        message = choice.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        text = _flatten_content(content)
        encoded.extend(match.group(2) for match in DATA_VIDEO_RE.finditer(text))
        for match in MARKDOWN_LINK_RE.finditer(text):
            links.append(match.group(1))
            if not match.group().startswith('!'):
                video_links.add(match.group(1))
        links.extend(RAW_MEDIA_URL_RE.findall(text))
        if isinstance(content, list):
            entries.extend(content)
    if isinstance(data.get('data'), list):
        entries.extend(data['data'])
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get('b64_json'), str) and entry['b64_json'].strip():
            encoded.append(entry['b64_json'])
        for field in ('video_url', 'url'):
            url = entry.get(field)
            if isinstance(url, dict):
                url = url.get('url')
            if isinstance(url, str) and url.startswith(('http://', 'https://')):
                links.append(url)
                if field == 'video_url':
                    video_links.add(url)

    def priority(url):
        path = url.partition('?')[0].partition('#')[0].lower()
        if path.endswith(('.mp4', '.webm')):
            return 0
        if path.endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif')):
            return 3
        return 1 if url in video_links or 'video' in path else 2

    last_error = None
    for raw in encoded:
        try:
            content = _decode_b64(raw)
            if len(content) > MAX_VIDEO_BYTES:
                raise ValueError('生成的视频超过 50 MB 限制')
            _detect_video_ext(content)
            return content
        except ValueError as error:
            last_error = error
    for url in sorted(dict.fromkeys(links), key=priority):
        try:
            content = _download_media(url, max_bytes=MAX_VIDEO_BYTES, timeout=timeout, api_key=api_key)
            _detect_video_ext(content)
            return content
        except (ValueError, httpx.HTTPError, OSError) as error:
            last_error = error
    if last_error:
        raise last_error
    raise ValueError('接口已返回但未找到生成的视频数据')


def _api_error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = body.get('error')
            if isinstance(err, dict) and err.get('message'):
                return f'HTTP {resp.status_code}: {str(err["message"])[:200]}'
            if isinstance(err, str) and err:
                return f'HTTP {resp.status_code}: {err[:200]}'
    except ValueError:
        pass
    return f'HTTP {resp.status_code}: {(resp.text or "").strip()[:200]}'


RETRYABLE_STATUSES = {502, 503, 504}


def _post_with_retry(url: str, *, headers: dict[str, str], body: dict, timeout: float, label: str) -> dict:
    last_err = ''
    for attempt in range(2):
        try:
            with _client_for(url, timeout) as client:
                resp = client.post(url, headers=headers, json=body)
        except httpx.TimeoutException as exc:
            raise ValueError(f'{label}接口等待超时（已等待 {int(timeout)} 秒）') from exc
        except httpx.TransportError as exc:
            last_err = str(exc)[:200] or type(exc).__name__
            if attempt == 0:
                time.sleep(2.0)
                continue
            raise ValueError(f'{label}接口连接中断（{last_err}）') from exc
        if resp.status_code == 200:
            return resp.json()
        detail = _api_error_detail(resp)
        if resp.status_code in RETRYABLE_STATUSES and attempt == 0:
            time.sleep(2.0)
            continue
        raise ValueError(f'{label}接口调用失败（{detail}）')
    raise ValueError(f'{label}接口调用失败（{last_err}）')


def _image_mime_for(content: bytes) -> str:
    ext = _detect_image_ext(content)
    return {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp', 'gif': 'image/gif'}[ext]


def _build_user_content(prompt: str, ref_paths: list[str] | None):
    cleaned = prompt.strip()
    paths = [p for p in (ref_paths or []) if isinstance(p, str) and p.strip()]
    if not paths:
        return cleaned
    parts: list[dict] = [{'type': 'text', 'text': cleaned}]
    for rel in paths[:4]:
        file_path = Path(rel)
        if not file_path.is_file():
            continue
        raw = file_path.read_bytes()
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError('参考原图超过 20 MB 限制')
        mime = _image_mime_for(raw)
        b64 = base64.b64encode(raw).decode('ascii')
        parts.append({'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{b64}'}})
    return parts if len(parts) > 1 else cleaned


def generate_image(prompt: str, config: dict, *, ref_paths: list[str] | None = None) -> dict:
    base_url = str(config.get('api_base_url') or '').strip()
    api_key = str(config.get('api_key') or '').strip()
    model = str(config.get('image_model') or 'gemini-3.1-flash-image').strip()
    endpoint = str(config.get('image_endpoint') or '/images/generations').strip()
    # Both image process limits budget two 300s attempts, 2s backoff and a 45s download.
    timeout = float(_clamp(config.get('image_timeout'), 15, 300, 180))
    if not base_url:
        raise ValueError('尚未配置生图与视频插件的接口地址（api_base_url）')
    if not prompt.strip():
        raise ValueError('请提供画图提示词')
    has_refs = bool(ref_paths)
    effective_endpoint = '/chat/completions' if has_refs else endpoint
    url = _endpoint_url(base_url, effective_endpoint)
    if effective_endpoint.rstrip('/').endswith('/chat/completions'):
        body = {
            'model': model,
            'messages': [{'role': 'user', 'content': _build_user_content(prompt, ref_paths)}],
            'stream': False,
        }
    else:
        body = {
            'model': model,
            'prompt': prompt.strip(),
            'n': 1,
            'response_format': 'b64_json',
        }
    started = time.monotonic()
    data = _post_with_retry(url, headers=_headers(api_key), body=body, timeout=timeout, label='生图')
    content = _extract_image_bytes(data, timeout=min(timeout, 45.0), api_key=api_key)
    if len(content) > MAX_IMAGE_BYTES:
        raise ValueError('生成的图片超过 20 MB 限制')
    ext = _detect_image_ext(content)
    rel_path = _save_output(content, ext)
    elapsed = round(time.monotonic() - started, 1)
    return {
        'path': rel_path,
        'size_bytes': len(content),
        'elapsed_seconds': elapsed,
        'model': model,
        'reference_count': len(ref_paths or []),
    }


def generate_video(prompt: str, config: dict, *, ref_paths: list[str] | None = None) -> dict:
    base_url = str(config.get('api_base_url') or '').strip()
    api_key = str(config.get('api_key') or '').strip()
    model = str(config.get('video_model') or 'gemini-video').strip()
    endpoint = str(config.get('video_endpoint') or '/chat/completions').strip()
    timeout = float(_clamp(config.get('video_timeout'), 30, 600, 600))
    if not base_url:
        raise ValueError('尚未配置生图与视频插件的接口地址（api_base_url）')
    if not prompt.strip():
        raise ValueError('请提供视频提示词')
    url = _endpoint_url(base_url, endpoint)
    body = {
        'model': model,
        'messages': [{'role': 'user', 'content': _build_user_content(prompt, ref_paths)}],
        'stream': False,
    }
    started = time.monotonic()
    data = _post_with_retry(url, headers=_headers(api_key), body=body, timeout=timeout, label='生视频')
    content = _extract_video_bytes(data, timeout=min(timeout, 60.0), api_key=api_key)
    if len(content) > MAX_VIDEO_BYTES:
        raise ValueError('生成的视频超过 50 MB 限制')
    ext = _detect_video_ext(content)
    rel_path = _save_output(content, ext)
    elapsed = round(time.monotonic() - started, 1)
    return {
        'path': rel_path,
        'size_bytes': len(content),
        'elapsed_seconds': elapsed,
        'model': model,
        'reference_count': len(ref_paths or []),
    }


def handle_command(payload: dict) -> dict:
    command = str(payload.get('command') or '').strip()
    args_text = str(payload.get('args_text') or '').strip()
    config = payload.get('config') or {}
    ref_paths = payload.get('reference_images') or []

    if command == 'image_command':
        if not args_text:
            return {'handled': True, 'reply': '🎨 用法：.img 画面描述（可附带或引用原图参考，例如 .img 把背景换成雪山）'}
        try:
            info = generate_image(args_text, config, ref_paths=ref_paths)
            return {
                'handled': True,
                'reply': '',
                'result_files': [{'kind': 'image', 'path': info['path']}],
            }
        except (ValueError, httpx.HTTPError, OSError) as exc:
            return {'handled': True, 'reply': f'🎨 生图失败：{exc}'}

    if command == 'video_command':
        if not args_text:
            return {'handled': True, 'reply': '🎬 用法：.video 视频画面描述（可附带或引用原图参考，例如 .video 让图里的猫动起来）'}
        try:
            info = generate_video(args_text, config, ref_paths=ref_paths)
            return {
                'handled': True,
                'reply': '',
                'result_files': [{'kind': 'video', 'path': info['path']}],
            }
        except (ValueError, httpx.HTTPError, OSError) as exc:
            return {'handled': True, 'reply': f'🎬 生视频失败：{exc}'}

    return {'handled': False, 'reply': ''}


def handle_tool(payload: dict) -> dict:
    tool = str(payload.get('tool') or '').strip()
    args = payload.get('arguments') or {}
    config = payload.get('config') or {}
    prompt = str(args.get('prompt') or '').strip()
    ref_paths = payload.get('reference_images') or []

    try:
        if tool == 'generate_image':
            info = generate_image(prompt, config, ref_paths=ref_paths)
            ref_note = f'（参考了 {info["reference_count"]} 张原图）' if info['reference_count'] else ''
            return {
                'state': 'succeeded',
                'message': f'已根据提示词生成图片{ref_note}（耗时 {info["elapsed_seconds"]}s），图片会随回复一起发送给用户。',
                'result_files': [{'kind': 'image', 'path': info['path']}],
                'data': {
                    'model': info['model'],
                    'elapsed_seconds': info['elapsed_seconds'],
                    'size_bytes': info['size_bytes'],
                    'reference_count': info['reference_count'],
                },
            }
        if tool == 'generate_video':
            info = generate_video(prompt, config, ref_paths=ref_paths)
            ref_note = f'（参考了 {info["reference_count"]} 张原图）' if info['reference_count'] else ''
            return {
                'state': 'succeeded',
                'message': f'已根据提示词生成 MP4 视频{ref_note}（耗时 {info["elapsed_seconds"]}s），视频会随回复发送给用户。',
                'result_files': [{'kind': 'video', 'path': info['path']}],
                'data': {
                    'model': info['model'],
                    'elapsed_seconds': info['elapsed_seconds'],
                    'size_bytes': info['size_bytes'],
                    'reference_count': info['reference_count'],
                },
            }
        return {'state': 'failed', 'message': f'未知工具：{tool}'}
    except (ValueError, httpx.HTTPError, OSError) as exc:
        return {'state': 'failed', 'message': str(exc)[:500]}


def main():
    payload = json.loads(sys.stdin.read())
    if payload.get('command'):
        out = handle_command(payload)
    else:
        out = handle_tool(payload)
    sys.stdout.write(json.dumps(out, ensure_ascii=False))


if __name__ == '__main__':
    main()
