"""Real Python action bindings, using synthetic rows and a component transport stub."""
import uuid
from types import SimpleNamespace
from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest
from marketlens.ui import consumer_design as ui,consumer_views as views


def test_progress_distinguishes_partial_completion_waiting_and_blocked():
    job=dict(status='completed',created_at=ui.service.utc_now(),config=dict(category='腮红'))
    p=dict(search_done=1,search_total=1,hits=20,unique=18,details_done=15,details_failed=2,
           details_total=18,details_settled=17,details_pending=1,errors=[])
    html=views.progress_html(job,p)
    assert '本轮结束 · 部分未成功' in html and '17 / 18 · 已处理' in html
    assert '成功 15 · 失败 2 · 跳过 0 · 待处理 1' in html
    job['status']='blocked';job['reason']='需要登录';p['current']=dict(keyword='错误的下一项',sort_method='综合')
    assert '连接或登录需要检查' in views.progress_html(job,p)
    assert '错误的下一项' not in views.progress_html(job,p)
    job['status']='running';p['waiting']=dict(phase='batch',seconds=42)
    html=views.progress_html(job,p)
    assert '批次休息，还需约 42 秒' in html
    p['waiting']=None;p['current']=None;p['details_settled']=18;p['details_done']=16
    assert '正在完成图片保存与任务收尾' in views.progress_html(job,p)

def test_interrupted_search_groups_recovery_and_retains_progress():
    job=dict(status='blocked',reason='RequestOrIngestionFailed',created_at=ui.service.utc_now(),
             config=dict(category='粉底液',keyword_indices=[0,1]))
    p=dict(search_done=1,search_total=2,hits=20,unique=20,details_done=0,details_failed=0,
           details_total=20,errors=[dict(task_id=1,task_type='search',status='failed',
                                       error_type='<service error>',http_status=500)])
    html=views.progress_html(job,p)
    assert '已中断 · 待处理' in html and '搜索请求暂时中断' in html
    assert 'HTTP 500' in html and '无需重新开始本轮搜索' in html
    assert html.count('data-action="resume"')==1
    assert 'class="primary" data-action="resume"' in html
    assert 'data-action="nav" data-value="settings"' in html
    assert html.index('class="interruption"') < html.index('class="progress-note"')
    assert '<service error>' not in html
    assert '查看异常详情' not in html and '失败及尚未完成的请求' not in html
    p.update(search_done=2,details_done=7)
    html=views.progress_html(job,p)
    assert '帖子详情采集暂时中断' in html and '已成功采集 <strong>7 篇</strong>' in html
    p['errors'][0]['http_status']=401
    assert '连接或登录需要检查' in views.progress_html(job,p)


def test_partial_collection_keeps_successes_and_does_not_offer_whole_run_resume():
    job=dict(status='completed',created_at=ui.service.utc_now(),config=dict(category='粉底液'))
    p=dict(search_done=50,search_total=50,hits=975,unique=487,details_done=462,details_failed=0,
           details_total=464,details_settled=463,details_cancelled=1,details_review=1,
           errors=[dict(task_id=1,task_type='feed_detail',status='partial',post_title='<粉底液测评>',error_type='Timeout',http_status=None)])
    html=views.progress_html(job,p)
    assert '本轮采集结束，部分帖子未成功' in html
    assert '已保留 462 篇' in html and 'data-action="resume"' not in html
    assert '失败及尚未完成的请求' not in html and 'data-action="retry"' not in html
    assert '查看未成功帖子（1 篇）' in html and '<dialog class="unsuccessful-dialog"' in html
    assert '&lt;粉底液测评&gt;' in html and '请求超时，结果待核对' in html and '暂不可重试' in html
    p['errors'].append(dict(task_id=2,task_type='feed_detail',status='failed',http_status=503))
    assert 'data-action="retry" data-value="2"' in views.progress_html(job,p)
    job['status']='running';p['details_failed']=1
    html=views.progress_html(job,p)
    assert '其余采集仍在继续' in html and 'data-action="resume"' not in html
    assert 'data-action="retry"' not in html


@pytest.fixture
def screen(monkeypatch,tmp_path):
    key=str(uuid.uuid4())
    job=dict(key=key,data_dir=str(tmp_path),database=str(tmp_path/'unused.db'),run_id=7,project_id=1,
        status='completed',config=dict(category='腮红',keyword_indices=[8],selected_sorts=['综合']),created_at=ui.service.utc_now())
    ui.service.dump(ui.service.job_path(tmp_path,key),job)
    posts=[dict(post_id=i,snapshot_id=i+100,source_post_id='p'+str(i),title='真实原标题 '+str(i),description='<原始正文>',likes_count=i,favorites_count=45-i,comments_count=i,search_hits=[]) for i in range(1,46)]
    progress=dict(search_done=1,search_total=2,hits=45,unique=45,details_done=45,details_failed=0,details_total=50,details_settled=45,current=None,errors=[])
    reads=[];events=[];renders=[];calls=[]
    def component(**kwargs):
        renders.append(kwargs['data']);return SimpleNamespace(action=events.pop(0) if events else None)
    def results(job):reads.append(1);return dict(posts=posts.copy(),comments=[],media=[])
    monkeypatch.setattr(ui,'HOME',component);monkeypatch.setattr(ui,'RESULTS',component)
    monkeypatch.setattr(ui.service,'locations',lambda:(tmp_path,tmp_path/'unused.db'))
    monkeypatch.setattr(ui.service,'results',results)
    monkeypatch.setattr(ui.service,'progress',lambda job:progress)
    monkeypatch.setattr(ui.service,'saved_post_url',lambda *a:None)
    monkeypatch.setattr(ui.service,'launch',lambda job,**kwargs:calls.append(('launch',job['key'],kwargs)))
    monkeypatch.setattr(ui.service,'prepare',lambda category,indices,sorts,key:(calls.append(('prepare',category,indices,sorts,key)) or job))
    monkeypatch.setattr(ui,'check_login',lambda:'not_logged_in')
    a=AppTest.from_file(Path(__file__).resolve().parents[2]/'mvp_app.py',default_timeout=20)
    def send(action,value=None,**extra):
        events.append(dict(action=action,value=value,nonce=str(uuid.uuid4()),**extra));a.run();assert not a.exception
        return renders[-1]
    return SimpleNamespace(app=a,send=send,job=job,posts=posts,progress=progress,reads=reads,calls=calls,renders=renders,events=events)

def test_current_search_analysis_archive_links_exact_saved_run(screen, monkeypatch, tmp_path):
    from marketlens.batch import mvp_analysis as batch
    from marketlens.ui import analysis_mvp

    def run(uid, position, selected, count, *, status='completed'):
        directory=tmp_path/uid
        directory.mkdir()
        report=directory/'report.json'
        ui.service.dump(report,{'run_id':uid,'page':{'brand_name_groups':count}})
        ui.service.dump(directory/'latest.json',{'report':str(report)})
        return dict(run_id=uid,creation_order=position,root=str(tmp_path),status=status,has_result=status!='prepared',
                    selected_posts=[screen.posts[i] for i in selected],updated='2026-12-07T02:00:00Z')

    saved=[run('second',2,[2,3],7,status='completed_with_failures'),run('first',1,[0],3),run('draft',3,[4],0,status='prepared')]
    opened=[]
    def history(job):
        assert job['key']==screen.job['key']
        return saved
    monkeypatch.setattr(batch,'analysis_history',history)
    monkeypatch.setattr(ui,'INSIGHTS',ui.RESULTS)
    def analysis_page(rid, *, insights, fallback_navigation, show_recovery_banner):
        opened.append(rid)
        insights(dict(run_id=rid,selected_posts=[]))

    monkeypatch.setattr(analysis_mvp,'analysis_page',analysis_page)
    monkeypatch.setattr(batch,'scoped_insights',lambda d:dict(posts=[],facts=[],products=[],identity_catalog={}))
    screen.app.query_params['job']=screen.job['key']
    screen.app.run()
    page=screen.send('analysis-history')
    html=page['html']
    assert page['screen']=='analysis-history' and html.index('-002')<html.index('-001')
    assert '真实原标题 3' in html and '真实原标题 1' in html and '真实原标题 5' not in html
    assert '部分完成' in html and '<b>7</b> 个' in html and 'aria-expanded="false"' in html
    assert '不属于本轮搜索' in screen.send('open-analysis-result','outside')['html']
    page=screen.send('open-analysis-result','first')
    assert opened[-1]=='first' and screen.app.query_params['analysis']=='first'
    assert 'data-action="leave-analysis"' in page['html'] and '返回本轮分析记录' in page['html']
    pin=screen.posts[0]
    screen.app.session_state['insight_source_scope']=(screen.job['key'],{pin['source_post_id']:pin})
    scoped_reads=[]
    def source_results(job, *, snapshot_id):
        scoped_reads.append(snapshot_id)
        return dict(posts=[pin],comments=[],media=[])
    monkeypatch.setattr(ui.service,'results',source_results)
    source=screen.send('insight-source',pin['source_post_id'])
    assert source['screen']=='detail' and screen.app.query_params['view']=='source'
    assert pin['title'] in source['html'] and source['html'].count('← 返回')==1
    screen.send('image',0)
    assert scoped_reads==[pin['snapshot_id']]
    screen.send('return-analysis')
    assert screen.app.query_params['analysis']=='first'
    screen.app.session_state['insight_state']={'brand':'previous','product':'previous-product','query':'previous-query'}
    screen.send('leave-analysis')
    assert screen.app.query_params['view']=='analysis-history' and 'analysis' not in screen.app.query_params
    page=screen.send('open-analysis-result','first')
    assert screen.app.session_state['insight_state']=={} and '品牌列表' in page['html']
    screen.send('leave-analysis')
    screen.send('return-job')
    assert 'view' not in screen.app.query_params and not screen.calls


def test_launch_requires_actual_login_and_continues_pending_config(screen,monkeypatch):
    s=screen;s.app.run();assert not s.app.exception and not s.calls
    config=dict(category='腮红',keywords=[8],sorts=['综合排序'])
    rendered=s.send('start',config=config)
    assert '请先登录小红书' in rendered['html'] and not s.calls
    pending=s.app.session_state['design_pending']['key']
    s.send('nav','settings')
    monkeypatch.setattr(ui,'check_login',lambda:'logged_in')
    # status() normally saves this state while checking MCP.
    s.app.session_state['xhs_status']='logged_in'
    rendered=s.send('login-check')
    assert rendered['screen']=='results' and s.app.query_params['job']==s.job['key']
    assert s.calls[0]==('prepare','腮红',[8],['综合'],pending)
    assert len([c for c in s.calls if c[0]=='launch'])==1
    s.app.run();assert len(s.calls)==2  # no duplicate launch on refresh

@pytest.mark.parametrize(('state', 'message'), [
    ('logged_in', '已登录，无需扫码'),
    ('unavailable', '本机小红书采集服务未连接'),
])
def test_qr_button_reports_when_no_qr_is_needed_or_available(screen, monkeypatch, state, message):
    screen.app.run()
    screen.send('nav', 'settings')
    monkeypatch.setattr(ui.xhs_connection, 'status', lambda: state)
    monkeypatch.setattr(ui.xhs_connection, 'client', lambda: pytest.fail('Should not request a QR code'))
    rendered = screen.send('login-qr')
    assert message in rendered['html']
    assert not screen.calls


def test_login_dialog_can_return_to_the_current_job(screen, monkeypatch):
    screen.app.query_params['job'] = screen.job['key']
    screen.app.run()
    screen.send('nav', 'settings')
    monkeypatch.setattr(ui.xhs_connection, 'status', lambda: 'logged_in')
    rendered = screen.send('login-qr')
    assert 'settings-login-dialog' in rendered['html']
    assert '>返回任务</button>' in rendered['html']
    assert screen.send('return-job')['screen'] == 'results'
    assert screen.app.query_params['job'] == screen.job['key']


def test_snapshot_pagination_selection_detail_and_refresh_are_read_only(screen):
    s=screen;s.app.query_params['job']=s.job['key'];s.app.run();assert not s.app.exception
    assert s.renders[-1]['progress'].count('aria-valuenow="50"')==1
    assert 'aria-valuenow="90"' in s.renders[-1]['progress']
    s.send('select-none');s.send('choose','1:101',checked=True)
    s.send('sort','favorites_count');rendered=s.send('page',2)
    assert '显示 21–40 / 45' in rendered['html'] and '<select id="page-select"' in rendered['html']
    assert '已选择 <strong>1</strong>' in rendered['html']
    rendered=s.send('preview','1:101');assert '原始正文' in rendered['html'] and '&lt;原始正文&gt;' in rendered['html']
    assert '没有已验证的本地图片' in rendered['html']
    s.send('step-post',1);assert s.app.session_state['design_preview']=='2:102'
    s.send('back-list');assert s.app.session_state['design_page']==2
    assert len(s.reads)==1 and not s.calls
    s.send('refresh');assert len(s.reads)==2 and not s.calls

def test_invalid_post_and_premature_extraction_cannot_cross_job_boundary(screen):
    s=screen;s.app.query_params['job']=s.job['key'];s.app.run()
    rendered=s.send('choose','999:999',checked=True)
    assert '不属于当前列表' in rendered['html'] and not s.calls
    s.job['status']='running';ui.service.dump(ui.service.job_path(s.job['data_dir'],s.job['key']),s.job)
    rendered=s.send('extract');assert '等待采集停止' in rendered['html']
    assert s.app.query_params.get('view')!='extract' and not s.calls

def test_browser_view_restore_is_validated_and_never_launches_collection(screen):
    s=screen;s.app.query_params['job']=s.job['key'];s.app.run()
    rendered=s.send('restore-view',dict(selected=['1:101','999:999'],manual=True,sort='likes_count',descending=False,page=2))
    assert '已选择 <strong>1</strong>' in rendered['html']
    assert s.app.session_state['design_page']==2 and not s.calls
    # A duplicate restore cannot overwrite newer choices.
    s.send('choose','2:102',checked=True)
    rendered=s.send('restore-view',dict(selected=[],manual=True,page=1))
    assert '已选择 <strong>2</strong>' in rendered['html'] and s.app.session_state['design_page']==2

def test_active_progress_polls_but_detail_and_completed_tasks_do_not(screen,monkeypatch):
    import streamlit as st
    original=st.fragment;intervals=[]
    def fragment(*args,**kwargs):
        intervals.append(kwargs.get('run_every'));return original(*args,**kwargs)
    monkeypatch.setattr(st,'fragment',fragment)
    s=screen;s.job['status']='running';ui.service.dump(ui.service.job_path(s.job['data_dir'],s.job['key']),s.job)
    s.app.query_params['job']=s.job['key'];s.app.run();assert not s.app.exception and intervals[-1]=='3s'
    s.send('preview','1:101');assert intervals[-1] is None
    s.send('back-list');assert intervals[-1]=='3s'
    s.job['status']='completed';ui.service.dump(ui.service.job_path(s.job['data_dir'],s.job['key']),s.job)
    s.app.run();assert not s.app.exception and intervals[-1] is None and len(s.reads)==1 and not s.calls

def test_saved_key_survives_a_fresh_session_without_echo_or_implicit_test(screen, monkeypatch):
    from marketlens.ui import analysis_mvp
    monkeypatch.setattr(analysis_mvp, '_saved_key', ('', 'unset'))
    monkeypatch.setattr(analysis_mvp.service, 'test_key', lambda key: pytest.fail('Save must not test'))
    screen.send('nav', 'settings')
    rendered = screen.send('save-key', api_key='synthetic-session-secret')
    assert '已保存 · 待测试' in rendered['html']
    fresh = AppTest.from_file(Path(__file__).resolve().parents[2] / 'mvp_app.py')
    fresh.query_params['view'] = 'settings'
    fresh.run()
    assert not fresh.exception
    html = screen.renders[-1]['html']
    assert '已保存 · 待测试' in html and 'synthetic-session-secret' not in html
    assert analysis_mvp.saved_key()[0] == 'synthetic-session-secret'


def test_key_test_feedback_and_saving_tested_input(screen, monkeypatch):
    from marketlens.ui import analysis_mvp
    monkeypatch.setattr(analysis_mvp, '_saved_key', ('', 'unset'))
    monkeypatch.setattr(analysis_mvp.service, 'test_key', lambda key: {
        'ok': key == 'synthetic-good-key', 'error': '认证失败',
    })
    screen.send('nav', 'settings')
    assert '配置失败' in screen.send('test-key', api_key='synthetic-bad-key')['html']
    assert '已成功配置' in screen.send('test-key', api_key='synthetic-good-key')['html']
    assert analysis_mvp.saved_key() == ('', 'unset')
    html = screen.send('save-key')['html']
    assert '已成功配置' in html and 'synthetic-good-key' not in html
    assert analysis_mvp.saved_key() == ('synthetic-good-key', 'verified')

def test_extract_opens_confirmation_over_selected_posts(screen,monkeypatch):
    from marketlens.ui import analysis_mvp
    monkeypatch.setattr(analysis_mvp.service,'analysis_history',lambda *args:[])
    estimates=[]
    def preview(job,selected):
        estimates.append(tuple(selected))
        return dict(model='qwen3.8-flash',estimated_extraction_cny=.04,compatible_extractions=0)
    monkeypatch.setattr(analysis_mvp.service,'preview_selection',preview)
    monkeypatch.setattr(analysis_mvp.service,'prepare',lambda *a,**k:pytest.fail('Unexpected task creation'))
    screen.app.query_params['job']=screen.job['key']
    screen.app.run()
    screen.send('select-none');screen.send('choose','2:102',checked=True)
    assert screen.send('extract')['screen']=='results'
    assert 'view' not in screen.app.query_params and 'analysis' not in screen.app.query_params
    assert any(button.label=='确认产品提取' for button in screen.app.button)
    assert not any(button.label=='开始产品提取' for button in screen.app.button)
    assert screen.app.number_input(key='analysis_budget').value==1.0 and not screen.calls
    assert estimates==[('2:102',)]
    next(b for b in screen.app.button if b.label=='← 返回选择').click().run()
    assert not screen.app.exception and not screen.app.number_input
    assert screen.app.session_state['design_selection'][screen.job['key']]=={'2:102'}

@pytest.mark.parametrize(('budget','key','authorized'),[(2.5,'synthetic-key',True),(0.0,'synthetic-key',False),(2.5,'',None)])
def test_extraction_confirm_authorizes_only_the_selected_budget(screen,monkeypatch,budget,key,authorized):
    from marketlens.ui import analysis_mvp
    from marketlens.ui.analysis_mvp import service

    calls=[]
    monkeypatch.setattr(analysis_mvp,'current_key',lambda:key)
    monkeypatch.setattr(analysis_mvp,'analysis_page',lambda *args,**kwargs:None)
    monkeypatch.setattr(service,'analysis_history',lambda *args:[])
    monkeypatch.setattr(service,'preview_selection',lambda *args:dict(model='qwen3.8-flash',
                        estimated_extraction_cny=.04,compatible_extractions=0,options={}))

    def prepare(job, selected, *, budget, options):
        calls.append(('prepare',budget))
        return dict(run_id='prepared',budget_cny=budget)

    def start(descriptor, submitted_key, *, authorized):
        calls.append(('start',submitted_key,authorized))
        return True

    monkeypatch.setattr(service,'prepare',prepare)
    monkeypatch.setattr(service,'start',start)
    screen.app.query_params['job']=screen.job['key']
    screen.app.run()
    screen.send('extract')
    screen.app.number_input(key='analysis_budget').set_value(budget).run()
    assert not calls and not screen.app.checkbox
    next(b for b in screen.app.button if b.label=='确认产品提取').click().run()
    assert not screen.app.exception
    if authorized is None:
        assert not calls and any('填写 API Key' in warning.value for warning in screen.app.warning)
    else:
        assert calls==[('prepare',budget),('start',key if authorized else None,authorized)]
        assert screen.app.query_params['analysis']=='prepared'


def test_400_posts_fit_page_selector_and_escape_untrusted_content():
    posts=[dict(post_id=i,snapshot_id=i,title='<script>alert(1)</script>',likes_count=1,favorites_count=None,comments_count=2) for i in range(400)]
    html=views.results_html(dict(status='completed'),posts,[],metric='default',page=20,descending=True)
    assert html.count('<option ')==20 and '显示 381–400 / 400' in html
    assert '<script>' not in html and '&lt;script&gt;' in html
    assert views.sort_posts([dict(likes_count=None),dict(likes_count=2),dict(likes_count=1)],'likes_count',False)[-1]['likes_count'] is None

def test_search_configuration_rejects_unrecognized_and_duplicate_inputs():
    for config in [dict(category='腮红',keywords=[8,8],sorts=['综合排序']),dict(category='腮红',keywords=[8],sorts=['bad']),dict(category='',keywords=[8],sorts=['综合排序'])]:
        with pytest.raises(ValueError):views.validate_config(config)
