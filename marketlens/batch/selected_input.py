"""Bind existing Run exports to batch inputs; attest exact selected SQLite rows."""
from contextlib import closing
from pathlib import Path
import re,json
from .store import read,dump
from .dataset import estimate,reusable,compatible_results
from experiments.product_identity_kb.storage import digest
from experiments.product_identity_kb.v03_adapter import file_sha
from marketlens.research.database import connect
from experiments.extraction_v2.validation import source_index

def proofs(conn,selection):
    result=[]
    for pin in selection:
        s=conn.execute('SELECT * FROM post_snapshots WHERE snapshot_id=? AND post_id=?',(pin['snapshot_id'],pin['post_id'])).fetchone()
        if not s:raise ValueError('selected_snapshot_missing')
        comments=[dict(r) for r in conn.execute('SELECT * FROM comment_observations WHERE collection_attempt_id=? AND post_id=? ORDER BY observation_id',(s['collection_attempt_id'],pin['post_id']))]
        artifact=conn.execute('SELECT * FROM raw_artifacts WHERE raw_artifact_id=?',(s['raw_artifact_id'],)).fetchone()
        identities=[dict(r) for r in conn.execute('SELECT * FROM comments WHERE comment_id IN (SELECT comment_id FROM comment_observations WHERE collection_attempt_id=? AND post_id=?) ORDER BY comment_id',(s['collection_attempt_id'],pin['post_id']))]
        result.append(dict(post_id=pin['post_id'],snapshot_id=pin['snapshot_id'],snapshot_sha256=digest(dict(s)),comments_sha256=digest(comments),identities_sha256=digest(identities),artifact_sha256=artifact['sha256'],artifact_path=artifact['file_path']))
    return result

def verify_source(source):
    try:
        frozen=read(source['manifest'])
        with closing(connect(Path(source['database']),readonly=True)) as conn:
            conn.execute('BEGIN')
            current=proofs(conn,frozen['selection']['selected_posts'])
        return current==frozen['row_proofs'] and all(file_sha(p['artifact_path'])==p['artifact_sha256'] for p in current)
    except (ValueError,OSError,KeyError):return False

def inventory(job,selection_path,cfg,*,cache_root=None):
    """Only the user's pins, never latest snapshots or all historical evidence."""
    selection=read(selection_path)
    if selection['collection_run_id']!=job['run_id']:raise ValueError('collection_run_mismatch')
    manifest=Path(selection['run_export_manifest'])
    if file_sha(manifest)!=selection['manifest_sha256']:raise ValueError('run_export_changed')
    exported=read(manifest)
    rows={}
    for kind in ('posts','comments'):
        p=manifest.parent/(kind+'.jsonl')
        if file_sha(p)!=exported['files'][p.name]['sha256']:raise ValueError('run_export_members_changed')
        rows[kind]=[json.loads(line) for line in p.read_text(encoding='utf8').splitlines()]
    pins=selection['selected_posts']
    if not pins or len({p['post_id'] for p in pins})!=len(pins):raise ValueError('empty_or_duplicate_selection')
    with closing(connect(Path(selection['source_database']),readonly=True)) as conn:
        conn.execute('BEGIN');attest=proofs(conn,pins)
        source_comments={r['comment_id']:r['source_comment_id'] for r in conn.execute('SELECT comment_id,source_comment_id FROM comments')}
    source_manifest=Path(selection_path).with_name(Path(selection_path).stem+'_frozen.json')
    frozen=dict(format='selected_rows_v1',selection=selection,row_proofs=attest)
    if source_manifest.exists() and read(source_manifest)!=frozen:raise ValueError('frozen_source_changed')
    if not source_manifest.exists():dump(source_manifest,frozen)
    dataset=dict(dataset_id=job['run_id'],project_id=job['project_id'],source_run_id=job['run_id'],dataset_name='collection_run_export',
                 version=selection['manifest_sha256'],manifest_sha256=selection['manifest_sha256'],verification='run_export_snapshot')
    cache,issues=compatible_results(dict(cfg,_reuse_posts_filter=[p['source_post_id'] for p in pins]),cache_root=cache_root) if cfg['reuse'] else ([],[])
    items,candidates=build_items(rows,pins,dataset,source_comments,cfg,cache)
    return dict(source_manifest=str(source_manifest),source_manifest_sha256=file_sha(source_manifest),source_database=selection['source_database'],
                source_database_sha256=file_sha(selection['source_database']),source_validation='selected_rows_v1',dataset=dataset,posts=candidates,
                summary=dict(eligible_posts=len(candidates)),cache_issues=issues),items


def build_items(rows,pins,dataset,source_comments,cfg,cache):
    by_snapshot={p["snapshot_id"]:p for p in rows["posts"]}
    comments_by_snapshot={}
    for comment in rows['comments']:
        comments_by_snapshot.setdefault(comment['snapshot_id'],[]).append(comment)
    items=[];candidates=[]
    for pin in pins:
        post=by_snapshot.get(pin['snapshot_id'])
        if not post or (post['post_id'],post['source_post_id'])!=(pin['post_id'],pin['source_post_id']):raise ValueError('snapshot_not_in_collection_run')
        pid=post['source_post_id'];sources=[];mapping={};missing=[]
        for kind,col in [('title','title'),('body','description')]:
            if post[col] is None:missing.append(kind+'_missing');continue
            sid=f'post:{pid}:{kind}';sources.append(dict(source_id=sid,source_type=kind,text=post[col]));mapping[sid]=dict(post_id=post['post_id'],snapshot_id=post['snapshot_id'])
        for i,tag in enumerate(re.findall(r'#[^#\s]+#',post['description'] or '')):
            sources.append(dict(source_id=f'post:{pid}:tag:{i}',source_type='tag',text=tag))
        for c in comments_by_snapshot.get(pin['snapshot_id'],[]):
            sid=f"observation:{c['observation_id']}"
            mapping[sid]=dict(c,source_comment_id=source_comments.get(c['comment_id']),parent_status='exact' if c['parent_observation_id'] else 'not_applicable')
            if c['content'] is None:missing.append(sid+':text_missing');continue
            s=dict(source_id=sid,source_type='reply' if c['comment_level']==2 else 'comment',text=c['content'])
            if c['parent_observation_id']:s['parent_source_id']=f"observation:{c['parent_observation_id']}"
            sources.append(s)
        original=dict(post_id=pid,sources=sources,verified_identities=[]);source_index(original)
        if not any(s['text'].strip() for s in sources):raise ValueError('no_readable_text')
        item=dict(input=original,dataset=dataset,snapshot_id=post['snapshot_id'],source_mapping=mapping,missing=missing,
                  source_url=pin.get('source_url'))
        reuse=reusable(item,cfg,cache) if cache else None;stat=estimate(item,cfg,reuse)
        items.append(item);candidates.append(dict(post_id=pid,internal_post_id=post['post_id'],snapshot_id=post['snapshot_id'],state='eligible',reuse=reuse,estimate=stat,input_sha256=digest(original),title=post['title'],source_url=item['source_url']))
    return items,candidates


def preview(job,selected,cfg):
    """Read selected text only; do not export, freeze, hash media or scan caches."""
    wanted=set(selected)
    if not wanted:raise ValueError('empty_or_duplicate_selection')
    rows=dict(posts=[],comments=[]);pins=[];source_comments={}
    with closing(connect(Path(job['database']),readonly=True)) as conn:
        conn.execute('BEGIN')
        for key in sorted(wanted):
            try:post_id,snapshot_id=map(int,key.split(':'))
            except (ValueError,AttributeError):raise ValueError('invalid_selected_snapshot')
            post=conn.execute("""SELECT s.*,p.source_post_id FROM post_snapshots s
                JOIN posts p USING(post_id) JOIN collection_attempts a ON a.attempt_id=s.collection_attempt_id
                JOIN collection_tasks t USING(task_id)
                WHERE s.post_id=? AND s.snapshot_id=? AND t.run_id=?
                AND t.task_type='feed_detail' AND a.status='succeeded'""",
                (post_id,snapshot_id,job['run_id'])).fetchone()
            if post is None:raise ValueError('snapshot_not_in_collection_run')
            rows['posts'].append(dict(post))
            pins.append(dict(post_id=post_id,snapshot_id=snapshot_id,source_post_id=post['source_post_id']))
            for row in conn.execute("""SELECT o.*,c.source_comment_id FROM comment_observations o
                LEFT JOIN comments c USING(comment_id) WHERE o.collection_attempt_id=? AND o.post_id=?
                ORDER BY o.observation_id""",(post['collection_attempt_id'],post_id)):
                comment=dict(row);comment['snapshot_id']=snapshot_id
                source_comments[comment['comment_id']]=comment.pop('source_comment_id')
                rows['comments'].append(comment)
    # A conservative estimate: compatibility is confirmed against frozen input
    # only after explicit confirmation, so never promise unverified free reuse.
    _,candidates=build_items(rows,pins,{},source_comments,cfg,[])
    return candidates
