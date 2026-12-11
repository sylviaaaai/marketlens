"""Standalone v0.3 JSON Schema and dependency-free strict structural checker."""
VERSION = 'extraction_v2_qwen_system_v0.3'


def obj(fields):
    return dict(type='object', properties=fields, required=list(fields), additionalProperties=False)


def enum(values):
    return dict(enum=values.split())


TEXT = dict(type='string', minLength=1)
NULLABLE = dict(type=['string', 'null'], minLength=1)
def array(item): return dict(type='array', items=item)
IDENTITY = obj({k: NULLABLE for k in ('brand', 'family', 'model', 'generation', 'variant', 'category')})
MENTION = obj(dict(source_id=TEXT, surface=TEXT,
    mention_scope=enum('brand family specific_product ambiguous_reference'), identity_candidate=IDENTITY,
    candidate_basis=enum('explicit context verified_alias general_knowledge context_and_general_knowledge unresolved')))
EVIDENCE = obj(dict(source_id=TEXT, quote=TEXT, purpose=TEXT))
TARGET = obj(dict(surface=NULLABLE, anchor_source_id=NULLABLE, anchor_quote=NULLABLE,
    linkage=enum('direct title_context body_context tag_context parent_context author_confirmation other_comment_context ambiguous unresolved'),
    role=enum('subject object from to referent'), supporting_evidence=array(EVIDENCE)))
RELATION = obj(dict(type=enum('comparison behavior'), dimension=NULLABLE,
    direction=dict(enum=[None, 'more', 'less', 'better', 'worse', 'similar', 'different']),
    action=dict(enum=[None, 'switch', 'purchase', 'repurchase', 'purchase_intent', 'recommend', 'avoid'])))
CLAIM = obj(dict(source_id=TEXT, quote=TEXT,
    kind=enum('opinion observation product_fact marketing_claim comparison behavior'),
    aspect=NULLABLE, phenomenon=NULLABLE,
    phenomenon_state=enum('present absent improved worsened unclear not_applicable'),
    sentiment=dict(enum=[None, 'positive', 'negative', 'neutral', 'uncertain']), summary=NULLABLE,
    evidence_nature=enum('firsthand reported visual_observation promotional unspecified'),
    conditions=array(obj(dict(name=TEXT, value=TEXT, source_id=TEXT, quote=TEXT))),
    targets=array(TARGET), relation=dict(anyOf=[dict(type='null'), RELATION])))
SCHEMA = obj(dict(schema_version=dict(enum=[VERSION]), mentions=array(MENTION), claims=array(CLAIM)))


def errors(value, schema, path='$'):
    if 'anyOf' in schema:
        return [] if any(not errors(value, s, path) for s in schema['anyOf']) else [path + ':anyOf']
    if 'enum' in schema and value not in schema['enum']: return [path + ':enum']
    kinds = dict(object=dict, array=list, string=str, null=type(None))
    expected = schema.get('type')
    if expected and type(value) not in [kinds[t] for t in ([expected] if isinstance(expected, str) else expected)]:
        return [path + ':type']
    out = []
    if isinstance(value, str) and len(value) < schema.get('minLength', 0): out.append(path + ':empty')
    if expected == 'object':
        if not set(schema['required']) <= set(value) <= set(schema['properties']): out.append(path + ':fields')
        for k, s in schema['properties'].items():
            if k in value: out.extend(errors(value[k], s, path + '.' + k))
    if expected == 'array':
        for i, item in enumerate(value): out.extend(errors(item, schema['items'], f'{path}[{i}]'))
    return out
