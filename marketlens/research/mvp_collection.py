"""User collection orchestration over BaselineCollector, never extraction."""
from dataclasses import dataclass
from pathlib import Path
from contextlib import closing
from datetime import datetime,timezone
import hashlib,json,os,subprocess,sys,uuid
from urllib.parse import urlparse
from .baseline_config import BaselineConfig,DetailPacingPolicy,SUFFIXES
from .baseline_collector import BaselineCollector
from .database import connect
from .access_cache import AccessCache,atomic_write
from .run_export import read_run,export_run
from marketlens.adapters.xiaohongshu_mcp import XiaohongshuMCP,load_auth,utc_now
from scripts.phase1d_baseline_collect import single_writer

ROOT=Path(__file__).resolve().parents[2]
DEFAULT_DATA=ROOT/'local_data/phase1d_v05'
SORTS={'综合排序':'综合','最多点赞':'最多点赞','最多评论':'最多评论','最多收藏':'最多收藏','最新发布':'最新'}
MVP_PACING=DetailPacingPolicy(buffer_min_seconds=0,buffer_max_seconds=3,
    after_min_seconds=0,after_max_seconds=5,batch_enabled=True,
    batch_min_tasks=40,batch_max_tasks=50,batch_min_seconds=30,batch_max_seconds=60)

def pacing_for(job):
    return DetailPacingPolicy(**job.get('pacing_policy',MVP_PACING.persisted()))

def collector_for(conn,adapter,data,job,**kwargs):
    policy=pacing_for(job)
    return BaselineCollector(conn,adapter,data,config_for(job),
        detail_pacing_policy=policy,search_pacing_policy=policy,skip_failed_details=True,
        retry_failed_task_ids=job.get('retry_failed_task_ids',()),**kwargs)

def locations():
    configured = os.environ.get('MARKETLENS_COLLECTION_DATA')
    data = Path(configured or DEFAULT_DATA).resolve()
    if os.environ.get('MARKETLENS_V05_OFFLINE') == '1' and (not configured or not data.is_relative_to(ROOT/'local_data')):
        raise ValueError('explicit_isolated_collection_directory_required')
    return data,data/'research_baseline.db'

def dump(path,value):atomic_write(path,(json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode('utf8'))
def read(path):return json.loads(path.read_text(encoding='utf8'))

@dataclass(frozen=True)
class SearchConfig(BaselineConfig):
    pilot: bool=False
    keyword_indices: tuple=(8,)
    selected_sorts: tuple=('综合',)
    search_result_limit: int=20

    def __post_init__(self):
        super().__post_init__()
        if (not self.keyword_indices or len(set(self.keyword_indices))!=len(self.keyword_indices)
            or any(type(i) is not int or i not in range(10) for i in self.keyword_indices)
            or not self.selected_sorts or len(set(self.selected_sorts))!=len(self.selected_sorts)
            or any(s not in SORTS.values() for s in self.selected_sorts) or self.search_result_limit!=20):
            raise ValueError('无效搜索配置')

    @property
    def keywords(self):return tuple(self.category+SUFFIXES[i] for i in sorted(self.keyword_indices))
    @property
    def sorts(self):return self.selected_sorts
    def persisted(self):
        value=super().persisted()
        value.update(keyword_indices=list(self.keyword_indices),selected_sorts=list(self.selected_sorts))
        return value

def job_path(data,key):
    uuid.UUID(key)
    return Path(data)/'mvp_jobs'/key/'job.json'

def prepare(category,indices,sorts,key=None,*,data=None,db=None):
    data,db=(Path(data),Path(db)) if data is not None else locations()
    if not db.is_file():raise ValueError('现有采集数据库不存在；不会创建平行数据库')
    config=SearchConfig(category=category.strip(),keyword_indices=tuple(indices),selected_sorts=tuple(sorts))
    key=key or str(uuid.uuid4());path=job_path(data,key)
    with single_writer(data):
        if path.exists():
            old=read(path)
            if old['config']!=config.persisted():raise ValueError('任务标识与配置不一致')
            return old
        with closing(connect(db)) as conn:
            collector=BaselineCollector(conn,XiaohongshuMCP(None),data,config)
            run=collector.create()
            project=conn.execute('SELECT project_id FROM collection_plans p JOIN collection_runs r USING(plan_id) WHERE run_id=?',(run,)).fetchone()[0]
        job=dict(key=key,run_id=run,project_id=project,config=config.persisted(),database=str(db),data_dir=str(data),status='prepared',created_at=utc_now(),
                 pacing_policy=MVP_PACING.persisted())
        dump(path,job)
    return job

def config_for(job):
    fields=SearchConfig.__dataclass_fields__
    return SearchConfig(**{k:v for k,v in job['config'].items() if k in fields})

def launch(job,*,resume=False,retry_failed_task_ids=()):
    path=job_path(job['data_dir'],job['key'])
    with single_writer(path.parent):
        current=read(path)
        if not resume and current['status']!='prepared':return
        if resume and current['status'] not in ('blocked','paused','error','completed'):raise ValueError('当前任务不可恢复')
        if retry_failed_task_ids:
            eligible={r['task_id'] for r in progress(current)['errors'] if r['task_type']=='feed_detail'
                      and r.get('task_status',r['status'])=='failed' and r['status']=='failed'
                      and r['http_status'] in (500,502,503,504)}
            if not set(retry_failed_task_ids).issubset(eligible):raise ValueError('只能重试已记录的服务端失败；超时或登录问题仍需先检查')
        current['retry_failed_task_ids']=list(retry_failed_task_ids)
        current.pop('finished_at',None)
        current.setdefault('pacing_policy',pacing_for(current).persisted())
        current.update(status='starting',worker_started_at=utc_now());dump(path,current)
        try:
            with (path.parent/'worker.log').open('ab') as log:
                process=subprocess.Popen([sys.executable,'-X','utf8','-m','marketlens.research.mvp_collection','--job',str(path)],
                    cwd=ROOT,stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            # Worker owns subsequent state; no post-launch stale-state overwrite.
        except OSError:
            current.update(status='error',reason='WorkerLaunchFailed');dump(path,current);raise

def execute(path,adapter=None):
    job=read(path);data=Path(job['data_dir']);db=Path(job['database'])
    try:
        with single_writer(data),closing(connect(db)) as conn:
            job.setdefault('pacing_policy',pacing_for(job).persisted())
            adapter=adapter or XiaohongshuMCP(load_auth())
            info,version=adapter.preflight()
            if not info['ready']:
                job.update(status='blocked',reason='MCP 未连接或未登录',preflight=info,finished_at=utc_now());dump(path,job);return
            job.update(status='running',reason=None);dump(path,job)
            cache=AccessCache(data/'private_access',db) if os.name=='nt' else None
            collector=collector_for(conn,adapter,data,job,access_cache=cache)
            result=collector.run(version,run_id=job['run_id'],stage='search')
            if collector.phase(job['run_id'])['search_complete']:
                result=collector.run(run_id=job['run_id'],stage='details')
            job.update(status='completed' if result['result'] in ('SUCCESS','PARTIAL','ALREADY_CLOSED') else 'blocked',reason=result.get('reason'),finished_at=utc_now())
            dump(path,job)
    except Exception as exc:
        job.update(status='error',reason=type(exc).__name__,finished_at=utc_now());dump(path,job)

def progress(job):
    with closing(connect(Path(job['database']),readonly=True)) as c:
        c.execute('BEGIN')  # All counters describe the same committed snapshot.
        run=job['run_id']
        requests=[dict(r) for r in c.execute('SELECT keyword,sort_method,status FROM search_requests WHERE run_id=? ORDER BY sequence_no',(run,))]
        hits=c.execute('SELECT count(*),count(DISTINCT post_id) FROM search_hits JOIN search_requests USING(search_request_id) WHERE run_id=?',(run,)).fetchone()
        details=dict(c.execute("SELECT status,count(*) FROM collection_tasks WHERE run_id=? AND task_type='feed_detail' GROUP BY status",(run,)).fetchall())
        attempts=[dict(r) for r in c.execute('''
            SELECT t.task_id,t.task_type,t.status AS task_status,p.source_post_id,
                   a.status,a.error_type,a.http_status,
                   (SELECT h.card_title FROM search_hits h JOIN search_requests q USING(search_request_id)
                    WHERE q.run_id=t.run_id AND h.post_id=t.post_id AND trim(h.card_title)<>''
                    ORDER BY h.search_hit_id LIMIT 1) AS post_title
            FROM collection_attempts a JOIN collection_tasks t USING(task_id)
            LEFT JOIN posts p USING(post_id)
            WHERE t.run_id=? AND a.status<>'succeeded' AND t.status<>'succeeded'
              AND a.attempt_id=(SELECT max(b.attempt_id) FROM collection_attempts b WHERE b.task_id=t.task_id)
            ORDER BY t.sequence_no,t.task_id
        ''',(run,))]
        current=next((r for r in requests if r['status']=='running'),None)
        running=c.execute("SELECT t.task_type,p.source_post_id FROM collection_tasks t LEFT JOIN posts p USING(post_id) WHERE t.run_id=? AND t.status='running' ORDER BY t.sequence_no LIMIT 1",(run,)).fetchone()
        attempted=c.execute("SELECT count(DISTINCT t.task_id) FROM collection_tasks t JOIN collection_attempts a USING(task_id) WHERE t.run_id=? AND t.task_type='feed_detail'",(run,)).fetchone()[0]
        waiting=None
        if job['status'] in ('starting','running'):
            # Only the final complete journal event can represent a current wait.
            # A concurrently appended partial line is ignored until the next poll.
            path=Path(job['data_dir'])/'logs'/f'detail_pacing_{run}.jsonl'
            try:
                with path.open('rb') as handle:
                    handle.seek(0,2);size=handle.tell();handle.seek(max(0,size-16384))
                    lines=handle.read().split(b'\n')[:-1]
                event=json.loads(lines[-1]) if lines else {}
                if event.get('run_id')==run and event.get('event')=='wait_started':
                    import time
                    remaining=max(0,int(event['not_before']-time.time()+.999))
                    if remaining:waiting=dict(phase=event.get('phase'),seconds=remaining)
            except (OSError,ValueError,KeyError,TypeError):pass
        return dict(search_done=sum(r['status']=='succeeded' for r in requests),search_total=len(requests),hits=hits[0],unique=hits[1],
                    details_done=details.get('succeeded',0),details_failed=details.get('failed',0),
                    details_total=sum(details.values()),details_cancelled=details.get('cancelled',0),
                    details_pending=details.get('pending',0),details_running=details.get('running',0),
                    details_review=details.get('partial',0),details_attempted=attempted,
                    details_settled=sum(details.get(s,0) for s in ('succeeded','failed','cancelled')),
                    current=current,running=dict(running) if running else None,waiting=waiting,requests=requests,errors=attempts)

def recover_stopped_worker(job):
    """Explicit recovery only, under the same collector lock; never replay I/O."""
    path=job_path(job['data_dir'],job['key'])
    with single_writer(Path(job['data_dir'])):
        current=read(path)
        if current['status'] not in ('starting','running'):raise ValueError('任务不需要中断检查')
        current.update(status='blocked',reason='Worker 已停止；恢复将沿用原请求记录，结果不确定时仍会阻断',finished_at=utc_now())
        dump(path,current)

def results(job, *, snapshot_id=None):
    with closing(connect(Path(job['database']),readonly=True)) as c:
        return read_run(c,job['project_id'],job['run_id'],Path(job['data_dir']),snapshot_id=snapshot_id)

def saved_post_url(job,post):
    """Only a URL actually stored in this snapshot's verified raw artifact."""
    from marketlens.annotation.product_catalog_view import trusted_link
    with closing(connect(Path(job['database']),readonly=True)) as c:
        row=c.execute('SELECT file_path,sha256 FROM raw_artifacts WHERE raw_artifact_id=?',(post['raw_artifact_id'],)).fetchone()
    if not row:return None
    raw=Path(row['file_path']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=row['sha256']:raise ValueError('原始证据校验失败')
    def find(value):
        if isinstance(value,dict):
            for v in value.values():yield from find(v)
        elif isinstance(value,list):
            for v in value:yield from find(v)
        elif isinstance(value,str) and trusted_link(value) and post['source_post_id'] in urlparse(value).path.split('/'):
            yield value
    return next(find(json.loads(raw)),None)

def sorted_posts(posts,metric):
    return sorted(posts,key=lambda p:(p.get(metric) is not None,p.get(metric) or 0,-p['post_id']),reverse=True)

def post_key(post):return f"{post['post_id']}:{post['snapshot_id']}"

def analysis_input(job,selected):
    """Existing Run export manifest plus stable selected member references."""
    rows=results(job);wanted=set(selected);posts=[p for p in rows['posts'] if post_key(p) in wanted]
    if not posts or wanted!={post_key(p) for p in posts}:raise ValueError('选择包含失败或不属于当前 Run 的快照')
    output=job_path(job['data_dir'],job['key']).parent/'exports'
    with single_writer(Path(job['data_dir'])),closing(connect(Path(job['database']),readonly=True)) as c:
        export_run(c,job['project_id'],job['run_id'],Path(job['data_dir']),output)
    manifest=output/'export_manifest.json'
    value=dict(collection_run_id=job['run_id'],project_id=job['project_id'],category=job['config']['category'],
               source_database=job['database'],run_export_manifest=str(manifest),manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
               selected_posts=[dict(post_id=p['post_id'],source_post_id=p['source_post_id'],snapshot_id=p['snapshot_id'],
                                    source_url=saved_post_url(job,p)) for p in posts],status='frozen_for_extraction')
    # Version selected handoffs by content; never overwrite a previous selection.
    digest=hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
    target=output/f'selection_{digest}.json'
    if not target.exists():dump(target,value)
    return target,value

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--job',type=Path,required=True)
    execute(parser.parse_args().job)
