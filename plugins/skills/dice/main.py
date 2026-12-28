"""Dice skill plugin: direct command fast-path and natural-language roll_dice tool."""

import json
import re
import secrets
import sys

RNG = secrets.SystemRandom()

TERM_RE = re.compile(
    r'([+-]?)\s*(?:(\d*)[dD](\d+)(?:([kK][hHlL]?)(\d+))?|(\d+))'
)
EXPR_HEAD_RE = re.compile(
    r'^\s*(?:(\d+)\s*#\s*)?([+-]?\s*(?:\d*[dD]\d+(?:[kK][hHlL]?\d+)?|\d+)'
    r'(?:\s*[+-]\s*(?:\d*[dD]\d+(?:[kK][hHlL]?\d+)?|\d+))*)(.*)$'
)


def _limits(config: dict) -> dict:
    return {
        'default_sides': max(2, min(100000, int(config.get('default_sides', 100)))),
        'max_dice_count': max(1, min(500, int(config.get('max_dice_count', 100)))),
        'max_dice_sides': max(2, min(100000, int(config.get('max_dice_sides', 10000)))),
        'max_rounds': max(1, min(20, int(config.get('max_rounds', 10)))),
    }


def _eval_once(expr: str, limits: dict) -> tuple[str, int, str]:
    compact = re.sub(r'\s+', '', expr)
    if not compact:
        raise ValueError('骰子表达式为空')
    pos = 0
    total = 0
    detail_parts: list[str] = []
    canonical_parts: list[str] = []
    total_dice = 0
    while pos < len(compact):
        match = TERM_RE.match(compact, pos)
        if not match or match.start() != pos:
            raise ValueError(f'无法解析表达式：{expr}')
        sign_str, count_str, sides_str, keep_mode, keep_str, const_str = match.groups()
        sign = -1 if sign_str == '-' else 1
        prefix_sign = '-' if sign < 0 else ('+' if canonical_parts else '')
        if const_str is not None:
            val = int(const_str)
            total += sign * val
            canonical_parts.append(f'{prefix_sign}{val}')
            detail_parts.append(f'{prefix_sign}{val}')
        else:
            count = int(count_str) if count_str else 1
            sides = int(sides_str)
            if count < 1 or count > limits['max_dice_count']:
                raise ValueError(f'骰子数量需在 1 到 {limits["max_dice_count"]} 之间')
            if sides < 2 or sides > limits['max_dice_sides']:
                raise ValueError(f'骰子面数需在 2 到 {limits["max_dice_sides"]} 之间')
            total_dice += count
            if total_dice > limits['max_dice_count']:
                raise ValueError(f'单次总骰子数不能超过 {limits["max_dice_count"]}')
            rolls = [RNG.randint(1, sides) for _ in range(count)]
            if keep_mode:
                keep_n = int(keep_str)
                if keep_n < 1 or keep_n > count:
                    raise ValueError('保留骰子数量超出范围')
                low = keep_mode.lower().endswith('l')
                kept = sorted(rolls, reverse=not low)[:keep_n]
                term_sum = sum(kept)
                canon = f'{prefix_sign}{count}d{sides}{keep_mode.lower()}{keep_n}'
                detail = f'{prefix_sign}{rolls}→{kept}'
            else:
                term_sum = sum(rolls)
                canon = f'{prefix_sign}{count}d{sides}'
                detail = f'{prefix_sign}{rolls[0]}' if count == 1 else f'{prefix_sign}{rolls}'
            total += sign * term_sum
            canonical_parts.append(canon)
            detail_parts.append(detail)
        pos = match.end()
    canonical = ''.join(canonical_parts)
    detail_str = ''.join(detail_parts)
    return canonical, total, detail_str


def roll_expression(expr: str, limits: dict) -> tuple[str, list[dict]]:
    text = (expr or '').strip()
    if not text:
        text = f'1d{limits["default_sides"]}'
    match = EXPR_HEAD_RE.match(text)
    if not match or match.group(3).strip():
        raise ValueError(f'不支持的骰子表达式：{text}')
    rounds = int(match.group(1)) if match.group(1) else 1
    if rounds < 1 or rounds > limits['max_rounds']:
        raise ValueError(f'多轮掷骰次数需在 1 到 {limits["max_rounds"]} 之间')
    body = match.group(2)
    results = []
    canonical = ''
    for _ in range(rounds):
        canonical, total, detail = _eval_once(body, limits)
        results.append({'total': total, 'detail': detail})
    label = f'{rounds}#{canonical}' if rounds > 1 else canonical
    return label, results


def format_roll(label: str, results: list[dict], *, reason: str = '') -> str:
    head = f'🎲 掷骰（{reason}）' if reason else '🎲 掷骰 '
    if len(results) == 1:
        item = results[0]
        detailed = f'{head}{label} = {item["detail"]} = {item["total"]}'
        if item['detail'] != str(item['total']) and len(detailed) <= 1900:
            return detailed
        totals = f' = {item["total"]}'
    else:
        lines = [f'{head}{label}：']
        for idx, item in enumerate(results, 1):
            detail = '' if item['detail'] == str(item['total']) else f'{item["detail"]} = '
            lines.append(f'第{idx}次：{detail}{item["total"]}')
        detailed = '\n'.join(lines)
        if len(detailed) <= 1900:
            return detailed
        totals = '：' + ''.join(f'\n第{idx}次：{item["total"]}' for idx, item in enumerate(results, 1))
    return (head + label)[:1900 - len(totals)] + totals


def judge_check(roll: int, target: int) -> str:
    if roll == 1:
        return '大成功'
    if roll == 100 or (target < 50 and roll >= 96):
        return '大失败'
    if roll <= target // 5:
        return '极难成功'
    if roll <= target // 2:
        return '困难成功'
    if roll <= target:
        return '成功'
    return '失败'


def _split_expr_and_reason(args_text: str, limits: dict) -> tuple[str, str]:
    text = (args_text or '').strip()
    if not text:
        return f'1d{limits["default_sides"]}', ''
    match = EXPR_HEAD_RE.match(text)
    if match:
        rounds = match.group(1)
        body = match.group(2).strip()
        rest = match.group(3).strip()
        if re.search(r'[dD]', body) or rounds:
            expr = f'{rounds}#{body}' if rounds else body
            return expr, rest
        # Bare integer after .r like ".r 60" or ".r 100 理由" -> treat as 1dN
        if re.fullmatch(r'\d+', body):
            return f'1d{body}', rest
    return f'1d{limits["default_sides"]}', text[:100]


def handle_command(payload: dict) -> dict:
    prefix = str(payload.get('prefix', '')).strip().lower().replace('。', '.')
    args_text = str(payload.get('args_text', '')).strip()
    sender = str(payload.get('sender_name', '') or payload.get('user_id', '')).strip()
    is_group = bool(payload.get('is_group', True))
    limits = _limits(payload.get('config') or {})

    try:
        if prefix == '.ra':
            m = re.match(r'^([^\d\s]*)\s*(\d+)(?:\s+(.*))?$', args_text)
            if not m:
                return {'handled': True, 'reply': '🎲 检定格式：.ra [技能名] 目标值（例如 .ra 侦查 60）'}
            skill_a, target_str, skill_b = m.groups()
            target = int(target_str)
            if target < 1 or target > 1000:
                return {'handled': True, 'reply': '🎲 检定目标值需在 1 到 1000 之间'}
            label_name = (skill_a or skill_b or '').strip()[:40]
            roll = RNG.randint(1, 100)
            verdict = judge_check(roll, target)
            title = f'{label_name}检定' if label_name else '检定'
            return {'handled': True, 'reply': f'🎲 {title} 1d100 = {roll}/{target}（{verdict}）'}

        if prefix == '.rd':
            m = re.match(r'^(\d+)?\s*(.*)$', args_text)
            sides = int(m.group(1)) if m and m.group(1) else limits['default_sides']
            reason = (m.group(2) if m else '').strip()[:100]
            label, results = roll_expression(f'1d{sides}', limits)
            return {'handled': True, 'reply': format_roll(label, results, reason=reason)}

        if prefix == '.rh':
            expr, reason = _split_expr_and_reason(args_text, limits)
            label, results = roll_expression(expr, limits)
            detail = format_roll(label, results, reason=reason)
            if not is_group:
                return {'handled': True, 'reply': detail}
            who = sender or '群友'
            return {
                'handled': True,
                'reply': f'🎲 [暗骰] {who} 进行了暗骰掷骰',
                'private_reply': detail.replace('🎲 ', '🎲 [暗骰] ', 1),
            }

        # Default .r
        expr, reason = _split_expr_and_reason(args_text, limits)
        label, results = roll_expression(expr, limits)
        return {'handled': True, 'reply': format_roll(label, results, reason=reason)}
    except ValueError as exc:
        return {'handled': True, 'reply': f'🎲 掷骰失败：{exc}'}


def handle_tool(payload: dict) -> dict:
    args = payload.get('arguments') or {}
    limits = _limits(payload.get('config') or {})
    reason = str(args.get('reason', '') or '').strip()[:100]
    target = args.get('target')
    try:
        if target is not None:
            target_int = int(target)
            if target_int < 1 or target_int > 1000:
                return {'state': 'failed', 'message': '检定目标值需在 1 到 1000 之间'}
            roll = RNG.randint(1, 100)
            verdict = judge_check(roll, target_int)
            title = f'{reason}检定' if reason else '检定'
            msg = f'🎲 {title} 1d100 = {roll}/{target_int}（{verdict}）'
            return {
                'state': 'succeeded',
                'message': msg,
                'data': {'expression': '1d100', 'total': roll, 'target': target_int, 'verdict': verdict},
            }
        raw_expr = str(args.get('expression', '') or '').strip()
        label, results = roll_expression(raw_expr, limits)
        msg = format_roll(label, results, reason=reason)
        return {
            'state': 'succeeded',
            'message': msg,
            'data': {'expression': label, 'results': results, 'reason': reason},
        }
    except ValueError as exc:
        return {'state': 'failed', 'message': str(exc)}


def main():
    payload = json.loads(sys.stdin.read())
    if payload.get('command'):
        out = handle_command(payload)
    else:
        out = handle_tool(payload)
    sys.stdout.write(json.dumps(out, ensure_ascii=False))


if __name__ == '__main__':
    main()
