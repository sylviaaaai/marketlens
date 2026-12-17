"""Identity catalog projection and explicitly selected seed import."""
from copy import deepcopy
from collections import Counter,defaultdict
import json
from marketlens.knowledge.identity.storage import canonical,connection,digest
from .cross_post_insights import summarize
from marketlens.knowledge.identity.brand_evidence import PREFIX as BRAND_PROJECTION_PREFIX

def copy_inputs(kb,runs):
    for run in runs:kb.import_catalog(run/'experiment.db')
    for run in runs:
        with connection(run/'experiment.db') as source:
            with connection(kb.path,True) as dest:
                for event in source.execute("SELECT * FROM events WHERE kind IN ('entity','alias') OR operation_key LIKE 'candidate-group:%' OR operation_key LIKE 'identity22:%' OR operation_key LIKE ? ORDER BY id",(BRAND_PROJECTION_PREFIX+'%',)):
                    row=dict(event);row.pop('id');old=dest.execute('SELECT payload_sha256 FROM events WHERE operation_key=?',(row['operation_key'],)).fetchone()
                    if old:
                        if old[0]!=row['payload_sha256']:raise ValueError('event_provenance_conflict')
                    else:dest.execute('INSERT INTO events('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',list(row.values()))
                for table in ['mentions','claim_refs','targets','experiment_sources','experiment_records','experiment_targets','pi_products','legacy_links']:
                    columns=list(source.execute('PRAGMA table_info('+table+')'))
                    pk=[col[1] for col in sorted(columns,key=lambda col:col[5]) if col[5]]
                    for row in source.execute('SELECT * FROM '+table):
                        old=dest.execute('SELECT * FROM '+table+' WHERE '+' AND '.join(k+'=?' for k in pk),[row[k] for k in pk]).fetchone()
                        if old and tuple(old)!=tuple(row):raise ValueError('immutable_source_collision:'+table)
                        if not old:dest.execute('INSERT INTO '+table+' VALUES('+','.join('?' for _ in row)+')',tuple(row))
                for r in source.execute('SELECT r.* FROM resolutions r JOIN (SELECT mention_id,max(id) id FROM resolutions GROUP BY mention_id) x ON r.id=x.id'):
                    result=dict(status=r['status'],entity_id=r['entity_id'],reason=r['reason'],evidence=json.loads(r['evidence']))
                    event,_=kb._event(dest,'import-resolution:'+r['mention_id']+':'+digest([str(run),result]),'resolve','applied',dict(kind='import_saved_resolution',source_run=str(run),resolution=result))
                    if kb._current(dest,r['mention_id']) is None:kb._append(dest,r['mention_id'],result,event,kb._knowledge(dest))


def project_evidence(kb,data,search_category,*,decisions=None,include_legacy_aspects=True):
    """Shared candidate/parent projection, keeping immutable evidence and Validator."""
    with connection(kb.path) as c:
        entities={r['id']:dict(r) for r in c.execute('SELECT * FROM entities')}
        mention_rows={r['id']:dict(r) for r in c.execute('SELECT * FROM mentions')}
        source_parents={(r['namespace'],r['source_id']):r['parent_source_id'] for r in c.execute('SELECT * FROM experiment_sources')}
        mids=list(mention_rows)
    after={mid:kb.classify_mention(mid) for mid in mids} if decisions is None else decisions
    groups=[]
    with connection(kb.path) as c:
        for g in kb.candidate_groups():
            if g['action']!='active':continue
            try:kb._group_proof(c,g['members'])
            except ValueError:continue
            groups.append(g)
    groupmap={uid:g for g in groups for uid in g['members']}
    for g in groups:
        sig=g['signature'];entities[g['group_id']]=dict(id=g['group_id'],name=sig[2],kind=g['level'],parent_id=sig[0],category=sig[1],
            generation=sig[3] or None,model=sig[4] or None,variant=sig[5] or None,evidence=canonical(g))
    def assignment(mid,fallback=None):
        decision=after.get(mid)
        if not decision:return fallback,None
        uid=decision.get('display_group_id') or decision.get('entity_id')
        if uid in groupmap:uid=groupmap[uid]['group_id']
        return uid,decision
    facts=[]
    soft={'brand_scope_unverified','usage_quantity_not_verified_repurchase'}
    for old in data['facts']:
        f=deepcopy(old);uid,decision=assignment(f['mention_id'],f.get('entity_id'))
        f.update(original_entity_id=old['entity_id'],entity_id=uid,grouping_decision=decision,review_flags=[])
        reasons=list(f['reasons'])
        if uid:reasons=[r for r in reasons if r!='identity_unresolved']
        if decision and decision['classification']=='conflicting_candidates':reasons.append('conflicting_candidates')
        for flag in soft:
            if flag in reasons:reasons.remove(flag);f['review_flags'].append(flag)
        if not uid and 'identity_unresolved' not in reasons:reasons.append('identity_unresolved')
        if decision and decision['classification']=='partial_identity':f['review_flags'].append('product_unspecified_keep_parent_level')
        f['identity_status']=('tentative_group' if decision and decision['classification']=='tentative_group' else
            'partial_identity' if decision and decision['classification']=='partial_identity' else old['identity_status'])
        f['reasons']=reasons
        f['bucket']='quarantine' if reasons else 'confirmed_identity_preview' if old['bucket']=='confirmed_identity_preview' and uid==old['entity_id'] else 'candidate_preview'
        f['semantic_review']='pending_review';facts.append(f)
        if f['claim']!=old['claim'] or f['mention']!=old['mention'] or f['raw_target']!=old['raw_target']:raise AssertionError('raw_record_changed')
    appearances=[]
    for old in data['mention_occurrences']:
        a=deepcopy(old);uid,decision=assignment(a['mention_id'],a.get('entity_id'));a['original_entity_id']=a.get('entity_id');a['entity_id']=uid
        a['grouping_decision']=decision
        a['identity_status']='tentative_group' if decision and decision['classification']=='tentative_group' else a.get('identity_status','candidate_or_ambiguous')
        m=mention_rows.get(a['mention_id'])
        a['text']=m['source_text'] if m else None
        a['parent_source_id']=source_parents.get((m['namespace'],m['source_id'])) if m else None
        appearances.append(a)
    products=summarize(facts,entities,appearances,include_legacy_aspects=include_legacy_aspects)
    for p in products:
        p['member_entity_ids']=next((g['members'] for g in groups if g['group_id']==p['entity_id']),[p['entity_id']])
        p['is_tentative_group']=p['entity_id'].startswith('candidate_group_')
    result=dict(data,facts=facts,products=products,mention_occurrences=appearances,provisional_groups=groups,grouping_version='candidate_group_v1',grouping_database=str(kb.path),target_category=search_category)
    return result
