"""Independent worker: checkpointed paid chunks, local adaptation and run publications."""
from copy import deepcopy
import json
import os
import re
from pathlib import Path
from time import sleep,perf_counter
from experiments.extraction_v2.inputs import batch_record_is_active
from experiments.extraction_v2.run import api_key
from experiments.extraction_v2.fusion import ASPECT_VERSIONS, configure_extraction, messages_for, schema_for
from experiments.extraction_v2.validation import validate
from experiments.product_identity_kb.storage import digest,connection
from experiments.product_identity_kb.v03_adapter import file_sha,adapt
from experiments.product_identity_kb.identity_recognition import recognize,Budget
from .dataset import extraction_batches,extraction_request_config,extraction_signature,upper_tokens,price
from .store import read,dump,now,PROJECT
from .transport import Broker,BudgetStop,UncertainRequest,PauseRequested,RejectedRequest,NetworkCircuitOpen
from .aggregate import open_kb,load_item,aggregate,adapt_item


def update_active_preview(store,rid,folder):
    """Follow this run without replacing another run explicitly chosen by the user."""
    if read(folder/'config.json').get('run_profile') == 'formal':return
    active=store.root/'active_insights.json'
    if active.is_file() and read(active).get('run_id')!=rid:return
    latest=read(folder/'latest.json')
    dump(active,dict(run_id=rid,insights=latest['insights'],published=now(),preview=True))


class SnapshotUpdater:
    """Synchronous, local-only checkpoints between posts; never interrupts a request."""
    def __init__(self,store,rid,kb,cfg,clock=perf_counter):
        self.store,self.rid,self.kb,self.cfg,self.clock=store,rid,kb,cfg,clock
        self.folder=Path(store.run(rid)['manifest']).parent
        self.posts=cfg.get('snapshot_every_posts',5)
        self.seconds=cfg.get('snapshot_every_seconds',300)
        self.last_count=0;self.last_time=clock();self.retry_after=0
        latest=self.folder/'latest.json'
        if latest.is_file():
            from datetime import datetime
            report=read(read(latest)['report'])
            self.last_count=report['extraction']['posts']
            age=max(0,(datetime.fromisoformat(now())-datetime.fromisoformat(report['created'])).total_seconds())
            self.last_time-=age

    def maybe_update(self):
        tick=self.clock()
        count=sum(j['state']=='completed' for j in self.store.jobs(self.rid))
        if count<=self.last_count or tick<self.retry_after:return
        if count-self.last_count<self.posts and tick-self.last_time<self.seconds:return
        started=self.clock()
        try:
            aggregate(self.store,self.rid,self.kb,self.cfg)
            update_active_preview(self.store,self.rid,self.folder)
        except Exception as error:
            self.retry_after=self.clock()+60
            with self.store.db() as c:
                self.store.event(c,self.rid,'periodic_snapshot_failed',dict(error=safe_error(error),completed=count))
            return
        self.last_count=count;self.last_time=self.clock()
        with self.store.db() as c:
            self.store.event(c,self.rid,'periodic_snapshot_updated',dict(completed=count,elapsed_seconds=self.last_time-started))


def safe_error(error,key=None):
    code=type(error).__name__;message=str(error)
    if isinstance(error,ValueError) and re.fullmatch(r'[A-Za-z0-9_:.,+-]{1,200}',message) and (not key or key not in message):code+=':'+message
    status=getattr(error,'status_code',None)
    if type(status) is int:code+=':HTTP_'+str(status)
    return code


def preflight(store,rid):
    run=store.run(rid);cfg=json.loads(run['config']);m=read(run['manifest']);errors=[]
    if cfg.get('offline') or os.environ.get('MARKETLENS_V05_OFFLINE') == '1':
        paths = [store.root, run['manifest'], m['source'].get('database'), m['source'].get('archive'), m['source'].get('manifest'), m.get('seed_kb')]
        paths.extend(s['path'] for s in m.get('seed_sources', []))
        paths.extend(r['input_path'] for r in m['posts'])
        paths.extend(r['reuse']['path'] for r in m['posts'] if r.get('reuse'))
        if any(p and not Path(p).resolve().is_relative_to(PROJECT) for p in paths):
            raise ValueError('offline_manifest_path_outside_checkout')
    unsigned={k:v for k,v in m.items() if k!='fingerprint'}
    if digest(unsigned)!=m['fingerprint'] or digest(cfg)!=m['config_fingerprint']:errors.append('manifest_or_config_changed')
    frozen_data = 'archive' if 'archive' in m['source'] else 'database'
    for key in (frozen_data, 'manifest'):
        if key=='database' and m['source'].get('validation')=='selected_rows_v1':
            from .selected_input import verify_source
            if not verify_source(m['source']):errors.append('selected_source_rows_changed')
            continue
        if file_sha(m['source'][key])!=m['source'][key+'_sha256']:errors.append('frozen_source_'+key+'_changed')
    expected = extraction_request_config(cfg)
    actual = cfg['extraction']
    if actual['prompt_version'] in ASPECT_VERSIONS:
        snapshot = cfg.get('aspect_kb_snapshot')
        if snapshot and (not Path(snapshot).is_file() or file_sha(snapshot)!=cfg['aspect_kb_snapshot_sha256']):
            errors.append('aspect_kb_snapshot_changed')
            snapshot = None
        expected = configure_extraction(expected, cfg['search_category'], inject_aspects=cfg.get('inject_aspects', True),
            version=actual['prompt_version'], kb_path=snapshot, kb_version=actual['aspect_kb_version'])
    for key in ('model', 'params', 'prompt_version', 'prompt_sha256', 'aspect_kb', 'aspect_kb_sha256', 'aspect_kb_version'):
        if actual.get(key) != expected.get(key):
            errors.append('extraction_version_changed')
            break
    if digest(schema_for(expected)) != cfg['schema_sha256']:
        errors.append('extraction_schema_changed')
    if cfg.get('run_profile'):
        folder = Path(run['manifest']).parent
        try:
            if digest(read(folder/'schema.json')) != cfg['schema_sha256'] or read(folder/'config.json') != cfg:
                errors.append('run_snapshot_changed')
        except (OSError, ValueError):
            errors.append('run_snapshot_unreadable')
    if file_sha(PROJECT/'experiments/extraction_v2/validation.py')!=cfg['validator_sha256']:errors.append('validator_version_changed')
    if file_sha(PROJECT/'experiments/product_identity_kb/v03_adapter.py')!=cfg['adapter_sha256']:errors.append('adapter_version_changed')
    if not cfg.get('knowledge_code_sha256') or not cfg.get('identity_version'):errors.append('config_version_pins_missing_recreate_manifest')
    with store.db() as c:update=c.execute("SELECT payload FROM events WHERE run_id=? AND action='execution_code_update' ORDER BY id DESC LIMIT 1",(rid,)).fetchone()
    revision=json.loads(update[0]) if update else {}
    if revision.get('manifest_fingerprint')!=m['fingerprint']:revision={}
    for name,sha in revision.get('knowledge_code_sha256',cfg.get('knowledge_code_sha256',{})).items():
        if file_sha(PROJECT/name)!=sha:errors.append('knowledge_code_version_changed:'+name)
    for name,sha in revision.get('batch_code_sha256',cfg.get('batch_code_sha256',{})).items():
        if file_sha(PROJECT/name)!=sha:errors.append('batch_code_version_changed:'+name)
    from experiments.product_identity_kb import identity_recognition as ir
    if cfg.get('identity_version') and (file_sha(ir.PROMPT)!=cfg['identity_version']['prompt_sha256'] or digest(ir.SCHEMA)!=cfg['identity_version']['schema_sha256']):errors.append('identity_prompt_or_schema_changed')
    if m.get('seed_kb') and file_sha(m['seed_kb'])!=m['seed_kb_sha256']:errors.append('identity_seed_changed')
    for source in m.get('seed_sources',[]):
        if file_sha(source['path'])!=source['sha256']:errors.append('identity_seed_history_changed')
    if len({r['post_id'] for r in m['posts']})!=len(m['posts']):errors.append('duplicate_post_id')
    for r in m['posts']:
        if file_sha(r['input_path'])!=r['frozen_sha256']:errors.append('frozen_item_changed:'+r['post_id'])
        item=read(r['input_path'])
        if item['snapshot_id']!=r['snapshot_id'] or digest(item['input'])!=r['input_sha256']:errors.append('snapshot_or_input_changed:'+r['post_id'])
        if r.get('reuse') and file_sha(r['reuse']['path'])!=r['reuse']['sha256']:errors.append('cached_original_changed:'+r['post_id'])
    result=dict(ok=not errors,errors=errors,run_id=rid,posts=len(m['posts']),reuse=sum(bool(r.get('reuse')) for r in m['posts']),
        estimated_extraction_calls=sum(r['estimate']['batch_count'] for r in m['posts'] if not r.get('reuse')),
        estimated_extraction_cny=sum(r['estimate']['estimated_extraction_cny'] for r in m['posts']),
        identity_max_calls=cfg['identity_max_calls'] if cfg['secondary_identity'] else 0,budget_cny=cfg['budget_cny'],dry_run=cfg['dry_run'],
        config_fingerprint=m['config_fingerprint'],manifest_fingerprint=m['fingerprint'])
    dump(Path(run['manifest']).parent/'preflight.json',result)
    return result


def authorize_execution_update(store,rid,evidence):
    """Append execution revision; frozen inputs/config and monetary consent stay intact."""
    run=store.run(rid);cfg=json.loads(run['config']);m=read(run['manifest'])
    if run['owner'] or not evidence:raise ValueError('stopped_run_and_update_evidence_required')
    pins={group:{name:file_sha(PROJECT/name) for name in cfg.get(group,{})} for group in ('batch_code_sha256','knowledge_code_sha256')}
    pins['batch_code_sha256'].update({str(p.relative_to(PROJECT)).replace('\\','/'):file_sha(p) for p in Path(__file__).parent.glob('*.py')})
    payload=dict(manifest_fingerprint=m['fingerprint'],evidence=evidence,**pins)
    with store.db() as c:store.event(c,rid,'execution_code_update',payload)
    return preflight(store,rid)


def retry_token(store,rid,pid):
    with store.db() as c:
        rows=c.execute("SELECT payload FROM events WHERE run_id=? AND action='post_retry_authorized' ORDER BY id DESC",(rid,)).fetchall()
    return next((r['retry_token'] for row in rows if (r:=json.loads(row[0]))['post_id']==pid),None)


def _extract(store,rid,row,cfg,key,transport=None):
    item=read(row['input_path']);pid=row['post_id']
    if cfg['reuse'] and row.get('reuse'):return Path(row['reuse']['path']),'historical_compatible'
    signature=digest([item['dataset'],item['snapshot_id'],item['input'],extraction_signature(cfg)])
    token=retry_token(store,rid,pid)
    folder=store.root/'extraction_cache'/signature
    if (folder/'items.json').is_file():
        cached=load_item(folder/'items.json',pid,cfg['search_category'])
        if cached['input']!=item['input'] or cached['snapshot_id']!=item['snapshot_id']:raise ValueError('cache_content_conflict')
        return folder/'items.json','batch_cache'
    folder.mkdir(parents=True,exist_ok=True)
    dump(folder/'config.json',cfg['extraction']);dump(folder/'schema.json',schema_for(cfg['extraction']))
    packed,coverage=extraction_batches(item,cfg);responses=[]
    out_of_scope=[]
    merged=dict(schema_version=cfg['extraction']['prompt_version'],mentions=[],claims=[])
    for bi,batch in enumerate(packed):
        import hashlib
        filename='input_'+hashlib.sha256((pid+':'+str(bi)).encode()).hexdigest()[:16]+'.json'
        dump(folder/filename,batch)
        messages=messages_for(cfg['extraction'], batch)
        succeeded=False
        for attempt in range(cfg['max_retries']+1):
            scope=[signature,bi,attempt]+([token] if token else [])
            broker=Broker(store,rid,pid,cfg,scope,'extraction',key,transport)
            started=perf_counter()
            try:
                response=broker(dict(model_id=cfg['model']),key,'extraction',messages,cfg['extraction']['params'],None)
                choice=response.choices[0];raw=choice.message.content or ''
                saved=dict(batch_index=bi,raw=raw,complete=choice.finish_reason=='stop',
                    telemetry=dict(model=response.model,usage=response.usage.model_dump() if response.usage else None,elapsed_seconds=perf_counter()-started,calls=1))
                # Raw responses are already durable in calls; this also preserves parsing failures.
                dump(folder/f'response_{bi}_{attempt}_{token or "initial"}.json',saved)
                checked=validate(raw,batch,expected_version=cfg['extraction']['prompt_version'])
                if not saved['complete'] or checked['errors']:raise ValueError('invalid_or_truncated_model_response')
                decoded=json.loads(raw)
                responses.append(saved)
                for kind in ('mentions','claims'):
                    for index,record in enumerate(decoded[kind]):
                        if not batch_record_is_active(record,batch):
                            out_of_scope.append(dict(batch_index=bi,kind=kind,index=index,
                                                     source_id=record.get('source_id') if isinstance(record,dict) else None))
                            continue
                        if record not in merged[kind]:merged[kind].append(record)
                succeeded=True;break
            except (BudgetStop,UncertainRequest,PauseRequested):raise
            except Exception as error:
                retryable=isinstance(error,(RejectedRequest,json.JSONDecodeError)) or str(error)=='invalid_or_truncated_model_response' or getattr(error,'status_code',None)==429
                with store.db() as c:store.event(c,rid,'batch_attempt_failed',dict(post_id=pid,batch=bi,attempt=attempt,code=type(error).__name__,retryable=retryable))
                if not retryable or attempt==cfg['max_retries']:raise ValueError('extraction_failed:'+safe_error(error,key)) from None
                sleep(min(2**attempt,30))
        if not succeeded:raise ValueError('extraction_not_completed')
    if cfg.get('separate_post'):
        coverage['out_of_scope_outputs']=out_of_scope
    item.update(batches=packed,coverage=coverage,responses=responses,model_output=merged,validation=validate(merged,item['input']),
        telemetry=dict(calls=len(responses),batches=[r['telemetry'] for r in responses]))
    dump(folder/'items.json',[item])
    return folder/'items.json','new_extraction'


def _identity(store,rid,pid,kb,cfg,key,adapted,transport=None):
    if not cfg['secondary_identity']:return {}
    mids={m['mention_id'] for m in adapted['mentions'] if m['mention_id']}
    mids.update(t['mention_id'] for t in adapted['targets'] if t['mention_id'])
    routes={}
    for mid in sorted(mids):
        decision=kb.classify_mention(mid)
        # Candidate-only knowledge never becomes confirmed, but safe existing identity is reusable.
        if decision['classification'] in ('confirmed','tentative_group','unique_candidate'):
            routes[mid]=dict(route='local_kb',classification=decision['classification'],calls=0);continue
        with connection(kb.path) as c:m=dict(c.execute('SELECT * FROM mentions WHERE id=?',(mid,)).fetchone())
        q=json.loads(m['constraints_json']);metadata=q.get('candidate_metadata') or q.get('metadata') or {}
        context_rows=metadata.get('bounded_identity_context',[])
        context=dict(post_title=next((s['text'] for s in context_rows if s.get('source_type')=='title'),None),
            ancestors=[dict(source_id=s['source_id'],text=s['text']) for s in context_rows if s.get('role')=='ancestor'])
        token=retry_token(store,rid,pid)
        broker=Broker(store,rid,pid,cfg,[m['namespace'],mid]+([token] if token else []),'identity',key,transport)
        try:
            route=recognize(kb,mid,search_category=cfg['search_category'],context=context,
                budget=Budget(max_calls=1,max_tokens=200000,max_cny=10),key=key,allow_api=True,
                request=broker,request_preflight=broker.check,retry_token=token)
            routes[mid]=route
            with store.db() as c:unknown=c.execute("SELECT 1 FROM calls WHERE id=? AND state='started'",(getattr(broker,'last_request_id',None),)).fetchone()
            if unknown:raise UncertainRequest('identity_paid_request_outcome_unknown')
        except BudgetStop as error:
            if str(error)=='identity_call_limit_reached':
                routes[mid]=dict(route='deferred_identity_call_limit',calls=0)
                continue
            raise
        except (PauseRequested,UncertainRequest):raise
        except (ValueError,KeyError) as error:routes[mid]=dict(route='identity_unresolved',error=type(error).__name__)
    return routes


def execute(store,rid,*,transport=None,stop_after=None,owner_token=None,concurrency=1,max_posts=None,key_override=None):
    token=owner_token or store.acquire(rid);status='failed';error_code=None
    try:
        check=preflight(store,rid)
        if not check['ok']:raise ValueError('preflight_failed:'+','.join(check['errors']))
        run=store.run(rid);cfg=json.loads(run['config']);manifest=read(run['manifest']);folder=Path(run['manifest']).parent
        if cfg['dry_run']:
            dump(folder/'dry_run.json',dict(check,api_calls=0,executed_posts=0,planned_posts=len(manifest['posts'])));status='dry_run';return
        with store.db() as c:approval=c.execute('SELECT 1 FROM approvals WHERE run_id=?',(rid,)).fetchone()
        # No credentials required to complete a reuse-only run with second pass disabled.
        needs_paid=any(not r.get('reuse') for r in manifest['posts']) or cfg['secondary_identity']
        offline = cfg.get('offline') or os.environ.get('MARKETLENS_V05_OFFLINE') == '1'
        if needs_paid and transport is None and offline:
            raise BudgetStop('offline_external_transport_disabled')
        session_mode=cfg.get('credential_mode')=='session'
        if needs_paid and not approval and not session_mode:raise BudgetStop('budget_not_authorized')
        key=(key_override or 'offline-no-api') if session_mode or offline else (key_override or api_key(cfg.get('env_file'))) if needs_paid else 'offline-no-api'
        kb=open_kb(folder,manifest,cfg);lookup={r['post_id']:r for r in manifest['posts']}
        if concurrency not in (1,2) or (max_posts is not None and (type(max_posts) is not int or max_posts<1)):raise ValueError('invalid_parallel_limits')
        snapshots=SnapshotUpdater(store,rid,kb,cfg)
        if concurrency==2:
            from .parallel import run_posts
            status,error_code=run_posts(store,rid,kb,cfg,key,lookup,folder,snapshots,transport,stop_after,max_posts)
        else:
            attempted = 0
            for job in store.jobs(rid):
                snapshots.maybe_update()
                if job['state'] in ('completed','skipped','failed','failed_uncertain'):continue
                with store.db() as c:unknown=c.execute("SELECT 1 FROM calls WHERE run_id=? AND post_id=? AND state='started'",(rid,job['post_id'])).fetchone()
                if unknown and not retry_token(store,rid,job['post_id']):
                    with store.db() as c:
                        c.execute("UPDATE jobs SET state='failed_uncertain',error='paid_request_outcome_unknown_manual_reconciliation_required' WHERE run_id=? AND post_id=?",(rid,job['post_id']))
                        store.event(c,rid,'post_held_uncertain',dict(post_id=job['post_id']))
                    continue
                if stop_after is not None and store.counts(rid)['states'].get('completed',0)>=stop_after:
                    status='checkpoint_ready';break
                if max_posts is not None and attempted >= max_posts:
                    status='checkpoint_ready';break
                if store.run(rid)['pause']:status='paused';break
                pid=job['post_id']
                attempted += 1
                with store.db() as c:c.execute("UPDATE jobs SET state='running',attempts=attempts+1,error=NULL WHERE run_id=? AND post_id=?",(rid,pid))
                try:
                    path,route=_extract(store,rid,lookup[pid],cfg,key,transport)
                    item=load_item(path,pid,cfg['search_category'],formal=cfg.get('run_profile')=='formal');a=adapt_item(kb,item)
                    routes=_identity(store,rid,pid,kb,cfg,key,a,transport)
                    dump(folder/'identity_routes'/(pid+'.json'),routes)
                    with store.db() as c:
                        c.execute("UPDATE jobs SET state='completed',result=?,error=NULL WHERE run_id=? AND post_id=?",(str(path),rid,pid))
                        store.event(c,rid,'post_completed',dict(post_id=pid,extraction_route=route))
                except NetworkCircuitOpen as error:
                    with store.db() as c:
                        c.execute("UPDATE jobs SET state='failed_uncertain',error=? WHERE run_id=? AND post_id=?",(str(error),rid,pid))
                        c.execute('UPDATE runs SET pause=1 WHERE id=?',(rid,))
                        store.event(c,rid,'network_circuit_opened',dict(post_id=pid,reason=str(error)))
                    status='paused';error_code=str(error);break
                except UncertainRequest as error:
                    with store.db() as c:
                        c.execute("UPDATE jobs SET state='failed_uncertain',error=? WHERE run_id=? AND post_id=?",(str(error),rid,pid))
                        store.event(c,rid,'post_held_uncertain',dict(post_id=pid,error=str(error)))
                    continue
                except (BudgetStop,PauseRequested) as error:
                    with store.db() as c:c.execute("UPDATE jobs SET state='retryable',error=? WHERE run_id=? AND post_id=?",(str(error),rid,pid))
                    status='needs_reconciliation' if isinstance(error,UncertainRequest) else 'budget_paused' if isinstance(error,BudgetStop) else 'paused'
                    error_code=str(error);break
                except Exception as error:
                    with store.db() as c:
                        c.execute("UPDATE jobs SET state='failed',error=? WHERE run_id=? AND post_id=?",(safe_error(error,key),rid,pid))
                        store.event(c,rid,'post_failed',dict(post_id=pid,error=safe_error(error,key)))
            else:status='completed' if all(j['state']=='completed' for j in store.jobs(rid)) else 'completed_with_failures'
        report=aggregate(store,rid,kb,cfg)
        update_active_preview(store,rid,folder)
        dump(folder/'execution_summary.json',dict(status=status,error=error_code,report=report))
    except (BudgetStop,UncertainRequest,PauseRequested) as error:
        status='budget_paused' if isinstance(error,BudgetStop) else 'needs_reconciliation' if isinstance(error,UncertainRequest) else 'paused';error_code=str(error)
    except Exception as error:
        error_code=str(error) if isinstance(error,ValueError) and len(str(error))<400 else type(error).__name__
        raise
    finally:
        if owner_token:
            with store.db() as c:c.execute('UPDATE runs SET status=?,error=?,updated=? WHERE id=? AND owner=?',(status,error_code,now(),rid,token))
        else:store.release(rid,token,status,error_code)


def checkpoint_gate(store,rid):
    run=store.run(rid);folder=Path(run['manifest']).parent;cfg=json.loads(run['config']);jobs=store.jobs(rid)
    failed=sum(j['state'] in ('failed','failed_uncertain') for j in jobs);done=sum(j['state']=='completed' for j in jobs)
    reasons=[]
    if not done:reasons.append('no_completed_posts')
    # Individual failed posts are reportable outcomes, not a batch stop signal.
    with store.db() as c:
        unheld=c.execute("SELECT 1 FROM calls c JOIN jobs j ON j.run_id=c.run_id AND j.post_id=c.post_id WHERE c.run_id=? AND c.state='started' AND j.state NOT IN ('failed_uncertain','completed')",(rid,)).fetchone()
    if unheld:reasons.append('unisolated_paid_request')
    latest=read(folder/'latest.json');report=read(latest['report']);metrics=report['extraction']
    if metrics['raw_claims']>=10 and metrics['validator'].get('invalid',0)/metrics['raw_claims']>0.8:reasons.append('validator_rejection_rate_above_80_percent')
    identity_calls=report['execution']['calls_by_stage']['identity']
    if identity_calls>=3 and report['execution'].get('identity_model_errors',0)/identity_calls>0.5:reasons.append('secondary_identity_error_rate_above_50_percent')
    with connection(folder/'experiment.db') as c:
        if list(c.execute('PRAGMA foreign_key_check')):reasons.append('kb_foreign_key_errors')
    if not preflight(store,rid)['ok']:reasons.append('source_or_version_integrity_failed')
    result=dict(passed=not reasons,reasons=reasons,completed=done,failed=failed,created=now())
    dump(folder/f'checkpoint_{done}.json',result)
    with store.db() as c:store.event(c,rid,'checkpoint_gate',result)
    return result


def campaign(store,rid,*,transport=None,concurrency=1):
    """One frozen full manifest and budget: checkpoints, then all remaining jobs."""
    token=store.acquire(rid);status='failed'
    try:
        cfg=json.loads(store.run(rid)['config']);total=len(store.jobs(rid))
        for stop in sorted({n for n in cfg['checkpoints'] if 0<n<total})+[None]:
            if stop is not None and store.counts(rid)['states'].get('completed',0)>=stop:continue
            execute(store,rid,transport=transport,stop_after=stop,owner_token=token,concurrency=concurrency)
            status=store.run(rid)['status']
            if status not in ('checkpoint_ready','completed','completed_with_failures'):return
            gate=checkpoint_gate(store,rid)
            if not gate['passed']:status='checkpoint_blocked';return
        if status in ('completed','completed_with_failures'):publish(store,rid)
    finally:store.release(rid,token,status,store.run(rid)['error'])


def publish(store,rid):
    run=store.run(rid);folder=Path(run['manifest']).parent
    if run['status'] not in ('completed','completed_with_failures'):raise ValueError('publish_requires_finished_checkpoint')
    latest=read(folder/'latest.json');report=read(latest['report'])
    if not report['extraction']['posts']:raise ValueError('empty_publication')
    publication=folder/'published.json'
    with store.db() as c:
        if publication.is_file() and read(publication)==latest:return latest
        # One active scope and one stable pointer per run. Neither combines projects.
        dump(store.root/'active_insights.json',dict(run_id=rid,insights=latest['insights'],published=now(),preview=False))
        dump(publication,latest)
        store.event(c,rid,'published',dict(insights=latest['insights']))
    return latest
