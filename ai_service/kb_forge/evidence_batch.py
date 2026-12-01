"""Validate review batches without silently downgrading JSON Schema dialects."""
from copy import deepcopy
import hashlib
import json
import jsonschema


def validator_for(schema):
    declared = schema.get('$schema', '')
    if declared.startswith('https://json-schema.org/draft/2020-12/'):
        modern = getattr(jsonschema, 'Draft202012Validator', None)
        if modern:
            modern.check_schema(schema)
            return modern(schema), 'draft2020-12'
        # The current v2 schema uses a strict subset also defined by Draft 7. Check every
        # schema keyword before translating; a future newer feature must fail explicitly.
        supported = {'$schema','title','type','required','properties','items','allOf','if','then',
                     'enum','const','minItems','minimum','minLength','pattern'}
        def check(node):
            if not isinstance(node, dict) or set(node) - supported:
                raise ValueError('JSON Schema dependency is too old for this schema; install jsonschema>=4.18')
            for child in node.get('properties', {}).values(): check(child)
            for key in ('items','if','then'):
                if key in node: check(node[key])
            for child in node.get('allOf', []): check(child)
        check(schema)
        converted = deepcopy(schema)
        converted['$schema'] = 'http://json-schema.org/draft-07/schema#'
        jsonschema.Draft7Validator.check_schema(converted)
        return jsonschema.Draft7Validator(converted), 'explicit-draft7-compatible-subset'
    raise ValueError('unsupported evidence schema dialect')


def load_batch(path, schema):
    validator, engine = validator_for(schema)
    batch = json.loads(path.read_text(encoding='utf-8'))
    records, seen = [], set()
    for entry in batch['entries']:
        validator.validate(entry)
        if entry['id'] in seen: raise ValueError('duplicate batch entry ID: ' + entry['id'])
        seen.add(entry['id'])
        if hashlib.sha256(entry['text'].encode()).hexdigest() != entry['content_hash']:
            raise ValueError('review batch content hash mismatch: ' + entry['id'])
        records.append({'collection':'v2_review_batch', 'id':entry['id'],
                        'document':entry['text'], 'metadata':entry})
    return records, engine
