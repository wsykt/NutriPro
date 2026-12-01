"""Exact threshold search for full-text character-shingle Jaccard, without embeddings.

Length and globally ordered prefix filtering cover every input document. The output
is a review queue, never permission to merge sources or conflicting quantities.
"""
from collections import Counter, defaultdict
from math import ceil
import re
import unicodedata


def normalize(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text or '')).lower()


def find_candidates(records, threshold=.85):
    if not 0 < threshold <= 1:
        raise ValueError('threshold must be within (0, 1]')
    vocab, docs, exact = {}, [], {}
    frequency = Counter()
    for row in records:
        text = normalize(row['document'])
        if not text:
            continue
        member = {'collection': row['collection'], 'id': row['id']}
        if text in exact:
            docs[exact[text]]['members'].append(member)
            continue
        tokens = set()
        for pos in range(max(1, len(text) - 3)):
            gram = text[pos:pos + 4]
            if gram not in vocab: vocab[gram] = len(vocab)
            tokens.add(vocab[gram])
        exact[text] = len(docs)
        docs.append({'text': text, 'tokens': tokens, 'members': [member]})
        frequency.update(tokens)
    index, pairs, compared = defaultdict(list), [], 0
    for current in sorted(range(len(docs)), key=lambda i: (len(docs[i]['tokens']), i)):
        doc = docs[current]
        tokens = doc['tokens']
        ordered = sorted(tokens, key=lambda token: (frequency[token], token))
        prefix = ordered[:len(tokens) - ceil(threshold * len(tokens)) + 1]
        candidates = set()
        min_length = ceil(threshold * len(tokens))
        for token in prefix:
            for previous in index[token]:
                if len(docs[previous]['tokens']) >= min_length:
                    candidates.add(previous)
        for previous in sorted(candidates):
            other = docs[previous]
            compared += 1
            common = len(tokens & other['tokens'])
            score = common / (len(tokens) + len(other['tokens']) - common)
            if score >= threshold:
                pairs.append({'left': other['members'], 'right': doc['members'],
                              'lexical_similarity': round(score, 6), 'action': 'manual_review',
                              'quantity_tokens_differ': set(re.findall(r'\d+(?:\.\d+)?', other['text'])) != set(re.findall(r'\d+(?:\.\d+)?', doc['text']))})
        for token in prefix: index[token].append(current)
    pairs.sort(key=lambda pair: -pair['lexical_similarity'])
    return {'method': 'full-text normalized 4-character Jaccard with exact prefix filtering',
            'threshold': threshold, 'input_records': len(records), 'unique_nonempty_texts': len(docs),
            'skipped_large_bucket_documents': 0, 'lexical_scan_complete': True,
            'semantic_scan_complete': False, 'candidate_comparisons': compared, 'pairs': pairs}
