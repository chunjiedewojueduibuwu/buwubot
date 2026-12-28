import pytest


@pytest.mark.parametrize('tail', ['希望这能帮到你。', '如果你还有其他问题，随时问我！', '有需要随时告诉我'])
def test_external_filter_removes_only_empty_standalone_footer(tail):
    from buwubot.chat_cliches import strip_cliche_footer

    assert strip_cliche_footer('先点保存。\n\n'+tail, source_texts=[])=='先点保存。'
    assert strip_cliche_footer('先点保存。'+tail, source_texts=[])=='先点保存。'


@pytest.mark.parametrize('text,sources', [
    ('希望这能帮到你。', []),
    ('文案：\n希望这能帮到你。', ['请原样写一句：希望这能帮到你。']),
    ('```python\nprint("希望这能帮到你。")\n```', []),
    ('他在信里写：“希望这能帮到你。”', []),
    ('https://example.com/希望这能帮到你', []),
    ('我想说希望这能帮到你，但没有把握', []),
    ('这根梁能撑得起两吨。', []),
    ('原句是“你这句话撑得起整段情绪”。', ['分析原句“你这句话撑得起整段情绪”']),
])
def test_filter_preserves_requested_quotes_code_urls_and_substantive_content(text,sources):
    from buwubot.chat_cliches import strip_cliche_footer

    assert strip_cliche_footer(text,source_texts=sources)==text
