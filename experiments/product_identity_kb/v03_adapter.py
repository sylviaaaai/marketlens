"""Read-only v0.3 adaptation. No provider, collection, Gold or Insights writes."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
from copy import deepcopy

from marketlens.annotation.ai.entity_resolution import norm, resolve,name_normalize,name_in_text
from experiments.extraction_v2.identity import match
from experiments.extraction_v2.inputs import batch_record_is_active
from experiments.extraction_v2.validation import source_index, target_linkage, validate
from .storage import canonical, connection, digest
from .service import generic_identity_surface



def file_sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def load_original(path, *, expected_posts):
    """Prove merged output comes from saved raw responses, not a review export."""
    path = Path(path).resolve()
    sha = file_sha(path)
    items = json.loads(path.read_text(encoding='utf-8'))
    if {i['input']['post_id'] for i in items} != set(expected_posts) or len(items) != len(expected_posts):
        raise ValueError('unexpected_or_duplicate_post_population')
    for item in items:
        source_index(item['input'])
        merged = dict(schema_version=item['model_output']['schema_version'], mentions=[], claims=[])
        locations = defaultdict(list)
        batch_checks=defaultdict(list)
        for response_index, response in enumerate(item['responses']):
            if not response['complete']:
                raise ValueError('incomplete_original_response')
            raw = json.loads(response['raw'])
            batch = item['batches'][response['batch_index']]
            batch_name=hashlib.sha256((item['input']['post_id']+':'+str(response['batch_index'])).encode()).hexdigest()[:16]
            saved_input=path.parent/('input_'+batch_name+'.json')
            if not saved_input.is_file() or json.loads(saved_input.read_text(encoding='utf-8'))!=batch:
                raise ValueError('saved_batch_input_missing_or_mismatched')
            if batch['post_id'] != item['input']['post_id']:
                raise ValueError('batch_post_mismatch')
            if any(s not in item['input']['sources'] for s in batch['sources']):
                raise ValueError('batch_source_mismatch')
            batch_validation=validate(raw,batch)
            for kind in ('mentions','claims'):
                for row in batch_validation[kind]:
                    if batch_record_is_active(row['record'], batch):
                        batch_checks[(kind,digest(row['record']))].append(dict(status=row['status'],errors=row['errors']+batch_validation['errors']))
            for kind in ('mentions', 'claims'):
                for index, record in enumerate(raw[kind]):
                    if not batch_record_is_active(record, batch):
                        continue
                    locations[(kind, digest(record))].append(dict(
                        response_index=response_index, batch_index=response['batch_index'],
                        raw_sha256=hashlib.sha256(response['raw'].encode()).hexdigest(),
                        raw_pointer=f'/{kind}/{index}'))
                    if record not in merged[kind]:
                        merged[kind].append(record)
        if merged != item['model_output']:
            raise ValueError('saved_merged_output_not_original_raw')
        item['_locations'] = locations
        item['_batch_checks'] = batch_checks
        item['_input_file'] = dict(path=str(path), sha256=sha, run_id=path.parent.name)
    return items


def checked(item):
    """Current Validator is authoritative; old verdict remains audit metadata."""
    fresh = validate(item['model_output'], item['input'])
    saved = item['validation']
    for kind in ('mentions', 'claims'):
        if len(saved[kind]) != len(fresh[kind]):
            raise ValueError('saved_validation_population_mismatch')
        for a, b in zip(fresh[kind], saved[kind]):
            if (a['index'], a['record']) != (b['index'], b['record']):
                raise ValueError('saved_validation_record_mismatch')
            a['saved_status'] = b['status']
            a['previous_errors']=b['errors']
            a['errors'] = sorted(set(a['errors'] + fresh['errors']))
            per_batch=item.get('_batch_checks',{}).get((kind,digest(a['record'])),[])
            a['errors']=sorted(set(a['errors']+[error for r in per_batch for error in r['errors']]))
            if a['errors']:
                a['status'] = 'invalid'
    return fresh


def namespace(item):
    d, f = item['dataset'], item['_input_file']
    return (f"experiment:qwen-v03:{f['run_id']}:dataset:{d['dataset_id']}:"
            f"manifest:{d['manifest_sha256']}:post:{item['input']['post_id']}:"
            f"snapshot:{item['snapshot_id']}:items:{f['sha256']}")


def reference(item, kind, record):
    locations = item.get('_correction_locations',{}).get((kind,digest(record))) or item['_locations'][(kind, digest(record))]
    provenance = dict(file=item['_input_file'], post_id=item['input']['post_id'],
                      dataset=item['dataset'], snapshot_id=item['snapshot_id'],
                      source_id=record.get('source_id'), record_sha256=digest(record), locations=locations)
    # Content, frozen namespace and original file locator, never array index alone.
    stable_provenance=dict(provenance,file={k:v for k,v in item['_input_file'].items() if k!='path'})
    return kind[:-1] + ':' + digest(stable_provenance), provenance


def ancestors(item, sid):
    index = source_index(item['input'])
    out = []
    parent = index[sid].get('parent_source_id')
    while parent:
        mapping = item.get('source_mapping', {}).get(sid, {})
        if mapping.get('parent_status') != 'exact':
            break
        out.append(index[parent])
        sid = parent
        parent = index[sid].get('parent_source_id')
    return out


def context_refs(item, sid):
    sources = item['input']['sources']
    return [dict(source_id=s['source_id'], role='ancestor' if s['source_id'].startswith('observation:') else s['source_type'],
                 text_sha256=hashlib.sha256(s['text'].encode()).hexdigest(), author_role=s.get('author_role', 'unknown'))
            for s in sources if s['source_type'] in ('title', 'body', 'tag')] + [
        dict(source_id=s['source_id'], role='ancestor', text_sha256=hashlib.sha256(s['text'].encode()).hexdigest(),
             author_role=s.get('author_role', 'unknown')) for s in ancestors(item, sid)]


def _immutable(c, table, fields, values, key_fields):
    """Idempotent append; do not hide changed data via INSERT OR IGNORE."""
    record = dict(zip(fields, values))
    old = c.execute(f"SELECT * FROM {table} WHERE " + ' AND '.join(k + '=?' for k in key_fields),
                    tuple(record[k] for k in key_fields)).fetchone()
    if old:
        if dict(old) != record:
            raise ValueError('immutable_adapter_record_conflict:' + table)
    else:
        c.execute(f"INSERT INTO {table}({','.join(fields)}) VALUES({','.join('?' for _ in fields)})", values)


def persist_record(kb, item, kind, row):
    record = row['record']
    ref, locator = reference(item, kind, record)
    metadata = dict(saved_status=row['saved_status'],previous_errors=row.get('previous_errors',[]),validation_version='phase21')
    if row.get('correction'):metadata.update(origin='review_source_correction',correction=row['correction'],review_status='pending_review',is_gold=False)
    if kind == 'mentions':
        metadata.update(identity_candidate=record.get('identity_candidate'), mention_scope=record.get('mention_scope'),
                        candidate_basis=record.get('candidate_basis'))
    with connection(kb.path, True) as c:
        _immutable(c, 'experiment_records', ['namespace', 'origin_ref', 'record_type', 'source_id', 'record_sha256',
                   'locator_json', 'validation_status', 'errors_json', 'metadata_json'],
                   (namespace(item), ref, kind, record.get('source_id'), digest(record), canonical(locator),
                    row['status'], canonical(row['errors']), canonical(metadata)), ['namespace', 'origin_ref'])
    return ref, locator


def candidate_knowledge(kb, item, mention, *, directory=None):
    """All model/rule proposals remain candidate, including model-only names."""
    raw = mention['identity_candidate']
    if raw is None or not raw['brand'] or any(word in mention['surface'] for word in ('和','与','/')):
        return None
    formal = item.get('_formal_identity_scope')
    if formal and (generic_identity_surface(mention['surface']) or generic_identity_surface(raw['brand'])
                   or raw['category'] not in (None,formal)):
        return None
    evidence = canonical(dict(kind='qwen_candidate_not_verified', source_id=mention['source_id'],
                              candidate_basis=mention['candidate_basis'], namespace=namespace(item)))
    from experiments.extraction_v2.fusion import FUSED_VERSIONS
    brand = None
    if item['model_output']['schema_version'] in FUSED_VERSIONS:
        from .brand_evidence import BrandEvidence
        directory = directory or BrandEvidence.from_kb(kb)
        source = source_index(item['input'])[mention['source_id']]['text']
        names = raw.get('brand_names') or {}
        proposed = {name for name in (raw['brand'], names.get('en'), names.get('zh'), * (raw.get('brand_aliases') or [])) if name}
        canonical_brand = directory.exact(raw['brand'])
        declared = {uid for name in proposed for uid in directory.exact(name)}
        if formal:
            if directory.is_non_brand(raw['brand'], formal):
                return None
            # A model-supplied alias cannot prove its own brand. Consult the literal name
            # or an already reviewed brand alias in the occurrence or its parent chain.
            context = [source,*(s['text'] for s in ancestors(item,mention['source_id']))]
            if not any(name_in_text(raw['brand'], text) or canonical_brand & directory.in_text(text) for text in context):
                return None
        if (not directory.proposal_allowed(mention['surface'], source, raw['brand'])
                or len(canonical_brand | declared) > 1):
            with connection(kb.path, True) as c:
                kb._event(c,'brand-proposal-conflict:'+digest([namespace(item),mention]),'resolve','applied',
                          dict(kind='brand_proposal_quarantined', evidence=evidence, raw_candidate=raw))
            return None
        brand = next(iter(canonical_brand),None)
    brand = brand or kb.register_candidate(raw['brand'], 'brand', evidence=evidence)
    if item['model_output']['schema_version'] in FUSED_VERSIONS:
        for label in sorted(proposed):
            if not directory.exact(label):
                kb.register_alias(label,brand,evidence=evidence,rule_version='qwen-v05-brand-candidate')
    target = brand
    if raw['family']:
        target = kb.register_candidate(raw['family'], 'family', parent_id=brand,
                                        category=raw['category'], evidence=evidence)
    dims = {k: raw[k] for k in ('model', 'generation', 'variant')}
    if any(dims.values()) and raw['family']:
        # Reuse an exact existing structured identity even when its display name
        # already includes the generation. Unknown dimensions are not wildcards.
        with connection(kb.path) as c:
            equivalents=[r['id'] for r in c.execute("SELECT * FROM entities WHERE parent_id=? AND kind='product'",(target,))
                         if norm(r['category'])==norm(raw['category']) and all(norm(r[k])==norm(v) for k,v in dims.items())
                         and kb._entity_state(c,r['id'])!='deprecated']
        if len(equivalents)>1:
            for uid in equivalents:
                kb.register_alias(mention['surface'],uid,brand_scope=brand,category_scope=raw['category'],
                                   evidence=evidence,rule_version='qwen-v03-proposal-only')
            return None
        target = equivalents[0] if equivalents else kb.register_candidate(raw['family'], 'product', parent_id=target,
                                        category=raw['category'], evidence=evidence, **dims)
    kb.register_alias(mention['surface'], target, brand_scope=brand, category_scope=raw['category'],
                      evidence=evidence, rule_version='qwen-v03-proposal-only')
    return target


def target_mention(kb,item,claim,claim_ref,target,lookup):
    """Single authoritative anchor-to-identity path, independent of Qwen arrays."""
    sources=source_index(item['input']);sid=claim['source_id']
    anchor=target['anchor_source_id'];surface=target['surface'];linkage=target['linkage']
    proof=dict(original_target=target,claim_source_id=sid,parent_source_id=sources[sid].get('parent_source_id'))
    parent_ids={s['source_id'] for s in ancestors(item,sid)}
    inherited=linkage=='parent_context'
    if linkage=='other_comment_context' or linkage=='ambiguous':return None,'unsafe_or_unresolved_linkage',proof
    if linkage=='unresolved' and not anchor:
        if claim['kind'] not in ('opinion','observation') or not re.search('它|这款|这个|这瓶|这支|你说的',claim['quote']):return None,'unresolved_reference_without_semantic_pointer',proof
        anchor=next((s['source_id'] for s in ancestors(item,sid)),None);inherited=True
    if inherited:
        if anchor not in parent_ids:return None,'unreliable_parent_context',proof
        if re.fullmatch(r'(谢谢|感谢|好的|收到|点了|蹲|哈哈|求链接)[！!。.\s]*',claim['quote']):return None,'not_product_evaluation',proof
        if claim['kind'] not in ('opinion','observation','product_fact') or re.search('换成|换到|改用|另一款|改成',sources[sid]['text']):return None,'child_switches_or_not_product_evaluation',proof
        parent_mentions={mid for (source,_),ids in lookup.items() if source==anchor for mid in ids}
        parent_states=[kb.get_resolution(mid) for mid in parent_mentions]
        if any(r['reason']=='composite_mention_requires_individual_targets' for r in parent_states):return None,'parent_product_not_unique',proof
        objects={kb.get_resolution(mid)['entity_id'] or mid for mid in parent_mentions}
        if len(objects)!=1:return None,'parent_product_not_unique',proof
        spellings={name for (source,name),ids in lookup.items() if source==anchor and ids}
        if len(spellings)>1 and not all(r['status']=='confirmed' for r in parent_states):return None,'parent_product_not_unique',proof
        child_mentions={mid for (source,_),ids in lookup.items() if source==sid for mid in ids}
        if any((kb.get_resolution(mid)['entity_id'] or mid) not in objects for mid in child_mentions):return None,'child_product_conflict',proof
        if not surface:
            mid=next(iter(parent_mentions));proof.update(identity_inheritance='unique_parent_explicit_reference',effective_anchor_source_id=anchor)
            return mid,'linked_parent_identity',proof
    if not anchor or not surface or not name_in_text(surface,sources.get(anchor,{}).get('text','')):return None,'no_valid_product_anchor',proof
    matches=lookup[(anchor,name_normalize(surface))]
    if len(matches)>1:
        ids={kb.get_resolution(mid)['entity_id'] or mid for mid in matches}
        if len(ids)!=1:return None,'multiple_valid_mentions_for_anchor',proof
    if matches:
        proof.update(identity_inheritance='parent_context' if inherited else None,effective_anchor_source_id=anchor)
        return matches[0],'linked_parent_identity' if inherited else 'linked',proof
    # A validated Target is an evidence-backed identity occurrence in its own
    # right, not a fabricated original Qwen Mention. No product fact is created.
    origin='derived-target:'+digest([claim_ref,target])
    metadata=dict(origin='validated_claim_target',claim_ref=claim_ref,original_target=target,
                  identity_inheritance='parent_context' if inherited else None,
                  parent_source_id=sources[sid].get('parent_source_id'),
                  bounded_identity_context=[dict(s,role=s['source_type']) for s in sources.values() if s['source_type'] in ('title','body','tag')]+
                    [dict(s,role='ancestor') for s in ancestors(item,anchor)])
    topic=item.get('_search_category','粉底液')
    category=topic if any(topic in s['text'] for s in sources.values() if s['source_type'] in ('title','body','tag')) else None
    metadata['category_origin']='post_topic_only' if category else 'unknown'
    if item.get('_formal_identity_scope'):metadata['formal_identity_scope']=item['_formal_identity_scope']
    mid=kb.import_mention(namespace(item),origin,anchor,surface,sources[anchor]['text'],category=category,candidate_metadata=metadata)
    proof.update(derived_reference=origin,effective_anchor_source_id=anchor,identity_inheritance=metadata['identity_inheritance'])
    return mid,'linked_parent_identity' if inherited else 'linked_validated_target',proof


def corrected_claims(item,corrections):
    """Explicit, separately hashed source corrections; never edits raw output."""
    out=[];seen={}
    for correction in corrections:
        if correction['post_id']!=item['input']['post_id']:continue
        key=correction['original_claim_sha256'];token=digest(correction)
        if key in seen:
            if seen[key]!=token:raise ValueError('conflicting_source_corrections')
            continue
        seen[key]=token
        original=next((c for c in item['model_output']['claims'] if digest(c)==correction['original_claim_sha256']),None)
        if original is None:raise ValueError('correction_original_claim_missing')
        original_check=validate(dict(schema_version=item['model_output']['schema_version'],mentions=[],claims=[original]),item['input'])['claims'][0]
        if 'source_evidence' not in original_check['errors']:raise ValueError('correction_requires_wrong_source_original')
        source=correction['source_id'];anchor=original['source_id']
        sources=source_index(item['input'])
        if anchor not in {s['source_id'] for s in ancestors(item,source)} or not original['quote'] or original['quote'] not in sources[source]['text']:raise ValueError('correction_not_attested_child_source')
        corrected=deepcopy(original);corrected['source_id']=source
        for target in corrected['targets']:
            if target['anchor_source_id']!=anchor:raise ValueError('correction_target_not_parent')
            target['linkage']='parent_context'
        result=validate(dict(schema_version=item['model_output']['schema_version'],mentions=[],claims=[corrected]),item['input'])['claims'][0]
        if result['status']=='invalid':raise ValueError('corrected_claim_still_invalid')
        result.update(index=len(item['model_output']['claims'])+len(out),saved_status='not_in_original_output',previous_errors=[],correction=correction)
        item.setdefault('_correction_locations',{})[('claims',digest(corrected))]=[dict(original_locations=item['_locations'][('claims',digest(original))],correction=correction,correction_sha256=digest(correction))]
        out.append(result)
    return out


def adapt(kb, items,*,corrections=()):
    if kb.mode != 'experiment':
        raise ValueError('real_adapter_requires_experiment_database')
    result = []
    from experiments.extraction_v2.fusion import C2_VERSIONS, FUSED_VERSIONS
    from .brand_evidence import BrandEvidence
    directory = BrandEvidence.from_kb(kb) if any(item['model_output']['schema_version'] in FUSED_VERSIONS for item in items) else None
    # Seed all proposals first, so import order cannot silently remove ambiguity.
    grounded_candidates={}
    for item in items:
        for row in checked(item)['mentions']:
            if row['status'] != 'invalid':
                candidate=candidate_knowledge(kb, item, row['record'], directory=directory)
                if item.get('_formal_identity_scope') and candidate:
                    grounded_candidates[(namespace(item),digest(row['record']))]=candidate
    for item in items:
        v = checked(item)
        c2 = item['model_output']['schema_version'] in C2_VERSIONS
        v['claims']+=corrected_claims(item,corrections)
        ns = namespace(item)
        sources = source_index(item['input'])
        lookup = defaultdict(list)
        adapted = dict(item=item, namespace=ns, validation=v, mentions=[], claims=[], targets=[])
        with connection(kb.path, True) as c:
            for s in sources.values():
                _immutable(c, 'experiment_sources', ['namespace', 'source_id', 'parent_source_id', 'source_type',
                           'text_sha256', 'author_role', 'locator_json'],
                           (ns, s['source_id'], s.get('parent_source_id'), s['source_type'],
                            hashlib.sha256(s['text'].encode()).hexdigest(), s.get('author_role'),
                            canonical(dict(file=item['_input_file'], snapshot_id=item['snapshot_id'], source_id=s['source_id'],
                                           frozen_metadata=item.get('_frozen_source_metadata',{}).get(s['source_id'],{})))),
                           ['namespace', 'source_id'])
        for row in v['mentions']:
            m = row['record']
            ref, locator = persist_record(kb, item, 'mentions', row)
            entry = dict(row, origin_ref=ref, mention_id=None, baseline=None, identity_v2=None)
            if row['status'] != 'invalid' and m['identity_candidate'] is not None:
                source = sources[m['source_id']]
                raw = m['identity_candidate']
                # Dimensions are preserved separately; only literal own-source
                # values become hard constraints. Inferred names stay metadata.
                dims = {k: raw[k] if raw[k] and name_in_text(raw[k],source['text']) else None
                        for k in ('generation', 'model', 'variant')}
                category = raw['category']
                category_origin = 'qwen_candidate' if category else 'unknown'
                topic=item.get('_search_category','粉底液')
                if not category and any(topic in s['text'] for s in sources.values() if s['source_type'] in ('title', 'body', 'tag')):
                    category, category_origin = topic, 'post_topic_only'
                entry['baseline'] = match(m, item['input'])
                entry['identity_v2'] = resolve(dict(brand=raw['brand'], product_name=raw['family'],
                    model=raw['model'], generation=raw['generation'], variant_attributes=dict(variant=raw['variant'],category=raw['category']),
                    version=raw['generation'], mention=m['surface'], identity_level='brand_only' if m['mention_scope']=='brand' else 'specific'),
                    source['text'], context_texts=[dict(s, role='ancestor') for s in ancestors(item,m['source_id'])])
                entry['mention_id'] = kb.import_mention(ns, ref, m['source_id'], m['surface'], source['text'],
                    category=category, **dims, candidate_metadata=dict(identity_candidate=raw, mention_scope=m['mention_scope'],
                    candidate_basis=m['candidate_basis'], category_origin=category_origin, locator=locator,
                    context=context_refs(item,m['source_id']), identity_v2=entry['identity_v2'],
                    bounded_identity_context=[dict(s,role=s['source_type']) for s in sources.values() if s['source_type'] in ('title','body','tag')] +
                        [dict(s,role='ancestor') for s in ancestors(item,m['source_id'])],
                    **({'formal_identity_scope':item['_formal_identity_scope'],
                        'formal_grounded_candidate':grounded_candidates.get((ns,digest(m)))} if item.get('_formal_identity_scope') else {})))
                lookup[(m['source_id'], name_normalize(m['surface']))].append(entry['mention_id'])
            adapted['mentions'].append(entry)
        for row in v['claims']:
            claim = row['record']
            ref, _ = persist_record(kb,item,'claims',row)
            entry = dict(row, origin_ref=ref, claim_id=None)
            if row['status'] != 'invalid':
                entry['claim_id'] = kb.register_claim_reference(ns, ref, claim['source_id'], digest(claim))
            targets = claim.get('targets')
            for ti, raw_target in enumerate(targets if isinstance(targets, list) else []):
                t = raw_target
                blocked = 'validator_rejected_claim' if row['status'] == 'invalid' else None
                if c2:
                    raw_fields = raw_target if isinstance(raw_target, dict) else {}
                    anchor = raw_fields.get('anchor_source_id')
                    surface = raw_fields.get('surface')
                    linkage = 'unresolved'
                    if not blocked:
                        check = row['target_checks'][ti]
                        linkage = target_linkage(claim['source_id'], anchor, sources)
                        if check['status'] != 'valid':
                            blocked = check['errors'][0]
                    # Store derived topology in the identity binding. Keep raw records and locators unchanged.
                    role = raw_fields.get('role')
                    t = dict(surface=surface, anchor_source_id=anchor if isinstance(anchor, str) else None,
                             anchor_quote=surface if isinstance(surface, str) else None, linkage=linkage,
                             role=role if isinstance(role, str) else 'referent', supporting_evidence=[])
                if blocked:
                    mid, reason, proof = None, blocked, {}
                else:
                    mid, reason, proof = target_mention(kb, item, claim, ref, t, lookup)
                if mid:
                    kb.link_claim(ns,ref,mid,t['role'])
                target = dict(claim_ref=ref,target_index=ti,mention_id=mid,role=t['role'],linkage=t['linkage'],
                              anchor_source_id=t['anchor_source_id'],status='linked' if mid else 'unlinked',reason=reason,
                              evidence=dict(proof,anchor_quote=t['anchor_quote'], supporting_evidence=t['supporting_evidence'],
                                            claim_source_id=claim['source_id'],anchor_source_id=t['anchor_source_id']))
                with connection(kb.path,True) as c:
                    fields=['namespace','claim_ref','target_index','mention_id','role','linkage','anchor_source_id','status','reason','evidence_json']
                    _immutable(c,'experiment_targets',fields,
                        (ns,ref,ti,mid,t['role'],t['linkage'],t['anchor_source_id'],target['status'],reason,canonical(target['evidence'])),
                        ['namespace','claim_ref','target_index'])
                adapted['targets'].append(target)
            adapted['claims'].append(entry)
        result.append(adapted)
    return result
