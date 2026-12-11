"""Stage A small-sample persistence and offline execution protocol.

No SDK import or network entry point. Real execution stays disabled until Stage
B acceptance. Each request start/result is durable; absent results are uncertain,
never silently retried. Status is derived from append-only attempts/results.
"""
from datetime import datetime, timezone
from contextlib import contextmanager
import os
import threading
import json
from pathlib import Path
import re
from time import perf_counter

from . import storage
from .response_adapter import validate_response,validation_policy,validate_model_response
from .samples import validate_package, post_from_dict, model_input,MIN_POSTS,MAX_POSTS
from .service import AIConfigService, _context, canonical, digest

_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


@contextmanager
def run_lock(path, ident):
    """Nonblocking thread + OS lock. A dead process releases its lock naturally."""
    name=str(Path(path).resolve())+f'.run-{ident}.lock'
    with _LOCKS_GUARD:
        lock=_LOCKS.setdefault(name,threading.Lock())
    require(lock.acquire(blocking=False),'ai_run_busy')
    handle=None;locked=False
    try:
        handle=open(name,'a+b')
        if handle.tell()==0:handle.write(b'0');handle.flush()
        handle.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            raise ValueError('ai_run_busy') from None
        locked=True
        yield
    finally:
        if handle is not None:
            if locked:
                handle.seek(0)
                if os.name=='nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(),fcntl.LOCK_UN)
            handle.close()
        lock.release()


def execution_preview(run,post_ids):
    from . import provider
    require(MIN_POSTS<=len(run['posts'])<=MAX_POSTS,'small_sample_required')
    require(type(post_ids) is list and 1<=len(post_ids)<=MAX_POSTS and
            all(type(i) is int for i in post_ids) and len(set(post_ids))==len(post_ids),'run_selection_invalid')
    by_id={p['post_id']:p for p in run['posts']}
    require(set(post_ids)<=set(by_id),'run_selection_invalid')
    requests=[dict(post_id=i,input_sha256=by_id[i]['input_sha256'],
                   **(run['frozen_requests'][str(i)] if run.get('frozen_requests') is not None else
                      provider.annotation_request(run['config'],by_id[i]['post']))) for i in post_ids]
    binding=dict(run_id=run['run_id'],config_sha256=run['config_sha256'],dataset=run['dataset'],requests=requests,
                 attempt_anchor=[dict(post_id=i,status=by_id[i]['status'],
                     attempts=[a['attempt_id'] for a in by_id[i]['attempts']]) for i in post_ids])
    return dict(sha256=digest(canonical(binding)),requests=requests,
                request_count=sum(len(q['steps']) if 'steps' in q else 1 for q in requests))


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def require(ok, code):
    if not ok:
        raise ValueError(code)


class AIRunService:
    def extraction(self):
        """Stage B uses the same AI file/locking, with an isolated contract."""
        from .insights import InsightsService
        return InsightsService(self.path)

    def __init__(self, path):
        self.path = Path(path).resolve()
        storage.validate_structure(path)
        with storage.transaction(path) as c:
            require(c.execute('PRAGMA user_version').fetchone()[0] in (2,3), 'ai_run_upgrade_required')

    def import_sample(self, context, package, *, reviewed=False):
        require(reviewed is True, 'sample_manual_privacy_review_required')
        validate_package(package)
        context_hash = digest(_context(context))
        with storage.transaction(self.path, True) as c:
            old = c.execute('SELECT sample_id FROM ai_samples WHERE context_sha256=? AND package_sha256=?',
                            (context_hash, package['sha256'])).fetchone()
            if old:
                return old[0]
            return c.execute('INSERT INTO ai_samples(context_sha256,package_sha256,package_json,reviewed_at) VALUES(?,?,?,?)',
                             (context_hash, package['sha256'], canonical(package), now())).lastrowid

    def samples(self, context):
        with storage.transaction(self.path) as c:
            rows = c.execute('SELECT * FROM ai_samples WHERE context_sha256=? ORDER BY sample_id', (digest(_context(context)),))
            return [dict(r) for r in rows]

    def create_run(self, context, sample_id, config_id, *, request_id,research_scope=None):
        require(isinstance(request_id, str) and re.fullmatch('[A-Za-z0-9_-]{16,100}', request_id), 'ai_request_invalid')
        config = AIConfigService(self.path).get(config_id, context)
        from .research_scope import GENERIC_PROMPT_REVISION
        require(not config['prompt'].startswith(GENERIC_PROMPT_REVISION+'\n') or research_scope is not None,
                'research_scope_required')
        with storage.transaction(self.path, True) as c:
            sample = c.execute('SELECT * FROM ai_samples WHERE sample_id=? AND context_sha256=?',
                               (sample_id, digest(_context(context)))).fetchone()
            require(sample is not None, 'sample_not_found')
            package = validate_package(json.loads(sample['package_json']))
            require(package['sha256'] == sample['package_sha256'], 'sample_hash_invalid')
            scope_raw=None
            if research_scope is not None:
                from . import research_scope as scopes
                scopes.validate(research_scope)
                d=package['payload']['dataset']
                require((research_scope['source_project_id'],research_scope['dataset_id'],research_scope['manifest_sha256'])==
                        (d['project_id'],d['dataset_id'],d['manifest_sha256']),'research_scope_source_mismatch')
                require(c.execute('PRAGMA user_version').fetchone()[0]==3,'ai_scope_upgrade_required')
                scope_raw=canonical(research_scope)
            old = c.execute('SELECT * FROM ai_runs WHERE create_request_id=?', (request_id,)).fetchone()
            if old:
                require(old['sample_id'] == sample_id and old['config_version_id'] == config_id and
                        old['context_sha256'] == config['context_sha256'], 'ai_request_conflict')
                if c.execute('PRAGMA user_version').fetchone()[0]==3:
                    stored=c.execute('SELECT scope_json FROM ai_run_scopes WHERE run_id=?',(old['run_id'],)).fetchone()
                    require((stored[0] if stored else None)==scope_raw,'ai_request_conflict')
                return old['run_id']
            ident = c.execute('INSERT INTO ai_runs(context_sha256,sample_id,config_version_id,config_sha256,created_at,create_request_id) VALUES(?,?,?,?,?,?)',
                              (config['context_sha256'], sample_id, config_id, config['content_sha256'], now(), request_id)).lastrowid
            for sequence, entry in enumerate(package['payload']['posts'], 1):
                p = entry['post']
                c.execute('INSERT INTO ai_run_posts VALUES(?,?,?,?,?,?)',
                          (ident, p['post_id'], sequence, p['snapshot_id'], entry['input_sha256'], canonical(p)))
            if scope_raw is not None:
                from . import provider
                requests=[dict(post_id=e['post']['post_id'],input_sha256=e['input_sha256'],
                    **provider.annotation_request(config,post_from_dict(e['post']),research_scope=research_scope))
                    for e in package['payload']['posts']]
                from . import body_decisions
                # Hashes use canonical(), while new wire requests preserve the
                # explicit decision-first property order through SQLite reloads.
                rendered=(json.dumps(requests,ensure_ascii=False,separators=(',',':'),allow_nan=False)
                          if body_decisions.protocol(config) in (body_decisions.VERSION4,body_decisions.VERSION5) else canonical(requests))
                c.execute('INSERT INTO ai_run_scopes VALUES(?,?,?,?,?)',
                          (ident,scope_raw,digest(scope_raw),rendered,digest(rendered)))
            return ident

    def _run(self, c, context, ident):
        row = c.execute('SELECT * FROM ai_runs WHERE run_id=? AND context_sha256=?',
                        (ident, digest(_context(context)))).fetchone()
        require(row is not None, 'ai_run_not_found')
        return dict(row)

    def detail(self, context, ident):
        with storage.transaction(self.path) as c:
            run = self._run(c, context, ident)
            scope_record=(c.execute('SELECT * FROM ai_run_scopes WHERE run_id=?',(ident,)).fetchone()
                          if c.execute('PRAGMA user_version').fetchone()[0]==3 else None)
            sample = dict(c.execute('SELECT * FROM ai_samples WHERE sample_id=?', (run['sample_id'],)).fetchone())
            package = validate_package(json.loads(sample['package_json']))
            require(sample['package_sha256'] == package['sha256'], 'sample_hash_invalid')
            expected = {e['post']['post_id']: e for e in package['payload']['posts']}
            posts = [dict(r) for r in c.execute('SELECT * FROM ai_run_posts WHERE run_id=? ORDER BY sequence_no', (ident,))]
            require([p['post_id'] for p in posts] == [e['post']['post_id'] for e in package['payload']['posts']], 'run_members_invalid')
            for p in posts:
                post = post_from_dict(json.loads(p['post_json']))
                require(p['input_sha256'] == digest(canonical(model_input(post))) == expected[p['post_id']]['input_sha256']
                        and p['post_json'] == canonical(expected[p['post_id']]['post']) and p['snapshot_id'] == post.snapshot_id,
                        'run_input_hash_invalid')
                p['post'] = post
                attempts = [dict(r) for r in c.execute('SELECT a.*,r.status,r.raw_output,r.prediction_json,r.validation_json,r.telemetry_json,r.error_code,r.completed_at '
                    'FROM ai_attempts a LEFT JOIN ai_attempt_results r ON r.attempt_id=a.attempt_id '
                    'WHERE a.run_id=? AND a.post_id=? ORDER BY a.attempt_id', (ident, p['post_id']))]
                p['attempts'] = attempts
                latest = attempts[-1] if attempts else None
                p['status'] = ('uncertain' if latest['status'] is None else latest['status']) if latest else 'pending'
                p['result'] = latest
        config = AIConfigService(self.path).get(run['config_version_id'], context)
        require(config['content_sha256'] == run['config_sha256'], 'ai_config_hash_invalid')
        run.update(research_scope=None,scope_sha256=None,rendered_prompt_sha256=None,frozen_requests=None)
        if scope_record is not None:
            from . import research_scope as scopes
            scope=scopes.validate(json.loads(scope_record['scope_json']))
            require(digest(scope_record['scope_json'])==scope_record['scope_sha256'] and
                    digest(scope_record['requests_json'])==scope_record['rendered_prompt_sha256'],'research_scope_hash_invalid')
            d=package['payload']['dataset']
            require((scope['source_project_id'],scope['dataset_id'],scope['manifest_sha256'])==
                    (d['project_id'],d['dataset_id'],d['manifest_sha256']),'research_scope_source_mismatch')
            requests=json.loads(scope_record['requests_json'])
            require([q['post_id'] for q in requests]==[p['post_id'] for p in posts],'run_members_invalid')
            from .provider import isolated
            fields={'post_id','input_sha256','profile','steps'} if isolated(config) else {'post_id','input_sha256','messages','params'}
            require(all(q['input_sha256']==p['input_sha256'] and set(q)==fields for q,p in zip(requests,posts)),
                    'run_input_hash_invalid')
            run.update(research_scope=scope,scope_sha256=scope_record['scope_sha256'],
                rendered_prompt_sha256=scope_record['rendered_prompt_sha256'],
                frozen_requests={str(q['post_id']):{k:v for k,v in q.items() if k not in ('post_id','input_sha256')} for q in requests})
        statuses = [p['status'] for p in posts]
        run.update(config=config, dataset=package['payload']['dataset'], posts=posts,
                   status='uncertain' if 'uncertain' in statuses else 'pending' if 'pending' in statuses else 'completed_with_errors' if 'failed' in statuses else 'completed')
        return run

    def list_runs(self, context):
        with storage.transaction(self.path) as c:
            ids = [r[0] for r in c.execute('SELECT run_id FROM ai_runs WHERE context_sha256=? ORDER BY run_id DESC', (digest(_context(context)),))]
        return [self.detail(context, ident) for ident in ids]

    def _claim(self, context, run_id, post_id):
        with storage.transaction(self.path, True) as c:
            self._run(c, context, run_id)
            return c.execute('INSERT INTO ai_attempts(run_id,post_id,started_at) VALUES(?,?,?)',
                             (run_id, post_id, now())).lastrowid

    def _finish(self, attempt_id, raw, post, *, elapsed=0.0, error=None, policy=None,config=None):
        validation = validate_model_response(raw,post,config) if config is not None else validate_response(raw, post, policy=policy)
        ok = error is None and validation['valid']
        # Stage A accepts no API key and no SDK object; all telemetry is offline.
        telemetry = dict(execution='synthetic_mock', elapsed_seconds=elapsed, usage=None,
                         finish_reason='stop' if error is None else None)
        with storage.transaction(self.path, True) as c:
            c.execute('INSERT INTO ai_attempt_results VALUES(?,?,?,?,?,?,?,?)',
                      (attempt_id, 'succeeded' if ok else 'failed', raw,
                       canonical(validation['items']) if validation['items'] is not None else None,
                       canonical(validation), canonical(telemetry), error or (None if ok else
                           'ai_policy_validation_failed' if validation.get('policy_errors') else 'schema_validation_failed'), now()))

    def resolve_uncertain(self, context, run_id, *, confirm_no_active_request=False):
        """Explicit operator acknowledgement; records uncertainty, no model call."""
        require(confirm_no_active_request is True, 'uncertain_confirmation_required')
        with run_lock(self.path,run_id):
            self._resolve_uncertain(context,run_id)

    def _resolve_uncertain(self,context,run_id):
        with storage.transaction(self.path, True) as c:
            self._run(c, context, run_id)
            for r in c.execute('SELECT a.attempt_id FROM ai_attempts a LEFT JOIN ai_attempt_results r ON a.attempt_id=r.attempt_id '
                               'WHERE a.run_id=? AND r.attempt_id IS NULL', (run_id,)).fetchall():
                c.execute('INSERT INTO ai_attempt_results VALUES(?,?,?,?,?,?,?,?)',
                          (r[0], 'failed', None, None, canonical({'valid':False,'errors':[{'code':'request_outcome_unknown'}]}),
                           canonical({'execution':'operator_acknowledgement'}), 'request_outcome_unknown', now()))

    def execute(self,context,ident,api_key,post_ids,*,consent_sha256,
                external_confirmed=False,retry_failed=False,progress=None,client_factory=None):
        """Explicit bounded synchronous batch; durable before/after every request.

        No Streamlit calls until each result commits. Lost requests remain as
        unresolved attempts. API failures stop the batch; never implicitly retry.
        """
        from . import provider
        require(external_confirmed is True,'external_consent_required')
        require(isinstance(api_key,str) and bool(api_key.strip()),'api_key_missing')
        with run_lock(self.path,ident):
            run=self.detail(context,ident)
            require(run['status']!='uncertain','ai_attempt_uncertain')
            preview=execution_preview(run,post_ids)
            require(preview['sha256']==consent_sha256,'run_consent_changed')
            require(api_key.strip() not in canonical(preview),'credential_in_input')
            by_id={p['post_id']:p for p in run['posts']}
            queue=[by_id[i] for i in post_ids if by_id[i]['status']=='pending' or
                   (by_id[i]['status']=='failed' and retry_failed is True)]
            for index,p in enumerate(queue,1):
                if provider.isolated(run['config']):
                    api_ok=self._execute_isolated(context,run,p,api_key,client_factory)
                    if progress:progress(index,len(queue))
                    if not api_ok:break
                    continue
                attempt=self._claim(context,ident,p['post_id'])
                snapshot=run['frozen_requests'][str(p['post_id'])] if run.get('frozen_requests') is not None else None
                result=provider.run_annotation(run['config'],api_key,p['post'],client_factory=client_factory,request_snapshot=snapshot)
                raw=result['raw_response']
                validation=validate_model_response(raw,p['post'],run['config'])
                ok=bool(result['api_ok'] and result['output_complete'] and result['error_code'] is None and validation['valid'])
                telemetry=dict(execution='qwen_text',elapsed_seconds=result['elapsed_seconds'],usage=result['usage'],
                    finish_reason=result['finish_reason'],request_params=result['request_params'],
                    consent_sha256=consent_sha256,input_sha256=p['input_sha256'],
                    config_sha256=run['config_sha256'],output_complete=result['output_complete'],
                    scope_sha256=run.get('scope_sha256'),rendered_prompt_sha256=run.get('rendered_prompt_sha256'),
                    request_outcome_may_be_unknown=not result['api_ok'])
                with storage.transaction(self.path,True) as c:
                    c.execute('INSERT INTO ai_attempt_results VALUES(?,?,?,?,?,?,?,?)',
                        (attempt,'succeeded' if ok else 'failed',raw,
                         canonical(validation['items']) if validation['items'] is not None else None,
                         canonical(validation),canonical(telemetry),
                         None if ok else result['error_code'] or 'schema_validation_failed',now()))
                if progress:progress(index,len(queue))
                if not result['api_ok']:break
        return self.detail(context,ident)

    def _execute_isolated(self,context,run,p,api_key,client_factory):
        """Checkpoint each actual call in existing append-only Attempt tables.

        Intermediate valid steps use steps_pending (not a valid Prediction).
        The final row stores the explicitly assembled wire JSON plus its own
        unmodified model response in telemetry. Previous step raws stay intact.
        """
        from . import provider
        from .response_adapter import validate_item_response
        bundle=run['frozen_requests'][str(p['post_id'])]
        require(bundle==provider.annotation_request(run['config'],p['post'],research_scope=run['research_scope']),
                'isolated_request_incompatible')
        by_kind={q['kind']:q for q in bundle['steps']};completed={}
        for attempt in p['attempts']:
            if not attempt['telemetry_json']:continue
            meta=json.loads(attempt['telemetry_json']);kind=meta.get('step_kind')
            if (meta.get('execution')!=provider.ISOLATED_PROFILE or kind not in by_kind or not meta.get('step_valid') or
                meta.get('input_sha256')!=p['input_sha256'] or meta.get('config_sha256')!=run['config_sha256'] or
                meta.get('step_request_sha256')!=digest(canonical(by_kind[kind]))):continue
            raw=meta.get('step_raw_output')
            checked=validate_item_response(raw,p['post'],run['config'],kind)
            require(checked['valid'],'isolated_checkpoint_invalid')
            completed[kind]=checked['items'][kind]
        for step in bundle['steps']:
            kind=step['kind']
            if kind in completed:continue
            attempt=self._claim(context,run['run_id'],p['post_id'])
            result=provider.run_item(run['config'],api_key,p['post'],step,client_factory=client_factory)
            raw=result['raw_response'];checked=validate_item_response(raw,p['post'],run['config'],kind)
            ok=bool(result['api_ok'] and result['output_complete'] and result['error_code'] is None and checked['valid'])
            if ok:completed[kind]=checked['items'][kind]
            final=ok and set(completed)==set(provider.ITEM_KINDS)
            wire=canonical(completed) if final else raw
            validation=validate_model_response(wire,p['post'],run['config']) if final else dict(
                valid=False,json_parsed=checked['json_parsed'],items_complete=False,items=None,
                errors=checked['errors'] if not ok else [dict(path=kind,code='steps_pending')])
            succeeded=final and validation['valid']
            telemetry=dict(execution=provider.ISOLATED_PROFILE,step_kind=kind,step_valid=ok,step_raw_output=raw,
                step_request_sha256=digest(canonical(step)),input_sha256=p['input_sha256'],config_sha256=run['config_sha256'],
                elapsed_seconds=result['elapsed_seconds'],usage=result['usage'],finish_reason=result['finish_reason'],
                output_complete=result['output_complete'],request_params=result['request_params'],
                assembled=final,completed_steps=list(completed),scope_sha256=run['scope_sha256'],
                rendered_prompt_sha256=run['rendered_prompt_sha256'],request_outcome_may_be_unknown=not result['api_ok'])
            if checked.get('normalizations'):telemetry['normalizations']=checked['normalizations']
            error=None if succeeded else 'steps_pending' if ok and not final else result['error_code'] or 'schema_validation_failed'
            with storage.transaction(self.path,True) as c:
                c.execute('INSERT INTO ai_attempt_results VALUES(?,?,?,?,?,?,?,?)',
                    (attempt,'succeeded' if succeeded else 'failed',wire,
                     canonical(validation['items']) if final and validation['items'] is not None else None,
                     canonical(validation),canonical(telemetry),error,now()))
            if not ok:return result['api_ok']
        return True

    def execute_synthetic(self, context, ident, mock, *, confirmed=False, retry_failed=False, progress=None):
        """Offline acceptance hook, not a real-data execution API. Serial, no retry."""
        require(confirmed is True, 'run_confirmation_required')
        run = self.detail(context, ident)
        require(all(p['post'].source_platform == 'synthetic' for p in run['posts']), 'real_execution_not_enabled')
        require(run['status'] != 'uncertain', 'ai_attempt_uncertain')
        for index, p in enumerate(run['posts'], 1):
            if p['status'] == 'succeeded' or (p['status'] == 'failed' and not retry_failed):
                continue
            attempt = self._claim(context, ident, p['post_id'])
            start = perf_counter()
            try:
                raw = mock(run['config'], model_input(p['post']))
                require(raw is None or isinstance(raw, str) and len(raw) <= 200000, 'response_too_large')
            except Exception:
                self._finish(attempt, None, p['post'], elapsed=perf_counter()-start, error='mock_request_failed',config=run['config'])
            else:
                self._finish(attempt, raw, p['post'], elapsed=perf_counter()-start,config=run['config'])
            if progress:
                progress(index, len(run['posts']))
        return self.detail(context, ident)


def quality(run):
    """Operational diagnostics, never accuracy or Gold evaluation."""
    total = len(run['posts']); succeeded = 0; parsed = 0; valid = 0; invalid_evidence = 0
    scores = {kind:{'0':0,'1':0,'2':0,'N/A':0,'unavailable':0} for kind in ('body','comments_section')}
    elapsed = 0.0
    usage_totals={k:0 for k in ('prompt_tokens','completion_tokens','total_tokens','reasoning_tokens')}
    usage_seen=set()
    for p in run['posts']:
        r = p['result']
        v = json.loads(r['validation_json']) if r and r['validation_json'] else {}
        succeeded += p['status'] == 'succeeded'; parsed += v.get('json_parsed') is True; valid += v.get('valid') is True
        invalid_evidence += sum(e.get('code') == 'invalid_frozen_evidence' for e in v.get('errors', []))
        for a in p['attempts']:
            if a['telemetry_json']:
                telemetry=json.loads(a['telemetry_json'])
                elapsed += telemetry.get('elapsed_seconds', 0)
                for k,usage_value in (telemetry.get('usage') or {}).items():
                    if k in usage_totals and type(usage_value) is int:
                        usage_totals[k]+=usage_value;usage_seen.add(k)
        for kind in scores:
            if p['status'] == 'succeeded':
                value = v['items'][kind]['labels']['answers'][('comments' if kind=='comments_section' else kind)+'_relevance_score']
                scores[kind]['N/A' if value is None else str(value)] += 1
            else:
                scores[kind]['unavailable'] += 1
    finished = sum(p['status'] in ('succeeded','failed') for p in run['posts'])
    return dict(total=total, completed=succeeded, completion_rate=succeeded/total,
                latest_finished_posts=finished, json_valid=parsed,
                json_valid_rate=parsed/finished if finished else None,
                schema_valid=valid, schema_valid_rate=valid/finished if finished else None,
                invalid_evidence_errors=invalid_evidence,
                scores=scores, elapsed_seconds=elapsed,
                token_usage={k:(v if k in usage_seen else None) for k,v in usage_totals.items()} if usage_seen else None,
                note='Operational telemetry only, not model accuracy; usage may be missing for interrupted calls.')
