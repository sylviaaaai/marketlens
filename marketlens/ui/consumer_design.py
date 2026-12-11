"""Approved consumer design bound to existing MCP/collection/analysis services.

The HTML component emits explicit actions. Python validates every action and
keeps SQLite, original snapshots and the existing worker as the authority.
"""
from pathlib import Path
import json
import sqlite3
import time
import uuid
import streamlit as st
from marketlens.research import mvp_collection as service
from marketlens.ui import consumer_views as views
from marketlens.ui import xhs_connection
from scripts.phase1d_baseline_collect import single_writer

ASSETS=views.ASSETS
def asset(name):return (ASSETS/name).read_text(encoding='utf-8')
COMMON=asset('style.css')
JS=asset('consumer.js')
HOME=st.components.v2.component('marketlens_consumer_home',html='<div id="ml-app"></div>\n',css=COMMON+'\n'+asset('marketlens-editorial.css')+'\n'+asset('consumer.css'),js=JS)
RESULTS=st.components.v2.component('marketlens_consumer_results',html='<div id="ml-app"></div>\n',css=COMMON+'\n'+asset('results.css')+'\n'+asset('results-decor.css')+'\n'+asset('consumer.css'),js=JS)
INSIGHTS=st.components.v2.component('marketlens_brand_insights',html='<div id="ml-app"></div>\n',
    css=COMMON+'\n'+asset('consumer.css')+'\n'+asset('brand-insights.css')+'\n'+asset('analysis-history.css')
    # Bare insights are embedded in Streamlit and already have a page background.
    +'\n#ml-app:has(> .ml-insights) {background:transparent}',js=JS)

def init_state():
    defaults={'design_revision':0,'design_scroll':'top','design_view':'home',
              'design_draft':dict(category='',keywords=[1,3,8],sorts=['综合排序']),
              'design_selection':{},'design_manual_selection':{},'design_page':1,
              'design_restored_jobs':set(),
              'design_sort':'default','design_descending':True,'design_image':0}
    for key,value in defaults.items():st.session_state.setdefault(key,value)

def refresh_view(top=False):
    st.session_state.design_revision+=1
    st.session_state.design_scroll='top' if top else 'preserve'

def read_job(key):
    data,_=service.locations();path=service.job_path(data,key)
    if not path.is_file():raise ValueError('搜索任务不存在。')
    return service.read(path)

def job_rows(job):
    key='collection_rows_'+job['key']
    if key not in st.session_state:st.session_state[key]=service.results(job)
    return st.session_state[key]

def chosen_posts(job,posts):
    key=job['key'];mapping=st.session_state.design_selection
    available={service.post_key(p) for p in posts}
    if key not in mapping:mapping[key]=set(available)
    else:
        old=st.session_state.get('design_known_'+key,set())
        mapping[key]&=available
        if not st.session_state.design_manual_selection.get(key):mapping[key]|=available-old
    st.session_state['design_known_'+key]=available
    return mapping[key]

def navigate(view):
    if view not in ('home','history','settings','products','analysis-history'):raise ValueError('页面不存在。')
    st.session_state.design_view=view
    st.session_state.pop('design_login_prompt',None)
    st.session_state.pop('design_login_confirmed',None)
    st.session_state.pop('design_notice',None)
    st.session_state.pop('extraction_dialog',None)
    if st.session_state.pop('return_insights',None):st.session_state.pop('design_preview',None)
    st.session_state.pop('insight_snapshot',None)
    st.session_state.pop('return_analysis',None)
    st.query_params.pop('analysis',None)
    if view=='home':
        st.query_params.clear();st.session_state.pop('design_preview',None)
        st.session_state.pop('design_pending',None)
    else:st.query_params['view']=view
    refresh_view(top=True)

def check_login():
    data,_=service.locations()
    with single_writer(data):return xhs_connection.status()

def start_pending():
    pending=st.session_state.get('design_pending')
    if not pending:return
    config=views.validate_config(pending['config'])
    job=service.prepare(config['category'],config['keywords'],[service.SORTS[s] for s in config['sorts']],pending['key'])
    service.launch(job)
    st.query_params.clear();st.query_params['job']=job['key']
    st.session_state.pop('design_pending',None)
    st.session_state.pop('design_login_prompt',None)
    st.session_state.pop('design_preview',None)
    st.session_state.design_view='results';st.session_state.design_page=1
    refresh_view(top=True)

def dispatch(event):
    """Handle one frontend trigger; polling never calls this without an action."""
    if not isinstance(event,dict) or not event.get('nonce'):return
    if event['nonce']==st.session_state.get('design_seen_event'):return
    st.session_state.design_seen_event=event['nonce']
    action=event.get('action');value=event.get('value')
    if event.get('config') is not None:
        # Preserve incomplete drafts on navigation, but only validated drafts launch.
        config=event['config']
        if isinstance(config,dict):st.session_state.design_draft=config
    st.session_state.pop('design_notice',None)
    if action=='nav':navigate(value);return
    if action=='new-search':
        st.session_state.pop('design_draft',None)
        navigate('home');return
    if action=='cancel-pending':
        st.session_state.pop('design_pending',None);st.session_state.pop('design_login_prompt',None)
        refresh_view();return
    if action=='return-job':
        if not st.query_params.get('job'):raise ValueError('没有可返回的搜索任务。')
        st.session_state.pop('design_login_confirmed',None)
        st.query_params.pop('view',None);st.query_params.pop('analysis',None)
        refresh_view(top=True);return
    if action=='leave-analysis':
        analysis=st.query_params.get('analysis')
        if not analysis:raise ValueError('没有可离开的分析任务。')
        leave_analysis(analysis);return
    if action == 'dismiss-login-result':
        st.session_state.pop('design_login_confirmed',None)
        st.session_state.pop('xhs_qr',None)
        refresh_view();return
    if action=='return-analysis':
        if route := st.session_state.pop('return_insights',None):
            st.query_params.from_dict(route)
            st.session_state.pop('insight_snapshot',None)
            st.session_state.pop('design_preview',None);refresh_view(top=True);return
        rid=st.session_state.get('return_analysis')
        if not rid:raise ValueError('没有可返回的分析任务。')
        st.query_params.pop('view',None);st.query_params['analysis']=rid
        st.session_state.pop('design_preview',None);refresh_view(top=True);return
    if action=='start':
        config=views.validate_config(event.get('config'))
        st.session_state.design_pending={'config':config,'key':str(uuid.uuid4())}
        if check_login()=='logged_in':start_pending()
        else:
            st.session_state.design_login_prompt=True
            refresh_view()
        return
    if action in ('login-check','login-qr'):
        if action=='login-qr':
            data,_=service.locations()
            with single_writer(data):
                state = xhs_connection.status()
                if state == 'unavailable':
                    raise ValueError('本机小红书采集服务未连接，请启动服务后重试。')
                qr = (
                    {'logged_in': True}
                    if state == 'logged_in'
                    else xhs_connection.parse_qr(xhs_connection.client().login_qrcode())
                )
            st.session_state.xhs_status='logged_in' if qr['logged_in'] else 'not_logged_in'
            if not qr['logged_in']:st.session_state.xhs_qr=qr
            else:st.session_state.pop('xhs_qr',None)
        else:check_login()
        st.session_state.design_login_confirmed = st.session_state.get('xhs_status') == 'logged_in'
        if st.session_state.get('xhs_status')=='logged_in' and st.session_state.get('design_pending'):start_pending()
        else:refresh_view()
        return
    if action in ('save-key','test-key'):
        from marketlens.ui import analysis_mvp
        typed = event.get('api_key', '')
        if not isinstance(typed, str) or len(typed) > 4096:
            raise ValueError('API Key 格式无效。')
        draft_key, draft_status = st.session_state.get('design_key_draft', ('', 'untested'))
        saved_key, _ = analysis_mvp.saved_key()
        key = typed.strip() or draft_key or saved_key
        if not key:
            raise ValueError('请先填写 API Key。')
        if action == 'save-key':
            analysis_mvp.remember_key(key, draft_status if key == draft_key else 'untested')
            st.session_state.pop('design_key_draft', None)
            st.session_state.pop('analysis_session_key', None)
            st.session_state.design_notice = '已保存，本次服务器运行期间有效。'
        else:
            result = analysis_mvp.service.test_key(key)
            status = 'verified' if result['ok'] else 'failed'
            if analysis_mvp.record_key_test(key, status):
                st.session_state.pop('design_key_draft', None)
            else:
                st.session_state.design_key_draft = (key, status)
            if not result['ok']:
                st.session_state.design_notice = result['error']
        refresh_view();return
    if action=='open-job':
        job=read_job(value)
        st.query_params.clear();st.query_params['job']=job['key']
        st.session_state.pop('design_preview',None);st.session_state.design_view='results';st.session_state.design_page=1
        refresh_view(top=True);return
    if action.startswith('insight-'):
        insight_action(action,value);return
    key=st.query_params.get('job')
    if not key:raise ValueError('请先打开一个搜索任务。')
    job=read_job(key)
    if st.query_params.get('view')=='source' and action=='image':
        st.session_state.design_image=max(0,int(value))
        refresh_view();return
    if action=='analysis-history':
        st.session_state.pop('design_preview',None)
        navigate('analysis-history');return
    if action=='open-analysis-result':
        from marketlens.batch.mvp_analysis import analysis_history
        if not any(r['run_id']==value and r['has_result'] for r in analysis_history(job)):
            raise ValueError('这条分析结果不属于本轮搜索或暂不可用。')
        st.session_state.insight_state={}
        st.query_params.from_dict({'job':key,'view':'analysis-history','analysis':value})
        refresh_view(top=True);return
    rows=job_rows(job);posts=rows['posts'];chosen=chosen_posts(job,posts)
    available={service.post_key(p) for p in posts}
    ordered=views.sort_posts(posts,st.session_state.design_sort,st.session_state.design_descending)
    visible,page,_=views.page_posts(ordered,st.session_state.design_page)
    st.session_state.design_page=page
    if action=='restore-view':
        saved=value if isinstance(value,dict) else {}
        if key not in st.session_state.design_restored_jobs:
            if saved.get('manual') is True:
                ids=saved.get('selected',[])
                if isinstance(ids,list):chosen.intersection_update({v for v in ids if isinstance(v,str)})
                st.session_state.design_manual_selection[key]=True
            metric=saved.get('sort','default')
            if metric in ('default','comments_count','likes_count','favorites_count'):st.session_state.design_sort=metric
            st.session_state.design_descending=saved.get('descending',True) is not False
            try:page_number=int(saved.get('page',1))
            except (ValueError,TypeError):page_number=1
            st.session_state.design_page=views.page_posts(ordered,page_number)[1]
            st.session_state.design_restored_jobs.add(key)
    elif action=='refresh':st.session_state.pop('collection_rows_'+key,None)
    elif action=='sort':
        if value not in ('default','comments_count','likes_count','favorites_count'):raise ValueError('排序无效。')
        st.session_state.design_descending=not st.session_state.design_descending if value==st.session_state.design_sort else True
        st.session_state.design_sort=value;st.session_state.design_page=1
    elif action=='page':st.session_state.design_page=views.page_posts(ordered,int(value))[1]
    elif action in ('select-all','select-none','choose','choose-page'):
        if action=='choose' and value not in available:raise ValueError('此帖子不属于当前列表。')
        target=available if action.startswith('select-') else {service.post_key(p) for p in visible} if action=='choose-page' else {value}
        enabled=action=='select-all' or action in ('choose','choose-page') and event.get('checked') is True
        chosen.update(target) if enabled else chosen.difference_update(target)
        st.session_state.design_manual_selection[key]=True
    elif action=='preview':
        if value not in available:raise ValueError('此帖子不属于当前任务。')
        st.session_state.design_preview=value;st.session_state.design_image=0
    elif action=='step-post':
        position=next((i for i,p in enumerate(ordered) if service.post_key(p)==st.session_state.get('design_preview')),None)
        offset=int(value)
        if position is None or offset not in (-1,1):raise ValueError('帖子切换无效。')
        position=max(0,min(len(ordered)-1,position+offset))
        st.session_state.design_preview=service.post_key(ordered[position]);st.session_state.design_image=0
    elif action=='image':st.session_state.design_image=max(0,int(value))
    elif action=='back-list':st.session_state.pop('design_preview',None)
    elif action=='extract':
        review_extraction(job,posts,chosen);return
    elif action=='resume':
        if check_login()!='logged_in':
            navigate('settings');st.session_state.design_notice='请完成小红书登录后返回原任务恢复。';return
        service.launch(job,resume=job['status']!='prepared')
    elif action=='retry':service.launch(job,resume=True,retry_failed_task_ids=[int(value)])
    elif action=='recover-worker':service.recover_stopped_worker(job)
    else:raise ValueError('不支持的操作。')
    refresh_view(top=action in ('preview','step-post'))
    if action=='back-list':st.session_state.design_scroll='list'

def mount(html,screen,*,progress='',job=None,selected=0,new_posts=0,detail=False):
    data=dict(html=html,screen=screen,token=f'{screen}:{st.query_params.get("job", "")}:{st.session_state.get("design_preview", "")}:{st.session_state.design_revision}',
              scroll=st.session_state.design_scroll,detail=detail,progress=progress,
              navigation_error=st.session_state.get('design_notice','').startswith('操作未完成：'),
              active=bool(job and job['status'] in views.ACTIVE),selected_count=selected,new_posts=new_posts,job_key=job['key'] if job else '',
              draft=st.session_state.design_draft,sorts=list(service.SORTS),suffixes=list(service.SUFFIXES))
    if job:
        data['restore_needed']=job['key'] not in st.session_state.design_restored_jobs
        data['view_state']=dict(selected=sorted(st.session_state.design_selection.get(job['key'],set())),
            manual=bool(st.session_state.design_manual_selection.get(job['key'])),page=st.session_state.design_page,
            sort=st.session_state.design_sort,descending=st.session_state.design_descending)
    component=HOME if screen=='home' else INSIGHTS if screen in ('insights','analysis-history') else RESULTS
    # Keep the history DOM (and its loading dialog) mounted while results load.
    component_key='consumer_results' if screen in ('history','results') else 'consumer_'+screen
    result=component(data=data,key=component_key,on_action_change=lambda:None)
    if result.action and result.action.get('nonce')!=st.session_state.get('design_seen_event'):
        try:dispatch(result.action)
        except (ValueError,OSError,KeyError,TypeError,sqlite3.Error) as error:
            st.session_state.design_notice='操作未完成：'+str(error)[:300]
            refresh_view()
        st.rerun()

def home_page():
    html=views.shell(asset('home.html'),message=st.session_state.get('design_notice',''),home=True,dialog=views.login_dialog() if st.session_state.get('design_login_prompt') else '')
    mount(html,'home')


def review_extraction(job,posts,chosen):
    from marketlens.batch.mvp_analysis import analysis_history
    if not chosen or job['status'] in views.ACTIVE:raise ValueError('请等待采集停止，并至少选择一篇帖子。')
    matches=analysis_history(job,chosen)
    existing=next((d for d in matches if d['has_result']),None)
    if existing is None:
        existing=next((d for d in matches if d['status'] not in ('prepared','completed','completed_with_failures')),None)
    rows=[{'帖子标题':p['title'] or '未提供标题'} for p in posts if service.post_key(p) in chosen]
    st.session_state.extraction_dialog=dict(job=job['key'],selected=tuple(sorted(chosen)),rows=rows,existing=existing)


def results_page(key,was_active=False):
    job=read_job(key);rows=job_rows(job);posts=rows['posts'];chosen=chosen_posts(job,posts)
    if was_active and job['status'] not in views.ACTIVE:st.rerun()
    selected_post=next((p for p in posts if service.post_key(p)==st.session_state.get('design_preview')),None)
    ordered=views.sort_posts(posts,st.session_state.design_sort,st.session_state.design_descending)
    if selected_post:
        back_action='return-analysis' if st.session_state.get('return_analysis') or st.session_state.get('return_insights') else 'back-list'
        body=views.detail_html(job,selected_post,rows,chosen,ordered,st.session_state.design_image,back_action=back_action)
        mount(views.shell(body,message=st.session_state.get('design_notice','')),'detail',job=job,selected=len(chosen),detail=True)
        return
    p=service.progress(job)
    body=views.results_html(job,posts,chosen,metric=st.session_state.design_sort,page=st.session_state.design_page,descending=st.session_state.design_descending)
    mount(views.shell(body,message=st.session_state.get('design_notice','')),'results',progress=views.progress_html(job,p),job=job,selected=len(chosen),new_posts=max(0,p['details_done']-len(posts)))


def insight_snapshot_page(key):
    snapshot=st.session_state.get('insight_snapshot')
    if not snapshot or snapshot['job_key']!=key:
        raise ValueError('采集快照入口已失效，请从品牌洞察重新打开。')
    job=read_job(key)
    rows=snapshot['rows'];post=rows['posts'][0]
    body=views.detail_html(job,post,rows,set(),[post],st.session_state.design_image,
                           evidence_only=True,back_action='return-analysis')
    mount(views.shell(body,message=st.session_state.get('design_notice','')),'detail',detail=True)

@st.fragment(run_every='5s')
def settings_page():
    from marketlens.ui import analysis_mvp
    qr=st.session_state.get('xhs_qr')
    if qr and qr['expires_at']>time.time() and time.time()-st.session_state.get('xhs_checked_at',0)>=8:
        try:
            if check_login()=='logged_in':
                if st.session_state.get('design_pending'):
                    start_pending();st.rerun()
                st.session_state.design_login_confirmed = True
            refresh_view()
        except OSError:pass  # Collector owns the connection; do not disturb it.
    elif qr and qr['expires_at'] <= time.time() and not qr.get('expired_shown'):
        qr['expired_shown'] = True
        refresh_view()
    has_job = bool(st.query_params.get('job'))
    saved_key, key_status = analysis_mvp.saved_key()
    draft_key, draft_status = st.session_state.get('design_key_draft', ('', 'untested'))
    body = views.settings_html(
        st.session_state.get('xhs_status'),
        pending=bool(st.session_state.get('design_pending')),
        key_saved=bool(saved_key),
        key_status=draft_status if draft_key else key_status,
        key_draft=bool(draft_key),
    )
    if has_job:
        body='<div class="wrap" style="padding-top:20px">'+views.button('返回当前任务','return-job')+'</div>'+body
    qr = st.session_state.get('xhs_qr')
    message = st.session_state.get('design_notice', '')
    dialog_error = message if qr and message.startswith('操作未完成：') else ''
    dialog = views.login_settings_dialog(
        qr=qr,
        confirmed=st.session_state.get('design_login_confirmed', False),
        has_job=has_job,
        error=dialog_error,
    )
    mount(views.shell(body,message='' if dialog_error else message,active='settings',dialog=dialog),'settings')

def history_page():
    from marketlens.batch import mvp_analysis
    data,_=service.locations();jobs=[]
    for path in sorted((data/'mvp_jobs').glob('*/job.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:job=service.read(path)
        except (OSError,ValueError):continue
        try:job['collected_count']=service.progress(job)['details_done']
        except (OSError,sqlite3.Error):job['collected_count']=None
        try:job['latest_analysis']=next(iter(mvp_analysis.analysis_history(job)),None)
        except (OSError,sqlite3.Error):job['analysis_unavailable']=True
        jobs.append(job)
    mount(views.shell(views.history_html(jobs),message=st.session_state.get('design_notice',''),active='history'),'history')


def analysis_history_page(key):
    from marketlens.batch.mvp_analysis import analysis_history
    from marketlens.ui import analysis_history_view
    job=read_job(key)
    runs=analysis_history(job)
    posts=job_rows(job)['posts'] if any(r['has_result'] for r in runs) else []
    body=analysis_history_view.render(job,runs,posts)
    mount(views.shell(body,message=st.session_state.get('design_notice','')),'analysis-history')


def insight_action(action, value):
    from marketlens.ui import brand_discovery
    state=st.session_state.get('insight_state')
    if state is None or not isinstance(value,str) or len(value)>200:
        raise ValueError('无效的洞察操作。')
    if action=='insight-source':
        job_key,pins=st.session_state.get('insight_source_scope',(None,{}))
        if not job_key or value not in pins:raise ValueError('当前发布没有此帖子的采集快照。')
        job=read_job(job_key);pin=pins[value]
        rows=service.results(job,snapshot_id=pin['snapshot_id'])
        if len(rows['posts'])!=1 or rows['posts'][0]['source_post_id']!=value or service.post_key(rows['posts'][0])!=service.post_key(pin):
            raise ValueError('当前采集快照暂不可读取。')
        st.session_state.return_insights=st.query_params.to_dict()
        st.session_state.insight_snapshot=dict(job_key=job_key,rows=rows)
        st.session_state.design_image=0
        st.query_params.from_dict({'job':job_key,'view':'source'})
    elif action=='insight-brand':
        state.update(brand=value,product='',version='',aspect='',sentiment='')
    elif action=='insight-product':
        state.update(product=value,version='')
    elif action=='insight-version':
        state['version']=value
    elif action=='insight-query':
        state['query']=value.strip()[:100]
    elif action=='insight-sort' and value in brand_discovery.SORTS:
        state['sort']=value
    elif action=='insight-aspect':
        state['aspect']=value
    elif action=='insight-sentiment' and value in ('',*brand_discovery.SENTIMENTS):
        state['sentiment']=value
    else:raise ValueError('无效的洞察筛选。')
    refresh_view(top=action in ('insight-brand','insight-source'))


def insight_page(data, scope, *, embedded=False, analysis_back=''):
    from marketlens.ui import brand_discovery
    if st.session_state.get('insight_scope')!=scope:
        st.session_state.insight_scope=scope
        st.session_state.insight_state={}
        refresh_view(top=True)
    st.session_state.insight_source_scope=(data.get('mvp_collection_job'),brand_discovery.source_navigation(data))
    body=brand_discovery.render(data,st.session_state.insight_state,analysis_back=analysis_back)
    message=st.session_state.get('design_notice','')
    if embedded and message:st.warning(message)
    mount(body if embedded else views.shell(body,active='products',message=message),'insights')


def published_page():
    from marketlens.ui.product_insights_mvp import catalog_path,read_data
    path,official=catalog_path()
    if path is None or not path.is_file():
        mount(views.shell('<main class="wrap"><p>暂无可读取的正式发布产品洞察。</p></main>',active='products'),'native')
        return
    data=read_data(str(path),path.stat().st_mtime_ns)
    if official and path.parent.parent.name=='publications':
        descriptor=path.parents[2]/'mvp_analysis.json'
        if descriptor.is_file():
            d=service.read(descriptor)
            if d['run_id']==data.get('batch_run_id'):
                published={(p['post_id'],p['snapshot_id']) for p in data['posts']}
                data['mvp_collection_job']=d['collection_job']
                data['mvp_selected_pins']=[p for p in d['selected_posts'] if (p['source_post_id'],p['snapshot_id']) in published]
    insight_page(data,str(path))

def analysis_from_history():
    return bool(st.query_params.get('job') and st.query_params.get('view')=='analysis-history')


def leave_analysis(analysis):
    from marketlens.batch import mvp_analysis
    from_history=analysis_from_history()
    job=st.query_params.get('job')
    if not job:
        try:job=mvp_analysis.task(analysis)[2]['collection_job']
        except (ValueError,OSError,KeyError):pass
    route={'job':job} if job else {}
    if from_history:route['view']='analysis-history'
    st.query_params.from_dict(route)
    refresh_view(top=True)


def native_page(analysis):
    from marketlens.ui import analysis_mvp
    # Native Streamlit progress lives outside the HTML canvas. Reuse the same
    # decorative shapes in the page background, behind all native controls.
    st.html('''<style>
        [data-testid="stAppViewContainer"]:has(.ml-native-background) {isolation:isolate;}
        .ml-native-background {position:fixed;inset:0;overflow:hidden;z-index:-1;pointer-events:none;}
        .ml-native-background .background-circle {position:absolute;box-sizing:border-box;
            max-width:720px;max-height:720px;border-radius:50%;transform:translateX(-50%);}
        </style>'''+views.decoration().replace('class="decor"','class="ml-native-background"'))
    mount(views.header(),'native')
    back='← 返回本轮分析记录' if analysis_from_history() else '← 返回帖子选择'

    def fallback_navigation():
        if st.button(back,key='design_return_analysis'):
            leave_analysis(analysis)
            st.rerun()

    with st.container(key='consumer_native_content'):
        in_brand_detail = (st.session_state.get('insight_scope') == analysis
                           and bool(st.session_state.get('insight_state', {}).get('brand')))
        analysis_mvp.analysis_page(analysis,insights=lambda d:analysis_insights(d,back),
                                   fallback_navigation=fallback_navigation,
                                   show_recovery_banner=not in_brand_detail)


def analysis_insights(d, back):
    from marketlens.batch.mvp_analysis import scoped_insights
    data=scoped_insights(d)
    published={(p['post_id'],p['snapshot_id']) for p in data['posts']}
    data['mvp_selected_pins']=[p for p in d['selected_posts'] if (p['source_post_id'],p['snapshot_id']) in published]
    insight_page(data,d['run_id'],embedded=True,analysis_back=back)

def main():
    st.set_page_config(page_title='MarketLens — Consumer Intelligence',layout='wide')
    init_state()
    if st.session_state.get('preview_post'):
        # Preserve evidence links from the existing Product Insights pages.
        st.session_state.design_preview=st.session_state.pop('preview_post')
        st.session_state.design_image=0;refresh_view(top=True)
    st.html('''<style>
        [data-testid="stAppViewContainer"] { background:radial-gradient(ellipse at top right,#DCE7F5 0%,transparent 65%),radial-gradient(ellipse at bottom left,#F1E7DB 0%,transparent 65%),#F8F7F4;background-attachment:fixed; }
        .stMainBlockContainer { padding:0!important;max-width:none!important; }
        [data-testid="stHeader"] {display:none;}
        .st-key-consumer_native_content {width:min(calc(100% - clamp(32px, 8vw, 112px)), 1440px);margin:0 auto;padding:24px 0;}
        /* Keep the last progress snapshot readable during fragment polling. */
        .st-key-consumer_native_content [data-testid="stElementContainer"][data-stale="true"] {
            opacity:1;
        }
        .st-key-design_return_analysis button p,
        .st-key-analysis_pause button p {
            font-family:'PingFang SC','Microsoft YaHei',system-ui,sans-serif;
            font-size:14px;font-weight:600;line-height:1.5;color:#405780;
        }
        </style>''')
    try:
        analysis=st.query_params.get('analysis');view=st.query_params.get('view');key=st.query_params.get('job')
        if analysis:native_page(analysis)
        elif view in ('settings','login'):settings_page()
        elif view=='history':history_page()
        elif view=='analysis-history' and key:analysis_history_page(key)
        elif view=='products':published_page()
        elif view=='source' and key:insight_snapshot_page(key)
        elif key:
            job=read_job(key)
            if view=='extract':
                st.query_params.pop('view',None)
                posts=job_rows(job)['posts']
                selection=chosen_posts(job,posts)
                if selection and job['status'] not in views.ACTIVE:review_extraction(job,posts,selection)
            active=job['status'] in views.ACTIVE and not st.session_state.get('design_preview')
            st.fragment(run_every='3s' if active else None)(results_page)(key,active)
            review=st.session_state.get('extraction_dialog')
            if review and review['job']==key:
                from marketlens.ui.analysis_mvp import extraction_dialog
                extraction_dialog(job,review)
        else:home_page()
    except (ValueError,OSError,KeyError,sqlite3.Error) as error:
        # Render through the component so its ready/error acknowledgement also
        # releases any route-loading overlay, rather than leaving it stuck.
        body='<main class="wrap"><p role="alert">页面暂不可用：'+views.e(str(error)[:300])+'</p>'+views.button('返回首页','new-search')+'</main>'
        mount(views.shell(body),'error')
