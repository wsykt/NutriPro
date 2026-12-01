"""Read-only lexical shadow retrieval. Never switches the live Chroma retriever."""
from collections import Counter, defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
import unicodedata


def tokens(text):
    parts = re.findall(r'[\u3400-\u9fff]+|[a-z0-9]+(?:\.[0-9]+)?', unicodedata.normalize('NFKC', str(text)).lower())
    return [token for part in parts for token in ([part] if not re.match(r'[\u3400-\u9fff]', part) or len(part) == 1
            else [part[i:i+2] for i in range(len(part)-1)])]


def load_registry(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        return [dict(row) for row in conn.execute('''SELECT a.*,s.locator,s.review_status AS source_status
            FROM alias a JOIN source s ON s.source_id=a.source_id
            ORDER BY a.collection_name,a.document_id''')]


class ShadowRetriever:
    def __init__(self, rows):
        self.rows = []
        for row in rows:
            item = dict(row)
            item['metadata'] = json.loads(item.get('metadata_json') or '{}')
            if not isinstance(item['metadata'], dict): raise ValueError('metadata must be an object')
            self.rows.append(item)

    def search(self, query, top_k=5, *, preview=False, purpose='evidence', population=None, flat=False, ranking='lexical', usage='public_citation'):
        if ranking not in ('lexical', 'citation_v1'): raise ValueError('unknown ranking version')
        if type(top_k) is not int or not 1 <= top_k <= 50: raise ValueError('top_k must be 1..50')
        if purpose not in ('evidence', 'template', 'standards', 'education'): raise ValueError('unknown retrieval purpose')
        if not isinstance(query, str) or len(query) > 300: raise ValueError('query must be text up to 300 characters')
        query_terms = set(tokens(query))
        if not query_terms: return []
        single_char_terms = {term for term in query_terms if re.fullmatch(r'[\u3400-\u9fff]', term)}
        eligible = []
        for row in self.rows:
            meta = row['metadata']
            template = row['role'] == 'template' or meta.get('kind') == 'answer_template'
            if not flat:
                if row['role'] == 'staging' or template != (purpose == 'template'): continue
                domains=meta.get('retrieval_domains')
                required_domain={'evidence':'health_guidance','standards':'standards_reference','education':'education_reference'}.get(purpose)
                if required_domain and (domains is not None or purpose in ('standards','education')):
                    if not isinstance(domains,list) or required_domain not in domains:continue
                # Preview includes pending only; rejected/retired records remain excluded.
                states = ('approved', 'pending_review') if preview else ('approved',)
                if row['review_status'] not in states or row['source_status'] not in states: continue
                if not preview and not row['locator']: continue
                tags = meta.get('population_tags')
                if population and isinstance(tags, list) and tags and population not in tags and '通用' not in tags: continue
            text = row['original_document']
            if not text.strip(): continue
            searchable = unicodedata.normalize('NFKC', str(meta.get('title') or '') + ' ' + text).lower()
            counts = Counter(tokens(searchable))
            # Bigrams omit characters embedded in words. Add only explicitly queried
            # single characters so ordinary multi-character ranking stays unchanged.
            for term in single_char_terms:
                counts[term] = searchable.count(term)
            eligible.append((row, counts))
        if not eligible: return []
        aliases = defaultdict(list)
        for row, _ in eligible:
            aliases[row['chunk_id']].append({'collection': row['collection_name'], 'id': row['document_id'],
                'source_id': row['source_id'], 'locator': row['locator']})
        if not flat:
            unique = {}
            for row, counts in sorted(eligible, key=lambda pair: (
                    pair[0]['source_status'] != 'approved', pair[0]['review_status'] != 'approved',
                    pair[0]['collection_name'], pair[0]['document_id'])):
                unique.setdefault(row['chunk_id'], (row, counts))
            eligible = list(unique.values())
        frequencies = Counter(term for _, counts in eligible for term in counts)
        avg_len = sum(sum(counts.values()) for _, counts in eligible) / len(eligible)
        ranked = []
        for row, counts in eligible:
            length, score = sum(counts.values()), 0.0
            for term in query_terms:
                tf = counts[term]
                if not tf: continue
                idf = math.log(1 + (len(eligible) - frequencies[term] + .5) / (frequencies[term] + .5))
                score += idf * tf * 2.2 / (tf + 1.2 * (.25 + .75 * length / max(avg_len, 1)))
            if score > 0: ranked.append((score, row))
        ranked.sort(key=lambda pair: (-pair[0], pair[1]['collection_name'], pair[1]['document_id']))
        # Dedup only eligible hits, after filtering. Keep all eligible citations per text identity.
        results, seen = [], set()
        for score, row in ranked:
            if not flat and row['chunk_id'] in seen: continue
            seen.add(row['chunk_id'])
            results.append({'chunk_id': row['chunk_id'], 'id': row['document_id'], 'collection': row['collection_name'],
                'text': row['original_document'], 'score': round(score, 6), 'source_id': row['source_id'],
                'source_locator': row['locator'], 'role': row['role'], 'review_status': row['review_status'],
                'source_status': row['source_status'], 'preview_only': bool(preview or flat),
                'usable_as_evidence': bool(not preview and not flat and purpose == 'evidence'),
                'aliases': aliases[row['chunk_id']] if not flat else [
                    {'collection': row['collection_name'], 'id': row['document_id'], 'source_id': row['source_id'], 'locator': row['locator']}]})
            if len(results) >= (50 if ranking == 'citation_v1' else top_k): break
        if ranking == 'citation_v1':
            from services.evidence_selection import rank_candidates
            index = {(r['collection_name'], r['document_id']): r for r in self.rows}
            for hit in results:
                row = index[(hit['collection'], hit['id'])]
                hit['metadata'] = dict(row['metadata'])
                hit['metadata']['review_status'] = row['review_status']
                hit['metadata']['source_status'] = row['source_status']
                hit['metadata']['locator'] = row['locator']
            results = rank_candidates(query, results, usage=usage)
        return results[:top_k]
