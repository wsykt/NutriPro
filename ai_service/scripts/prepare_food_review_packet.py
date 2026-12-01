"""Create one pending food/source mapping packet. Audit utility; never edits either active database."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.settings import resolve_chroma_db_path  # noqa: E402
from scripts.audit_knowledge_readonly import load_records
from scripts.reconcile_food_db_kb import reconcile, parse_cfcd


def fingerprint(value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def build_packet(food, cards):
    """Keep all name candidates and raw provenance; never select a winner by value agreement."""
    if type(food.get('food_id')) is not int or food['food_id'] <= 0 or food.get('status') != 'approved':
        raise ValueError('a positive approved food record is required')
    # Freeze inputs: a caller's later edit must not rewrite the recorded audit baseline.
    food = json.loads(json.dumps(food, ensure_ascii=False, allow_nan=False))
    cards = json.loads(json.dumps(cards, ensure_ascii=False, allow_nan=False))
    report = reconcile([food], cards)['records'][0]
    candidate_ids = set(report['kb_candidates'])
    sources = []
    for card in cards:
        if card['id'] not in candidate_ids:
            continue
        snapshot = {key: card.get(key) for key in ('collection', 'id', 'document', 'metadata')}
        sources.append({'record': snapshot, 'snapshot_hash': fingerprint(snapshot),
                        'parsed_claim': parse_cfcd(card), 'original_source_verified': False,
                        'food_form_verified': False, 'mapping_approved': False})
    blockers = ['原始来源、版次及定位信息尚未核验', '生熟/加工形态与可食部计量口径尚未核验']
    if len(sources) != 1: blockers.append('尚未建立唯一证据映射')
    if report['status'] == 'numeric_difference': blockers.append('存在数值差异，不能据此判定业务库或知识库哪边正确')
    if report['status'] == 'insufficient_comparable_values': blockers.append('双方没有可比较的已填营养值')
    packet = {'schema_version': 1, 'kind': 'food_mapping_review', 'review_status': 'pending_review',
              'food_id': food['food_id'], 'selection_method': 'exact_normalized_name_candidates_only',
              'baseline': {'food': food, 'snapshot_hash': fingerprint(food)},
              'knowledge_candidates': sources, 'reconciliation': report,
              'review': {'reviewer': None, 'reviewed_at': None, 'decision': None,
                         'selected_knowledge_id': None, 'original_source_reference': None,
                         'edition': None, 'page_or_locator': None, 'food_form': None,
                         'preparation_method': None, 'numeric_basis': None, 'note': None},
              'blockers': blockers, 'proposed_changes': [],
              'active_database_written': False, 'publication_allowed': False}
    packet['packet_id'] = 'food-review:' + fingerprint(packet)
    return packet


def read_approved_food(path, food_id):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('BEGIN')
        row = conn.execute("SELECT * FROM food WHERE food_id=? AND status='approved'", (food_id,)).fetchone()
        if row is None: raise ValueError('food not found or not approved')
        return dict(row)


def review_markdown(packet):
    food = packet['baseline']['food']
    lines = [f"# 食物 #{food['food_id']} 来源与形态待审包", '',
             '状态：pending_review。仅整理证据，未采用知识库数值，未建立正式映射。', '',
             '## 必须补齐的审核信息', '',
             '- 原始来源、版次、页码或可复查定位；第三方OCR文本不等同原版核验。',
             '- 生/熟/加工形态、烹调方式、可食部克重与每100克口径。',
             '- 数值差异原因与采用依据；先核对一条，保存旧值、版本及回滚方案。',
             '- 审核前重新核对业务和知识记录指纹，避免使用过时快照。', '',
             '## 当前阻断项', '', *['- ' + item for item in packet['blockers']], '',
             '## 原始快照与待填写字段', '',
             '下面为原始记录及声明；source字段是来源声明，不代表来源已核验。', '']
    # Indented JSON preserves arbitrary upstream text without letting Markdown fences escape.
    lines.extend('    ' + line for line in json.dumps(packet, ensure_ascii=False, indent=2).splitlines())
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--food-id', type=int, required=True)
    parser.add_argument('--food-db', type=Path, default=ROOT.parent / 'backend-health/data/health.db')
    parser.add_argument('--kb-db', type=Path, default=Path(resolve_chroma_db_path()) / 'chroma.sqlite3')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.food_id <= 0: parser.error('--food-id must be positive')
    food = read_approved_food(args.food_db, args.food_id)
    cards = [row for row in load_records(args.kb_db) if row['collection'] == 'kb_food']
    packet = build_packet(food, cards)
    folder = args.output or ROOT / 'test_results/food_review' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '-food-' + str(args.food_id))
    folder.mkdir(parents=True, exist_ok=False)
    with (folder / 'packet.json').open('x', encoding='utf-8') as handle:
        json.dump(packet, handle, ensure_ascii=False, indent=2, allow_nan=False)
    with (folder / 'review.md').open('x', encoding='utf-8') as handle:
        handle.write(review_markdown(packet))
    print(json.dumps({'folder': str(folder), 'food_id': args.food_id, 'status': packet['review_status'],
                      'candidates': len(packet['knowledge_candidates']), 'comparison': packet['reconciliation']['status'],
                      'active_database_written': False}, ensure_ascii=False))


if __name__ == '__main__': main()
