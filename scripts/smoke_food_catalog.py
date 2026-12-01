"""Read-only HTTP/SQLite consistency checks against a local isolated backend."""
import argparse
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlparse
import requests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if urlparse(args.base_url).hostname not in ('localhost', '127.0.0.1', '::1'):
        raise SystemExit('Only local test servers are allowed')
    session = requests.Session()
    session.trust_env = False
    with sqlite3.connect(args.db.resolve().as_uri() + '?mode=ro', uri=True) as conn:
        conn.row_factory = sqlite3.Row
        count = conn.execute("SELECT COUNT(*) FROM food WHERE status='approved'").fetchone()[0]
        expected = conn.execute("SELECT * FROM food WHERE status='approved' ORDER BY priority DESC,food_id ASC LIMIT 1").fetchone()
    response = session.get(args.base_url + '/api/food/catalog', params={'size': 24}, timeout=15)
    response.raise_for_status()
    catalog = response.json()['data']
    assert catalog['total'] == count
    assert len(catalog['items']) == min(count, 24)
    food_id = expected['food_id']
    response = session.get(args.base_url + '/api/food/catalog/' + str(food_id), timeout=15)
    response.raise_for_status()
    detail = response.json()['data']
    assert detail['food']['foodId'] == food_id
    for key in ('calorie', 'protein', 'fat', 'carb'):
        actual = detail['food'].get(key)
        value = expected[key]
        assert (actual is None and value is None) or (value is not None and float(actual) == float(value)), key
    assert session.get(args.base_url + '/api/food/catalog', params={'size': 101}, timeout=15).status_code == 400
    assert session.get(args.base_url + '/api/food/catalog/2147483647', timeout=15).status_code == 404
    report = {'success': True, 'approved_food_count': count, 'page_size': len(catalog['items']),
              'food_id_verified': food_id, 'nutrient_fields_verified': ['calorie', 'protein', 'fat', 'carb'],
              'invalid_size_status': 400, 'missing_food_status': 404, 'database_written': False}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__': main()
