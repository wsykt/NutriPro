"""A shared note prefix must not hide a lost or reversed condition."""
import pytest

from scripts.eval_table_set import _check_required


NOTE = '本表所列数据仅供参考使用，不适用于孕妇及哺乳期人群。'


@pytest.mark.parametrize('provided', [
    NOTE[:12],
    '本表所列数据仅供参考使用，适用于孕妇及哺乳期人群。',
    '本表所列数据仅供参考使用。',
])
def test_shared_prefix_is_not_complete(provided):
    result = _check_required(
        {'footnote_texts': [{'marker': 'a', 'text': NOTE}]},
        f'脚注 a：{provided}', ['a'])
    assert not result['ok']
    assert 'footnote_text:a' in result['missing']


def test_complete_note_allows_layout_whitespace():
    result = _check_required(
        {'footnote_texts': [{'marker': 'a', 'text': NOTE}]},
        f'脚注 a：{NOTE[:12]}\n{NOTE[12:]}', ['a'])
    assert result['ok']


def test_explicit_empty_note_requirement_is_not_complete():
    result = _check_required({'footnote_texts': []}, '没有条件正文', [])
    assert not result['ok']
