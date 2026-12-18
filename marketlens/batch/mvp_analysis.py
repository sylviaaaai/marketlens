"""MVP glue for the existing batch ledger/runner. Credentials remain in memory."""
import json,os,threading,sqlite3
from pathlib import Path
from .store import Store,read,dump,process_alive,mvp_root
from .dataset import config,create_run
from .public_identity import PUBLIC_SEED
from .selected_input import inventory,preview
from .runner import execute,publish,safe_error
from marketlens.knowledge.identity.storage import digest
from marketlens.knowledge.aspects.aspect_kb import REVIEWED_VERSION
from marketlens.research import mvp_collection as collection

_threads={};_lock=threading.Lock()
FORMAL_OPTIONS = dict(run_profile='formal', model='qwen3.8-flash', separate_post=False,
                      secondary_identity=False, seed_kb=str(PUBLIC_SEED), publication_policy='candidate_preview',
                      aspect_kb_version=REVIEWED_VERSION, max_output_tokens=16384, temperature=0.2,
                      enable_thinking=False, identity_max_calls=0, max_retries=0, request_interval=1.0)


def analysis_history(job,selected=None,*,root=None):
    """Read existing tasks only; viewing history never prepares or starts a Run."""
    path=Path(root or mvp_root())/'tasks.db'
    if not path.is_file():return []
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as conn:
        runs=conn.execute("""
            SELECT id, status, manifest, updated, runs.rowid AS creation_order,
                (SELECT count(*) FROM jobs WHERE run_id=runs.id AND state='completed')
            FROM runs ORDER BY updated DESC
        """).fetchall()
    history=[]
    for rid,status,manifest,updated,creation_order,completed_count in runs:
        folder=Path(manifest).parent;descriptor=folder/'mvp_analysis.json'
        if not descriptor.is_file():continue
        try:d=read(descriptor)
        except (OSError,ValueError):continue
        if d.get('collection_job')!=job['key'] or d.get('collection_run_id')!=job['run_id']:continue
        if selected is not None and {collection.post_key(p) for p in d['selected_posts']}!=set(selected):continue
        has_result=status in ('completed','completed_with_failures') and (folder/'latest.json').is_file()
        history.append(dict(d,status=status,updated=updated,creation_order=creation_order,
                            has_result=has_result,completed_count=completed_count))
    return history

def formal_options():
    options = dict(FORMAL_OPTIONS)
    path = os.environ.get('MARKETLENS_MVP_ANALYSIS_CONFIG')
    if not path:return options
    overrides = read(Path(path))
    if not isinstance(overrides, dict) or overrides.get('run_profile') != 'formal':
        raise ValueError('formal_analysis_profile_required')
    mode = overrides.get('identity_seed_mode', 'public')
    if mode not in ('public', 'private'):
        raise ValueError('unknown_identity_seed_mode')
    if mode == 'private':
        seed = overrides.get('seed_kb')
        if not isinstance(seed, str) or Path(seed).name != 'experiment.db' or not Path(seed).is_file():
            raise ValueError('explicit_private_identity_seed_required')
        options['seed_kb'] = str(Path(seed).resolve())
        overrides['seed_kb'] = options['seed_kb']
    elif 'seed_kb' in overrides and (
        overrides['seed_kb'] is None or isinstance(overrides['seed_kb'], str) and not overrides['seed_kb'].strip()
    ):
        overrides['seed_kb'] = str(PUBLIC_SEED)
    if any(key in options and value != options[key] for key,value in overrides.items()):
        raise ValueError('formal_analysis_profile_mismatch')
    options.update(overrides)
    return options

def settings(category, budget=1.0, *, options=None):
    selected = formal_options() if options is None else dict(FORMAL_OPTIONS,**options)
    selected.update(run_profile='formal', search_category=category, budget_cny=float(budget),
                    dry_run=False, checkpoints=[], snapshot_every_posts=5, env_file=None,identity_max_calls=0,
                    credential_mode='session')
    return config(**selected)


def extraction_estimate(posts):
    return dict(estimated_extraction_cny=sum(p['estimate']['estimated_extraction_cny'] for p in posts),
                compatible_extractions=sum(bool(p.get('reuse')) for p in posts))


def preview_selection(job, selected):
    """Estimate the frozen scope without creating or starting an analysis run."""
    options=formal_options()
    cfg=settings(job['config']['category'],options=options)
    posts=preview(job,selected,cfg)
    return dict(model=cfg['model'],options=options,reuse_pending=True,**extraction_estimate(posts))


def prepare(job,selected,*,budget=1.0,store=None,options=None):
    cfg = settings(job['config']['category'], budget, options=options)
    store=store or Store(mvp_root());selection_path,selection=collection.analysis_input(job,selected)
    scope=digest([selection,cfg,str(store.root)])
    marker=selection_path.parent/('analysis_'+scope+'.json')
    # Same task selection/config returns the same ledger Run, including after refresh.
    with collection.single_writer(selection_path.parent):
        if marker.is_file():return read(marker)
        inv,items=inventory(job,selection_path,cfg,cache_root=store.root)
        rid=create_run(store,inv,items,cfg)
        run=store.run(rid);manifest=read(run['manifest'])
        descriptor=dict(run_id=rid,root=str(store.root),collection_job=job['key'],collection_run_id=job['run_id'],
            category=cfg['search_category'],selection_path=str(selection_path),selected_posts=selection['selected_posts'],
            estimated_identity_ceiling_cny=0,budget_cny=budget,post_count=len(items),**extraction_estimate(manifest['posts']),
            execution=dict(model=cfg['model'], extraction_version=cfg['extraction_version'],
                           separate_post=cfg['separate_post'], secondary_identity=cfg['secondary_identity'],
                           publication_policy=cfg['publication_policy']))
        dump(Path(run['manifest']).parent/'mvp_analysis.json',descriptor);dump(marker,descriptor)
        return descriptor

def task(rid,root=None):
    root=Path(root or mvp_root())
    if not (root/'tasks.db').is_file():raise ValueError('run_not_found')
    store=Store(root)
    run=store.run(rid)
    d=read(Path(run['manifest']).parent/'mvp_analysis.json')
    return store,run,d

def start(descriptor,key=None,*,authorized=False,transport=None,background=True):
    store=Store(descriptor['root']);rid=descriptor['run_id']
    with _lock:
        if rid in _threads and _threads[rid].is_alive():return False
        run=store.run(rid)
        if run['status'] in ('completed','completed_with_failures'):return False
        if run['owner'] and process_alive(run['pid']):raise ValueError('worker_already_running')
        if authorized:
            if not key or not key.strip():raise ValueError('session_api_key_required')
            store.approve(rid,descriptor['budget_cny'],'mvp_user_explicit_task_budget')
        else:key=None  # An existing approval never authorizes a new caller's key.
        # The exact key for this authorized task is captured by this thread only.
        # No env mutation, key files, subprocess arguments, or global key registry.
        if run['status'] in ('paused','budget_paused','ready'):store.control(rid,'resume')
        def work():
            try:execute(store,rid,key_override=key,transport=transport,concurrency=2)
            except Exception:return  # Existing runner persists safe failure codes.
            run=store.run(rid)
            if run['status']=='completed' and json.loads(run['config']).get('run_profile')=='formal':
                publish(store,rid)
        if not background:work();return True
        thread=threading.Thread(target=work,name='mvp-analysis-'+rid,daemon=True)
        _threads[rid]=thread;thread.start();return True

def stats(descriptor):
    store,run,_=task(descriptor['run_id'],descriptor['root']);jobs=store.jobs(descriptor['run_id']);counts=store.counts(descriptor['run_id'])
    folder=Path(run['manifest']).parent
    latest=read(folder/'latest.json') if (folder/'latest.json').is_file() else None
    report=read(latest['report']) if latest else None
    with store.db() as conn:
        routes=[json.loads(r[0]).get('extraction_route') for r in conn.execute("SELECT payload FROM events WHERE run_id=? AND action='post_completed'",(run['id'],))]
        active=conn.execute("SELECT stage FROM calls WHERE run_id=? AND state='started' ORDER BY created DESC LIMIT 1",(run['id'],)).fetchone()
    stage=('提取产品与消费者观点' if active[0]=='extraction' else '解析产品身份') if active else '汇总产品洞察' if any(j['state']=='running' for j in jobs) else '准备选中的帖子'
    return dict(run=run,jobs=jobs,counts=counts,latest=latest,report=report,stage=stage,reused=sum(r in ('historical_compatible','batch_cache') for r in routes))

def scoped_insights(descriptor):
    value=stats(descriptor)
    if not value['latest']:raise ValueError('insights_not_ready')
    from marketlens.annotation.product_catalog_view import load_data
    data=load_data(value['latest']['insights'])
    pins={(p['source_post_id'],p['snapshot_id']) for p in descriptor['selected_posts']}
    if any((p['post_id'],p['snapshot_id']) not in pins for p in data['posts']):raise ValueError('insights_scope_mismatch')
    if any((f['post_id'],f['snapshot_id']) not in pins for f in data['facts']):raise ValueError('claim_scope_mismatch')
    data['mvp_collection_job']=descriptor['collection_job']
    return data

def developer_key():
    if os.environ.get('MARKETLENS_DEVELOPER_MODE')!='1':raise ValueError('developer_mode_disabled')
    from marketlens.extraction.run import api_key
    return api_key(None)  # Explicit local developer mode, environment only.

def test_key(key):
    if os.environ.get('MARKETLENS_V05_OFFLINE') == '1':
        return dict(ok=False, error='offline_external_transport_disabled')
    from marketlens.annotation.ai import provider
    # Reuse Provider transport settings; models.list does not extract or send posts.
    try:
        with provider._client(api_key=key,base_url=provider.BASE_URL,max_retries=0,timeout=30) as client:
            client.models.list()
        return dict(ok=True)
    except Exception as error:return dict(ok=False,error=provider._error(error)[1])
