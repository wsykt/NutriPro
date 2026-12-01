import json
import sqlite3
import pytest
from scripts.prepare_food_review_packet import build_packet, fingerprint, read_approved_food, review_markdown
from scripts.reconcile_food_db_kb import reconcile
from contextlib import closing


def food():
    return {'food_id': 5, 'food_name': '测试食物', 'status': 'approved', 'calorie': 100}


def card(id_, calorie=20):
    return {'collection': 'kb_food', 'id': id_, 'document': f'测试食物（测试）：每100克可食部含 能量{calorie}千卡。',
            'metadata': {'category': '测试', 'source': '来源声明尚未核验'}}


def test_conflict_is_a_frozen_pending_packet_without_proposed_overwrite():
    source, evidence = food(), [card('kb_food_cfcd_1')]
    packet = build_packet(source, evidence)
    source['calorie'] = 999
    evidence[0]['document'] = 'later change'
    assert packet['baseline']['food']['calorie'] == 100
    assert packet['baseline']['snapshot_hash'] == fingerprint(food())
    assert packet['review_status'] == 'pending_review'
    assert packet['review']['selected_knowledge_id'] is None
    assert packet['reconciliation']['status'] == 'numeric_difference'
    assert packet['proposed_changes'] == []
    assert not packet['publication_allowed'] and not packet['active_database_written']
    assert not packet['knowledge_candidates'][0]['original_source_verified']
    assert 'later change' not in json.dumps(packet)
    assert '原始来源' in review_markdown(packet)


def test_duplicate_name_candidates_are_preserved_even_if_one_number_agrees():
    packet = build_packet(food(), [card('kb_food_cfcd_1', 100), card('kb_food_cfcd_2', 20)])
    assert packet['reconciliation']['status'] == 'ambiguous'
    assert len(packet['knowledge_candidates']) == 2
    assert all(not row['mapping_approved'] for row in packet['knowledge_candidates'])
    assert packet['review']['decision'] is None


def test_absent_values_cannot_pass_as_agreement_but_actual_zero_can():
    source = food(); source['calorie'] = None
    report = reconcile([source], [card('kb_food_cfcd_1')])['records'][0]
    assert report['status'] == 'insufficient_comparable_values'
    assert report['compared_fields'] == []
    source['calorie'] = 0
    report = reconcile([source], [card('kb_food_cfcd_1', 0)])['records'][0]
    assert report['status'] == 'name_and_present_values_match'
    assert report['compared_fields'] == ['calorie']


def test_read_only_selection_rejects_pending_and_does_not_create_missing_db(tmp_path):
    path = tmp_path / 'health.db'
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute('CREATE TABLE food(food_id INTEGER, food_name TEXT, status TEXT, calorie REAL)')
        conn.executemany('INSERT INTO food VALUES(?,?,?,?)', [(5, '测试食物', 'approved', 100), (6, '待审', 'pending_review', 10)])
    baseline = path.read_bytes()
    assert read_approved_food(path, 5)['calorie'] == 100
    with pytest.raises(ValueError): read_approved_food(path, 6)
    with pytest.raises(sqlite3.OperationalError): read_approved_food(tmp_path / 'missing.db', 1)
    assert path.read_bytes() == baseline
    assert not (tmp_path / 'missing.db').exists()


def test_unmatched_and_invalid_records_stay_unmapped():
    packet = build_packet(food(), [])
    assert packet['knowledge_candidates'] == []
    assert packet['reconciliation']['status'] == 'unmapped'
    pending = food(); pending['status'] = 'pending_review'
    with pytest.raises(ValueError): build_packet(pending, [])
