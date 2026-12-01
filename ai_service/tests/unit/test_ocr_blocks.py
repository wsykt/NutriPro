import pytest
from kb_forge.ocr_blocks import parse_document
from scripts.ocr_otsl import check_pairs, parse_otsl


def test_merge_keeps_previous_value_and_placeholder():
    assert parse_otsl('<fcel>甲<fcel>110<ucel><nl>') == [['甲', '110', '']]


def test_separate_tables_and_captions():
    data = parse_document('表A.1\n<fcel>甲<fcel>1<nl>\n表A.2\n<fcel>乙<fcel>2<nl>')
    tables = [x for x in data['blocks'] if x['kind']=='table']
    assert [t['caption'] for t in tables] == ['表A.1','表A.2']
    assert [t['rows'] for t in tables] == [[['甲','1']],[['乙','2']]]


def test_empty_cells_are_not_zero_and_merge_directions_survive():
    d = parse_document('<fcel>甲<ecel><lcel><nl><ucel><fcel>2<nl>')
    t = d['blocks'][0]
    assert t['rows'] == [['甲','',''],['','2']]
    assert t['cells'][2]['merge_direction'] == 'left'
    assert t['cells'][3]['merge_direction'] == 'up'
    assert not d['activation_allowed']


@pytest.mark.parametrize('number', ['2.8', '12', '12.8'])
def test_number_substring_does_not_pass(number):
    assert check_pairs([['甲','2']], '甲'+number)['adjacent'] == 0


def test_exact_decimal_and_layout_whitespace():
    assert check_pairs([['甲','2.8']], '甲2.8')['adjacent'] == 1


def test_incomplete_output_is_flagged():
    assert 'unterminated_last_row' in parse_document('<fcel>甲<fcel>2')['errors']


def test_paragraphs_do_not_become_cells():
    d = parse_document('引言\n表1\n<fcel>甲<nl>\n表下注释')
    assert [b['rows'] for b in d['blocks'] if b['kind']=='table'] == [[['甲']]]
