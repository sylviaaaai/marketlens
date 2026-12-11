"""Strict JSON contract. Offsets are Python Unicode indices, end-exclusive.

source_id is post_id for title/body and frozen observation_id for comments,
including replies. comment_id (possibly null) remains separate source metadata.
Each opinion targets one product; repeat rows to annotate multiple products.
"""
from typing import Literal, NotRequired, TypedDict

SCHEMA_VERSION = 'stage_b_human_v1'
POST_STATUSES = ('unannotated', 'draft', 'confirmed', 'needs_review')
SOURCE_STATUSES = ('unchecked', 'checked', 'checked_no_annotations', 'needs_review')
LINKAGES = ('direct', 'context', 'unresolved')


class StageBError(ValueError):
    """Stable error code, without source text or database details."""


def require(condition, code):
    if not condition:
        raise StageBError(code)


class Evidence(TypedDict):
    source_type: Literal['title', 'body', 'comment']
    source_id: int
    start: int
    end: int
    evidence: str


class Source(TypedDict):
    source_type: Literal['title', 'body', 'comment']
    source_id: int
    comment_id: int | None
    observation_id: int | None
    level: Literal[1, 2] | None
    parent_observation_id: int | None
    source_text: str | None
    text_sha256: str
    review_status: Literal['unchecked', 'checked', 'checked_no_annotations', 'needs_review']


class Product(TypedDict):
    product_id: str
    brand: str | None
    product_name: str | None
    version: str | None
    identity_level: Literal['specific', 'series_only', 'brand_only', 'unknown']
    mentions: list[Evidence]


class Opinion(TypedDict):
    product_id: str | None
    product_mention: str | None
    aspect: str
    sentiment: Literal['positive', 'negative', 'neutral', 'uncertain']
    opinion_type: Literal['explicit']
    evidence: Evidence
    linkage: NotRequired[Literal['direct', 'context', 'unresolved']]
    linkage_basis: NotRequired[str | None]


class Comparison(TypedDict):
    subject_id: str | None
    subject_mention: str | None
    object_id: str | None
    object_mention: str | None
    aspect: str
    relation: Literal['more', 'less', 'better', 'worse', 'similar', 'different']
    evidence: Evidence


class Switch(TypedDict):
    from_product_id: str | None
    from_mention: str | None
    to_product_id: str
    to_mention: str | None
    evidence: Evidence


class Annotations(TypedDict):
    schema_version: str
    products: list[Product]
    opinions: list[Opinion]
    comparisons: list[Comparison]
    switches: list[Switch]


def empty_annotations() -> Annotations:
    return dict(schema_version=SCHEMA_VERSION, products=[], opinions=[], comparisons=[], switches=[])


def shape(value, fields, *, optional=''):
    required=set(fields.split())
    require(type(value) is dict and required <= set(value) <= required | set(optional.split()), 'invalid_fields')


def text(value):
    return type(value) is str and bool(value.strip())


def optional_text(value):
    return value is None or text(value)


def source_key(source):
    return source['source_type'], source['source_id']


def linkage_complete(annotations):
    return all(op.get('linkage') in LINKAGES for op in annotations['opinions'])


def validate(annotations, sources, *, complete=False, require_linkage=False):
    """Validate a whole post, including exact quote ownership and all references.

    Drafts may leave sources unchecked but persisted records must be structurally
    valid. Incomplete form inputs can stay in UI memory until a valid save.
    Returns source keys with any explicit human annotation (including mentions).
    """
    shape(annotations, 'schema_version products opinions comparisons switches')
    require(annotations['schema_version'] == SCHEMA_VERSION, 'schema_version_invalid')
    require(all(type(annotations[k]) is list for k in ('products','opinions','comparisons','switches')),
            'invalid_collection')
    by_source = {}
    for s in sources:
        key = source_key(s)
        require(key not in by_source, 'source_duplicate')
        require(s['review_status'] in SOURCE_STATUSES, 'source_status_invalid')
        by_source[key] = s
    used = set()

    def quote(q):
        shape(q, 'source_type source_id start end evidence')
        require(q['source_type'] in ('title','body','comment') and
                type(q['source_id']) is int and q['source_id'] > 0, 'source_reference_invalid')
        key = source_key(q)
        require(key in by_source, 'source_reference_invalid')
        original = by_source[key]['source_text']
        require(type(q['start']) is int and type(q['end']) is int and
                type(original) is str and 0 <= q['start'] < q['end'] <= len(original) and
                text(q['evidence']) and original[q['start']:q['end']] == q['evidence'], 'evidence_invalid')
        used.add(key)
        return original

    def source_mentions(original, *mentions):
        require(all(mention is None or mention in original for mention in mentions), 'product_mention_source_invalid')

    ids = set()
    for p in annotations['products']:
        shape(p, 'product_id brand product_name version identity_level mentions')
        require(text(p['product_id']) and p['product_id'] not in ids, 'product_id_invalid')
        ids.add(p['product_id'])
        require(all(optional_text(p[k]) for k in ('brand','product_name','version')), 'product_identity_invalid')
        require(p['identity_level'] in ('specific','series_only','brand_only','unknown'), 'identity_level_invalid')
        if p['identity_level'] == 'specific':
            require(text(p['product_name']), 'product_identity_invalid')
        if p['identity_level'] == 'series_only':
            require(text(p['product_name']) and p['version'] is None, 'product_identity_invalid')
        if p['identity_level'] == 'brand_only':
            require(text(p['brand']) and p['product_name'] is None and p['version'] is None, 'product_identity_invalid')
        if p['identity_level'] == 'unknown':
            require(all(p[k] is None for k in ('brand','product_name','version')), 'product_identity_invalid')
        require(type(p['mentions']) is list and bool(p['mentions']), 'mentions_required')
        for mention in p['mentions']:
            quote(mention)

    def reference(pid, mention, *, unknown=True):
        require(optional_text(mention), 'product_mention_invalid')
        require((pid is None and unknown) or (type(pid) is str and pid in ids), 'product_reference_invalid')
        if pid is None and unknown:
            # Unknown switch-out has no necessary mention; other unknown targets
            # are checked by their callers below.
            return

    for op in annotations['opinions']:
        shape(op, 'product_id product_mention aspect sentiment opinion_type evidence',optional='linkage linkage_basis')
        linkage=op.get('linkage')
        require('linkage' not in op or linkage in LINKAGES, 'linkage_invalid')
        require(optional_text(op.get('linkage_basis')) and
                (op.get('linkage_basis') is None or linkage=='context'), 'linkage_basis_invalid')
        if require_linkage:require(linkage in LINKAGES, 'linkage_required')
        if linkage in ('direct','context'):require(op['product_id'] is not None, 'linkage_product_required')
        if linkage=='unresolved':require(op['product_id'] is None, 'linkage_unresolved_product')
        reference(op['product_id'], op['product_mention'])
        require(linkage=='unresolved' or op['product_id'] is not None or text(op['product_mention']), 'product_mention_required')
        require(text(op['aspect']) and op['sentiment'] in ('positive','negative','neutral','uncertain') and
                op['opinion_type'] == 'explicit', 'opinion_invalid')
        source_mentions(quote(op['evidence']),op['product_mention'])
    for comp in annotations['comparisons']:
        shape(comp, 'subject_id subject_mention object_id object_mention aspect relation evidence')
        for side in ('subject','object'):
            reference(comp[side+'_id'], comp[side+'_mention'])
            require(comp[side+'_id'] is not None or text(comp[side+'_mention']), 'product_mention_required')
        require(comp['subject_id'] is None or comp['subject_id'] != comp['object_id'], 'comparison_self_reference')
        require(text(comp['aspect']) and comp['relation'] in ('more','less','better','worse','similar','different'),
                'comparison_invalid')
        source_mentions(quote(comp['evidence']),comp['subject_mention'],comp['object_mention'])
    for switch in annotations['switches']:
        shape(switch, 'from_product_id from_mention to_product_id to_mention evidence')
        reference(switch['from_product_id'], switch['from_mention'])
        reference(switch['to_product_id'], switch['to_mention'], unknown=False)
        require(switch['from_product_id'] != switch['to_product_id'], 'switch_self_reference')
        source_mentions(quote(switch['evidence']),switch['from_mention'],switch['to_mention'])
    for key, source in by_source.items():
        require(source['review_status'] != 'checked_no_annotations' or key not in used,
                'source_not_empty')
        if complete:
            require(source['review_status'] in ('checked','checked_no_annotations') and
                    source['source_text'] is not None, 'sources_incomplete')
    return used
