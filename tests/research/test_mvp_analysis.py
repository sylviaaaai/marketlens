"""Complete synthetic selected-Run flow; no network or real credentials."""
import hashlib
import json
from pathlib import Path
from contextlib import closing
import pytest
from openai.types.chat import ChatCompletion
from test_mvp_collection import collected
from marketlens.batch import mvp_analysis as m,dataset
from marketlens.batch.store import Store,read
from marketlens.batch.runner import preflight
from marketlens.research.database import connect
from experiments.extraction_v2.test_offline import output,mention,claim,target
from experiments.extraction_v2.fusion import C2_R1_VERSION

@pytest.fixture
def setup(collected,tmp_path,monkeypatch):
    job,adapter=collected
    from experiments.product_identity_kb import storage
    monkeypatch.setattr(storage,'EXPERIMENT_ROOT',tmp_path)
    store=Store(tmp_path/'analysis');monkeypatch.setattr(dataset,'DEFAULT_ROOT',store.root)
    # No previous platform fixtures, and only this test's isolated cache.
    from marketlens.research.mvp_collection import results,post_key
    posts=results(job)['posts']
    return job,posts,store,tmp_path,monkeypatch

def prepare(setup,n=1,**kw):
    job,posts,s,tmp,monkeypatch=setup
    from marketlens.research.mvp_collection import post_key
    options = dict(model='qwen3.8-flash', separate_post=False, secondary_identity=False,
                   seed_kb=None, publication_policy='candidate_preview')
    return m.prepare(job,[post_key(p) for p in posts[:n]],store=s,options=options,**kw)


def test_preview_reads_selected_text_without_export_freeze_or_cache_scan(setup,monkeypatch):
    from marketlens.batch import selected_input
    from marketlens.research.mvp_collection import post_key
    job,posts,store,_,_=setup
    options=dict(m.FORMAL_OPTIONS,seed_kb=None)
    monkeypatch.setattr(m,'formal_options',lambda:options)
    captured=[];build=selected_input.build_items
    def capture(*args):
        result=build(*args);captured.append(result[0]);return result
    monkeypatch.setattr(selected_input,'build_items',capture)
    def prohibited(*args,**kwargs):raise AssertionError('preview must only read selected text')
    with monkeypatch.context() as patch:
        patch.setattr(m.collection,'analysis_input',prohibited)
        patch.setattr(selected_input,'proofs',prohibited)
        patch.setattr(selected_input,'file_sha',prohibited)
        patch.setattr(selected_input,'dump',prohibited)
        patch.setattr(selected_input,'compatible_results',prohibited)
        estimate=m.preview_selection(job,[post_key(posts[0])])
        assert estimate['reuse_pending'] and estimate['compatible_extractions']==0
        with pytest.raises(ValueError):m.preview_selection(job,['999:999'])
    d=m.prepare(job,[post_key(posts[0])],store=store,options=options)
    assert captured[0][0]['input']==captured[1][0]['input']
    assert estimate['estimated_extraction_cny']==d['estimated_extraction_cny']

def transport(calls,fail=False):
    def request(model,key,kind,messages,params,factory):
        calls.append(dict(key=key,kind=kind,post=json.loads(messages[-1]['content']).get('post_id')))
        assert model['model_id']=='qwen3.8-flash' and kind=='extraction'
        assert params['max_tokens']==16384 and params['temperature']==0.2 and params['extra_body']['enable_thinking'] is False
        if fail:raise ValueError('synthetic-provider-failure')
        original=json.loads(messages[-1]['content']);sid=next(s['source_id'] for s in original['sources'] if s['source_type']=='body')
        raw=output([claim('很好用',source_id=sid,aspect='使用体验',summary='原文描述',phenomenon='很好用',targets=[target('测试牌腮红',sid=sid)])],
                   [dict(mention('测试牌腮红',brand='测试牌',family='测试牌腮红',category='腮红'),source_id=sid)])
        assert '<aspect_kb>' in messages[0]['content']
        raw['schema_version']=C2_R1_VERSION
        for row in raw['claims']:
            for field in ('summary','phenomenon','phenomenon_state'):
                row.pop(field)
            row['aspect']=dict(status='standard',id='overall_experience')
            row['targets']=[{k:t[k] for k in ('surface','anchor_source_id','role')} for t in row['targets']]
        return ChatCompletion.model_validate(dict(id='synthetic',object='chat.completion',created=1,model=model['model_id'],
            choices=[dict(index=0,message=dict(role='assistant',content=json.dumps(raw,ensure_ascii=False)),finish_reason='stop')],
            usage=dict(prompt_tokens=100,completion_tokens=80,total_tokens=180)))
    return request

def disable_secondary(d):
    # Test requests must still exercise the actual identity adapter/resolver,
    # but model-based second-pass knowledge is not needed for synthetic names.
    return d


@pytest.mark.parametrize('seed', [None, '', '  '])
def test_empty_formal_seed_is_bound_to_public_catalog(setup, seed):
    from marketlens.batch.aggregate import open_kb
    from marketlens.batch.public_identity import PUBLIC_SEED
    from marketlens.research.mvp_collection import post_key

    job, posts, store, tmp, patch = setup
    config_path = tmp/'formal.json'
    config_path.write_text(json.dumps(dict(run_profile='formal', seed_kb=seed)), encoding='utf8')
    patch.setenv('MARKETLENS_MVP_ANALYSIS_CONFIG', str(config_path))
    assert m.formal_options()['seed_kb'] == str(PUBLIC_SEED)
    descriptor = m.prepare(job, [post_key(posts[0])], store=store, options={'seed_kb':seed})
    run = store.run(descriptor['run_id'])
    path = Path(run['manifest'])
    manifest = read(path)
    cfg = json.loads(run['config'])
    assert manifest['identity_seed_mode'] == 'public' and manifest['seed_kb'] == str(PUBLIC_SEED)
    with pytest.raises(ValueError, match='public_identity_manifest_required'):
        open_kb(path.parent, dict(run_id=manifest['run_id'], fingerprint=manifest['fingerprint']), cfg)
    assert not (path.parent/'experiment.db').exists()
    assert open_kb(path.parent, manifest, cfg).path.is_file()


def test_public_seed_runs_formal_analysis_from_empty_workspace(setup, monkeypatch):
    from experiments.product_identity_kb.storage import connection
    from marketlens.batch.aggregate import open_kb
    from marketlens.batch.public_identity import PUBLIC_SEED
    from marketlens.research.mvp_collection import post_key

    job, posts, store, tmp, _ = setup
    monkeypatch.delenv('MARKETLENS_MVP_ANALYSIS_CONFIG', raising=False)
    # A decoy old seed is never consulted by the formal default.
    decoy = tmp/'knowledge/kb1-reviewed-foundation-names/experiment.db'
    decoy.parent.mkdir(parents=True)
    decoy.write_bytes(b'not a knowledge database')
    d = m.prepare(job, [post_key(posts[0])], store=store)
    run = store.run(d['run_id'])
    path = Path(run['manifest'])
    manifest = read(path)
    assert manifest['seed_kb'] == str(PUBLIC_SEED) and manifest['seed_sources'] == []
    kb = open_kb(path.parent, manifest, json.loads(run['config']))
    assert open_kb(path.parent, manifest).path == kb.path
    research = ('mentions','claim_refs','targets','experiment_sources','experiment_records',
                'experiment_targets','resolutions','plans','legacy_links','pi_products')
    with connection(kb.path) as c:
        assert all(c.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0 for table in research)
        assert c.execute("SELECT count(*) FROM events WHERE operation_key='public-identity:initialized'").fetchone()[0] == 1
        assert not c.execute('PRAGMA foreign_key_check').fetchall()
    with pytest.raises(Exception, match='append_only'), connection(kb.path, True) as c:
        c.execute('UPDATE entities SET name=name')
    calls = []
    assert m.start(d, 'synthetic-key', authorized=True, transport=transport(calls), background=False)
    stats = m.stats(d)
    assert len(calls) == 1 and stats['run']['status'] == 'completed'
    assert stats['report']['extraction']['validator']['valid'] == 1
    assert any(f['quote'] in f['source']['text'] for f in m.scoped_insights(d)['facts'] if f['quote'])


def test_public_seed_scopes_names_and_does_not_guess_identity(tmp_path, monkeypatch):
    from experiments.product_identity_kb import storage
    from experiments.product_identity_kb.brand_evidence import BrandEvidence
    from marketlens.batch.public_identity import PUBLIC_SEED, import_public_seed

    monkeypatch.setattr(storage, 'EXPERIMENT_ROOT', tmp_path)
    kb = import_public_seed(tmp_path/'experiment.db', dataset.file_sha(PUBLIC_SEED))
    directory = BrandEvidence.from_kb(kb)
    assert directory.exact('欧舒丹') == directory.exact('L’Occitane')
    assert directory.exact('欧缇丽') == directory.exact('Caudalie')
    assert directory.exact('Lelabo') == directory.exact('Le Labo')
    assert directory.exact('Lelabo').isdisjoint(directory.exact('欧舒丹'))
    estee = next(iter(directory.exact('雅诗兰黛')))
    carslan = next(iter(directory.exact('卡姿兰')))
    bobbi = next(iter(directory.exact('Bobbi Brown')))
    category = '粉底液'
    short = kb.preview_name('DW', brand_id=estee, category=category)
    full = kb.preview_name('Double Wear', brand_id=estee, category=category)
    assert short['entity_id'] == full['entity_id'] and full['status'] == 'confirmed'
    assert directory.catalog[full['entity_id']]['kind'] == 'family'
    wrong = kb.preview_name('DW', brand_id=bobbi, category=category)
    assert wrong['status'] != 'confirmed' and wrong['entity_id'] != full['entity_id']
    series = full['entity_id']
    unknown_model = kb.preview_name('未命名型号', brand_id=estee, family_id=series, category=category)
    assert unknown_model['entity_id'] == series and unknown_model['reason'] == 'known_family_generation_unknown'
    short = kb.preview_name('小夜猫', brand_id=carslan, category=category)
    full = kb.preview_name('卡姿兰昼夜锁妆粉底液', brand_id=carslan, category=category)
    assert short['entity_id'] == full['entity_id'] and full['status'] == 'confirmed'
    assert directory.catalog[full['entity_id']]['kind'] == 'product'
    brand_only = kb.preview_name('未命名配方', brand_id=estee, category=category)
    assert brand_only['entity_id'] == estee and brand_only['reason'] == 'known_brand_family_unknown'
    unknown = kb.preview_name('它', category=category)
    assert unknown['status'] == 'unresolved' and unknown['entity_id'] is None
    other = kb.register_candidate('合成实验牌', 'brand', evidence='synthetic scoped alias')
    extra = kb.register_candidate('Dew Window', 'family', parent_id=other, category=category, evidence='synthetic scoped alias')
    kb.confirm_entity(extra, operation_key='synthetic:family', evidence='synthetic scoped alias')
    alias = kb.register_alias('DW', extra, brand_scope=other, category_scope=category,
                              evidence='synthetic scoped alias', rule_version='synthetic')
    kb.confirm_alias(alias, operation_key='synthetic:alias', evidence='synthetic scoped alias')
    assert kb.preview_name('DW', category=category)['status'] == 'ambiguous'
    assert kb.preview_name('DW', brand_id=estee, category=category)['entity_id'] == series
    assert kb.preview_name('DW', brand_id=other, category=category)['entity_id'] == extra


def test_public_seed_replays_novel_synthetic_posts(tmp_path, monkeypatch):
    from experiments.extraction_v2.validation import validate
    from experiments.product_identity_kb import storage
    from marketlens.batch.aggregate import aggregate, open_kb
    from marketlens.batch.store import dump, now

    monkeypatch.setattr(storage, 'EXPERIMENT_ROOT', tmp_path)
    store = Store(tmp_path/'synthetic')
    cfg = m.settings('粉底液', options={'offline': True})
    rid = 'synthetic-public-replay'
    folder = store.root/rid
    cases = [
        ('雅诗兰黛', '雅诗兰黛', None), ('Estée Lauder', '雅诗兰黛', None),
        ('小夜猫', '卡姿兰', '小夜猫粉底液'), ('卡姿兰昼夜锁妆粉底液', '卡姿兰', '小夜猫粉底液'),
        ('DW', '芭比波朗', None), ('未命名配方', '雅诗兰黛', None),
        ('Double Wear', '雅诗兰黛', 'Double Wear'), ('它', None, None),
    ]
    manifest = dict(run_id=rid, dataset={}, fingerprint='synthetic',
                    identity_seed_mode='public', seed_kb=cfg['seed_kb'],
                    seed_kb_sha256=dataset.file_sha(cfg['seed_kb']), seed_sources=[], posts=[])
    with store.db() as c:
        c.execute('INSERT INTO runs(id,manifest,config,status,updated) VALUES(?,?,?,?,?)',
                  (rid,str(folder/'manifest.json'),json.dumps(cfg),'completed',now()))
        for i,(surface,brand,family) in enumerate(cases):
            pid, sid = f'synthetic-post-{i}', f'body:{i}'
            quote = f'{surface}上脸服帖'
            item_input = dict(post_id=pid, sources=[dict(source_id=sid, source_type='body', text=quote)],
                              verified_identities=[])
            row = claim(quote, source_id=sid, aspect='使用体验', summary='合成描述',
                        phenomenon='服帖', targets=[target(surface, sid=sid)])
            for field in ('summary','phenomenon','phenomenon_state'):
                row.pop(field)
            row['aspect'] = dict(status='standard',id='overall_experience')
            row['targets'] = [{k:t[k] for k in ('surface','anchor_source_id','role')} for t in row['targets']]
            model_output = output([row],[dict(mention(surface,brand=brand,family=family,category='粉底液'),source_id=sid)])
            model_output['schema_version'] = C2_R1_VERSION
            frozen = hashlib.sha256(f'{pid}:0'.encode()).hexdigest()[:16]
            path = folder/'fixtures'/pid/'items.json'
            dump(path.parent/f'input_{frozen}.json',item_input)
            dump(path,[dict(input=item_input, dataset=dict(dataset_id='synthetic',version='v1',manifest_sha256='a'*64),
                            snapshot_id=i, batches=[item_input], validation=validate(model_output,item_input),
                            model_output=model_output, responses=[dict(batch_index=0,raw=json.dumps(model_output),
                                                                         complete=True)])])
            manifest['posts'].append(dict(post_id=pid))
            c.execute('INSERT INTO jobs(run_id,post_id,snapshot_id,state,result) VALUES(?,?,?,?,?)',
                      (rid,pid,i,'completed',str(path)))
    dump(folder/'manifest.json',manifest)
    report = aggregate(store,rid,open_kb(folder,manifest,cfg),cfg)
    insights = read(report['insights_path'])
    facts = insights['facts']
    assert len(facts) == len(cases)
    assert all(f['quote'] == f['source']['text'] for f in facts)
    products = {p['entity_id']: (p['name'], p['level']) for p in insights['products']}
    expected = [
        ('雅诗兰黛', '雅诗兰黛', 'brand'), ('雅诗兰黛', '雅诗兰黛', 'brand'),
        ('卡姿兰', '小夜猫粉底液', 'product'), ('卡姿兰', '小夜猫粉底液', 'product'),
        ('雅诗兰黛', 'Double Wear', 'family'), None,
        ('雅诗兰黛', 'Double Wear', 'family'), None,
    ]
    for i, identity in enumerate(expected):
        fact = next(f for f in facts if f['post_id'] == f'synthetic-post-{i}')
        if identity is None:
            assert fact['entity_id'] is None and fact['publication_status'] == 'excluded'
            assert 'identity_unresolved' in fact['publication_reasons']
        else:
            brand = insights['identity_catalog'][fact['canonical_brand_id']]['name']
            assert (brand, *products[fact['entity_id']]) == identity
            assert fact['publication_status'] == 'displayable'
            assert not fact['publication_reasons']

def test_exact_selection_freeze_idempotence_and_append_safety(setup):
    d=prepare(setup,2);s=setup[2]
    assert d['post_count']==2 and prepare(setup,2)['run_id']==d['run_id']
    manifest=read(s.run(d['run_id'])['manifest'])
    assert len(manifest['posts'])==2 and manifest['search_category']=='腮红'
    assert preflight(s,d['run_id'])['ok']
    # New collection metadata may append while this analysis keeps exact pins.
    with closing(connect(Path(setup[0]['database']))) as c:
        c.execute("INSERT INTO research_projects(category,research_question) VALUES('other','synthetic append')")
    assert preflight(s,d['run_id'])['ok']
    # Unselected rows are absent from the frozen batch inputs.
    assert setup[1][2]['source_post_id'] not in {r['post_id'] for r in manifest['posts']}

def test_changed_frozen_raw_is_rejected_before_any_model_call(setup):
    d=prepare(setup,1);s=setup[2]
    manifest=read(s.run(d['run_id'])['manifest']);frozen=read(manifest['source']['manifest'])
    artifact=Path(frozen['row_proofs'][0]['artifact_path'])
    artifact.write_bytes(artifact.read_bytes()+b' ')
    check=preflight(s,d['run_id'])
    assert not check['ok'] and 'selected_source_rows_changed' in check['errors']
    assert sum(s.counts(d['run_id'])['calls_by_stage'].values())==0

def test_session_key_does_not_fall_back_to_environment_or_pay_without_consent(setup,monkeypatch):
    d=prepare(setup,1)
    monkeypatch.setattr('marketlens.batch.runner.api_key',lambda *a:(_ for _ in ()).throw(AssertionError('private key fallback')))
    calls=[];m.start(d,None,background=False,transport=transport(calls))
    s=setup[2];assert s.run(d['run_id'])['status']=='budget_paused' and not calls
    assert s.run(d['run_id'])['error']=='session_api_key_required'

def test_dead_process_owner_uses_original_recovery_without_api(setup):
    d=prepare(setup,1);s=setup[2]
    with s.db() as c:c.execute('UPDATE runs SET owner=?,pid=? WHERE id=?',('synthetic-dead',99999999,d['run_id']))
    m.start(d,None,background=False,transport=lambda *a:(_ for _ in ()).throw(AssertionError('No API')))
    assert s.run(d['run_id'])['owner'] is None
    assert s.run(d['run_id'])['status']=='budget_paused'
    with s.db() as c:assert c.execute("SELECT count(*) FROM events WHERE run_id=? AND action='recovered_dead_worker'",(d['run_id'],)).fetchone()[0]==1

def test_provider_failure_is_persisted_and_other_selected_posts_continue(setup):
    d=prepare(setup,2);calls=[]
    m.start(d,'synthetic-task-key',authorized=True,background=False,transport=transport(calls,fail=True))
    s=setup[2];assert len(calls)==2
    assert all(j['state'] in ('failed','failed_uncertain') for j in s.jobs(d['run_id']))
    assert s.run(d['run_id'])['status']=='completed_with_failures'
    folder=Path(s.run(d['run_id'])['manifest']).parent
    assert 'synthetic-task-key' not in (folder/'manifest.json').read_text(encoding='utf8')
    assert 'synthetic-task-key' not in (folder/'config.json').read_text(encoding='utf8')
    with s.db() as c:assert 'synthetic-task-key' not in str([tuple(r) for r in c.execute('SELECT * FROM events')])


def test_mvp_uses_existing_two_worker_path_with_overlapping_requests(setup):
    from threading import Barrier,Lock
    d=prepare(setup,2);calls=[];request=transport(calls)
    barrier=Barrier(2,timeout=15);lock=Lock();active=0;peak=0
    def overlapping(*args):
        nonlocal active,peak
        with lock:active+=1;peak=max(peak,active)
        try:
            barrier.wait()
            return request(*args)
        finally:
            with lock:active-=1
    m.start(d,'synthetic-task-key',authorized=True,background=False,transport=overlapping)
    s=setup[2]
    assert peak==2 and len(calls)==2
    assert all(j['state']=='completed' for j in s.jobs(d['run_id']))
    with s.db() as c:
        event=c.execute("SELECT payload FROM events WHERE run_id=? AND action='parallel_execution'",(d['run_id'],)).fetchone()
    assert json.loads(event[0])['workers']==2
    selected={p['source_post_id'] for p in d['selected_posts']}
    assert {f['post_id'] for f in m.scoped_insights(d)['facts']}==selected
    published=read(s.root/d['run_id']/'published.json')
    assert read(published['insights'])['opinion_metrics']['independent_opinion_sources']==2
    assert len({f['entity_id'] for f in read(published['insights'])['facts']})==1
    assert read(s.root/'active_insights.json')['preview'] is False

def test_success_scoped_insights_and_extraction_reuse(setup):
    d=prepare(setup,2);calls=[]
    m.start(d,'synthetic-task-key',authorized=True,background=False,transport=transport(calls))
    s=setup[2]
    assert all(j['state']=='completed' for j in s.jobs(d['run_id'])),s.jobs(d['run_id'])
    data=m.scoped_insights(d)
    assert data['target_category']=='腮红' and len(data['posts'])==2
    selected={p['source_post_id'] for p in d['selected_posts']}
    assert {p['post_id'] for p in data['posts']}==selected
    assert all(f['post_id'] in selected for f in data['facts'])
    assert len(data['facts'])>=2
    assert data['source_links']['p0']['url']=='https://www.xiaohongshu.com/explore/p0'
    from marketlens.annotation.product_experience import experience_projection, experience_statistics
    from marketlens.batch.store import read
    report=m.stats(d)['report']
    ui_counts=experience_statistics(experience_projection(data, data['target_category']))
    del ui_counts['source_keys']
    assert ui_counts==report['page']['opinion_metrics']
    assert ui_counts['displayable_opinion_claims']==report['opinion_metrics']['displayable_opinion_claims']
    run_folder=Path(s.run(d['run_id'])['manifest']).parent
    assert read(run_folder/'schema.json')['properties']['schema_version']['enum']==['extraction_v05_c2_r1']
    assert read(run_folder/'config.json')['run_profile']=='formal'
    before=len(calls);assert not m.start(d,'another-key',authorized=True,background=False,transport=transport(calls))
    assert len(calls)==before
    one=prepare(setup,1)
    assert one['compatible_extractions']==1
    m.start(one,None,background=False,transport=lambda *a:(_ for _ in ()).throw(AssertionError('No API for reusable identity')))
    assert s.run(one['run_id'])['status']=='completed'
    one_data=m.scoped_insights(one)
    assert len(one_data['posts'])==1
    assert {f['post_id'] for f in one_data['facts']}=={one['selected_posts'][0]['source_post_id']}
    assert s.counts(one['run_id'])['calls_by_stage']==dict(extraction=0,identity=0)


def test_formal_r2_keeps_large_post_in_one_request_with_exact_sources():
    cfg=m.settings('护手霜',options={'seed_kb':None})
    original=dict(post_id='whole', verified_identities=[], sources=[
        dict(source_id=f's{i}',source_type='comment',text='这款护手霜确实不黏手'*60) for i in range(70)])
    assert len(json.dumps(original,ensure_ascii=False))>cfg['max_chars']
    assert dataset.extraction_batches(dict(input=original),cfg)[0]==[original]


def test_formal_context_does_not_reuse_pronouns_or_unreviewed_cross_source_aliases(setup):
    from experiments.product_identity_kb import KnowledgeBase
    folder=setup[3]/'identity-scope';folder.mkdir()
    kb=KnowledgeBase.create_experiment(folder/'experiment.db',provenance={'run_id':'formal-context','input_sha256':'a'*64})
    brand=kb.register_candidate('外品', 'brand',evidence='历史候选')
    family=kb.register_candidate('旧系列','family',parent_id=brand,category='粉底液',evidence='历史候选')
    for surface,uid in (('这个',brand),('短昵称',family),('另一个简称',brand)):
        kb.register_alias(surface,uid,evidence='历史候选',rule_version='old')
        mid=kb.import_mention('experiment:current','formal:'+surface,'s',surface,surface+'不粘手',category='护手霜',
            candidate_metadata={'formal_identity_scope':'护手霜','bounded_identity_context':[
                dict(source_id='body',role='body',text='去外品门店试了一下')]})
        assert kb.resolve_mention(mid)['entity_id'] is None


def test_consumer_entry_publishes_frozen_selection_with_offline_responses(setup):
    import sys
    from streamlit.testing.v1 import AppTest
    from marketlens.research.mvp_collection import post_key
    import marketlens.ui as ui_package
    from marketlens.ui import analysis_mvp as ui
    job,posts,store,_,monkeypatch=setup
    monkeypatch.setenv('MARKETLENS_MVP_BATCH_ROOT',str(store.root))
    monkeypatch.setenv('MARKETLENS_COLLECTION_DATA',job['data_dir'])
    monkeypatch.setitem(m.FORMAL_OPTIONS,'seed_kb',None)
    monkeypatch.setattr(ui,'current_key',lambda:'synthetic-app-key')
    calls=[];start=m.start
    monkeypatch.setattr(m,'start',lambda d,key,authorized: start(d,key,authorized=authorized,
                                                            background=False,transport=transport(calls)))
    # AppTest creates a fresh Component v2 registry for this script runtime.
    monkeypatch.delattr(ui_package,'consumer_design',raising=False)
    monkeypatch.delitem(sys.modules,'marketlens.ui.consumer_design',raising=False)
    app=AppTest.from_file(Path.cwd()/'mvp_app.py',default_timeout=30)
    app.query_params.update(view='extract',job=job['key'])
    app.session_state['design_selection']={job['key']:{post_key(p) for p in posts[:2]}}
    app.session_state['design_manual_selection']={job['key']:True}
    app.run()
    assert 'analysis' not in app.query_params and not app.exception
    with store.db() as conn:assert conn.execute('SELECT count(*) FROM runs').fetchone()[0]==0
    assert not calls and any('首次提取估算' in item.value for item in app.caption)
    app.number_input(key='analysis_budget').set_value(1.3).run()
    assert not calls and not app.checkbox
    next(b for b in app.button if b.label=='确认产品提取').click().run()
    rid=app.query_params['analysis']
    assert not app.exception and len(calls)==2
    assert m.task(rid)[2]['budget_cny']==1.3
    assert app.session_state['insight_scope']==rid
    published=read(store.root/rid/'published.json')
    data=read(published['insights']);assert data['opinion_metrics']['independent_opinion_sources']==2
    assert len(data['posts'])==2 and data['publication_scope']['project_id']==job['project_id']
    app.query_params.clear();app.query_params['view']='products';app.run()
    assert not app.exception and app.session_state['insight_scope']==published['insights']
