"""Run-scoped projection over the existing v0.3 adapter, KB and Insights summarize."""
from collections import Counter
import json
from pathlib import Path
import random
from experiments.product_identity_kb import KnowledgeBase
from experiments.product_identity_kb.storage import connection,digest
from experiments.product_identity_kb.v03_adapter import load_original,adapt,reference,namespace,checked
from experiments.product_identity_kb.cross_post_insights import identity_state,semantic_flags
from experiments.product_identity_kb.candidate_grouping_eval import project_evidence,copy_inputs
from .store import read,dump,now
from .public_identity import PUBLIC_SEED, import_public_seed
from experiments.extraction_v2.fusion import ASPECT_VERSIONS
from experiments.extraction_v2.validation import record_checks
from marketlens.annotation.product_catalog_view import apply_publication_scope,catalog_statistics,countable,eligible,view_totals
from marketlens.annotation.product_experience import experience_brands,experience_projection,experience_statistics


def open_kb(folder,manifest,cfg=None):
    path=folder/'experiment.db'
    if manifest.get('identity_seed_mode') == 'public':
        if not manifest.get('seed_kb') or Path(manifest['seed_kb']).resolve() != PUBLIC_SEED or manifest.get('seed_sources'):
            raise ValueError('invalid_public_identity_manifest')
        return import_public_seed(path, manifest['seed_kb_sha256'])
    if cfg and cfg.get('identity_seed_mode') == 'public':
        raise ValueError('public_identity_manifest_required')
    if not path.exists():
        kb=KnowledgeBase.create_experiment(path,provenance=dict(run_id=manifest['run_id'],purpose='foundation_batch_isolated',input_sha256=manifest['fingerprint']))
    kb=KnowledgeBase(path)
    seeds=[]
    if manifest.get('seed_kb'):
        seeds=manifest.get('seed_sources') or [dict(path=manifest['seed_kb'],sha256=manifest['seed_kb_sha256'])]
        marker='foundation:seed-import-complete:'+digest(seeds)
        with connection(path) as c:done=c.execute('SELECT 1 FROM events WHERE operation_key=?',(marker,)).fetchone()
        if not done:
            copy_inputs(kb,[Path(s['path']).parent for s in seeds])
            with connection(path,True) as c:kb._event(c,marker,'resolve','applied',dict(source=manifest['seed_kb'],sha256=manifest['seed_kb_sha256']))
    if cfg and cfg['extraction']['prompt_version'] in ASPECT_VERSIONS:
        from experiments.product_identity_kb.brand_evidence import install_reviewed_brands, seed_brand_aliases
        seed_brand_aliases(kb, [s['path'] for s in seeds])
        install_reviewed_brands(kb)
    return kb


def load_item(path,pid,category,*,formal=False):
    ids={r['input']['post_id'] for r in read(path)}
    items=load_original(path,expected_posts=ids)
    item=next(r for r in items if r['input']['post_id']==pid);item['_search_category']=category
    if formal:item['_formal_identity_scope']=category
    return item


def adapt_item(kb,item):
    """Reuse saved, evidence-checked identity bindings without overwriting enriched metadata."""
    ns=namespace(item);sources={s['source_id']:s for s in item['input']['sources']}
    fresh=checked(item)
    with connection(kb.path) as c:
        stored={r['origin_ref']:dict(r) for r in c.execute('SELECT * FROM experiment_records WHERE namespace=?',(ns,))}
        stored_sources=[dict(r) for r in c.execute('SELECT * FROM experiment_sources WHERE namespace=?',(ns,))]
        ms={r['origin_ref']:r['id'] for r in c.execute('SELECT * FROM mentions WHERE namespace=?',(ns,))}
        out=dict(mentions=[],claims=[],targets=[dict(r) for r in c.execute('SELECT * FROM experiment_targets WHERE namespace=?',(ns,))])
    # Release the read transaction before the existing adapter opens write transactions.
    expected={reference(item,kind,row['record'])[0] for kind in ('mentions','claims') for row in fresh[kind]}
    expected_targets={(reference(item,'claims',row['record'])[0],i) for row in fresh['claims']
                      if isinstance(row['record'].get('targets'), list) for i in range(len(row['record']['targets']))}
    missing_mention=any(row['status']!='invalid' and row['record']['identity_candidate'] is not None
                        and reference(item,'mentions',row['record'])[0] not in ms for row in fresh['mentions'])
    if not expected.issubset(stored) or not expected_targets.issubset({(r['claim_ref'],r['target_index']) for r in out['targets']}) or missing_mention:
        item['_frozen_source_metadata']={r['source_id']:json.loads(r['locator_json']).get('frozen_metadata',{}) for r in stored_sources}
        adapted = adapt(kb,[item])[0]
        return {kind: adapted[kind] for kind in ('mentions','claims','targets')}
    # Existing human annotations/context metadata may be richer than a fresh adapter call.
    # Reuse bindings only when every raw record and frozen source is exactly attested.
    for r in stored_sources:
        s=sources.get(r['source_id'])
        import hashlib
        if not s or hashlib.sha256(s['text'].encode()).hexdigest()!=r['text_sha256'] or s.get('parent_source_id')!=r['parent_source_id']:
            raise ValueError('saved_identity_source_mismatch')
    for kind in ('mentions','claims'):
        for row in fresh[kind]:
            ref,_=reference(item,kind,row['record']);old=stored.get(ref)
            if not old or old['record_sha256']!=digest(row['record']):raise ValueError('saved_identity_record_mismatch')
            if old['validation_status']!=row['status']:raise ValueError('saved_identity_validator_version_mismatch')
            out[kind].append(dict(row,origin_ref=ref,**({'mention_id':ms.get(ref)} if kind=='mentions' else {})))
    return out


def aggregate(store,rid,kb,cfg,*,incremental=True):
    run=store.run(rid);folder=Path(run['manifest']).parent;manifest=read(run['manifest'])
    jobs=[j for j in store.jobs(rid) if j['state']=='completed']
    facts=[];appearances=[];posts=[];sources_all={};raw_mentions=[];extraction_by_source={}
    from .incremental import IncrementalSnapshot
    cache=IncrementalSnapshot(folder,kb,cfg,enabled=incremental)
    prepared=[]
    for job in jobs:
        item,a=cache.input(job,lambda:load_item(job['result'],job['post_id'],cfg['search_category'],formal=cfg.get('run_profile')=='formal'),lambda item:adapt_item(kb,item))
        prepared.append((job,item,a))
    # All new bindings are registered before dependency fingerprints are frozen.
    cache.refresh()
    wanted={namespace(item) for _,item,_ in prepared}
    # Knowledge cannot change here: all adapters have finished and this is
    # the sole KB consumer. Resolution events are excluded from _knowledge.
    # Reuse its exact fingerprint for this phase, then restore the normal API.
    original_knowledge=kb._knowledge
    if incremental:kb._knowledge=lambda c:cache.knowledge
    try:
        for mid,m in cache.mentions.items():
            if m['namespace'] in wanted:cache.decision(mid,'resolutions',kb.resolve_mention)
    finally:kb._knowledge=original_knowledge
    with connection(kb.path) as c:
        entities={r['id']:dict(r) for r in c.execute('SELECT * FROM entities')}
        resolutions={r['mention_id']:dict(r) for r in c.execute('SELECT * FROM resolutions ORDER BY id')}
        events={(r['kind'],r['entity_id'] or r['alias_id']):dict(r) for r in c.execute("SELECT * FROM events WHERE kind IN ('entity','alias') ORDER BY id")}
    for job,item,a in prepared:
        sources={s['source_id']:s for s in item['input']['sources']};sources_all[job['post_id']]=sources
        ns=namespace(item)
        with connection(kb.path) as c:
            ms=[dict(r) for r in c.execute('SELECT * FROM mentions WHERE namespace=?',(ns,))]
        pid=job['post_id'];posts.append(dict(post_id=pid,snapshot_id=item['snapshot_id'],schema=item['model_output']['schema_version'],
            extraction_path=job['result'],identity_run=str(folder),dataset=item['dataset'],title=next((s['text'] for s in sources.values() if s['source_type']=='title'),''),
            raw_mentions=len(item['model_output']['mentions']),raw_claims=len(item['model_output']['claims'])))
        processed = {sid for batch in item.get('batches', [])
                     for sid in batch.get('active_source_ids', [s['source_id'] for s in batch['sources']])}
        extracted = {row['record'].get('source_id') for row in a['claims'] if row['record'].get('kind')=='opinion'}
        extraction_by_source[pid] = {
            sid: 'extracted' if sid in extracted else 'no_opinion_emitted' if sid in processed else 'not_in_extraction_scope'
            for sid in sources
        }
        for m in ms:
            r=resolutions.get(m['id'],{});uid=r.get('entity_id')
            appearances.append(dict(post_id=pid,source_id=m['source_id'],mention_id=m['id'],surface=m['surface'],entity_id=uid,
                resolution=r,identity_status=identity_state(uid,entities,events,r.get('status'))))
        raw_mentions+=a['mentions']
        mentions={m['id']:m for m in ms}
        for v in a['claims']:
            claim=v['record'];ref,locator=reference(item,'claims',claim)
            statuses=(v['status'],v.get('saved_status',v['status']))
            effective_status=next((s for s in ('invalid','unresolved','ambiguous') if s in statuses),'valid')
            effective_errors=sorted(set(v['errors']+v.get('previous_errors',[])))
            source=sources.get(claim.get('source_id'),dict(source_id=claim.get('source_id'),text='',source_type='unknown'))
            targets = claim.get('targets')
            for ti,target in enumerate(targets if isinstance(targets, list) and targets else [None]):
                t=next((t for t in a['targets'] if t['claim_ref']==ref and t['target_index']==ti),None) if target else None
                mid=t['mention_id'] if t else None;m=mentions.get(mid,{});r=resolutions.get(mid,{})
                uid=r.get('entity_id');e=entities.get(uid);surface=m.get('surface') or (target if isinstance(target, dict) else {}).get('surface') or ''
                state=identity_state(uid,entities,events,r.get('status'));reasons=[]
                # Reuse the original strict validator; unresolved is not valid.
                if effective_status!='valid':reasons.append('validator_'+effective_status)
                if not t or t['status']!='linked':reasons.append('target_unlinked')
                if not uid:reasons.append('identity_unresolved')
                if state=='deprecated':reasons.append('identity_deprecated')
                if e and e['category'] and e['category']!=cfg['search_category']:reasons.append('category_mismatch')
                if any(term in surface for term in cfg.get('scope_excluded_terms',[])):reasons.append('outside_configured_category_scope')
                # Search topic is context, not proof of the product category.
                metadata=json.loads(m.get('constraints_json') or '{}').get('metadata',{})
                if e and e['kind']!='brand' and not e['category']:reasons.append('product_category_unverified')
                reasons+=semantic_flags(claim,source['text'],surface)
                bucket='quarantine' if reasons else 'confirmed_identity_preview' if state=='human_confirmed_identity' else 'candidate_preview'
                facts.append(dict(claim_key=digest([item['dataset']['manifest_sha256'],pid,item['snapshot_id'],ref]),claim_ref=ref,
                    raw_index=v['index'],post_id=pid,snapshot_id=item['snapshot_id'],namespace=ns,dataset=item['dataset'],source_id=claim.get('source_id'),
                    source=source,parent_source=sources.get(source.get('parent_source_id')),quote=claim.get('quote'),claim=claim,
                    validator_status=effective_status,validator_errors=effective_errors,raw_target=target,target=t,mention_id=mid,mention=m,
                    record_checks=record_checks(effective_errors, legacy_status=effective_status, aspect_errors=v.get('aspect_errors', [])),
                    target_checks=v.get('target_checks', []),
                    entity_id=uid,identity_status=state,resolution=r,second_identity_proposal=None,surface=surface,
                    bucket=bucket,reasons=reasons,semantic_review='pending_review',is_gold=False,locator=locator))
    kb.discover_candidate_groups()
    cache.refresh()
    decisions={mid:cache.decision(mid,'classifications',kb.classify_mention) for mid,m in cache.mentions.items() if m['namespace'] in wanted}
    extraction=cfg.get('extraction',{})
    fused=extraction.get('prompt_version') in ASPECT_VERSIONS
    result=project_evidence(kb,dict(format='phase23_v03_evidence_preview_v1',facts=facts,posts=posts,
        mention_occurrences=appearances,metrics={},products=[],
        non_independent_sources=cfg.get('non_independent_sources', {}),
        publication_policy=cfg.get('publication_policy', 'candidate_preview')),cfg['search_category'],decisions=decisions,
        include_legacy_aspects=not fused)
    if fused:
        from experiments.product_identity_kb.brand_evidence import install_reviewed_brand_display_edges
        from .fusion_projection import project_fusion
        install_reviewed_brand_display_edges(kb)
        result['all_sources'] = sources_all
        result = project_fusion(kb, result, aspect_context=extraction['aspect_kb'])
    else:
        result = apply_publication_scope(result)
    for fact in result['facts']:
        fact['publication_status'] = 'displayable' if eligible(fact) else 'excluded'
        fact['publication_reasons'] = sorted(set(fact['reasons']) | {
            reason for reason in [fact.get('publication_excluded')] if reason
        })
    unique={f['claim_key']:f for f in result['facts']};included={f['claim_key'] for f in result['facts'] if eligible(f)}
    source_counts=Counter()
    for sources in sources_all.values():source_counts.update(s['source_type'] for s in sources.values())
    metrics=dict(posts=len(posts),raw_mentions=len(raw_mentions),mention_validation=dict(Counter(m['status'] for m in raw_mentions)),
        raw_claims=len(unique),validator=dict(Counter(f['validator_status'] for f in unique.values())),
        included_unique_claims=len(included),fully_quarantined_unique_claims=len(set(unique)-included),
        sentiments=dict(Counter(f['claim'].get('sentiment') or 'not_provided' for f in unique.values() if f['validator_status']=='valid' and countable(f))),
        kinds=dict(Counter(f['claim']['kind'] for f in unique.values())),source_counts=dict(source_counts),
        quarantine_reasons={reason:len({f['claim_key'] for f in result['facts'] if f['claim_key'] not in included and reason in f['reasons']}) for reason in {r for f in result['facts'] for r in f['reasons']}},
        identity_classifications=dict(Counter((m.get('grouping_decision') or {}).get('classification','unknown') for m in result['mention_occurrences'])),
        entity_levels=dict(Counter(p['level'] for p in result['products'])),
        brands=len({p['brand_id'] for p in result['products']}),
        human_confirmed_display_entities=sum('human_confirmed_identity' in p['identity_states'] for p in result['products']),
        quarantined_target_rows=sum(f['bucket']=='quarantine' for f in result['facts']),
        source_id_is_not_consumer_id=True)
    included_rows={f['claim_key']:f for f in result['facts'] if eligible(f)}
    opinion_metrics=catalog_statistics(result)
    metrics['aggregated_opinion_sentiments']=opinion_metrics['opinion_sentiments']
    result.update(metrics=metrics,batch_run_id=rid,source_links={r['post_id']:dict(url=r.get('source_url')) for r in manifest['posts']},
        all_sources=sources_all,opinion_metrics=opinion_metrics,opinion_extraction_by_source=extraction_by_source,
        generated=now(),ai_status='AI-generated / Not human-verified')
    if cfg.get('run_profile')=='formal':
        dataset=manifest['dataset']; project=dataset.get('project_id'); collection=dataset.get('source_run_id')
        result['publication_scope']=dict(project_id=project,collection_run_id=collection,
            label=f'研究项目 {project} · 采集任务 {collection}',selection_run_id=rid,selected_count=len(manifest['posts']))
    # New immutable publication path on every snapshot; previous snapshots are retained.
    import uuid
    target=folder/'publications'/uuid.uuid4().hex;target.mkdir(parents=True)
    dump(target/'insights.json',result)
    cards=experience_projection(result,cfg['search_category'])
    page_opinions=experience_statistics(cards)
    del page_opinions['source_keys']
    page=dict(view_totals(cards),brand_name_groups=len(experience_brands(cards)),opinion_metrics=page_opinions)
    report=dict(incremental_cache=cache.metrics,run_id=rid,created=now(),extraction=metrics,page=page,
        opinion_metrics=opinion_metrics,execution=store.counts(rid),insights_path=str(target/'insights.json'),
        scope_posts=len(manifest['posts']),full_scope_complete=len(jobs)==len(manifest['posts']),
        dataset_eligible_posts=manifest.get('dataset_eligible_posts'),scope_is_full_dataset=manifest.get('scope_is_full_dataset',False),
        full_dataset_complete=manifest.get('scope_is_full_dataset',False) and len(jobs)==len(manifest['posts']),
        costs='provider usage × verified list price estimate; not an actual billing invoice',semantic_status='ai_prelabel_pending_review')
    failures=[dict(post_id=j['post_id'],snapshot_id=j['snapshot_id'],state=j['state'],reason=j['error'],attempts=j['attempts']) for j in store.jobs(rid) if j['state'] in ('failed','failed_uncertain','retryable')]
    report['failures']=failures;report['failed_posts']=len(failures)
    report['all_posts_attempted']=all(j['state'] in ('completed','failed','failed_uncertain','skipped') for j in store.jobs(rid))
    dump(target/'failed_posts.json',failures)
    with store.db() as c:
        report['execution']['extraction_routes']=dict(Counter(json.loads(r['payload']).get('extraction_route') for r in c.execute("SELECT payload FROM events WHERE run_id=? AND action='post_completed'",(rid,))))
    routes={}
    for path in (folder/'identity_routes').glob('*.json'):
        for mid,route in read(path).items():
            if isinstance(route,dict):routes[mid]=route
    report['execution']['identity_routes']=dict(Counter(r.get('route','unknown') for r in routes.values()))
    report['execution']['identity_model_errors']=sum(r.get('calls',0)>0 and r.get('result',{}).get('status')=='error' for r in routes.values())
    report['execution']['secondary_identity_enabled']=cfg['secondary_identity']
    report['execution']['kb_seed_source_count']=len(manifest.get('seed_sources',[]))
    with connection(kb.path) as c:report['execution']['saved_identity_proposals_in_reused_kb']=c.execute("SELECT count(*) FROM events WHERE operation_key LIKE 'identity22:request:%'").fetchone()[0]
    report['execution']['estimated_list_cny_per_completed_post']=report['execution']['estimated_list_cost_cny']/len(jobs) if jobs else None
    dump(target/'report.json',report)
    # Seeded random sample plus coverage across brand/sentiment/identity/multi-product.
    pool=[included_rows[k] for k in sorted(included)];rng=random.Random(20261123)
    sample=rng.sample(pool,min(40,len(pool)));seen={f['claim_key'] for f in sample}
    strata={}
    for f in pool:strata.setdefault((f['entity_id'],f['claim'].get('sentiment'),f['identity_status'],len(f['claim']['targets'])>1),f)
    for f in strata.values():
        if len(sample)>=100:break
        if f['claim_key'] not in seen:sample.append(f);seen.add(f['claim_key'])
    dump(target/'review_sample.json',dict(seed=20261123,status='ai_prelabel_pending_review',gold=False,records=sample))
    dump(folder/'latest.json',dict(publication=str(target),insights=str(target/'insights.json'),report=str(target/'report.json')))
    with store.db() as c:store.event(c,rid,'aggregation_snapshot',dict(path=str(target),claims=len(unique),included=len(included)))
    return report
