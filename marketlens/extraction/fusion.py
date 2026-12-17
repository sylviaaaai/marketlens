
"""Current aspect contract, with frozen v0.3/v0.5 readers."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .schema import CLAIM, IDENTITY, MENTION, SCHEMA, TEXT, array, obj
from marketlens.knowledge.aspects.aspect_kb import aspect_catalog, aspect_snapshot
from experiments.product_identity_kb.storage import digest

VERSION = 'extraction_v05_aspects'
C2_VERSION = 'extraction_v05_c2'
C2_R1_VERSION = 'extraction_v05_c2_r1'
C2_VERSIONS = (C2_VERSION, C2_R1_VERSION)
PREVIOUS_VERSION = 'extraction_v05'
ASPECT_VERSIONS = (VERSION, *C2_VERSIONS)
FUSED_VERSIONS = (PREVIOUS_VERSION, *ASPECT_VERSIONS)
KB_VERSION = '0.1.2'
PROMPT = Path(__file__).with_name('extraction_v05_prompt.md')

IDENTITY_V05 = deepcopy(IDENTITY)
IDENTITY_V05['properties'].update(
    brand_surface=dict(type=['string','null'],minLength=1),
    brand_names=dict(anyOf=[dict(type='null'),obj(dict(zh=IDENTITY['properties']['brand'],en=IDENTITY['properties']['brand']))]),
    brand_aliases=array(TEXT),
)
MENTION_V05 = deepcopy(MENTION)
MENTION_V05['properties']['identity_candidate'] = IDENTITY_V05
CLAIM_V05 = deepcopy(CLAIM)
CLAIM_V05['properties']['kind']['enum'].append('demand')
CLAIM_V05['properties']['standard_aspect_id'] = CLAIM_V05['properties']['aspect']

ASPECT = dict(anyOf=[
    dict(type='null'),
    obj(dict(status=dict(enum=['standard']), id=TEXT)),
    obj(dict(status=dict(enum=['candidate']), label=TEXT)),
])
CLAIM_ASPECTS = deepcopy(CLAIM_V05)
for field in ('phenomenon', 'phenomenon_state', 'summary', 'standard_aspect_id'):
    CLAIM_ASPECTS['properties'].pop(field)
    if field in CLAIM_ASPECTS['required']:
        CLAIM_ASPECTS['required'].remove(field)
CLAIM_ASPECTS['properties']['aspect'] = ASPECT
CLAIM_CORE = deepcopy(CLAIM_ASPECTS)
CLAIM_CORE['properties'].pop('aspect')
CLAIM_CORE['required'].remove('aspect')

C2_TARGET = obj({key: CLAIM['properties']['targets']['items']['properties'][key]
                 for key in ('surface', 'anchor_source_id', 'role')})
C2_TARGET['properties'].update(surface=TEXT, anchor_source_id=TEXT)
C2_CLAIM = deepcopy(CLAIM_ASPECTS)
C2_CLAIM['properties']['targets'] = array(C2_TARGET)
C2_CLAIM['properties']['evidence_nature']['enum'].append('summary')
C2_CLAIM_CORE = deepcopy(C2_CLAIM)
del C2_CLAIM_CORE['properties']['aspect']
C2_CLAIM_CORE['required'].remove('aspect')

C2_R1_MENTION = dict(anyOf=[
    MENTION,
    obj(dict(MENTION['properties'], identity_candidate=dict(type='null'),
             mention_scope=dict(enum=['ambiguous_reference']),
             candidate_basis=dict(enum=['context', 'unresolved']))),
])

SCHEMAS = {
    SCHEMA['properties']['schema_version']['enum'][0]: SCHEMA,
    PREVIOUS_VERSION: obj(dict(schema_version=dict(enum=[PREVIOUS_VERSION]),mentions=array(MENTION_V05),claims=array(CLAIM_V05))),
    VERSION: obj(dict(schema_version=dict(enum=[VERSION]),mentions=array(MENTION_V05),claims=array(CLAIM_ASPECTS))),
    C2_VERSION: obj(dict(schema_version=dict(enum=[C2_VERSION]), mentions=array(MENTION), claims=array(C2_CLAIM))),
    C2_R1_VERSION: obj(dict(schema_version=dict(enum=[C2_R1_VERSION]), mentions=array(C2_R1_MENTION), claims=array(C2_CLAIM))),
}


def taxonomy(category, *, kb_version=KB_VERSION, kb_path=None):
    catalog = aspect_snapshot(kb_version, kb_path) if kb_path else aspect_catalog(kb_version)
    return [row for row in catalog if row['status']=='active'
            and ('*' in row['applicable_categories'] or category in row['applicable_categories'])]


def configure_extraction(legacy, category, *, inject_aspects=True, version=VERSION, kb_version=KB_VERSION, kb_path=None):
    context = taxonomy(category, kb_version=kb_version, kb_path=kb_path) if inject_aspects else []
    path = PROMPT.with_name(f'{version}_prompt.md') if version in C2_VERSIONS else PROMPT
    prompt = path.read_bytes()
    return dict(legacy, prompt_version=version, prompt=prompt.decode('utf8'),
                prompt_sha256=hashlib.sha256(prompt).hexdigest(),
                aspect_kb=context, aspect_kb_sha256=digest(context), aspect_kb_version=kb_version)


def schema_for(extraction):
    return SCHEMAS[extraction['prompt_version']]


def messages_for(extraction, batch):
    prompt = extraction['prompt']
    if context := extraction.get('aspect_kb'):
        prompt += '\n\n<aspect_kb>\n' + json.dumps(context, ensure_ascii=False, separators=(',', ':')) + '\n</aspect_kb>'
    return [dict(role='system', content=prompt), dict(role='user', content=json.dumps(batch, ensure_ascii=False))]


def aspect_index(rows):
    """Index active IDs and versioned aliases of IDs; never infer via source words."""
    lookup = {}
    for row in rows:
        if row['status'] != 'active':
            continue
        for identifier in (row['aspect_id'], *row.get('previous_ids',[])):
            if identifier in lookup:
                raise ValueError('duplicate_aspect_id')
            lookup[identifier] = row
    return lookup
