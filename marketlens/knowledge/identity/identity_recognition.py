"""Bounded second-pass identity proposals using the existing Provider and KB."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
from time import perf_counter

from jsonschema import Draft202012Validator,ValidationError
from marketlens.annotation.ai import provider
from marketlens.annotation.ai.entity_resolution import name_in_text,norm
from .storage import canonical,connection,digest

VERSION='product_identity_recognition_v2'
MODEL='qwen3.7-plus'
MODEL_DOC='https://help.aliyun.com/zh/model-studio/qwen3-7-plus'
PROMPT=Path(__file__).resolve().with_name('identity_recognition_prompt_v2.txt')
NULLTEXT=dict(type=['string','null'],minLength=1,maxLength=300)
SCHEMA=dict(type='object',additionalProperties=False,properties={
    'decision':dict(enum=['matched_existing','new_candidate','ambiguous','unknown']),
    'matched_entity_id':NULLTEXT,'brand_zh':NULLTEXT,'brand_en':NULLTEXT,
    'product_common_name':NULLTEXT,'family_name':NULLTEXT,'product_name':NULLTEXT,
    'model':NULLTEXT,'generation':NULLTEXT,'variant':NULLTEXT,'official_full_name':NULLTEXT,'category':NULLTEXT,
    'identity_level':dict(enum=['brand','family','product','unknown']),
    'scope_status':dict(enum=['in_scope','out_of_scope','uncertain']),
    'reason':dict(type='string',minLength=1,maxLength=1000),'uncertainty':NULLTEXT})
SCHEMA['required']=list(SCHEMA['properties'])


@dataclass
class Budget:
    max_calls:int=6
    max_tokens:int=30000
    max_cny:float=0.50
    calls:int=0
    tokens:int=0
    cny:float=0.0

    def reserve(self,messages,output_tokens):
        # UTF-8 byte count is deliberately conservative versus input tokens.
        upper=len(canonical(messages).encode('utf-8'))+128
        estimate=(upper*2+output_tokens*8)/1_000_000
        if self.calls>=self.max_calls or self.tokens+upper+output_tokens>self.max_tokens or self.cny+estimate>self.max_cny:
            raise ValueError('identity_budget_exhausted')
        self.calls+=1
        return upper,estimate


def _entities(kb):
    with connection(kb.path) as c:
        return {r['id']:dict(r,state=kb._entity_state(c,r['id'])) for r in map(dict,c.execute('SELECT * FROM entities'))}


def _record(kb,key,payload):
    with connection(kb.path,True) as c:
        return kb._event(c,key,'resolve','applied',payload)


def _safe_usage(response):
    return response.usage.model_dump() if response.usage else None


def _context(kb,mention_id,search_category,context):
    with connection(kb.path) as c:
        row=c.execute('SELECT * FROM mentions WHERE id=?',(mention_id,)).fetchone()
        if not row:raise ValueError('mention_missing')
        m=dict(row)
    if not name_in_text(m['surface'],m['source_text']):raise ValueError('source_evidence_invalid')
    q=json.loads(m['constraints_json'])
    # Only caller-supplied, explicitly attested context is sent. No sibling data.
    if set(context)-{'post_title','ancestors'}:raise ValueError('unsupported_identity_context')
    payload=dict(search_category=search_category,name=m['surface'],source=dict(source_id=m['source_id'],text=m['source_text']),
                 context=context,constraints={k:q[k] for k in ('category','generation','model','variant')},
                 known_brand_id=q['brand_id'],known_family_id=q['family_id'])
    return m,q,payload


def retrieve(kb,payload,*,limit=5):
    if not 1<=limit<=8:raise ValueError('candidate_limit_invalid')
    entities=_entities(kb);name=norm(payload['name']);found=[]
    for e in entities.values():
        if e['state']=='deprecated' or e['kind']=='brand':continue
        if payload['known_brand_id']:
            node=e
            while node['parent_id']:node=entities[node['parent_id']]
            if node['id']!=payload['known_brand_id']:continue
        # Retrieval may include category alternatives; a search topic never
        # certifies the item's category. No answer labels or expected IDs.
        similarity=len(set(name)&set(norm(e['name'])))
        score=similarity*3+int(e['category']==payload['search_category'])
        brand=e
        while brand['parent_id']:brand=entities[brand['parent_id']]
        found.append((score,dict(entity_id=e['id'],name=e['name'],brand_id=brand['id'],brand_name=brand['name'],
            identity_level=e['kind'],category=e['category'],model=e['model'],generation=e['generation'],variant=e['variant'],status=e['state'])))
    return [row for _,row in sorted(found,key=lambda x:(-x[0],x[1]['entity_id']))[:limit]]


def check_output(output,payload,candidates,kb):
    Draft202012Validator(SCHEMA).validate(output)
    ids={c['entity_id']:c for c in candidates}
    if (output['decision']=='matched_existing')!=(output['matched_entity_id'] is not None):raise ValueError('decision_target_mismatch')
    for k in ('generation','model','variant'):
        wanted=payload['constraints'].get(k)
        if wanted and output[k] and norm(wanted)!=norm(output[k]):raise ValueError('output_'+k+'_conflict')
    from .brand_evidence import BrandEvidence, VERSION as BRAND_VERSION
    directory = BrandEvidence.from_kb(kb)
    if any(a['rule_version'] == BRAND_VERSION and a['status'] == 'confirmed' for a in directory.aliases):
        text = payload['source']['text']
        observed = directory.target(dict(surface=payload['name']), text, text)
        proposed = {uid for label in (output['brand_zh'],output['brand_en']) for uid in directory.exact(label)}
        if output['matched_entity_id']:
            proposed.add(directory.root(output['matched_entity_id']))
        if observed and output['decision'] not in ('unknown','ambiguous') and observed != proposed:
            raise ValueError('explicit_source_brand_conflict')
    reported_brand=confirmed_brand(kb,output['brand_zh'],output['brand_en'],directory=directory)
    known_brand=directory.canonical(payload['known_brand_id'])
    if known_brand and reported_brand and reported_brand!=known_brand:raise ValueError('reported_brand_conflict')
    if payload['known_family_id'] and output['family_name']:
        family=kb.preview_name(output['family_name'],brand_id=payload['known_brand_id'])
        if family['status']!='confirmed' or family['entity_id']!=payload['known_family_id']:raise ValueError('reported_family_conflict_or_unverified')
    if output['decision']!='matched_existing':return
    target=ids.get(output['matched_entity_id'])
    if not target:raise ValueError('model_selected_unoffered_id')
    if target['identity_level']!=output['identity_level']:raise ValueError('identity_level_conflict')
    for k in ('generation','model','variant'):
        wanted=payload['constraints'].get(k)
        if wanted and norm(wanted)!=norm(target[k]):raise ValueError(k+'_conflict')
        if output[k] and norm(output[k])!=norm(target[k]):raise ValueError('output_'+k+'_conflict')
    # Unknown generation is not permission to select a specific generation.
    if target['generation'] and not payload['constraints']['generation'] and not name_in_text(target['generation'],payload['source']['text']):raise ValueError('unspecified_generation_selected')
    if payload['constraints']['category'] and target['category'] and norm(payload['constraints']['category'])!=norm(target['category']):raise ValueError('category_conflict')
    if output['category'] and target['category'] and norm(output['category'])!=norm(target['category']):raise ValueError('output_category_conflict')
    target_brand=directory.canonical(target['brand_id'])
    if known_brand and known_brand!=target_brand:raise ValueError('brand_conflict')
    if reported_brand and reported_brand!=target_brand:raise ValueError('reported_brand_conflict')
    if payload['known_family_id']:
        e=_entities(kb)[target['entity_id']]
        if e['id']!=payload['known_family_id'] and e['parent_id']!=payload['known_family_id']:raise ValueError('family_conflict')


def confirmed_brand(kb,brand_zh,brand_en,*,directory=None):
    from .brand_evidence import BrandEvidence
    directory=directory or BrandEvidence.from_kb(kb)
    ids=set()
    entities=_entities(kb)
    for spelling in (brand_en,brand_zh):
        if not spelling:continue
        trusted=directory.exact(spelling)
        if trusted:
            ids.update(trusted)
            continue
        result=kb.preview_name(spelling)
        if result['status']=='ambiguous':raise ValueError('brand_alias_ambiguous')
        if result['status']=='confirmed' and result['entity_id'] and entities[result['entity_id']]['kind']=='brand':ids.add(directory.canonical(result['entity_id']))
    if len(ids)>1:raise ValueError('english_chinese_brand_conflict')
    return next(iter(ids)) if ids else None


def store_proposal(kb,m,payload,output,request_id):
    """Suggestions only. Never confirms an alias, entity, or consumer fact."""
    if output['scope_status']!='in_scope' or output['decision'] in ('ambiguous','unknown'):return dict(status='not_attributed',reason=output['scope_status'])
    if not output['category'] or norm(output['category'])!=norm(payload['search_category']):return dict(status='not_attributed',reason='search_category_not_established')
    evidence=canonical(dict(kind='qwen_identity_proposal',request_id=request_id,prompt_version=VERSION,output=output,
                            source_id=m['source_id'],namespace=m['namespace']))
    if output['decision']=='matched_existing':
        target=output['matched_entity_id'];entities=_entities(kb);brand=entities[target]
        while brand['parent_id']:brand=entities[brand['parent_id']]
        brand_id=brand['id']
    else:
        brand_id=payload['known_brand_id'] or confirmed_brand(kb,output['brand_zh'],output['brand_en'])
        if not brand_id and payload['known_family_id']:
            with connection(kb.path) as c:brand_id=kb._brand(c,payload['known_family_id'])
        if not brand_id:
            if not (output['brand_zh'] or output['brand_en']):return dict(status='not_attributed',reason='brand_unknown')
            brand_id=kb.register_candidate(output['brand_zh'] or output['brand_en'],'brand',evidence=evidence)
        parent=payload['known_family_id'] or brand_id
        if not payload['known_family_id'] and output['identity_level'] in ('family','product') and output['family_name']:
            parent=kb.register_candidate(output['family_name'],'family',parent_id=brand_id,category=output['category'],evidence=evidence)
        if output['identity_level']=='brand':target=brand_id
        elif output['identity_level']=='family':
            if parent==brand_id:return dict(status='not_attributed',reason='family_unknown')
            target=parent
        elif output['identity_level']=='product':
            name=output['product_common_name'] or output['product_name']
            if not name:return dict(status='not_attributed',reason='product_unknown')
            target=kb.register_candidate(name,'product',parent_id=parent,category=output['category'],model=output['model'],generation=output['generation'],variant=output['variant'],evidence=evidence)
        else:return dict(status='not_attributed',reason='level_unknown')
    aliases=[]
    for spelling,role in [(output['brand_en'],'standard_english_name_proposal'),(output['brand_zh'],'chinese_display_name_proposal')]:
        if spelling:aliases.append(kb.register_alias(spelling,brand_id,evidence=canonical(dict(kind='qwen_identity_proposal',role=role,request_id=request_id)),rule_version=VERSION))
    aid=kb.register_alias(m['surface'],target,brand_scope=brand_id,category_scope=output['category'],evidence=evidence,rule_version=VERSION)
    # Reuse existing resolver for projection. Candidate alias remains candidate.
    result=kb.resolve_mention(m['id'])
    return dict(status='ai_candidate_pending_review',entity_id=target,brand_id=brand_id,alias_id=aid,brand_alias_ids=aliases,resolution=result)


def recognize(kb,mention_id,*,search_category,context=None,budget=None,key=None,allow_api=False,request=None,request_preflight=None,retry_token=None):
    budget=budget or Budget();context=context or {}
    m,q,payload=_context(kb,mention_id,search_category,context)
    local=kb.resolve_mention(mention_id)
    semantic_signature=digest(dict(payload,source=dict(text=m['source_text'])))
    # Topic-only category is not source category. After explicit review, an
    # identical source/context may reuse its approved semantic interpretation.
    direct_category=q['category'] and name_in_text(q['category'],m['source_text'])
    with connection(kb.path) as c:
        approved=c.execute("SELECT 1 FROM events WHERE operation_key=?",('identity22:review-context:'+semantic_signature,)).fetchone()
    if local['status']=='confirmed' and (direct_category or approved):
        e=_entities(kb)[local['entity_id']]
        if e['category'] and norm(e['category'])!=norm(search_category):return dict(route='local',scope_status='out_of_scope',resolution=local,calls=0)
        return dict(route='local',scope_status='in_scope' if e['category'] else 'uncertain',resolution=local,calls=0)
    prompt=PROMPT.read_text(encoding='utf-8')
    request_id=digest([VERSION,digest(prompt),MODEL,payload])
    if retry_token:request_id=digest([request_id,retry_token])
    payload['candidates']=retrieve(kb,payload)
    with connection(kb.path) as c:cached=c.execute('SELECT payload FROM events WHERE operation_key IN (?,?) ORDER BY id DESC LIMIT 1',('identity22:request:'+request_id,'identity22:reconciled:'+request_id)).fetchone()
    if cached:return dict(route='pending_proposal_reuse',calls=0,request_id=request_id,result=json.loads(cached[0]))
    with connection(kb.path) as c:
        interrupted=c.execute('SELECT 1 FROM events WHERE operation_key=?',('identity22:started:'+request_id,)).fetchone()
    if interrupted:return dict(route='interrupted_pending_reconciliation',calls=0,request_id=request_id)
    if not allow_api or not key:raise ValueError('explicit_identity_api_authorization_and_key_required')
    messages=[dict(role='system',content=prompt+'\n输出JSON Schema：'+canonical(SCHEMA)),dict(role='user',content=canonical(payload))]
    if key in canonical(messages):raise ValueError('credential_in_request_data')
    params=dict(max_tokens=1536,response_format=dict(type='json_object'),extra_body=dict(enable_thinking=False))
    if request_preflight:request_preflight(dict(model_id=MODEL),messages,params)
    reserved,cost=budget.reserve(messages,params['max_tokens'])
    started=perf_counter();result=dict(request_id=request_id,requested_model=MODEL,prompt_version=VERSION,prompt_sha256=digest(prompt),
        input=payload,parameters=params,semantic_signature=semantic_signature,status='request_started',error=None)
    # Durable started record prevents silent retry after an interrupted call.
    _,created=_record(kb,'identity22:started:'+request_id,dict(request_id=request_id,input=payload,model=MODEL))
    if not created:
        budget.calls-=1
        return dict(route='interrupted_pending_reconciliation',calls=0,request_id=request_id)
    try:
        response=(request or provider._request)(dict(model_id=MODEL),key,'extraction',messages,params,None)
        usage=_safe_usage(response);raw=response.choices[0].message.content or '';finish=response.choices[0].finish_reason
        if key in raw:raise ValueError('credential_echo_rejected')
        result.update(actual_model=response.model,usage=usage,finish_reason=finish,raw=raw)
        if finish!='stop':raise ValueError('identity_output_incomplete')
        output=json.loads(raw);check_output(output,payload,payload['candidates'],kb)
        result.update(output=output,status='validated_model_proposal')
        result['proposal']=store_proposal(kb,m,payload,output,request_id)
    except Exception as error:
        result.update(status='error',error=dict(code=provider._error(error)[0],metadata=provider.failure_metadata(error),validation_code=str(error) if isinstance(error,ValueError) and not key in str(error) and len(str(error))<100 else None))
        if isinstance(error,ValidationError):
            result['error']['schema_error']=dict(path=list(error.absolute_path),validator=error.validator,
                missing_fields=sorted(set(SCHEMA['required'])-set(json.loads(raw))) if error.validator=='required' else [])
    finally:
        result['elapsed_seconds']=perf_counter()-started
        usage=result.get('usage') or {};prompt_tokens=usage.get('prompt_tokens');output_tokens=usage.get('completion_tokens')
        if type(prompt_tokens) is int and type(output_tokens) is int:
            charged_tokens=prompt_tokens+output_tokens;estimate=(prompt_tokens*2+output_tokens*8)/1_000_000
        else:charged_tokens=reserved+params['max_tokens'];estimate=cost
        budget.tokens+=charged_tokens;budget.cny+=estimate
        result['cost_cny_list_price_upper_estimate']=estimate
        result['token_charge_estimated']=not bool(usage)
        _record(kb,'identity22:request:'+request_id,result)
    return dict(route='qwen',calls=1,request_id=request_id,result=result)


def approve_alias(kb,*,alias_id,semantic_signature,operation_key,evidence):
    """Explicit reviewer action; does not confirm a candidate product entity."""
    kb.confirm_alias(alias_id,operation_key=operation_key,evidence=evidence)
    _record(kb,'identity22:review-context:'+semantic_signature,dict(kind='identity_semantic_context_review',alias_id=alias_id,operation_key=operation_key,evidence=evidence))
    plan=kb.preview_rematch(operation_key=operation_key+':rematch',alias_id=alias_id)
    kb.apply_rematch(plan['id'])
    return plan
