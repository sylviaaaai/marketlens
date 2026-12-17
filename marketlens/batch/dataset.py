"""Read-only Baseline inventory and version-pinned manifests, not a new data source."""
from collections import Counter
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import sqlite3
import uuid

from marketlens.extraction.inputs import load_posts,batches
from marketlens.extraction.run import prompt_config
from marketlens.extraction.fusion import ASPECT_VERSIONS, C2_R1_VERSION, KB_VERSION, configure_extraction, messages_for, schema_for
from marketlens.knowledge.aspects.aspect_kb import MVP_ASPECT_VERSIONS
from experiments.product_identity_kb.storage import digest
from experiments.product_identity_kb.v03_adapter import file_sha,load_original
from .store import PROJECT,DEFAULT_ROOT,now,dump,read
from .public_identity import PUBLIC_SEED

PRICING={
    'verified_at':'2026-12-04','region':'cn-beijing','currency':'CNY','billing':'synchronous text, list price estimate; not invoice',
    'qwen-flash':dict(input_per_million=0.15,output_per_million=1.5,max_input=128000,source='https://help.aliyun.com/zh/model-studio/qwen-flash'),
    'qwen3.8-flash':dict(input_per_million=0.8,output_per_million=2.7,max_input=991808,source='https://help.aliyun.com/zh/model-studio/qwen3-8-flash'),
    'qwen3.7-plus':dict(input_per_million=2.0,output_per_million=8.0,max_input=256000,source='https://help.aliyun.com/zh/model-studio/qwen3-7-plus')}


def config(**updates):
    profile = updates.get('run_profile')
    if profile not in (None, 'formal', 'experiment'):
        raise ValueError('unknown_run_profile')
    if profile == 'formal':
        required = {'model', 'separate_post', 'secondary_identity', 'publication_policy'}
        if not required <= updates.keys():
            raise ValueError('formal_run_config_requires_explicit_choices')
        if updates.get('extraction_version', C2_R1_VERSION) != C2_R1_VERSION:
            raise ValueError('formal_run_requires_c2_r1')
        if updates['model'] != 'qwen3.8-flash' or updates['separate_post'] or updates['secondary_identity']:
            raise ValueError('formal_run_requires_flash_whole_post_without_secondary_identity')
    cfg=dict(search_category='粉底液',model='qwen-flash',max_chars=24000,budget_cny=0.0,
        max_retries=2,request_interval=2.0,secondary_identity=True,identity_max_calls=100,
        dry_run=True,reuse=True,seed_kb=None,env_file=None,checkpoints=[10,30],max_failure_rate=0.1,
        snapshot_every_posts=5,snapshot_every_seconds=300)
    cfg.update(updates)
    if profile == 'formal':
        seed_mode = cfg.setdefault('identity_seed_mode', 'public')
        seed = updates.get('seed_kb')
        if seed_mode == 'private':
            if not seed or Path(seed).name != 'experiment.db':
                raise ValueError('explicit_private_identity_seed_required')
        else:
            if seed_mode != 'public' or (seed and str(seed).strip() and Path(seed).resolve() != PUBLIC_SEED):
                raise ValueError('formal_public_identity_seed_required')
            cfg['seed_kb'] = str(PUBLIC_SEED)
    cfg.setdefault('separate_post', False)
    cfg.setdefault('publication_policy', 'candidate_preview')
    cfg.setdefault('non_independent_sources', {})
    if type(cfg['separate_post']) is not bool or type(cfg['secondary_identity']) is not bool:
        raise ValueError('invalid_batch_or_identity_setting')
    if cfg['publication_policy'] not in ('candidate_preview', 'confirmed_only'):
        raise ValueError('invalid_publication_policy')
    exclusions = cfg['non_independent_sources']
    if not isinstance(exclusions, dict) or any(
        not isinstance(post, str) or not isinstance(ids, list) or
        any(not isinstance(sid, str) or not sid for sid in ids)
        for post, ids in exclusions.items()
    ):
        raise ValueError('invalid_non_independent_sources')
    profiles=read(Path(__file__).with_name('category_profiles.json'))
    cfg.setdefault('scope_excluded_terms',profiles.get(cfg['search_category'],{}).get('excluded_surface_terms',[]))
    models = ('qwen-flash', 'qwen3.7-plus', 'qwen3.8-flash') if profile else ('qwen-flash', 'qwen3.7-plus')
    if not cfg['search_category'].strip() or cfg['model'] not in models:raise ValueError('unsupported_config')
    if not 0<=cfg['max_retries']<=5 or not math.isfinite(cfg['budget_cny']) or cfg['budget_cny']<0 or not 0<=cfg['identity_max_calls']<=10000:raise ValueError('invalid_limits')
    if cfg['max_chars']<1000 or cfg['max_chars']>24000 or cfg['request_interval']<1:raise ValueError('invalid_request_limits')
    if not isinstance(cfg['checkpoints'],list) or any(type(n) is not int or n<=0 for n in cfg['checkpoints']) or not 0<=cfg['max_failure_rate']<=1:raise ValueError('invalid_checkpoint_policy')
    if type(cfg['snapshot_every_posts']) is not int or cfg['snapshot_every_posts']<1 or type(cfg['snapshot_every_seconds']) not in (int,float) or not math.isfinite(cfg['snapshot_every_seconds']) or cfg['snapshot_every_seconds']<=0:raise ValueError('invalid_snapshot_policy')
    extraction = extraction_request_config(cfg)
    version = cfg.get('extraction_version', C2_R1_VERSION if profile else extraction['prompt_version'])
    cfg['extraction_version'] = version
    if version in ASPECT_VERSIONS:
        kb_version = cfg.get('aspect_kb_version', KB_VERSION)
        kb_path = cfg.get('aspect_kb_snapshot')
        if kb_path:
            path = Path(kb_path).resolve(strict=True)
            if profile!='experiment' or not path.is_relative_to(PROJECT):
                raise ValueError('isolated_experiment_aspect_kb_required')
            cfg['aspect_kb_snapshot'] = str(path)
            cfg['aspect_kb_snapshot_sha256'] = file_sha(path)
        elif kb_version not in MVP_ASPECT_VERSIONS:
            raise ValueError('unsupported_aspect_kb_version')
        extraction = configure_extraction(extraction, cfg['search_category'], inject_aspects=cfg.get('inject_aspects', True),
                                          version=version, kb_version=kb_version, kb_path=kb_path)
        cfg['aspect_kb_version'] = extraction['aspect_kb_version']
    elif version != extraction['prompt_version']:
        raise ValueError('unsupported_extraction_version')
    cfg['extraction'] = extraction
    cfg['schema_sha256'] = digest(schema_for(extraction))
    if cfg.get('offline') or os.environ.get('MARKETLENS_V05_OFFLINE') == '1':
        if cfg.get('env_file'):
            raise ValueError('offline_credential_file_forbidden')
        cfg['offline'] = True
    cfg['adapter_sha256']=file_sha(PROJECT/'experiments/product_identity_kb/v03_adapter.py')
    cfg['validator_sha256']=file_sha(PROJECT/'marketlens/extraction/validation.py')
    cfg['pricing']=deepcopy(PRICING)
    from experiments.product_identity_kb import identity_recognition as ir
    cfg['identity_version']=dict(model=ir.MODEL,prompt_version=ir.VERSION,prompt_sha256=file_sha(ir.PROMPT),schema_sha256=digest(ir.SCHEMA))
    cfg['knowledge_code_sha256']={name:file_sha(PROJECT/name) for name in (
        'experiments/product_identity_kb/service.py','experiments/product_identity_kb/candidate_grouping_eval.py',
        'experiments/product_identity_kb/identity_recognition.py','marketlens/annotation/ai/identity_v2_rules.json')}
    if cfg.get('seed_kb') == str(PUBLIC_SEED):
        name = 'marketlens/batch/public_identity.py'
        cfg['knowledge_code_sha256'][name] = file_sha(PROJECT/name)
    if version in ASPECT_VERSIONS:
        for name in ('experiments/product_identity_kb/brand_evidence.py','marketlens/extraction/fusion.py',
                     'marketlens/knowledge/aspects/aspect_kb.py'):
            cfg['knowledge_code_sha256'][name] = file_sha(PROJECT/name)
    if profile or cfg.get('separate_post'):
        name = 'marketlens/extraction/inputs.py'
        cfg['knowledge_code_sha256'][name] = file_sha(PROJECT/name)
    if profile:
        for name in ('marketlens/annotation/product_catalog_view.py',
                     'marketlens/annotation/product_experience.py'):
            cfg['knowledge_code_sha256'][name] = file_sha(PROJECT/name)
    cfg['batch_code_sha256']={str(p.relative_to(PROJECT)).replace('\\','/'):file_sha(p) for p in Path(__file__).parent.glob('*.py')}
    # Paths are references only. No key is read during inventory or persisted.
    return cfg


def extraction_request_config(cfg):
    extraction = prompt_config(cfg['model'])
    if 'max_output_tokens' in cfg:
        if type(cfg['max_output_tokens']) is not int or not 1 <= cfg['max_output_tokens'] <= 16384:
            raise ValueError('invalid_max_output_tokens')
        extraction['params']['max_tokens'] = cfg['max_output_tokens']
    params = extraction['params']
    if 'temperature' in cfg:
        if type(cfg['temperature']) not in (float, int) or not 0 <= cfg['temperature'] < 2:
            raise ValueError('invalid_temperature')
        params['temperature'] = cfg['temperature']
    if 'enable_thinking' in cfg:
        # The shared JSON Object and answer-only budget require thinking off.
        if cfg['enable_thinking'] is not False:
            raise ValueError('extraction_requires_non_thinking_mode')
        params['extra_body'] = {'enable_thinking': False}
    return extraction


def extraction_signature(cfg):
    e=cfg['extraction']
    pins = cfg['knowledge_code_sha256'] if cfg.get('separate_post') else {}
    return digest(dict(prompt_sha256=e['prompt_sha256'],prompt_version=e['prompt_version'],
        model=e['model'],params=e['params'],schema=cfg['schema_sha256'],
        **({'aspect_kb':digest(e.get('aspect_kb', []))} if e['prompt_version'] in ASPECT_VERSIONS else {}),
        **({'separate_post': True, 'max_chars': cfg['max_chars'],
            'scoped_input_sha256': pins.get('marketlens/extraction/inputs.py',
                                                pins.get('experiments/extraction_v2/inputs.py'))}
           if cfg.get('separate_post') else {})))


def compatible_results(cfg, *, cache_root=None):
    out=[];issues=[]
    paths=list(((cache_root or DEFAULT_ROOT)/'extraction_cache').glob('*/items.json'))
    for p in sorted(paths):
        try:
            old=read(p.parent/'config.json');schema=read(p.parent/'schema.json')
            keys=('prompt_sha256','prompt_version','model','params')
            if any(old.get(k)!=cfg['extraction'][k] for k in keys) or schema!=schema_for(cfg['extraction']):continue
            if digest(old.get('prompt'))!=digest(cfg['extraction']['prompt']):continue
            if old.get('aspect_kb')!=cfg['extraction'].get('aspect_kb'):continue
            raw=read(p);ids={i['input']['post_id'] for i in raw}
            if cfg.get('_reuse_posts_filter') is not None and not ids.intersection(cfg['_reuse_posts_filter']):continue
            if not raw or any('model_output' not in i for i in raw):continue
            verified=load_original(p,expected_posts=ids)
            for item in verified:
                # Frozen item digest and exact batches are checked again before reuse.
                clean=next(i for i in raw if i['input']['post_id']==item['input']['post_id'])
                out.append(dict(path=str(p.resolve()),sha256=file_sha(p),item=clean))
        except (ValueError,KeyError,OSError,TypeError) as error:issues.append(dict(path=str(p),error=type(error).__name__))
    return out,issues


def reusable(item,cfg,cache):
    inputs,_=extraction_batches(item,cfg)
    return next((dict(path=c['path'],sha256=c['sha256'],post_id=item['input']['post_id']) for c in cache
        if c['item']['input']==item['input'] and c['item']['snapshot_id']==item['snapshot_id']
        and c['item']['dataset']==item['dataset'] and c['item']['batches']==inputs),None)


def upper_tokens(messages):
    # UTF-8 byte ceiling plus message overhead; this is not a tokenizer measurement.
    return len(json.dumps(messages,ensure_ascii=False).encode('utf8'))+512


def price(model,input_tokens,output_tokens,pricing=PRICING):
    p=pricing[model]
    if input_tokens>p['max_input']:raise ValueError('pricing_tier_not_configured')
    return (input_tokens*p['input_per_million']+output_tokens*p['output_per_million'])/1_000_000


def extraction_batches(item,cfg):
    whole_post = cfg.get('run_profile') == 'formal'
    return batches(item['input'], None if whole_post else cfg['max_chars'], separate_post=cfg.get('separate_post',False))


def estimate(item,cfg,existing):
    packed,coverage=extraction_batches(item,cfg)
    sizes = [upper_tokens(messages_for(cfg['extraction'], batch)) for batch in packed]
    upper = sum(sizes)
    outputs=len(packed)*cfg['extraction']['params']['max_tokens']
    return dict(batch_count=len(packed),source_counts=coverage['source_counts'],characters=coverage['characters'],
        input_tokens_byte_upper=upper,output_tokens_ceiling=outputs,
        estimated_extraction_cny=0 if existing else sum(price(cfg['model'], size, cfg['extraction']['params']['max_tokens'], cfg['pricing']) for size in sizes))


def inventory(manifest,cfg,progress=None):
    manifest=Path(manifest).resolve();m=read(manifest);db=Path(m['plan']['source']['database'])
    before=file_sha(db);cache,cache_issues=compatible_results(cfg) if cfg['reuse'] else ([],[])
    with sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True) as c:
        identities=dict(c.execute('SELECT post_id,source_post_id FROM posts'))
        snapshots={pid:[r[0] for r in c.execute('SELECT snapshot_id FROM post_snapshots WHERE post_id=? ORDER BY snapshot_id',(pid,))] for pid in identities}
    rows=[];frozen=[]
    for n,pin in enumerate(sorted(m['plan']['posts'],key=lambda r:r['post_id'])):
        row=dict(post_id=identities.get(pin['post_id']),internal_post_id=pin['post_id'],snapshot_id=pin['snapshot_id'],
            available_snapshots=snapshots.get(pin['post_id'],[]),disposition=pin['inclusion_status'],state='excluded',reason=pin['inclusion_status'],source_url=None)
        if pin['inclusion_status']=='included':
            try:
                item=load_posts(manifest,[row['post_id']])[0]
                if item['snapshot_id']!=pin['snapshot_id']:raise ValueError('snapshot_mismatch')
                if not any(s['text'].strip() for s in item['input']['sources']):raise ValueError('no_readable_text')
                reuse=reusable(item,cfg,cache);stat=estimate(item,cfg,reuse)
                sources=item['input']['sources'];ids={s['source_id'] for s in sources}
                if len(ids)!=len(sources):raise ValueError('duplicate_source_id')
                missing_parent=[s['source_id'] for s in sources if s.get('parent_source_id') and s['parent_source_id'] not in ids]
                if missing_parent:raise ValueError('missing_parent_source')
                row.update(state='eligible',reason=None,reuse=reuse,estimate=stat,
                    input_sha256=digest(item['input']),title=next((s['text'] for s in sources if s['source_type']=='title'),None),
                    body_present=any(s['source_type']=='body' and s['text'].strip() for s in sources),missing=item['missing'],
                    parent_relations=sum(bool(s.get('parent_source_id')) for s in sources))
                frozen.append(item)
            except (ValueError,OSError,KeyError,TypeError) as error:row.update(reason=str(error) if isinstance(error,ValueError) else type(error).__name__)
        rows.append(row)
        if progress and n%40==0:progress(n+1,len(m['plan']['posts']))
    selected=[r for r in rows if r['state']=='eligible'];counts=Counter()
    for r in selected:counts.update(r['estimate']['source_counts'])
    requires=[r for r in selected if not r['reuse']]
    extraction_cost=sum(r['estimate']['estimated_extraction_cny'] for r in requires)
    # Identity input varies after Extraction; cap each request at this configured byte/token upper.
    identity_ceiling=cfg['identity_max_calls']*price('qwen3.7-plus',24000,1536,cfg['pricing']) if cfg['secondary_identity'] else 0
    summary=dict(total_posts=len(rows),unique_posts=len({r['post_id'] for r in rows}),eligible_posts=len(selected),excluded_posts=len(rows)-len(selected),
        available_comments=counts['comment'],available_replies=counts['reply'],existing_compatible_extractions=len(selected)-len(requires),
        requires_extraction=len(requires),missing_source_links=sum(r['source_url'] is None for r in selected),
        estimated_input_tokens=sum(r['estimate']['input_tokens_byte_upper'] for r in requires),
        estimated_extraction_calls=sum(r['estimate']['batch_count'] for r in requires),
        estimated_output_tokens_ceiling=sum(r['estimate']['output_tokens_ceiling'] for r in requires),
        estimated_api_cost=extraction_cost+identity_ceiling,estimated_extraction_cost=extraction_cost,
        estimated_identity_cost_ceiling=identity_ceiling,identity_call_limit=cfg['identity_max_calls'] if cfg['secondary_identity'] else 0,
        cost_basis='UTF-8 bytes + overhead input ceiling; maximum allowed output; list price, no discounts; retries not included',
        exclusion_reasons=dict(Counter(r['reason'] for r in rows if r['state']!='eligible')))
    if file_sha(db)!=before:raise ValueError('source_database_changed_during_inventory')
    return dict(format='foundation_batch_inventory_v1',created=now(),source_manifest=str(manifest),source_manifest_sha256=file_sha(manifest),
        source_database=str(db),source_database_sha256=before,dataset=m['dataset'],summary=summary,posts=rows,
        cache_issues=cache_issues,snapshot_policy='exact frozen Dataset membership; no latest-snapshot substitution'),frozen


def create_run(store,inventory_data,items,cfg,limit=None,*,post_order=None):
    cfg=deepcopy(cfg)
    source = dict(manifest=inventory_data['source_manifest'], manifest_sha256=inventory_data['source_manifest_sha256'])
    if 'source_archive' in inventory_data:
        source.update(archive=inventory_data['source_archive'], archive_sha256=inventory_data['source_archive_sha256'])
    else:
        source.update(database=inventory_data['source_database'], database_sha256=inventory_data['source_database_sha256'])
    if cfg.get('offline'):
        for location in (store.root, source['manifest'], source.get('database'), source.get('archive'), cfg.get('seed_kb')):
            if location and not Path(location).resolve().is_relative_to(PROJECT):
                raise ValueError('offline_task_path_outside_checkout')
    cfg['budget_scope']=digest([inventory_data['source_manifest_sha256'],cfg['search_category'],extraction_signature(cfg)])
    candidates=[r for r in inventory_data['posts'] if r['state']=='eligible']
    if len({r['post_id'] for r in candidates})!=len(candidates):raise ValueError('duplicate_post_id')
    if len({i['input']['post_id'] for i in items})!=len(items):raise ValueError('duplicate_frozen_item')
    # A different model or batch configuration requires a fresh exact compatibility check.
    cache,_=compatible_results(dict(cfg,_reuse_posts_filter=[r['post_id'] for r in candidates]),cache_root=store.root) if cfg['reuse'] else ([],[])
    lookup={i['input']['post_id']:i for i in items}
    candidates=deepcopy(candidates)
    for r in candidates:
        item=lookup[r['post_id']]
        r['reuse']=reusable(item,cfg,cache);r['estimate']=estimate(item,cfg,r['reuse'])
    # Representative first checkpoint includes reusable evidence plus large/multi-reply texts.
    candidates.sort(key=lambda r:(not bool(r['reuse']),-r['estimate']['source_counts']['reply'],-r['estimate']['characters'],r['post_id']))
    if post_order is not None:
        if len(post_order) != len(candidates) or set(post_order) != {r['post_id'] for r in candidates}:
            raise ValueError('post_order_must_match_eligible_posts')
        by_id = {r['post_id']: r for r in candidates}
        candidates = [by_id[pid] for pid in post_order]
    selected=candidates if limit is None else candidates[:limit]
    if not selected or (limit is not None and limit<=0):raise ValueError('empty_task_scope')
    rid=uuid.uuid4().hex;folder=store.root/rid;folder.mkdir()
    for r in selected:
        p=folder/'inputs'/(r['post_id']+'.json');dump(p,lookup[r['post_id']])
    seed=Path(cfg['seed_kb']).resolve() if cfg.get('seed_kb') else None
    seed_sources=[]
    public_seed = seed == PUBLIC_SEED
    if seed and not public_seed:
        seed_sources=[dict(path=str(seed),sha256=file_sha(seed))]
        index=seed.parent/'insights.json'
        if index.is_file():
            evidence=read(index)
            for run in sorted({p['identity_run'] for p in evidence.get('posts',[]) if p.get('identity_run')}):
                path=(Path(run)/'experiment.db').resolve()
                if cfg.get('offline') and not path.is_relative_to(PROJECT):
                    raise ValueError('offline_seed_history_outside_checkout')
                if path!=seed:seed_sources.append(dict(path=str(path),sha256=file_sha(path)))
    manifest=dict(format='foundation_batch_manifest_v1',run_id=rid,created=now(),source=source,
        dataset=inventory_data['dataset'],search_category=cfg['search_category'],extraction_signature=extraction_signature(cfg),
        dataset_eligible_posts=inventory_data.get('summary',{}).get('eligible_posts',len(candidates)),scope_is_full_dataset=len(selected)==len(candidates),
        seed_kb=str(seed) if seed else None,seed_kb_sha256=file_sha(seed) if seed else None,
        **({'identity_seed_mode': 'public'} if public_seed else {}),
        seed_sources=seed_sources,
        posts=[dict(r,initial_processing_state='pending',input_path=str(folder/'inputs'/(r['post_id']+'.json')),frozen_sha256=file_sha(folder/'inputs'/(r['post_id']+'.json'))) for r in selected],
        config_fingerprint=digest(cfg),initial_status='pending')
    if inventory_data.get('source_validation'):
        manifest['source']['validation']=inventory_data['source_validation']
    manifest['fingerprint']=digest(manifest)
    dump(folder/'manifest.json',manifest);dump(folder/'inventory.json',inventory_data);dump(folder/'config.json',cfg)
    dump(folder/'schema.json',schema_for(cfg['extraction']))
    with store.db() as c:
        c.execute('INSERT INTO runs(id,manifest,config,status,updated) VALUES(?,?,?,?,?)',(rid,str(folder/'manifest.json'),json.dumps(cfg,ensure_ascii=False),'prepared',now()))
        c.executemany('INSERT INTO jobs(run_id,post_id,snapshot_id,state) VALUES(?,?,?,?)',[(rid,r['post_id'],r['snapshot_id'],'pending') for r in selected])
        store.event(c,rid,'created',dict(posts=len(selected),fingerprint=manifest['fingerprint']))
    return rid
