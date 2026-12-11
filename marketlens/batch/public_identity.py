"""Import reviewed catalog knowledge into a fresh, append-only runtime KB."""
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from experiments.product_identity_kb import KnowledgeBase
from experiments.product_identity_kb.brand_evidence import append_canonical_brand
from experiments.product_identity_kb.storage import canonical, connection, digest
from marketlens.annotation.ai.entity_resolution import norm

PUBLIC_SEED = Path(__file__).with_name('identity_seed_v1.json').resolve()
VERSION = 'marketlens_identity_seed_v1'
MARKER = 'public-identity:initialized'
ENTITY_FIELDS = {'id', 'name', 'kind', 'parent_id', 'category', 'model', 'generation', 'variant', 'status', 'source'}
ALIAS_FIELDS = {'id', 'surface', 'entity_id', 'brand_scope', 'category_scope', 'status', 'source'}


def _proof(seed, source):
    if source not in seed['sources']:
        raise ValueError('public_identity_source_missing')
    return canonical(dict(kind='public_identity_review', version=VERSION, source=source))


def _catalog(kb, c, seed):
    entities = {}
    for row in seed['entities']:
        if set(row) != ENTITY_FIELDS or not re.fullmatch(r'entity_[0-9a-f]{32}', row['id']):
            raise ValueError('invalid_public_entity')
        uid, kind, parent_id, name = (row[k] for k in ('id', 'kind', 'parent_id', 'name'))
        category, model, generation, variant = (row[k] for k in ('category', 'model', 'generation', 'variant'))
        parent = entities.get(parent_id)
        valid_parent = {'brand': parent_id is None, 'family': parent and parent['kind'] == 'brand',
                        'product': parent and parent['kind'] in ('brand', 'family')}
        if not norm(name) or not valid_parent.get(kind) or (kind != 'product' and any((model, generation, variant))):
            raise ValueError('invalid_public_identity_hierarchy')
        if category != (norm(category) or None) or (parent and parent['category'] and category and parent['category'] != category):
            raise ValueError('public_identity_category_conflict')
        if row['status'] not in ('candidate', 'confirmed', 'deprecated'):
            raise ValueError('invalid_public_entity_status')
        evidence = _proof(seed, row['source'])
        key = digest([kind, parent_id, norm(name), category, norm(model), norm(generation), norm(variant)])
        c.execute('INSERT INTO entities VALUES(?,?,?,?,?,?,?,?,?,?)',
                  (uid, key, name, kind, parent_id, category, model, generation, variant, evidence))
        if row['status'] != 'candidate':
            kb._event(c, 'public-identity:entity:'+uid, 'entity', row['status'], dict(evidence=evidence), entity_id=uid)
        entities[uid] = row

    for row in seed['aliases']:
        if set(row) != ALIAS_FIELDS or not re.fullmatch(r'alias_[0-9a-f]{32}', row['id']):
            raise ValueError('invalid_public_alias')
        uid, surface, entity_id, brand_scope, category = (row[k] for k in ('id', 'surface', 'entity_id', 'brand_scope', 'category_scope'))
        entity = entities.get(entity_id)
        normalized = norm(surface)
        if not entity or not normalized or (brand_scope and kb._brand(c, entity_id) != brand_scope):
            raise ValueError('invalid_public_alias_scope')
        if category != (norm(category) or None) or (category and entity['category'] and entity['category'] != category):
            raise ValueError('public_alias_category_conflict')
        if row['status'] not in ('candidate', 'confirmed', 'rejected', 'revoked'):
            raise ValueError('invalid_public_alias_status')
        evidence = _proof(seed, row['source'])
        key = digest([normalized, entity_id, brand_scope, category, VERSION])
        c.execute('INSERT INTO aliases VALUES(?,?,?,?,?,?,?,?,?)',
                  (uid, key, surface, normalized, entity_id, brand_scope, category, evidence, VERSION))
        if row['status'] != 'candidate':
            kb._event(c, 'public-identity:alias:'+uid, 'alias', row['status'], dict(evidence=evidence), alias_id=uid)

    for edge in seed['brand_edges']:
        if set(edge) != {'from', 'to', 'source'}:
            raise ValueError('invalid_public_brand_edge')
        source, target = edge['from'], edge['to']
        append_canonical_brand(kb, c, source, target, operation_key='public:'+digest([source,target]),
                               evidence=_proof(seed, edge['source']))


def import_public_seed(path, expected_sha):
    encoded = PUBLIC_SEED.read_bytes()
    if hashlib.sha256(encoded).hexdigest() != expected_sha:
        raise ValueError('public_identity_seed_changed')
    seed = json.loads(encoded)
    if set(seed) != {'version', 'sources', 'entities', 'aliases', 'brand_edges'} or seed['version'] != VERSION:
        raise ValueError('unsupported_public_identity_seed')
    for source, url in seed['sources'].items():
        link = urlsplit(url)
        if not re.fullmatch('[a-z0-9_]+', source) or link.scheme != 'https' or not link.hostname or link.username or link.query:
            raise ValueError('invalid_public_source')
    if not path.exists():
        KnowledgeBase.create_experiment(path, provenance=dict(run_id=VERSION, input_sha256=expected_sha,
                                                              purpose='public_identity_runtime'))
    kb = KnowledgeBase(path)
    with connection(path, True) as c:
        profile = json.loads(c.execute('SELECT provenance_json FROM experiment_metadata').fetchone()[0])
        if profile.get('run_id') != VERSION or profile.get('input_sha256') != expected_sha:
            raise ValueError('public_identity_requires_fresh_runtime')
        marker = c.execute('SELECT payload FROM events WHERE operation_key=?', (MARKER,)).fetchone()
        if marker:
            if json.loads(marker[0]) != dict(version=VERSION, sha256=expected_sha):
                raise ValueError('public_identity_manifest_conflict')
        else:
            _catalog(kb, c, seed)
            kb._event(c, MARKER, 'resolve', 'applied', dict(version=VERSION, sha256=expected_sha))
    return kb
