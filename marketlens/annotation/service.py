"""Human Stage A workflows. Labels persist only on explicit page submission."""
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import random
import hashlib
import json

from . import storage as db
from . import search_labels as search
from .context_reader import read_contexts, read_dataset_binding, preflight_dataset_text, read_dataset_membership


class AnnotationError(ValueError):
    pass


def require(ok, code):
    if not ok: raise AnnotationError(code)


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')


def row(c, table, key, value):
    r=c.execute(f'SELECT * FROM {table} WHERE {key}=?',(value,)).fetchone()
    require(r is not None,'not_found')
    return dict(r)


def insert(c, table, values):
    return c.execute(f"INSERT INTO {table}({','.join(values)}) VALUES({','.join('?' for _ in values)})",
                     tuple(values.values())).lastrowid


def validate_assessment(kind,status,reason,raw,note,text,comments=()):
    require(db.valid_labels(kind,status,reason,raw,note),'labels_invalid')
    labels=db.parse(raw)
    if labels['schema_version']==search.SCHEMA:
        error=search.validate_source(kind,labels['answers'],text,comments,note)
        require(error is None,error or 'assessment_source_mismatch')
        if kind=='comments_section':return
    missing='missing_text' if text is None else ('blank_text' if not text.strip() else None)
    require((missing is None and reason not in ('missing_text','blank_text')) or
            (status=='not_assessable' and reason==missing),'assessment_source_mismatch')


class AnnotationService:
    def __init__(self, annotation_database):
        self.path=Path(annotation_database).resolve()
        require(self.path.is_file(),'annotation_database_missing')
        # Never initialize or migrate an existing research database.
        try:db.validate_structure(self.path)
        except (ValueError,sqlite3.DatabaseError):
            raise AnnotationError('annotation_schema_invalid') from None

    def _project(self, project_id):
        with db.transaction(self.path,False) as c: return row(c,'annotation_projects','project_id',project_id)

    def _version(self, version_id):
        with db.transaction(self.path,False) as c:
            v=row(c,'annotation_versions','version_id',version_id)
            return v,row(c,'annotation_projects','project_id',v['project_id'])

    def _verify_binding(self,p):
        try:
            d=read_dataset_binding(p['source_database_path'],p['dataset_id'],
                data_dir=p['source_data_dir'],manifest_dir=p['manifest_dir'],expected_manifest_sha256=p['manifest_sha256'])
            require(all(d[k]==p[other] for k,other in [('project_id','research_project_id'),
                ('dataset_name','dataset_name'),('version','dataset_version'),('source_run_id','source_run_id')]),'source_binding_invalid')
            return d
        except AnnotationError: raise
        except (ValueError,OSError,sqlite3.Error): raise AnnotationError('source_invalid') from None

    def _contexts(self,p,post_ids):
        try:
            contexts=read_contexts(p['source_database_path'],p['dataset_id'],post_ids,
                data_dir=p['source_data_dir'],manifest_dir=p['manifest_dir'],expected_manifest_sha256=p['manifest_sha256'])
            for context in contexts:
                d=context.dataset
                require((d.project_id,d.source_run_id,d.dataset_name,d.version)==
                    (p['research_project_id'],p['source_run_id'],p['dataset_name'],p['dataset_version']),'source_binding_invalid')
            return contexts
        except AnnotationError: raise
        except (ValueError,OSError,sqlite3.Error): raise AnnotationError('source_invalid') from None

    def create_project(self,project_key,name,*,source_database,dataset_id,data_dir,manifest_dir,
                       screening_batch_key,guidelines_version,screening_metadata=None,
                       initialize_version=False,expected_manifest_sha256=None,labels_schema_version='stage_a_v2'):
        """Optionally create empty V1 in the SAME annotation transaction."""
        require(bool(project_key.strip()) and bool(name.strip()) and bool(guidelines_version.strip()),'invalid_project')
        require(type(initialize_version) is bool,'invalid_project')
        require(labels_schema_version in db.LABEL_SCHEMAS,'labels_schema_invalid')
        with db.transaction(self.path,False) as c:
            require(c.execute('PRAGMA user_version').fetchone()[0]>=dict(stage_a_v1=1,stage_a_v2=2,stage_a_search_v1=3)[labels_schema_version],
                    'annotation_storage_upgrade_required')
        source=Path(source_database).resolve()
        require(source!=self.path,'database_overlap')
        try:
            d=read_dataset_binding(source,dataset_id,data_dir=data_dir,manifest_dir=manifest_dir,
                                   expected_manifest_sha256=expected_manifest_sha256)
        except AnnotationError: raise
        except (ValueError,OSError,sqlite3.Error,KeyError): raise AnnotationError('source_invalid') from None
        require(screening_metadata is None or type(screening_metadata) is dict,'invalid_batch_metadata')
        values=dict(project_key=project_key,project_name=name,research_project_id=d['project_id'],
            dataset_id=dataset_id,dataset_name=d['dataset_name'],dataset_version=d['version'],source_run_id=d['source_run_id'],
            manifest_sha256=d['manifest_sha256'],source_database_path=str(source),
            source_data_dir=str(Path(data_dir).resolve()),manifest_dir=str(Path(manifest_dir).resolve()),
            screening_batch_key=screening_batch_key,screening_metadata_json=db.canonical(screening_metadata or {}),
            stage='A',guidelines_version=guidelines_version,labels_schema_version=labels_schema_version)
        with db.transaction(self.path) as c:
            old=c.execute('SELECT * FROM annotation_projects WHERE project_key=?',(project_key,)).fetchone()
            if old:
                require(all(old[k]==v for k,v in values.items()),'project_conflict');pid=old['project_id']
            else:pid=insert(c,'annotation_projects',{**values,'created_at':now()})
            if initialize_version:self._initial_version(c,pid)
            return pid

    def _initial_version(self,c,project_id):
        old=c.execute('SELECT version_id FROM annotation_versions WHERE project_id=? AND version_no=1',(project_id,)).fetchone()
        if old:return old[0]
        return insert(c,'annotation_versions',dict(project_id=project_id,version_no=1,status='editing',
            created_at=now(),scope_metadata_json=db.canonical(dict(schema_version='annotation_scope_v1',posts=[]))))

    def create_initial_version(self,project_id):
        p=self._project(project_id);self._verify_binding(p)
        with db.transaction(self.path) as c:
            return self._initial_version(c,project_id)

    @staticmethod
    def list_frozen_datasets(manifest_root):
        """Discover validated metadata from a configured Manifest directory only.

        No platform content, Full Audit or image file is read. Bad candidates
        are counted for UI feedback without exposing file/parser error text.
        """
        found={};unavailable=0
        for path in sorted(Path(manifest_root).glob('**/dataset_*.json')):
            try:
                raw=path.read_bytes();manifest=json.loads(raw);source=manifest['plan']['source']
                args=dict(source_database=source['database'],dataset_id=manifest['dataset']['dataset_id'],
                    data_dir=source['data_dir'],manifest_dir=str(path.parent.resolve()),
                    expected_manifest_sha256=hashlib.sha256(raw).hexdigest())
                d=read_dataset_binding(args['source_database'],args['dataset_id'],data_dir=args['data_dir'],
                    manifest_dir=args['manifest_dir'],expected_manifest_sha256=args['expected_manifest_sha256'])
                key=(str(Path(args['source_database']).resolve()),d['dataset_id'],d['manifest_sha256'])
                found[key]=dict(dataset_name=d['dataset_name'],version=d['version'],**args)
            except (ValueError,OSError,sqlite3.Error,KeyError,TypeError):unavailable+=1
        return list(found.values()),unavailable

    def _editable(self,c,version_id,revision):
        v=row(c,'annotation_versions','version_id',version_id)
        require(v['status']=='editing','version_locked')
        require(type(revision) is int and v['edit_revision']==revision,'edit_conflict')
        return v

    def _page_spec(self,context,sequence):
        p=context.post
        return dict(post_id=p.post_id,snapshot_id=p.snapshot_id,post_sequence_no=sequence,
                    observation_ids=sorted(c.observation_id for c in p.comments))

    def _expected(self,scope,schema='stage_a_v1'):
        result=[]
        for p in scope['posts']:
            tail=[('comments_section',None)] if schema==search.SCHEMA else [('comment',o) for o in p['observation_ids']]
            for seq,(kind,obs) in enumerate([('title',None),('body',None)]+tail,1):
                result.append((p['post_id'],p['snapshot_id'],kind,obs,p['post_sequence_no'],seq))
        return result

    def _scope_check(self,c,v):
        scope=db.parse(v['scope_metadata_json'])
        actual=[tuple(r) for r in c.execute('SELECT post_id,snapshot_id,item_type,observation_id,post_sequence_no,item_sequence_no FROM annotation_items WHERE version_id=? ORDER BY post_sequence_no,item_sequence_no',(v['version_id'],))]
        schema=row(c,'annotation_projects','project_id',v['project_id'])['labels_schema_version']
        require(actual==self._expected(scope,schema),'scope_items_mismatch')
        return scope

    def add_posts(self,version_id,post_ids,expected_revision):
        ids=list(post_ids)
        require(len(set(ids))==len(ids) and all(type(i) is int and i>0 for i in ids),'invalid_posts')
        _,p=self._version(version_id)
        contexts=dict(zip(ids,self._contexts(p,ids)))
        with db.transaction(self.path) as c:
            v=self._editable(c,version_id,expected_revision);scope=self._scope_check(c,v)
            existing={i['post_id'] for i in scope['posts']}
            additions=[self._page_spec(contexts[i],len(scope['posts'])+n+1)
                       for n,i in enumerate(i for i in ids if i not in existing)]
            if not additions:return v['edit_revision']
            for item in self._expected(dict(posts=additions),p['labels_schema_version']):
                insert(c,'annotation_items',dict(zip(('post_id','snapshot_id','item_type','observation_id','post_sequence_no','item_sequence_no'),item),version_id=version_id))
            scope['posts'].extend(additions)
            c.execute('UPDATE annotation_versions SET scope_metadata_json=?,edit_revision=edit_revision+1 WHERE version_id=?',
                      (db.canonical(scope),version_id))
            self._scope_check(c,row(c,'annotation_versions','version_id',version_id))
            return v['edit_revision']+1

    def load_page(self,version_id,post_id):
        _,p=self._version(version_id);context=self._contexts(p,[post_id])[0]
        with db.transaction(self.path,False) as c:
            v=row(c,'annotation_versions','version_id',version_id);scope=self._scope_check(c,v)
            spec=next((s for s in scope['posts'] if s['post_id']==post_id),None)
            require(spec is not None and spec==self._page_spec(context,spec['post_sequence_no']),'page_not_in_scope')
            items=[dict(r) for r in c.execute('SELECT i.*,r.record_id,r.annotator_id,r.assessment_status,r.reason_code,r.labels_json,r.note FROM annotation_items i LEFT JOIN annotation_records r USING(item_id) WHERE i.version_id=? AND i.post_id=? ORDER BY i.item_sequence_no',(version_id,post_id))]
            for item in items:
                if item['record_id'] is not None:
                    require(db.parse(item['labels_json'])['schema_version']==p['labels_schema_version'],
                            'labels_schema_mismatch')
                    require(db.valid_labels(item['item_type'],item['assessment_status'],item['reason_code'],
                                            item['labels_json'],item['note']),'labels_invalid')
                    text=context.post.title if item['item_type']=='title' else context.post.body
                    if item['item_type']=='comment':text=next(o.content for o in context.post.comments if o.observation_id==item['observation_id'])
                    validate_assessment(item['item_type'],item['assessment_status'],item['reason_code'],item['labels_json'],item['note'],text,context.post.comments)
            return dict(context=context,items=items,edit_revision=v['edit_revision'],status=v['status'],
                        labels_schema_version=p['labels_schema_version'])

    def submit_page(self,version_id,post_id,expected_revision,answers,annotator_id):
        page=self.load_page(version_id,post_id)
        require(isinstance(annotator_id,str) and bool(annotator_id.strip()),'invalid_annotator')
        require(type(answers) is dict and set(answers)=={i['item_id'] for i in page['items']},'page_incomplete')
        prepared={}
        for item in page['items']:
            a=answers[item['item_id']]
            require(type(a) is dict and set(a)=={'assessment_status','reason_code','labels','note'},'invalid_answer')
            raw=db.canonical(a['labels'])
            require(type(a['labels']) is dict and a['labels'].get('schema_version')==page['labels_schema_version'],
                    'labels_schema_mismatch')
            # Missing text is an explicit non-assessment, never an automatic zero.
            text=page['context'].post.title if item['item_type']=='title' else page['context'].post.body
            if item['item_type']=='comment': text=next(o.content for o in page['context'].post.comments if o.observation_id==item['observation_id'])
            validate_assessment(item['item_type'],a['assessment_status'],a['reason_code'],raw,a['note'],text,page['context'].post.comments)
            prepared[item['item_id']]=dict(annotator_id=annotator_id,assessment_status=a['assessment_status'],
                reason_code=a['reason_code'],labels_json=raw,note=a['note'])
        with db.transaction(self.path) as c:
            v=self._editable(c,version_id,expected_revision);self._scope_check(c,v)
            current={r[0] for r in c.execute('SELECT item_id FROM annotation_items WHERE version_id=? AND post_id=?',(version_id,post_id))}
            require(current==set(prepared),'page_incomplete')
            changed=False
            for item_id,values in prepared.items():
                old=c.execute('SELECT * FROM annotation_records WHERE item_id=?',(item_id,)).fetchone()
                if old and all(old[k]==value for k,value in values.items()):continue
                changed=True
                if old:
                    c.execute("UPDATE annotation_records SET "+','.join(f'{k}=?' for k in values)+',updated_at=? WHERE item_id=?',(*values.values(),now(),item_id))
                else:insert(c,'annotation_records',dict(values,item_id=item_id,submitted_at=now(),updated_at=now()))
            if changed:c.execute('UPDATE annotation_versions SET edit_revision=edit_revision+1 WHERE version_id=?',(version_id,))
            return v['edit_revision']+int(changed)

    def list_posts(self,version_id):
        with db.transaction(self.path,False) as c:
            return self._posts(c,row(c,'annotation_versions','version_id',version_id))

    def _posts(self,c,v):
        version_id=v['version_id'];scope=self._scope_check(c,v)
        schema=row(c,'annotation_projects','project_id',v['project_id'])['labels_schema_version']
        posts=[dict(r) for r in c.execute('SELECT i.post_id,i.post_sequence_no,count(*) required,count(r.record_id) submitted FROM annotation_items i LEFT JOIN annotation_records r USING(item_id) WHERE i.version_id=? GROUP BY i.post_id,i.post_sequence_no ORDER BY i.post_sequence_no',(version_id,))]
        require(all(p['submitted'] in (0,p['required']) for p in posts),'page_records_incomplete')
        for r in c.execute('SELECT i.item_type,i.post_id,r.* FROM annotation_items i JOIN annotation_records r USING(item_id) WHERE i.version_id=?',(version_id,)):
            require(db.parse(r['labels_json'])['schema_version']==schema,'labels_schema_mismatch')
            require(db.valid_labels(r['item_type'],r['assessment_status'],r['reason_code'],r['labels_json'],r['note']), 'labels_invalid')
            if schema==search.SCHEMA:
                spec=next(s for s in scope['posts'] if s['post_id']==r['post_id'])
                require(search.frozen_scope_valid(r['item_type'],db.parse(r['labels_json'])['answers'],spec),'comment_reference_invalid')
        return posts

    def list_versions(self,project_id):
        """Consistent progress/baseline metadata; next number comes from SQL MAX."""
        with db.transaction(self.path,False) as c:
            p=row(c,'annotation_projects','project_id',project_id)
            versions=[dict(r) for r in c.execute('SELECT * FROM annotation_versions WHERE project_id=? ORDER BY version_no',(project_id,))]
            next_no=c.execute('SELECT coalesce(max(version_no),0)+1 FROM annotation_versions WHERE project_id=?',(project_id,)).fetchone()[0]
            editing_copy=c.execute('PRAGMA user_version').fetchone()[0]>=4
            for v in versions:
                posts=self._posts(c,v)
                v.update(post_count=len(posts),completed_posts=sum(p['submitted']==p['required'] for p in posts),
                    is_baseline=v['version_id']==p['selected_version_id'],selected_version_id=p['selected_version_id'],next_version_no=next_no,
                    copy_supported=v['status']=='locked' or editing_copy)
            return versions

    def dataset_identity(self,project_id):
        """Fresh metadata binding for a session key; never a content credential."""
        p=self._project(project_id);d=self._verify_binding(p)
        return self._source_identity(p,d)

    def _source_identity(self,p,d):
        return tuple(p[k] for k in ('source_database_path','source_data_dir','manifest_dir'))+tuple(
            d[k] for k in ('project_id','dataset_id','dataset_name','version','source_run_id','frozen_at','manifest_sha256'))

    def sampling_pool(self,version_id):
        """Fresh bound candidates and one revision/scope snapshot, without writes.

        Candidate text is checked by session preflight and rechecked for the
        chosen batch by add_posts(). A failed batch is never silently resampled.
        """
        with db.transaction(self.path,False) as c:
            v=row(c,'annotation_versions','version_id',version_id)
            p=row(c,'annotation_projects','project_id',v['project_id'])
            scope=self._scope_check(c,v)
        try:
            d,ids=read_dataset_membership(p['source_database_path'],p['dataset_id'],
                data_dir=p['source_data_dir'],manifest_dir=p['manifest_dir'],expected_manifest_sha256=p['manifest_sha256'])
            require(all(d[k]==p[other] for k,other in [('project_id','research_project_id'),
                ('dataset_name','dataset_name'),('version','dataset_version'),('source_run_id','source_run_id')]),'source_binding_invalid')
        except AnnotationError:raise
        except (ValueError,OSError,sqlite3.Error):raise AnnotationError('source_invalid') from None
        selected={s['post_id'] for s in scope['posts']}
        require(selected.issubset(ids),'source_scope_mismatch')
        return dict(version_id=version_id,status=v['status'],edit_revision=v['edit_revision'],
            selected_count=len(selected),eligible_count=len(ids),remaining_post_ids=tuple(i for i in ids if i not in selected),
            source_identity=self._source_identity(p,d))

    def sample_posts(self,version_id,count,expected_revision,*,seed,expected_identity):
        """Explicit SRS without replacement; append once using version CAS.

        Stable ID ordering + caller seed make a selection reproducible for the
        same pool/runtime. Only actual scope/order persist; no seed audit log.
        Replaying this request with its old revision fails, rather than drawing
        another batch. All writes go through the existing atomic add_posts().
        """
        require(type(count) is int and count>0,'invalid_sample_count')
        require(type(seed) is int and 0<=seed<2**64,'invalid_sample_seed')
        pool=self.sampling_pool(version_id)
        require(pool['status']=='editing','version_locked')
        require(type(expected_revision) is int and expected_revision==pool['edit_revision'],'edit_conflict')
        require(expected_identity==pool['source_identity'],'source_binding_invalid')
        require(count<=len(pool['remaining_post_ids']),'sample_exceeds_remaining')
        chosen=tuple(random.Random(seed).sample(pool['remaining_post_ids'],count))
        revision=self.add_posts(version_id,chosen,expected_revision)
        return dict(post_ids=chosen,edit_revision=revision,seed=seed)

    def text_preflight(self,project_id):
        """Dataset-wide frozen text batch, independent of Human version scope."""
        p=self._project(project_id)
        try:
            result=preflight_dataset_text(p['source_database_path'],p['dataset_id'],
                data_dir=p['source_data_dir'],manifest_dir=p['manifest_dir'],expected_manifest_sha256=p['manifest_sha256'])
            d=result.pop('dataset')
            require(all(d[k]==p[other] for k,other in [('project_id','research_project_id'),
                ('dataset_name','dataset_name'),('version','dataset_version'),('source_run_id','source_run_id')]),'source_binding_invalid')
            return result
        except AnnotationError: raise
        except (ValueError,OSError,sqlite3.Error): raise AnnotationError('source_invalid') from None

    def _validate_source_scope(self,v,p):
        specs=db.parse(v['scope_metadata_json'])['posts']
        contexts=self._contexts(p,[s['post_id'] for s in specs])
        for spec,context in zip(specs,contexts):
            require(spec==self._page_spec(context,spec['post_sequence_no']),'source_scope_mismatch')
        return contexts

    def lock_version(self,version_id,expected_revision):
        before,p=self._version(version_id)
        if before['status']=='editing':require(type(expected_revision) is int and before['edit_revision']==expected_revision,'edit_conflict')
        contexts=self._validate_source_scope(before,p)
        with db.transaction(self.path) as c:
            v=row(c,'annotation_versions','version_id',version_id)
            if v['status']=='locked':
                require(v['content_sha256']==db.digest(c,version_id),'lock_hash_invalid');return v['content_sha256']
            v=self._editable(c,version_id,expected_revision);self._scope_check(c,v)
            require(bool(contexts),'scope_empty')
            by_post={context.post.post_id:context.post for context in contexts}
            for item in c.execute('SELECT i.*,r.record_id,r.assessment_status,r.reason_code,r.labels_json,r.note FROM annotation_items i LEFT JOIN annotation_records r USING(item_id) WHERE i.version_id=?',(version_id,)):
                require(item['record_id'] is not None,'records_incomplete')
                post=by_post[item['post_id']]
                text=post.title if item['item_type']=='title' else post.body
                if item['item_type']=='comment':text=next(o.content for o in post.comments if o.observation_id==item['observation_id'])
                validate_assessment(item['item_type'],item['assessment_status'],item['reason_code'],item['labels_json'],item['note'],text,post.comments)
            digest=db.digest(c,version_id)
            c.execute("UPDATE annotation_versions SET status='locked',locked_at=?,content_sha256=?,edit_revision=edit_revision+1 WHERE version_id=?",(now(),digest,version_id))
            return digest

    def copy_version(self,source_version_id,target_version_no=None,*,expected_revision=None,expected_project_id=None):
        """Atomically clone persisted rows only; absent records stay absent.

        A frozen-context precheck is tied to the annotation write snapshot by
        revision/scope/status checks. Concurrent source changes fail, not merge.
        Omit target number for MAX(version_no)+1 allocation under the write lock.
        """
        before,p=self._version(source_version_id)
        if expected_project_id is not None:require(type(expected_project_id) is int and before['project_id']==expected_project_id,'cross_project_version')
        if expected_revision is not None:require(type(expected_revision) is int and before['edit_revision']==expected_revision,'edit_conflict')
        contexts=self._validate_source_scope(before,p)
        with db.transaction(self.path) as c:
            source=row(c,'annotation_versions','version_id',source_version_id)
            require(all(source[k]==before[k] for k in ('project_id','edit_revision','scope_metadata_json','status','content_sha256')),'edit_conflict')
            require(source['status'] in ('locked','editing'),'source_version_invalid')
            if source['status']=='locked':require(source['content_sha256']==db.digest(c,source_version_id),'source_version_invalid')
            else:require(c.execute('PRAGMA user_version').fetchone()[0]>=4,'copy_storage_upgrade_required')
            self._scope_check(c,source);self._posts(c,source)
            by_post={ctx.post.post_id:ctx.post for ctx in contexts}
            items=c.execute('SELECT * FROM annotation_items WHERE version_id=? ORDER BY item_id',(source_version_id,)).fetchall()
            records={}
            for item in items:
                record=c.execute('SELECT * FROM annotation_records WHERE item_id=?',(item['item_id'],)).fetchone()
                if record is None:continue
                post=by_post[item['post_id']];text=post.title if item['item_type']=='title' else post.body
                if item['item_type']=='comment':text=next(o.content for o in post.comments if o.observation_id==item['observation_id'])
                validate_assessment(item['item_type'],record['assessment_status'],record['reason_code'],record['labels_json'],record['note'],text,post.comments)
                records[item['item_id']]=dict(record)
            if target_version_no is None:
                target_version_no=c.execute('SELECT coalesce(max(version_no),0)+1 FROM annotation_versions WHERE project_id=?',(source['project_id'],)).fetchone()[0]
            require(type(target_version_no) is int and target_version_no>source['version_no'],'version_number_invalid')
            old=c.execute('SELECT * FROM annotation_versions WHERE project_id=? AND version_no=?',(source['project_id'],target_version_no)).fetchone()
            if old:
                require(old['source_version_id']==source_version_id,'version_conflict');return old['version_id']
            vid=insert(c,'annotation_versions',dict(project_id=source['project_id'],version_no=target_version_no,
                source_version_id=source_version_id,status='editing',created_at=now(),scope_metadata_json=source['scope_metadata_json']))
            for item in items:
                values=dict(item);values.pop('item_id');values['version_id']=vid
                new_id=insert(c,'annotation_items',values)
                if item['item_id'] in records:
                    record=records[item['item_id']];record.pop('record_id');record['item_id']=new_id;insert(c,'annotation_records',record)
            self._scope_check(c,row(c,'annotation_versions','version_id',vid))
            return vid

    def select_baseline(self,project_id,version_id):
        v,p=self._version(version_id)
        require(v['project_id']==project_id,'cross_project_version');self._validate_source_scope(v,p)
        with db.transaction(self.path) as c:
            v=row(c,'annotation_versions','version_id',version_id)
            require(v['status']=='locked' and v['content_sha256']==db.digest(c,version_id),'version_not_locked')
            c.execute('UPDATE annotation_projects SET selected_version_id=? WHERE project_id=?',(version_id,project_id))
            return version_id
