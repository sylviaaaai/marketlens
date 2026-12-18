"""Deterministic grouping and source checks shared by the formal pipeline."""
from collections import Counter,defaultdict
import json
import re

def human_evidence(value):
    if isinstance(value,str):
        try:return human_evidence(json.loads(value))
        except (TypeError,ValueError):return False
    if isinstance(value,dict):return value.get('kind')=='human_confirmation' and value.get('authority')=='user_explicit_instruction' or any(human_evidence(v) for v in value.values())
    return isinstance(value,list) and any(human_evidence(v) for v in value)


def identity_state(uid,entities,events,resolution_status):
    lineage=[];node=uid
    while node:
        if node not in entities:raise ValueError('identity_parent_missing')
        lineage.append(node);node=entities[node]['parent_id']
    if not lineage:return 'unresolved'
    states=[events.get(('entity',e),{}) for e in lineage]
    if any(e.get('status')=='deprecated' for e in states):return 'deprecated'
    if resolution_status=='confirmed' and all(e.get('status')=='confirmed' and human_evidence(e.get('payload','')) for e in states):return 'human_confirmed_identity'
    if resolution_status=='confirmed':return 'experiment_confirmed_not_human'
    return 'candidate_or_ambiguous'


def semantic_flags(claim,text,surface):
    flags=[]
    if re.search(r'回购|repurchase',(claim.get('kind') or '')+' '+(claim.get('summary') or ''),re.I) and re.search(r'用空|用完|用过|[0-9一二三四五六七八九十]+瓶',text):flags.append('usage_quantity_not_verified_repurchase')
    if claim.get('kind')=='opinion' and len(text.strip())<18 and surface and text.strip().lower()==surface.strip().lower():flags.append('bare_name_performance_needs_semantic_review')
    return flags


def summarize(facts,entities,occurrences=(),*,include_legacy_aspects=True):
    groups=defaultdict(list)
    for f in facts:
        if f.get('entity_id'):groups[f['entity_id']].append(f)
    for m in occurrences:
        if m.get('entity_id'):groups.setdefault(m['entity_id'],[])
    products=[]
    for uid,rows in groups.items():
        e=entities[uid];node=e
        appearances=[m for m in occurrences if m.get('entity_id')==uid]
        while node['parent_id']:node=entities[node['parent_id']]
        # Claim identity, not display/Target row count, is the counting unit.
        unique={r['claim_key']:r for r in rows if r['bucket'] in ('confirmed_identity_preview','candidate_preview')}
        aspects=defaultdict(dict)
        if include_legacy_aspects:
            for r in unique.values():
                c=r['claim'];key=(c.get('aspect'),c.get('sentiment'),c.get('kind'),c.get('summary'))
                aspects[key][r['claim_key']]=r
        aspects_out=[dict(aspect=k[0],sentiment=k[1],kind=k[2],summary=k[3],claim_count=len(v),
            source_count=len({(r['post_id'],r['source_id']) for r in v.values()}),claim_keys=list(v)) for k,v in aspects.items()]
        products.append(dict(entity_id=uid,brand_id=node['id'],brand=node['name'],name=e['name'],level=e['kind'],
            category=e['category'],model=e['model'],generation=e['generation'],variant=e['variant'],parent_id=e['parent_id'],
            identity_states=sorted({r['identity_status'] for r in rows+appearances}),aliases=sorted({r['surface'] for r in rows+appearances if r['surface']}),
            post_count=len({r['post_id'] for r in unique.values()}),appearance_post_count=len({r['post_id'] for r in rows+appearances}),
            valid_claim_count=len(unique),source_count=len({(r['post_id'],r['source_id']) for r in unique.values()}),
            sentiments=dict(Counter(r['claim'].get('sentiment','未提供') for r in unique.values())),
            kinds=dict(Counter(r['claim'].get('kind','未提供') for r in unique.values())),aspects=aspects_out,
            quarantined_claim_count=len({r['claim_key'] for r in rows if r['bucket']=='quarantine'}),
            pending_claim_count=len({r['claim_key'] for r in rows if r['bucket']=='candidate_preview'}),
            claim_keys=sorted({r['claim_key'] for r in rows}),
            grouping='unknown_family' if e['kind']=='brand' else 'unknown_generation' if e['kind']=='family' else 'specific'))
    return sorted(products,key=lambda p:(-p['post_count'],-p['valid_claim_count'],p['entity_id']))
