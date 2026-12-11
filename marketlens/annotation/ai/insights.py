"""AI-first extraction runs and product views in an additive AI SQLite extension.

No human database writes. Raw extraction uses the existing five-array validator.
"""
from pathlib import Path
import json
import sqlite3
import unicodedata
import uuid

from . import storage,provider
from .service import canonical,digest
from .runs import run_lock,now
from .extraction import validate_extraction,source_index
from ..context_reader import read_contexts
from ..storage import parse

TABLES={
 'pi_metadata':'singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL CHECK(version=1)',
 'pi_runs':'id TEXT PRIMARY KEY, dataset TEXT NOT NULL, config TEXT NOT NULL, created TEXT NOT NULL',
 'pi_posts':'run TEXT NOT NULL REFERENCES pi_runs(id), post INTEGER NOT NULL, snapshot INTEGER NOT NULL, input TEXT NOT NULL, anchors TEXT NOT NULL, PRIMARY KEY(run,post)',
 'pi_attempts':'id INTEGER PRIMARY KEY, run TEXT NOT NULL, post INTEGER NOT NULL, started TEXT NOT NULL, FOREIGN KEY(run,post) REFERENCES pi_posts(run,post)',
 'pi_results':'attempt INTEGER PRIMARY KEY REFERENCES pi_attempts(id), raw TEXT, validation TEXT, telemetry TEXT NOT NULL, error TEXT',
 'pi_products':'id TEXT PRIMARY KEY, identity TEXT NOT NULL UNIQUE',
 'pi_events':'id INTEGER PRIMARY KEY, attempt INTEGER NOT NULL REFERENCES pi_attempts(id), path TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN (\'map\',\'review\')), value TEXT, created TEXT NOT NULL, actor TEXT NOT NULL',
}
DDL=tuple('CREATE TABLE '+name+'('+fields+')' for name,fields in TABLES.items())
DDL+=tuple(f"CREATE TRIGGER {name}_{op.lower()} BEFORE {op} ON {name} BEGIN SELECT RAISE(ABORT,'insights_append_only'); END" for name in TABLES for op in ('UPDATE','DELETE'))
DDL+=tuple(f"CREATE TRIGGER {name}_no_replace BEFORE INSERT ON {name} WHEN EXISTS(SELECT 1 FROM {name} WHERE {condition}) BEGIN SELECT RAISE(ABORT,'insights_append_only'); END" for name,condition in (
    ('pi_metadata','singleton=NEW.singleton'),('pi_runs','id=NEW.id'),('pi_posts','run=NEW.run AND post=NEW.post'),
    ('pi_attempts','id=NEW.id'),('pi_results','attempt=NEW.attempt'),('pi_products','id=NEW.id OR identity=NEW.identity'),('pi_events','id=NEW.id')))


def migrate(path,backup):
    """Explicit additive extension; retain base v3 and all historical rows."""
    path=Path(path).resolve();backup=Path(backup).resolve()
    storage.validate_structure(path)
    if storage.get_format(path)!=3:raise ValueError('insights_requires_ai_v3')
    if backup.exists() or backup==path:raise ValueError('backup_must_be_new')
    with storage.transaction(path) as c:
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='pi_metadata'").fetchone():raise ValueError('already_extended')
        if c.execute('SELECT 1 FROM ai_attempts a LEFT JOIN ai_attempt_results r USING(attempt_id) WHERE r.attempt_id IS NULL').fetchone():raise ValueError('ai_attempt_uncertain')
        fingerprint=storage._fingerprint(c)
        with backup.open('xb'):pass
        with sqlite3.connect(backup) as target:c.backup(target)
    storage.validate_structure(backup)
    if storage.logical_fingerprint(backup)!=fingerprint:raise ValueError('backup_verification_failed')
    with storage.transaction(path,True) as c:
        if storage._fingerprint(c)!=fingerprint:raise ValueError('migration_source_changed')
        for sql in DDL:c.execute(sql)
        c.execute('INSERT INTO pi_metadata VALUES(1,1)')
        storage._validate(c)
        if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('migration_integrity_failed')


def restore(backup,target):
    """Restore a verified snapshot to a NEW path, never replace a live file."""
    backup=Path(backup).resolve();target=Path(target).resolve()
    storage.validate_structure(backup)
    with target.open('xb'):pass
    with storage.transaction(backup) as source:
        with sqlite3.connect(target) as destination:source.backup(destination)
    storage.validate_structure(target)
    if storage.logical_fingerprint(target)!=storage.logical_fingerprint(backup):raise ValueError('restore_failed')


def frozen_items(database,dataset_id,post_ids,*,data_dir,manifest_dir,expected_manifest_sha256):
    contexts=read_contexts(database,dataset_id,post_ids,data_dir=data_dir,manifest_dir=manifest_dir,expected_manifest_sha256=expected_manifest_sha256)
    from dataclasses import asdict
    items=[]
    with sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro',uri=True) as c:
        for context in contexts:
            p=context.post
            ids=dict(c.execute('SELECT comment_id,source_comment_id FROM comments WHERE post_id=?',(p.post_id,)))
            external={s.observation_id:ids.get(s.comment_id) or 'observation:'+str(s.observation_id) for s in p.comments}
            original=dict(post=dict(id=p.source_post_id,title=p.title,body=p.body),comments=[dict(id=external[s.observation_id],parent_id=external.get(s.resolved_parent_observation_id),text=s.content) for s in p.comments])
            source_index(original)
            anchors=[dict(source_type=k,source_id=p.source_post_id,post_id=p.post_id,snapshot_id=p.snapshot_id,observation_id=None,parent_observation_id=None) for k in ('title','body')]
            anchors += [dict(source_type='comment',source_id=external[s.observation_id],post_id=p.post_id,snapshot_id=p.snapshot_id,observation_id=s.observation_id,comment_id=s.comment_id,parent_observation_id=s.resolved_parent_observation_id) for s in p.comments]
            items.append(dict(post_id=p.post_id,snapshot_id=p.snapshot_id,input=original,anchors=anchors))
    return asdict(contexts[0].dataset),items


def norm(s):return ' '.join(unicodedata.normalize('NFKC',s or '').casefold().split())
def identity(p):return {k:p.get(k) for k in ('brand','product_name','version','identity_level')}
def auto_key(p):
    if p.get('identity_level')!='specific' or not all(norm(p.get(k)) for k in ('brand','product_name','version')):return None
    return canonical({k:norm(v) for k,v in identity(p).items()})


class InsightsService:
    def __init__(self,path):
        self.path=Path(path).resolve();storage.validate_structure(self.path)
        with storage.transaction(self.path) as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='pi_metadata'").fetchone():raise ValueError('insights_migration_required')

    def create_run(self,dataset,items,prompt,model='qwen-flash',prompt_version='stage_b_extraction_v1'):
        if not items or not prompt.strip():raise ValueError('empty_batch_or_prompt')
        if len({p['post_id'] for p in items})!=len(items):raise ValueError('duplicate_posts')
        for p in items:
            texts,_=source_index(p['input']);anchors={(a['source_type'],a['source_id']) for a in p['anchors']}
            if len(anchors)!=len(p['anchors']) or set(texts)!=anchors or any(a['post_id']!=p['post_id'] or a['snapshot_id']!=p['snapshot_id'] for a in p['anchors']):raise ValueError('anchor_mismatch')
        from .extraction import VALIDATOR_VERSION
        config=dict(contract='stage_b_extraction_v1',validator_version=VALIDATOR_VERSION,identity_rules='exact_identity_v1',prompt=prompt,prompt_sha256=digest(prompt),prompt_version=prompt_version,model=model,params=dict(response_format=dict(type='json_object'),max_tokens=16384))
        rid=uuid.uuid4().hex
        with storage.transaction(self.path,True) as c:
            c.execute('INSERT INTO pi_runs VALUES(?,?,?,?)',(rid,canonical(dataset),canonical(config),now()))
            for p in items:c.execute('INSERT INTO pi_posts VALUES(?,?,?,?,?)',(rid,p['post_id'],p['snapshot_id'],canonical(p['input']),canonical(p['anchors'])))
        return rid

    def runs(self):
        with storage.transaction(self.path) as c:
            runs=[dict(r) for r in c.execute('SELECT * FROM pi_runs ORDER BY created DESC')]
            for run in runs:
                run['posts']=c.execute('SELECT count(*) FROM pi_posts WHERE run=?',(run['id'],)).fetchone()[0]
                attempts=[dict(r) for r in c.execute('SELECT a.id,r.attempt,r.error FROM pi_attempts a LEFT JOIN pi_results r ON r.attempt=a.id WHERE a.run=?',(run['id'],))]
                run['pending']=run['posts']-len(attempts)
                run['uncertain']=sum(r['attempt'] is None for r in attempts)
                run['failed']=sum(r['error'] is not None for r in attempts)
                run['completed']=sum(r['attempt'] is not None and r['error'] is None for r in attempts)
            return runs

    def catalog(self):
        with storage.transaction(self.path) as c:return [dict(global_id=r['id'],**parse(r['identity'])) for r in c.execute('SELECT * FROM pi_products')]

    def detail(self,run):
        """Saved input, frozen configuration and per-post durable status."""
        with storage.transaction(self.path) as c:
            row=c.execute('SELECT * FROM pi_runs WHERE id=?',(run,)).fetchone()
            if not row:raise ValueError('run_missing')
            result=dict(row);result['config']=parse(result['config']);result['dataset']=parse(result['dataset'])
            posts=[]
            for p in c.execute('SELECT * FROM pi_posts WHERE run=? ORDER BY rowid',(run,)):
                item=dict(p);item['input']=parse(item['input']);item['anchors']=parse(item['anchors'])
                attempt=c.execute('SELECT a.id,a.started,r.attempt,r.validation,r.telemetry,r.error FROM pi_attempts a LEFT JOIN pi_results r ON r.attempt=a.id WHERE a.run=? AND a.post=? ORDER BY a.id DESC LIMIT 1',(run,p['post'])).fetchone()
                item['attempt']=dict(attempt) if attempt else None
                item['status']='pending' if attempt is None else 'uncertain' if attempt['attempt'] is None else 'failed' if attempt['error'] else 'completed'
                if attempt and attempt['validation']:
                    validation=parse(attempt['validation'])
                    item['summary']=validation['summary'];item['coverage']=validation['coverage']
                posts.append(item)
            result['posts']=posts
        return result

    def execution_preview(self,run,*,max_calls=5,post_ids=None):
        if type(max_calls) is not int or not 1<=max_calls<=40:raise ValueError('request_cap_invalid')
        task=self.detail(run)
        if any(p['status']=='uncertain' for p in task['posts']):raise ValueError('uncertain_attempt')
        pending=[p for p in task['posts'] if p['status']=='pending']
        if post_ids is not None:
            if (type(post_ids) is not list or not post_ids or len(set(post_ids))!=len(post_ids)
                    or not all(type(p) is int for p in post_ids) or len(post_ids)>max_calls
                    or not set(post_ids)<={p['post'] for p in pending}):raise ValueError('post_selection_changed')
            by_id={p['post']:p for p in pending};selected=[by_id[p] for p in post_ids]
        else:selected=pending[:max_calls]
        if not selected:raise ValueError('no_pending_posts')
        config=task['config']
        if config.get('prompt_sha256')!=digest(config.get('prompt','')):raise ValueError('prompt_hash_mismatch')
        requests=[dict(post_id=p['post'],snapshot_id=p['snapshot'],anchors=p['anchors'],**provider.extraction_request(config,p['input'])) for p in selected]
        body=dict(run=run,dataset=task['dataset'],config=config,post_ids=[p['post'] for p in selected],requests=requests)
        return dict(body,sha256=digest(canonical(body)),request_count=len(selected))

    def fork_failed(self,run,*,acknowledged=False):
        """Explicit retry gets a NEW immutable Run, preserving failed attempts."""
        if acknowledged is not True:raise ValueError('retry_acknowledgement_required')
        with run_lock(self.path,'pi-'+run):
            task=self.detail(run)
            if any(p['status']=='uncertain' for p in task['posts']):raise ValueError('uncertain_attempt')
            posts=[p for p in task['posts'] if p['status']=='failed']
            if not posts:raise ValueError('no_failed_posts')
            config=dict(task['config'],retry_of=run);rid=uuid.uuid4().hex
            with storage.transaction(self.path,True) as c:
                c.execute('INSERT INTO pi_runs VALUES(?,?,?,?)',(rid,canonical(task['dataset']),canonical(config),now()))
                for p in posts:c.execute('INSERT INTO pi_posts VALUES(?,?,?,?,?)',(rid,p['post'],p['snapshot'],canonical(p['input']),canonical(p['anchors'])))
            return rid

    def resolve_uncertain(self,run,*,confirmed=False):
        if confirmed is not True:raise ValueError('interruption_acknowledgement_required')
        with run_lock(self.path,'pi-'+run):
            self.detail(run)
            with storage.transaction(self.path,True) as c:
                ids=[r[0] for r in c.execute('SELECT a.id FROM pi_attempts a LEFT JOIN pi_results r ON r.attempt=a.id WHERE a.run=? AND r.attempt IS NULL',(run,))]
                for ident in ids:c.execute('INSERT INTO pi_results VALUES(?,?,?,?,?)',(ident,None,None,canonical(dict(completed_at=now(),resolution='manual_no_active_request')),'interrupted_by_user'))
            return len(ids)

    def events(self):
        with storage.transaction(self.path) as c:return [dict(r) for r in c.execute('SELECT * FROM pi_events ORDER BY id DESC')]

    def process(self,run,responses=None,*,api_key=None,external_authorized=False,max_calls=5,post_ids=None,consent_sha256=None,progress=None):
        """Offline exact replay or explicitly authorized one-call-per-post batch."""
        with run_lock(self.path,'pi-'+run):
            with storage.transaction(self.path) as c:
                task=c.execute('SELECT * FROM pi_runs WHERE id=?',(run,)).fetchone()
                if not task:raise ValueError('run_missing')
                config=parse(task['config']);posts=[dict(r) for r in c.execute('SELECT * FROM pi_posts WHERE run=? ORDER BY rowid',(run,))]
                if c.execute('SELECT 1 FROM pi_attempts a LEFT JOIN pi_results r ON r.attempt=a.id WHERE a.run=? AND r.attempt IS NULL',(run,)).fetchone():raise ValueError('uncertain_attempt')
            if responses is None and not (external_authorized is True and isinstance(api_key,str) and api_key.strip()):raise ValueError('external_consent_required')
            if type(max_calls) is not int or not 1<=max_calls<=40:raise ValueError('request_cap_invalid')
            if post_ids is not None or consent_sha256 is not None:
                preview=self.execution_preview(run,max_calls=max_calls,post_ids=post_ids)
                if consent_sha256 is not None and preview['sha256']!=consent_sha256:raise ValueError('run_consent_changed')
                by_id={p['post']:p for p in posts};posts=[by_id[p] for p in preview['post_ids']]
            with storage.transaction(self.path) as c:
                attempted={r[0] for r in c.execute('SELECT post FROM pi_attempts WHERE run=?',(run,))}
            posts=[p for p in posts if p['post'] not in attempted]
            if responses is None:posts=posts[:max_calls]
            done=0;failed=0
            calls=0
            for p in posts:
                if responses is None and calls>=max_calls:break
                with storage.transaction(self.path,True) as c:
                    if c.execute('SELECT 1 FROM pi_attempts WHERE run=? AND post=?',(run,p['post'])).fetchone():continue
                    attempt=c.execute('INSERT INTO pi_attempts(run,post,started) VALUES(?,?,?)',(run,p['post'],now())).lastrowid
                raw=None;error=None;validation=None;telemetry={'execution':'offline_replay'}
                try:
                    if responses is not None:raw=responses[p['post']]
                    else:
                        calls+=1
                        telemetry={'execution':'qwen_extraction'}
                        response=provider.run_extraction(config,api_key,parse(p['input']))
                        raw=response['raw'];telemetry=response['telemetry']
                        error=response.get('error')
                    if not error:
                        output=parse(raw);validation=validate_extraction(output,parse(p['input']))
                except Exception as e:
                    error=type(e).__name__;telemetry['failure']=provider.failure_metadata(e)
                telemetry.update(completed_at=now(),input_sha256=digest(p['input']),raw_sha256=digest(raw) if isinstance(raw,str) else None)
                with storage.transaction(self.path,True) as c:
                    c.execute('INSERT INTO pi_results VALUES(?,?,?,?,?)',(attempt,raw,canonical(validation) if validation else None,canonical(telemetry),error))
                    if validation:
                        for candidate in validation['candidates']:
                            key=auto_key(candidate['record']) if candidate['kind']=='products' and candidate['status']=='needs_review' else None
                            if key:
                                existing=c.execute('SELECT id FROM pi_products WHERE identity=?',(key,)).fetchone()
                                gid=existing[0] if existing else uuid.uuid4().hex
                                if not existing:c.execute('INSERT INTO pi_products VALUES(?,?)',(gid,key))
                                c.execute('INSERT INTO pi_events(attempt,path,kind,value,created,actor) VALUES(?,?,?,?,?,?)',(attempt,candidate['path'],'map',gid,now(),'auto:exact_identity_v1'))
                done+=1;failed+=bool(error)
                if progress:progress(done,len(posts),p['post'],'failed' if error else 'completed')
                if error and responses is None:break
            return dict(processed=done,failed=failed,request_count=calls)

    def event(self,attempt,path,kind,value,actor='local_user'):
        if not actor.strip() or kind not in ('map','review'):raise ValueError('event_invalid')
        with storage.transaction(self.path,True) as c:
            row=c.execute('SELECT validation FROM pi_results WHERE attempt=?',(attempt,)).fetchone()
            if not row or not row[0]:raise ValueError('candidate_missing')
            item=next((x for x in parse(row[0])['candidates'] if x['path']==path),None)
            if not item:raise ValueError('candidate_missing')
            if kind=='review':
                if value not in ('verified','rejected','reset'):raise ValueError('review_invalid')
                if value=='verified' and item['status']!='needs_review':raise ValueError('invalid_cannot_verify')
            else:
                if item['kind']!='products' or item['status']!='needs_review':raise ValueError('entity_invalid')
                if value:
                    if item['record']['identity_level'] in ('brand_only','unknown'):raise ValueError('identity_unresolved')
                    target=c.execute('SELECT identity FROM pi_products WHERE id=?',(value,)).fetchone()
                    if not target:raise ValueError('global_product_missing')
                    target=parse(target[0]);local=item['record']
                    if local.get('version') and target.get('version') and norm(local['version'])!=target['version']:raise ValueError('version_conflict')
            c.execute('INSERT INTO pi_events(attempt,path,kind,value,created,actor) VALUES(?,?,?,?,?,?)',(attempt,path,kind,value,now(),actor))

    def register(self,attempt,path,actor='local_user'):
        if not actor.strip():raise ValueError('event_invalid')
        with storage.transaction(self.path,True) as c:
            data=parse(c.execute('SELECT validation FROM pi_results WHERE attempt=?',(attempt,)).fetchone()[0])
            item=next(x for x in data['candidates'] if x['path']==path)
            if item['kind']!='products' or item['status']!='needs_review' or item['record']['identity_level'] in ('unknown','brand_only'):raise ValueError('identity_unresolved')
            key=canonical({k:norm(v) for k,v in identity(item['record']).items()})
            old=c.execute('SELECT id FROM pi_products WHERE identity=?',(key,)).fetchone();gid=old[0] if old else uuid.uuid4().hex
            if not old:c.execute('INSERT INTO pi_products VALUES(?,?)',(gid,key))
        self.event(attempt,path,'map',gid,actor);return gid

    def view(self,mode='ai',dataset=None):
        if mode not in ('ai','verified'):raise ValueError('view_mode_invalid')
        with storage.transaction(self.path) as c:
            products={r['id']:parse(r['identity']) for r in c.execute('SELECT * FROM pi_products')}
            rows=[dict(r) for r in c.execute('SELECT a.id attempt,a.run,a.post,p.snapshot,p.input,p.anchors,t.dataset,r.validation FROM pi_attempts a JOIN pi_results r ON r.attempt=a.id JOIN pi_posts p ON p.run=a.run AND p.post=a.post JOIN pi_runs t ON t.id=a.run WHERE r.validation IS NOT NULL ORDER BY a.id DESC')]
            events={}
            for e in c.execute('SELECT * FROM pi_events ORDER BY id'):events[(e['attempt'],e['path'],e['kind'])]=e['value']
        seen=set();facts=[];quarantine=[];entities=[]
        for row in rows:
            if dataset and row['dataset']!=dataset:continue
            key=(row['dataset'],row['post'])
            if key in seen:continue
            seen.add(key)
            v=parse(row['validation']);maps={};rejected=set()
            for item in v['candidates']:
                if item['kind']!='products':continue
                review=events.get((row['attempt'],item['path'],'review'))
                gid=events.get((row['attempt'],item['path'],'map'))
                if review=='rejected' and isinstance(item['record'],dict):rejected.add(item['record'].get('product_id'))
                if gid and review!='rejected' and item['status']=='needs_review':maps[item['record']['product_id']]=gid
                entities.append(dict(attempt=row['attempt'],post=row['post'],dataset=row['dataset'],snapshot=row['snapshot'],path=item['path'],record=item['record'],status=item['status'],invalid_reasons=item['invalid_reasons'],global_id=gid,review=review))
            for item in v['rows']:
                r=item['record'];review=events.get((row['attempt'],item['path'],'review'))
                ids=([r.get('product_id')] if item['kind']=='opinions' else [r.get('subject_id'),r.get('object_id')] if item['kind']=='comparisons' else [r.get('from_product_id'),r.get('to_product_id')]) if isinstance(r,dict) else []
                gids=[maps.get(pid) for pid in ids]
                entry=dict(attempt=row['attempt'],run=row['run'],dataset=row['dataset'],post=row['post'],snapshot=row['snapshot'],path=item['path'],kind=item['kind'],record=r,status=item['status'],invalid_reasons=item['invalid_reasons'],matching_starts=item['matching_starts'],review=review,global_ids=gids,input=parse(row['input']),anchors=parse(row['anchors']))
                if item['kind'] in ('comparisons','switches') and len(gids)==2 and gids[0] and gids[0]==gids[1]:
                    entry['quarantine_reason']='global_self_relation';quarantine.append(entry);continue
                if item['status']!='needs_review' or review=='rejected' or any(pid in rejected for pid in ids) or not any(gids):
                    entry['quarantine_reason']='invalid_or_duplicate' if item['status']!='needs_review' else 'rejected' if review=='rejected' or any(pid in rejected for pid in ids) else 'unresolved_identity'
                    quarantine.append(entry);continue
                if (mode=='verified')!=(review=='verified'):continue
                facts.append(entry)
        summary=[]
        for gid,product in products.items():
            relevant=[r for r in facts if gid in r['global_ids']]
            mentions=[r for r in entities if r['global_id']==gid and r['status']=='needs_review' and r['review']!='rejected' and ((mode=='verified')==(r['review']=='verified'))]
            if not relevant and not mentions:continue
            summary.append(dict(global_id=gid,**product,post_count=len({(r['dataset'],r['post']) for r in [*relevant,*mentions]}),evidence_count=len(relevant),opinion_count=sum(r['kind']=='opinions' for r in relevant),opinion_post_count=len({(r['dataset'],r['post']) for r in relevant if r['kind']=='opinions'})))
        mention_posts={(r['dataset'],r['post']) for r in entities if r['global_id'] and r['status']=='needs_review' and r['review']!='rejected' and ((mode=='verified')==(r['review']=='verified'))}
        return dict(products=summary,post_count=len(mention_posts|{(r['dataset'],r['post']) for r in facts}),facts=facts,quarantine=quarantine,entities=entities,datasets=sorted({r['dataset'] for r in rows}),label='Human-verified' if mode=='verified' else 'AI-generated / Not human-verified')
