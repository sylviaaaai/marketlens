"""Single-annotator human Gold service over the existing Annotation SQLite.

All reads/saves/confirmations re-read the exact frozen sources. No API fetches
model predictions or accepts caller-supplied source text, a Dataset override or
a Gold flag. Confirmation is an explicit human workflow action.
"""
from pathlib import Path

from .. import storage as db
from ..context_reader import read_contexts
from ..service import now
from . import schema
from .storage import BINDING_FIELDS, SOURCE_FIELDS, text_hash


def _row(c, table, where, args):
    row = c.execute(f'SELECT * FROM {table} WHERE {where}', args).fetchone()
    schema.require(row is not None, 'not_found')
    return dict(row)


def _sources(post):
    rows = [dict(source_type=kind, source_id=post.post_id, comment_id=None,
                 observation_id=None, level=None, parent_observation_id=None,
                 source_text=value)
            for kind,value in (('title',post.title),('body',post.body))]
    rows += [dict(source_type='comment',source_id=s.observation_id,comment_id=s.comment_id,
                  observation_id=s.observation_id,level=s.level,
                  parent_observation_id=s.resolved_parent_observation_id,source_text=s.content)
             for s in post.comments]
    return [dict(s,text_sha256=text_hash(s['source_text']),review_status='unchecked') for s in rows]


def _spec(post):
    return dict(post_id=post.post_id, snapshot_id=post.snapshot_id,
                sources=[{k:s[k] for k in SOURCE_FIELDS} for s in _sources(post)])


def _contexts(binding, post_ids):
    values = read_contexts(binding['source_database_path'], binding['dataset_id'], post_ids,
                           data_dir=binding['source_data_dir'], manifest_dir=binding['manifest_dir'],
                           expected_manifest_sha256=binding['manifest_sha256'])
    schema.require([v.post.post_id for v in values]==post_ids, 'frozen_scope_mismatch')
    for value in values:
        d = value.dataset
        schema.require((d.project_id,d.dataset_id,d.dataset_name,d.version,d.source_run_id,d.manifest_sha256)==
                       tuple(binding[k] for k in ('research_project_id','dataset_id','dataset_name',
                                                 'dataset_version','source_run_id','manifest_sha256')),
                       'frozen_binding_mismatch')
    return values


class StageBService:
    def __init__(self, annotation_database):
        self.path = Path(annotation_database).resolve()
        schema.require(self.path.is_file(), 'annotation_database_missing')
        schema.require(db.validate_structure(self.path)==5, 'stage_b_migration_required')

    def create_task(self, project_id, post_ids, *, task_key, guidelines_version):
        """Capture an independent fixed Stage B scope from the bound Dataset.

        post_ids may come from the existing post selector. Stage A scores,
        records, version membership and completion are never changed/required.
        """
        schema.require(type(project_id) is int and type(post_ids) is list and bool(post_ids) and
                       all(type(p) is int and p>0 for p in post_ids) and len(set(post_ids))==len(post_ids),
                       'post_scope_invalid')
        schema.require(schema.text(task_key) and schema.text(guidelines_version), 'task_invalid')
        with db.transaction(self.path) as c:
            project = _row(c,'annotation_projects','project_id=?',(project_id,))
            binding = {k:project[k] for k in BINDING_FIELDS}
            schema.require(Path(binding['source_database_path']).resolve()!=self.path, 'database_overlap')
            values = _contexts(binding,post_ids)
            timestamp = now()
            task_id = c.execute('''INSERT INTO stage_b_tasks
                (task_key,project_id,schema_version,guidelines_version,binding_json,scope_json,created_at)
                VALUES(?,?,?,?,?,?,?)''', (task_key,project_id,schema.SCHEMA_VERSION,guidelines_version,
                                         db.canonical(binding),db.canonical([_spec(v.post) for v in values]),timestamp)).lastrowid
            for value in values:
                post = value.post
                c.execute('''INSERT INTO stage_b_posts(task_id,post_id,snapshot_id,status,revision,
                    annotations_json,created_at,updated_at) VALUES(?,?,?,'unannotated',0,?,?,?)''',
                          (task_id,post.post_id,post.snapshot_id,db.canonical(schema.empty_annotations()),timestamp,timestamp))
                for source in _sources(post):
                    c.execute('''INSERT INTO stage_b_sources(task_id,post_id,source_type,source_id,
                        comment_id,observation_id,level,parent_observation_id,source_text,text_sha256,review_status)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                              (task_id,post.post_id,*(source[k] for k in (*SOURCE_FIELDS[:-1], 'source_text','text_sha256','review_status'))))
            return task_id

    def list_tasks(self, project_id):
        with db.transaction(self.path,False) as c:
            return [dict(r) for r in c.execute('''SELECT task_id,task_key,project_id,schema_version,
                guidelines_version,created_at FROM stage_b_tasks WHERE project_id=? ORDER BY task_id''',(project_id,))]

    def list_posts(self, task_id):
        """Navigation metadata only; Gold eligibility is assessed by load_post."""
        with db.transaction(self.path,False) as c:
            task = _row(c,'stage_b_tasks','task_id=?',(task_id,))
            rows = {r['post_id']:dict(r) for r in c.execute('''SELECT post_id,snapshot_id,status,revision,
                confirmed_revision,confirmed_at FROM stage_b_posts WHERE task_id=?''',(task_id,))}
            return [rows[s['post_id']] for s in db.parse(task['scope_json'])]

    def _load(self, c, task_id, post_id):
        task = _row(c,'stage_b_tasks','task_id=?',(task_id,))
        project = _row(c,'annotation_projects','project_id=?',(task['project_id'],))
        binding = db.parse(task['binding_json'])
        schema.require(binding=={k:project[k] for k in BINDING_FIELDS}, 'frozen_binding_mismatch')
        row = _row(c,'stage_b_posts','task_id=? AND post_id=?',(task_id,post_id))
        frozen = _contexts(binding,[post_id])[0].post
        spec = _spec(frozen)
        schema.require(spec in db.parse(task['scope_json']) and row['snapshot_id']==frozen.snapshot_id,
                       'frozen_scope_mismatch')
        sources = [dict(r) for r in c.execute('''SELECT * FROM stage_b_sources
            WHERE task_id=? AND post_id=? ORDER BY source_type,source_id''',(task_id,post_id))]
        expected = {schema.source_key(s):s for s in _sources(frozen)}
        schema.require(len(sources)==len(expected), 'frozen_sources_mismatch')
        for source in sources:
            schema.require(schema.source_key(source) in expected, 'frozen_sources_mismatch')
            schema.require(all(source[k]==v for k,v in expected[schema.source_key(source)].items()
                               if k!='review_status'), 'frozen_sources_mismatch')
        annotations = db.parse(row.pop('annotations_json'))
        schema.validate(annotations,sources,complete=row['status']=='confirmed')
        metadata=db.parse(project['screening_metadata_json'])
        is_uat=(metadata.get('source_identity_type')=='external_uat_fixture' or
                binding['dataset_name']=='external_uat_fixture')
        if is_uat:
            for source in sources:
                source['original_post_id']=metadata.get('original_post_id')
                if source['source_type']=='comment':
                    mapping=metadata.get('comment_id_map',{}).get(str(source['observation_id']),{})
                    schema.require('original_comment_id' in mapping and 'original_parent_id' in mapping,
                                   'uat_comment_mapping_invalid')
                    source.update(mapping)
        return dict(**row, schema_version=task['schema_version'],guidelines_version=task['guidelines_version'],
                    dataset_identity=binding,annotations=annotations,sources=sources,
                    source_identity_type='external_uat_fixture' if is_uat else 'frozen_dataset',
                    uat_provenance=metadata if is_uat else None,
                    linkage_review_required=not schema.linkage_complete(annotations),
                    gold_eligible=not is_uat and schema.linkage_complete(annotations) and
                        row['status']=='confirmed' and row['confirmed_revision']==row['revision'])

    def load_post(self, task_id, post_id):
        with db.transaction(self.path,False) as c:
            return self._load(c,task_id,post_id)

    @staticmethod
    def _revision(page, expected_revision):
        schema.require(type(expected_revision) is int and page['revision']==expected_revision, 'revision_conflict')

    def save_draft(self, task_id, post_id, *, expected_revision, annotations, source_reviews,
                   annotator_id, status='draft'):
        """Atomically save a valid document and the COMPLETE source checklist.

        source_reviews: [{source_type, source_id, review_status}, ...]. Saving
        after confirmation clears the confirmation, even for identical content.
        """
        schema.require(status in ('draft','needs_review') and schema.text(annotator_id), 'save_invalid')
        with db.transaction(self.path) as c:
            page = self._load(c,task_id,post_id)
            self._revision(page,expected_revision)
            schema.require(type(source_reviews) is list, 'source_reviews_invalid')
            reviews = {}
            for review in source_reviews:
                schema.shape(review,'source_type source_id review_status')
                schema.require(type(review['source_id']) is int and review['source_type'] in ('title','body','comment'),
                               'source_reference_invalid')
                key = schema.source_key(review)
                schema.require(key not in reviews, 'source_duplicate')
                reviews[key] = review['review_status']
            schema.require(set(reviews)=={schema.source_key(s) for s in page['sources']}, 'source_reviews_invalid')
            sources = [dict(s,review_status=reviews[schema.source_key(s)]) for s in page['sources']]
            schema.validate(annotations,sources)
            raw = db.canonical(annotations)
            c.execute('''UPDATE stage_b_posts SET status=?,revision=revision+1,annotations_json=?,
                annotator_id=?,confirmed_at=NULL,confirmed_revision=NULL,updated_at=?
                WHERE task_id=? AND post_id=?''',(status,raw,annotator_id,now(),task_id,post_id))
            for source in sources:
                c.execute('''UPDATE stage_b_sources SET review_status=?
                    WHERE task_id=? AND post_id=? AND source_type=? AND source_id=?''',
                          (source['review_status'],task_id,post_id,source['source_type'],source['source_id']))
            return expected_revision+1

    def confirm_post(self, task_id, post_id, *, expected_revision, annotator_id):
        """Explicit HUMAN action. Only persisted drafts/review posts may confirm."""
        schema.require(schema.text(annotator_id), 'annotator_required')
        with db.transaction(self.path) as c:
            page = self._load(c,task_id,post_id)
            self._revision(page,expected_revision)
            schema.require(page['status'] in ('draft','needs_review'), 'confirmation_requires_draft')
            schema.validate(page['annotations'],page['sources'],complete=True,require_linkage=True)
            timestamp = now()
            c.execute('''UPDATE stage_b_posts SET status='confirmed',revision=revision+1,
                annotator_id=?,confirmed_at=?,confirmed_revision=revision+1,updated_at=?
                WHERE task_id=? AND post_id=?''',(annotator_id,timestamp,timestamp,task_id,post_id))
            return expected_revision+1

    def mark_needs_review(self, task_id, post_id, *, expected_revision, annotator_id):
        page = self.load_post(task_id,post_id)
        return self.save_draft(task_id,post_id,expected_revision=expected_revision,
                               annotations=page['annotations'],annotator_id=annotator_id,status='needs_review',
                               source_reviews=[{k:s[k] for k in ('source_type','source_id','review_status')}
                                               for s in page['sources']])

    def load_gold(self, task_id, post_id):
        """Verified human snapshot for future exporters/evaluators; no file I/O."""
        page = self.load_post(task_id,post_id)
        schema.require(page['source_identity_type']!='external_uat_fixture', 'uat_not_production_gold')
        schema.require(page['gold_eligible'], 'not_gold')
        return page
