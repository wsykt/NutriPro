import importlib.util
from pathlib import Path
import pytest
spec=importlib.util.spec_from_file_location('official_food_export',Path(__file__).resolve().parents[2]/'scripts/export_official_food_extracts.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
ROOT=Path(__file__).resolve().parents[3]
CAP=Path(__file__).resolve().parents[1]/'fixtures/official_food/spinach473-tool-extract.txt'

def test_missing_zero_and_symbols_are_distinct():
    assert len({m.amount(x)['value_status'] for x in ['', '—', 'Tr', 'un', '0g', '1g']})==6
    assert m.amount('—')['value'] is None

def test_energy_is_not_silently_converted():
    assert m.amount('116kJ')=={'value':'116','unit':'kJ','value_status':'reported'}
    assert m.amount('0.10mg')['value']=='0.10'

def test_unrecognised_units_are_not_guessed():
    assert m.amount('1 spoon')['value_status']=='unparsed'
    assert m.amount('未提供')['value'] is None

def test_actual_spinach_value_not_peer_mean_or_rank():
    rows=m.parse_capture(CAP.read_text(encoding='utf-8'),CAP.name)
    r=next(r for r in rows if r['source_record_id']=='473')
    calcium=next(c for c in r['components'] if c['component_label_raw']=='钙(Ca)')
    assert calcium['value']=='66' and calcium['unit']=='mg'
    assert calcium['peer_mean_raw']=='84mg' and calcium['rank_raw']=='31'
    assert r['fiber_field_status']=='blank'
    assert r['edible_basis'] is None and r['source_version'] is None
    assert r['raw_http_sha256'] is None and not r['activation_allowed']

def test_truncated_capture_rejected():
    text=CAP.read_text(encoding='utf-8').replace('L30:', 'LOST30:',1)
    with pytest.raises(ValueError,match='Incomplete'):m.parse_capture(text,'incomplete.txt')

def test_duplicate_identity_rejected_without_export(tmp_path):
    with pytest.raises(ValueError,match='Duplicate'):
        m.main(['--capture',str(CAP),'--capture',str(CAP),'--out',str(tmp_path/'out')])
    assert not (tmp_path/'out').exists()
