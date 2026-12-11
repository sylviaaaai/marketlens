import json
from contextlib import closing
from pathlib import Path
import pytest
from marketlens.research import mvp_collection as m
from marketlens.research.database import initialize,connect
from marketlens.research.baseline_collector import BaselineCollector
from marketlens.adapters.xiaohongshu_mcp import XiaohongshuMCP
from test_smoke import response,detail

SYNTHETIC_BODY='测试牌腮红很好用。'

class Adapter(XiaohongshuMCP):
    def __init__(self):super().__init__('fake');self.search_calls=[];self.detail_calls=[]
    def search(self,keyword,filters):
        self.search_calls.append((keyword,filters))
        return response(dict(success=True,data=dict(feeds=[dict(id=f'p{i%3}',xsecToken='fake',noteCard=dict(type='normal')) for i in range(25)])))
    def detail(self,sid,token,**opts):
        assert opts==dict(comment_target=20)
        self.detail_calls.append(sid);payload=detail(sid)
        payload['data']['data']['note'].update(title='原始标题',desc=SYNTHETIC_BODY,imageList=[])
        if sid=='p0':payload['data']['data']['note']['shareUrl']='https://www.xiaohongshu.com/explore/p0'
        if sid=='p1':payload['data']['data']['note']['shareUrl']='https://www.xiaohongshu.com/explore/wrong-id'
        return response(payload,'/api/v1/feeds/detail')

@pytest.fixture
def collected(tmp_path):
    db=tmp_path/'research.db';initialize(db).close()
    job=m.prepare('腮红',[8],['综合'],data=tmp_path,db=db)
    adapter=Adapter()
    with closing(connect(db)) as c:
        collector=BaselineCollector(c,adapter,tmp_path,m.SearchConfig(category='腮红',interval_seconds=0))
        # Task plan must exactly match configuration, including interval.
        # Real prepare uses the default pacing; patch sleep rather than the Plan.
        collector.config=m.config_for(job)
        import unittest.mock
        with unittest.mock.patch('marketlens.research.baseline_collector.time.sleep'):
            collector.run(run_id=job['run_id'],stage='search')
            collector.run(run_id=job['run_id'],stage='details')
    job['status']='completed';m.dump(m.job_path(tmp_path,job['key']),job)
    return job,adapter

def test_templates_defaults_and_strict_validation():
    cfg=m.SearchConfig(category='腮红')
    assert cfg.keywords==('腮红',) and cfg.sorts==('综合',)
    cfg=m.SearchConfig(category='口红',keyword_indices=tuple(range(10)))
    assert cfg.keywords[0]=='口红使用感受' and cfg.keywords[8]=='口红' and cfg.keywords[-1]=='口红购买'
    for kwargs in (dict(keyword_indices=()),dict(selected_sorts=()),dict(search_result_limit=21),dict(selected_sorts=('bogus',))):
        with pytest.raises(ValueError):m.SearchConfig(**kwargs)


def test_multiple_keywords_and_sort_orders_create_distinct_scheduled_requests(tmp_path):
    db=tmp_path/'research.db';initialize(db).close()
    job=m.prepare('护手霜',[0,8],['综合','最新','最多收藏'],data=tmp_path,db=db)
    assert job['project_id']>0 and job['run_id']>0
    plan=m.progress(job)
    assert {(r['keyword'],r['sort_method']) for r in plan['requests']}=={
        ('护手霜使用感受','综合'),('护手霜使用感受','最新'),('护手霜','综合'),('护手霜','最新'),
        ('护手霜使用感受','最多收藏'),('护手霜','最多收藏')}
    with closing(connect(db)) as conn:
        filters=[json.loads(r[0]) for r in conn.execute(
            "SELECT filters_json FROM search_requests WHERE run_id=? AND sort_method=?",
            (job['run_id'],'最多收藏'))]
    assert filters==[{'sort_by':'最多收藏','note_type':'图文'}]*2

def test_cap_dedup_snapshot_preview_and_refresh_no_calls(collected):
    job,a=collected;p=m.progress(job);rows=m.results(job)
    assert p['hits']==20 and p['unique']==3 and p['details_done']==3
    assert p['details_total']==3 and p['details_settled']==3
    assert len(a.detail_calls)==len(set(a.detail_calls))==3
    assert a.search_calls==[('腮红',{'sort_by':'综合','note_type':'图文'})]
    assert len(rows['posts'])==3 and len(rows['comments'])==12
    assert all(p['description']==SYNTHETIC_BODY for p in rows['posts'])
    assert any(c['parent_observation_id'] for c in rows['comments'])
    for _ in range(3):m.progress(job);m.results(job)
    assert len(a.search_calls)==1
    same=m.prepare('腮红',[8],['综合'],job['key'],data=job['data_dir'],db=job['database'])
    assert same['run_id']==job['run_id']

def test_selection_uses_snapshot_and_manifest_and_rejects_failed(collected):
    job,a=collected;rows=m.results(job);key=m.post_key(rows['posts'][1])
    path,value=m.analysis_input(job,[key])
    assert len(value['selected_posts'])==1 and value['selected_posts'][0]['snapshot_id']==rows['posts'][1]['snapshot_id']
    assert Path(value['run_export_manifest']).is_file()
    export_files=list(path.parent.glob('*.jsonl'))+[Path(value['run_export_manifest'])]
    timestamps={p:p.stat().st_mtime_ns for p in export_files}
    assert m.analysis_input(job,[key])[0]==path
    assert {p:p.stat().st_mtime_ns for p in export_files}==timestamps
    _,all_selected=m.analysis_input(job,[m.post_key(p) for p in rows['posts']])
    assert {p['source_post_id']:p['source_url'] for p in all_selected['selected_posts']}=={
        'p0':'https://www.xiaohongshu.com/explore/p0','p1':None,'p2':None}
    with pytest.raises(ValueError):m.analysis_input(job,['999:999'])

def test_metric_sort_missing_values_and_stable_keys():
    posts=[dict(post_id=i,snapshot_id=i+10,likes_count=v) for i,v in enumerate((None,8,2))]
    assert [p['likes_count'] for p in m.sorted_posts(posts,'likes_count')]==[8,2,None]
    assert {m.post_key(p) for p in posts}=={'0:10','1:11','2:12'}

def test_login_failure_persists_blocked_without_search(tmp_path):
    db=tmp_path/'research.db';initialize(db).close()
    job=m.prepare('腮红',[8],['综合'],data=tmp_path,db=db)
    adapter=Adapter();adapter.preflight=lambda:(dict(ready=False),None)
    path=m.job_path(tmp_path,job['key']);m.execute(path,adapter)
    assert m.read(path)['status']=='blocked' and not adapter.search_calls and not adapter.detail_calls
    with closing(connect(db,readonly=True)) as c:
        assert c.execute('SELECT count(*) FROM collection_attempts').fetchone()[0]==0
    assert m.progress(job)['hits']==0


def test_progress_reads_running_request_and_real_scheduler_wait(tmp_path):
    import time
    from unittest.mock import patch
    db=tmp_path/'research.db';initialize(db).close()
    job=m.prepare('腮红',[8],['综合'],data=tmp_path,db=db)
    job['status']='running';a=Adapter();original=a.search
    def search(keyword,filters):
        p=m.progress(job)
        assert p['search_done']==0 and p['current']['keyword']=='腮红'
        return original(keyword,filters)
    a.search=search
    original_detail=a.detail
    def detail_call(sid,token,**opts):
        p=m.progress(job)
        assert p['running']==dict(task_type='feed_detail',source_post_id=sid)
        assert p['details_running']==1 and p['details_attempted']>=1
        return original_detail(sid,token,**opts)
    a.detail=detail_call
    with closing(connect(db)) as c,patch('marketlens.research.baseline_collector.time.sleep'):
        collector=BaselineCollector(c,a,tmp_path,m.config_for(job))
        collector.run(run_id=job['run_id'],stage='search')
        collector.run(run_id=job['run_id'],stage='details')
    path=tmp_path/'logs'/f'detail_pacing_{job["run_id"]}.jsonl'
    event=dict(run_id=job['run_id'],event='wait_started',phase='batch',not_before=time.time()+60)
    path.write_text(json.dumps(event)+'\n'+ '{"incomplete":',encoding='utf-8')
    assert 58<=m.progress(job)['waiting']['seconds']<=60
    event['event']='wait_finished';path.write_text(json.dumps(event)+'\n',encoding='utf-8')
    assert m.progress(job)['waiting'] is None
    job['status']='completed';event['event']='wait_started'
    path.write_text(json.dumps(event)+'\n',encoding='utf-8')
    assert m.progress(job)['waiting'] is None

def test_explicit_stopped_worker_check_never_calls_api(tmp_path):
    db=tmp_path/'research.db';initialize(db).close()
    job=m.prepare('腮红',[8],['综合'],data=tmp_path,db=db)
    job['status']='running';path=m.job_path(tmp_path,job['key']);m.dump(path,job)
    m.recover_stopped_worker(job)
    assert m.read(path)['status']=='blocked'
    assert m.progress(job)['search_done']==0


@pytest.mark.parametrize('status,error,message,continued',[
    (500,'HTTPError','detail unavailable',True),
    (None,'TimeoutError','timeout',True),
    (401,'HTTPError','unauthorized',False),
    (500,'HTTPError','需要登录',False),
])
def test_mvp_detail_failure_skip_keeps_evidence_and_never_auto_retries(tmp_path,status,error,message,continued):
    from unittest.mock import patch
    db=tmp_path/'research.db';initialize(db).close()
    job=m.prepare('腮红',[8],['综合'],data=tmp_path,db=db)
    a=Adapter();original=a.detail
    def failing(sid,token,**opts):
        if sid=='p0':
            a.detail_calls.append(sid)
            return response(dict(success=False,message=message),'/api/v1/feeds/detail',status,error)
        return original(sid,token,**opts)
    a.detail=failing
    with closing(connect(db)) as c,patch('marketlens.research.baseline_collector.time.sleep'):
        collector=BaselineCollector(c,a,tmp_path,m.config_for(job),skip_failed_details=True)
        collector.run(run_id=job['run_id'],stage='search')
        result=collector.run(run_id=job['run_id'],stage='details')
        assert a.detail_calls==(['p0','p1','p2'] if continued else ['p0'])
        assert result['result']==('PARTIAL' if continued else 'BLOCKED')
        assert m.progress(job)['details_failed']==1
        if continued:
            collector.run(run_id=job['run_id'],stage='details')
            assert a.detail_calls==['p0','p1','p2']
            assert m.progress(job)['details_done']==2
            assert c.execute("SELECT count(*) FROM collection_attempts a JOIN collection_tasks t USING(task_id) WHERE t.run_id=? AND a.status='failed'",(job['run_id'],)).fetchone()[0]==1
            if status==500:
                task_id=m.progress(job)['errors'][0]['task_id']
                a.detail=original
                collector.retry_failed_task_ids={task_id}
                assert collector.run(run_id=job['run_id'],stage='details')['result']=='SUCCESS'
                assert a.detail_calls==['p0','p1','p2','p0']
                assert not m.progress(job)['errors']
