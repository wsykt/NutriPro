"""Read-only food ID/name/value reconciliation. Matching names do not prove equivalence."""
import json
from pathlib import Path
import re
import sqlite3
import sys
from collections import defaultdict, Counter
from decimal import Decimal
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.settings import resolve_chroma_db_path  # noqa: E402
from scripts.audit_knowledge_readonly import load_records, normalized
from contextlib import closing


def parse_cfcd(row):
    if not row['id'].startswith('kb_food_cfcd_'): return None
    category = row['metadata'].get('category', '')
    marker = '（' + category + '）：每100克可食部含'
    position = row['document'].find(marker)
    if position <= 0: return None
    name = row['document'][:position]
    units = {'calorie': ('能量', '千卡'), 'protein': ('蛋白质', '克'), 'fat': ('脂肪', '克'),
             'carb': ('碳水化合物', '克'), 'diet_fiber': ('膳食纤维', '克')}
    values = {}
    for field, (label, unit) in units.items():
        match = re.search(re.escape(label) + r'(\d+(?:\.\d+)?)' + re.escape(unit), row['document'][position:])
        if match: values[field] = match.group(1)
    return {'id': row['id'], 'name': name, 'values': values, 'source': row['metadata'].get('source')}


def reconcile(foods, cards):
    lookup = defaultdict(list)
    for card in cards:
        parsed = parse_cfcd(card)
        if parsed: lookup[normalized(parsed['name'])].append(parsed)
    output, counts = [], Counter()
    for food in foods:
        matches = lookup.get(normalized(food['food_name']), [])
        entry = {'food_id': food['food_id'], 'food_name': food['food_name'], 'basis': '每100克可食部',
                 'kb_candidates': [card['id'] for card in matches], 'action': 'manual_review', 'differences': [],
                 'compared_fields': [], 'missing_database_fields': []}
        if not matches: status = 'unmapped'
        elif len(matches) > 1: status = 'ambiguous'
        else:
            for field, value in matches[0]['values'].items():
                actual = food.get(field)
                if actual is None:
                    entry['missing_database_fields'].append(field)
                    continue
                entry['compared_fields'].append(field)
                if abs(Decimal(str(actual)) - Decimal(value)) > Decimal('0.1'):
                    entry['differences'].append({'field': field, 'database': str(actual), 'kb': value})
            status = ('numeric_difference' if entry['differences'] else
                      'name_and_present_values_match' if entry['compared_fields'] else 'insufficient_comparable_values')
        entry['status'] = status
        counts[status] += 1
        output.append(entry)
    return {'summary': dict(counts), 'records': output, 'active_database_written': False,
            'limitations': ['Only exact normalized names and recognized CFCD text records are compared.',
                           'Missing nutrients are not zero; agreement does not certify source accuracy.',
                           'Food form and provenance need human review before adopting an alias.']}


def main():
    with closing(sqlite3.connect((ROOT.parent / 'backend-health/data/health.db').as_uri() + '?mode=ro', uri=True)) as conn, conn:
        conn.row_factory = sqlite3.Row
        foods = [dict(row) for row in conn.execute("SELECT * FROM food WHERE status='approved'")]
    cards = [row for row in load_records(Path(resolve_chroma_db_path()) / 'chroma.sqlite3') if row['collection'] == 'kb_food']
    result = reconcile(foods, cards)
    folder = ROOT / 'test_results/food_reconciliation' / datetime.now().strftime('%Y%m%d-%H%M%S')
    folder.mkdir(parents=True)
    (folder / 'report.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'folder': str(folder), 'approved_foods': len(foods), 'summary': result['summary']}, ensure_ascii=False))


if __name__ == '__main__': main()
