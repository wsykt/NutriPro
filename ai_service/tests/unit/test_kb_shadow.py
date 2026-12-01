import itertools
import random
import sqlite3
import pytest
from kb_forge.near_duplicates import find_candidates, normalize
from scripts.build_kb_shadow_registry import build, source_locator
from contextlib import closing


def record(id_, text):
    return {'id': str(id_), 'collection': 'kb_literature', 'document': text, 'metadata': {}}


@pytest.mark.parametrize('threshold', [.5, .85, 1.0])
def test_prefix_search_matches_exhaustive_comparison(threshold):
    rng = random.Random(12)
    texts = [''.join(rng.choice('abcde12345') for _ in range(75)) for _ in range(15)]
    texts += [text[:-2] + 'xx' for text in texts[:10]]
    texts = list(dict.fromkeys(texts))
    rows = [record(i, text) for i, text in enumerate(texts)]
    expected = set()
    for i, j in itertools.combinations(range(len(texts)), 2):
        a = {texts[i][p:p+4] for p in range(len(texts[i])-3)}
        b = {texts[j][p:p+4] for p in range(len(texts[j])-3)}
        if len(a & b) / len(a | b) >= threshold: expected.add(frozenset((str(i), str(j))))
    actual = find_candidates(rows, threshold)
    pairs = {frozenset((p['left'][0]['id'], p['right'][0]['id'])) for p in actual['pairs']}
    assert pairs == expected


def test_shadow_preserves_original_text_and_keeps_unknown_sources_distinct(tmp_path):
    rows = [record(1, '原文 5g'), record(2, '原文５g')]
    report = build(rows, tmp_path / 'shadow')
    assert report['counts'] == {'source': 2, 'chunk': 1, 'alias': 2}
    with closing(sqlite3.connect(tmp_path / 'shadow/registry.sqlite3')) as conn, conn:
        assert [r[0] for r in conn.execute('select original_document from alias order by document_id')] == [r['document'] for r in rows]
        assert conn.execute("select count(*) from alias where review_status='pending_review'").fetchone()[0] == 2


def test_locators_do_not_treat_incidental_numbers_as_publication_ids():
    assert source_locator({'source': '每100克含20g'}) is None
    assert source_locator({'doi': 'https://doi.org/10.1234/ABC'}) == 'doi:10.1234/abc'
