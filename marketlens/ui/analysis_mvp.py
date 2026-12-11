"""Session settings and consent over the existing batch and Insights components."""
import os
from threading import Lock
import streamlit as st
from marketlens.batch import mvp_analysis as service
from marketlens.ui import analysis_views

# The local MVP keeps the saved credential in process memory until restart.
_saved_key = ('', 'unset')
_saved_key_lock = Lock()


def saved_key():
    with _saved_key_lock:
        return _saved_key


def remember_key(key, status='untested'):
    global _saved_key
    with _saved_key_lock:
        if key != _saved_key[0] or status != 'untested':
            _saved_key = (key, status)


def record_key_test(key, status):
    global _saved_key
    with _saved_key_lock:
        if key != _saved_key[0]:
            return False
        _saved_key = (key, status)
        return True


def current_key():
    if st.session_state.get('analysis_developer_key'):return service.developer_key()
    return st.session_state.get('analysis_session_key','').strip() or saved_key()[0]

def clear_test():st.session_state.pop('qwen_key_test',None)

def save_key():
    st.session_state.analysis_session_key=st.session_state.get('qwen_session_key','').strip();clear_test()

def save_developer_choice():
    st.session_state.analysis_developer_key=st.session_state.get('use_developer_key',False);clear_test()

def settings_page():
    st.subheader('Settings · 分析连接')
    st.session_state.setdefault('qwen_session_key',st.session_state.get('analysis_session_key',''))
    st.text_input('阿里云百炼 API Key',type='password',key='qwen_session_key',on_change=save_key)
    st.caption('仅当前会话保存；只用于你明确授权的任务，不写入数据库、日志或任务文件。搜索、采集和已有结果浏览不需要 Key。')
    if os.environ.get('MARKETLENS_DEVELOPER_MODE')=='1':
        st.session_state.setdefault('use_developer_key',st.session_state.get('analysis_developer_key',False))
        st.checkbox('本机开发者模式：本次会话使用已有环境变量凭证',key='use_developer_key',on_change=save_developer_choice)
    if st.button('测试分析连接（不发送帖子）'):
        try:
            key=current_key()
            if not key:st.warning('请先在上方填写 Key。')
            else:
                with st.spinner('检查服务连接…'):st.session_state.qwen_key_test=service.test_key(key)
        except ValueError:st.error('本机环境变量没有可用凭证。')
    result=st.session_state.get('qwen_key_test')
    if result:
        if result['ok']:st.success('连接测试通过。分析仍需单独确认范围和预算。')
        else:st.error(result['error'])
    st.caption('新分析任务使用 Qwen3.8 Flash 和 C2-R1 整帖提取。')

def selection_panel(job,selected):
    st.caption('只分析上方勾选的 Snapshot；复用历史产品知识，不纳入其他帖子的评价。')
    matches=service.analysis_history(job,selected)
    completed=next((d for d in matches if d['has_result']),None)
    if completed:
        st.success(f"当前勾选的 {completed['post_count']} 篇帖子已有分析结果，无需重新提取。")
        if st.button('查看所选帖子的品牌汇总',key='selected_analysis_result'):
            st.query_params['analysis']=completed['run_id'];st.rerun()
        return
    ongoing=next((d for d in matches if d['status'] not in ('completed','completed_with_failures')),None)
    if ongoing:
        if st.button('返回所选帖子的分析任务',key='selected_analysis_progress'):
            st.query_params['analysis']=ongoing['run_id'];st.rerun()
        return
    try:
        options = service.formal_options()
        config = service.settings(job['config']['category'], options=options)
    except (OSError, ValueError) as error:
        st.info('新任务需先选择正式分析配置。'+service.safe_error(error))
        return
    layout = 'R2 整帖提取'
    secondary = '开启' if config['secondary_identity'] else '关闭'
    st.caption(f"{config['model']} · {config['extraction_version']} · {layout} · 二次身份识别{secondary}")
    budget=st.number_input('本次分析预算上限（元）',min_value=0.0,value=1.0,step=1.0,key='analysis_budget')
    if st.button('开始产品提取',disabled=not selected,help='准备选帖及费用，随后单独确认。'):
        try:
            with st.spinner('冻结所选范围并检查兼容缓存…'):d=service.prepare(job,selected,budget=budget,options=options)
            st.query_params['analysis']=d['run_id'];st.rerun()
        except Exception as error:st.error('准备失败：'+service.safe_error(error))


def collection_analysis_entry(job):
    history=service.analysis_history(job)
    completed=next((d for d in history if d['has_result']),None)
    ongoing=next((d for d in history if d['status'] not in ('completed','completed_with_failures')),None)
    if completed:
        st.caption(f"本轮搜索已有分析结果，覆盖 {completed['post_count']} 篇所选帖子。")
        if st.button('查看品牌汇总',key='collection_analysis_result'):
            st.query_params['analysis']=completed['run_id'];st.rerun()
    if ongoing and (not completed or ongoing['updated']>completed['updated']):
        st.caption(f"本轮另有分析任务，覆盖 {ongoing['post_count']} 篇帖子。")
        if st.button('返回分析进度／继续分析',key='collection_analysis_progress'):
            st.query_params['analysis']=ongoing['run_id'];st.rerun()

def selected_post_rows(d):
    """Display exact selected snapshots by title without changing task identifiers."""
    from marketlens.research import mvp_collection as collection
    data,_=collection.locations()
    job=collection.read(collection.job_path(data,d['collection_job']))
    posts=collection.results(job)['posts']
    titles={(p['source_post_id'],p['snapshot_id']):p.get('title') for p in posts}
    rows=[]
    for pin in d['selected_posts']:
        key=(pin['source_post_id'],pin['snapshot_id'])
        title=titles.get(key)
        label=(title.strip() or '（原标题为空）') if isinstance(title,str) else ('（原标题为空）' if key in titles else '（标题暂不可读取）')
        rows.append({'帖子标题':label,'帖子 ID':pin['source_post_id'],'快照 ID':pin['snapshot_id']})
    return rows

def safe_post_rows(d):
    try:
        return selected_post_rows(d)
    except (OSError, ValueError, KeyError):
        return [{'帖子标题':'原标题暂不可读取 · '+p['source_post_id'], '帖子 ID':p['source_post_id']}
                for p in d.get('selected_posts',[])]


def connection_status():
    try:
        key=current_key()
    except ValueError:
        key=''
    if not key:return '未配置可用的 API Key'
    saved, status=saved_key()
    tested=st.session_state.get('qwen_key_test')
    if tested is None and key==saved and status=='verified':return '已配置 · 上次连接测试通过'
    if tested is not None:return '已配置 · 上次连接测试'+('通过' if tested['ok'] else '失败')
    if key==saved and status=='failed':return '已配置 · 上次连接测试失败'
    return '已配置 · 尚未测试连接'


KEY_REQUIRED = '请先在设置中填写 API Key，再开始付费提取。'


def analysis_key(budget, compatible, total):
    if budget == 0:
        return None
    try:key=current_key() or None
    except ValueError:key=None
    if key is None and compatible < total:
        raise ValueError('session_api_key_required')
    return key


def start_analysis(d, key, *, on_started=None):
    try:
        if service.start(d,key,authorized=bool(key)):
            st.session_state.mvp_starting_run=d['run_id']
        if on_started:on_started()
        st.rerun()
    except Exception as error:
        st.error('启动失败：'+service.safe_error(error))


def close_extraction_dialog():
    st.session_state.pop('extraction_dialog',None)


def open_analysis_run(job, run_id):
    close_extraction_dialog()
    st.query_params.from_dict({'job':job['key'],'analysis':run_id})


@st.dialog('确认产品提取',width='large',on_dismiss=close_extraction_dialog)
def extraction_dialog(job, review):
    from marketlens.ui.consumer_views import e
    selected=review['selected']
    match=review.get('existing')
    st.html(analysis_views.STYLES+'<div class="ml-analysis-eyebrow">Before extraction</div>')
    st.html('<h3 class="ml-confirm-heading ml-confirm-section"><span>01</span>API 连接状态</h3>')
    status_column,check_column=st.columns([3,1],vertical_alignment='center')
    with check_column:
        if st.button('重新检测',width='stretch'):
            try:
                if key := current_key():
                    with st.spinner('正在检测连接…'):
                        result=service.test_key(key)
                    st.session_state.qwen_key_test=result
                    record_key_test(key,'verified' if result['ok'] else 'failed')
                    if not result['ok']:st.caption(result.get('error','连接检测失败。'))
                else:st.caption('请先在设置中填写 Key。')
            except (OSError,ValueError) as error:
                st.caption(service.safe_error(error))
    if match:
        st.info('所选帖子已有分析结果。' if match['has_result'] else '所选帖子已有分析任务。')
        if match.get('budget_cny') is not None:
            st.caption(f"原任务预算上限 ¥{match['budget_cny']:.2f}")
    else:
        if 'estimate' not in review:
            try:
                with st.spinner('正在读取所选帖子并预估费用…'):
                    review['estimate']=service.preview_selection(job,selected)
            except Exception as error:
                st.warning('暂时无法预估费用：'+service.safe_error(error))
        estimate=review.get('estimate')
        if estimate:
            st.html('<h3 class="ml-confirm-heading ml-confirm-section"><span>02</span>本轮预算上限</h3>')
            budget_field,estimate_column=st.columns([1,2],vertical_alignment='center')
            with budget_field:
                budget=st.number_input('预算上限（人民币元）',min_value=0.0,value=1.0,step=0.1,
                                       format='%.2f',key='analysis_budget')
            with estimate_column:
                st.caption(f"首次提取估算 ¥{estimate['estimated_extraction_cny']:.4f}"+(' · 尚未扣除复用，确认后核验' if estimate.get('reuse_pending') else f" · 可复用 {estimate['compatible_extractions']} 篇"))
            st.caption('余额不足以发送下一条请求时，任务会暂停并保留已完成结果。')
    with status_column:
        model=(review.get('estimate') or (match or {}).get('execution') or {}).get('model')
        model_html=f'<span class="ml-confirm-model">{e(model)}</span>' if model else ''
        st.html(f'<div class="ml-confirm-state">{e(connection_status())}</div>{model_html}')
    post_count=len(selected)
    st.html(f'<h3 class="ml-confirm-heading ml-confirm-section"><span>{"02" if match else "03"}</span>选中帖子 · {post_count} 篇</h3>')
    st.html(analysis_views.post_list(review['rows']))
    if not match and review.get('estimate'):
        st.caption('点击「确认产品提取」，即授权本任务在所设预算内按需调用 Qwen。' if budget else '预算为 ¥0.00，本次仅复用已有结果。')
    left,right=st.columns([4,5])
    with left:
        if st.button('← 返回选择',width='stretch'):
            close_extraction_dialog();st.rerun()
    with right:
        if match:
            label='查看品牌分析' if match['has_result'] else '查看分析进度'
            if st.button(label,type='primary',width='stretch'):
                open_analysis_run(job,match['run_id']);st.rerun()
        elif review.get('estimate') and st.button('确认产品提取',type='primary',width='stretch'):
            try:
                key=analysis_key(budget,estimate['compatible_extractions'],post_count)
            except ValueError:
                st.warning(KEY_REQUIRED)
                return
            try:
                with st.spinner('正在核验并固定分析输入，检查可复用结果…'):
                    d=service.prepare(job,selected,budget=budget,options=estimate['options'])
            except Exception as error:
                st.error('准备失败：'+service.safe_error(error))
                return
            start_analysis(d,key,on_started=lambda:open_analysis_run(job,d['run_id']))


@st.dialog('确认产品提取', width='large', dismissible=False)
def confirmation(d):
    from marketlens.ui.consumer_views import e
    st.html(analysis_views.STYLES+f'<div class="ml-confirm-state">API 连接 · {e(connection_status())}</div>')
    st.write(f"预算上限 **¥{d['budget_cny']:.2f}** · 首次提取估算 **¥{d['estimated_extraction_cny']:.4f}**")
    if d.get('estimated_identity_ceiling_cny'):
        st.caption(f"附加身份识别保守上限 ¥{d['estimated_identity_ceiling_cny']:.4f}")
    st.caption(f"已选择 {d['post_count']} 篇 · 可兼容复用 {d['compatible_extractions']} 篇。费用依据预检估算。")
    st.html(analysis_views.post_list(safe_post_rows(d)))
    st.caption('点击「确认产品提取」，即授权本任务在所设预算内按需调用 Qwen。' if d['budget_cny'] else '预算为 ¥0.00，本次仅复用已有结果。')
    left,right=st.columns(2)
    with left:
        if st.button('返回选择',width='stretch'):
            st.query_params.from_dict({'job':d['collection_job']});st.rerun()
    with right:
        if st.button('确认产品提取',type='primary',width='stretch'):
            try:key=analysis_key(d['budget_cny'],d['compatible_extractions'],d['post_count'])
            except ValueError:st.warning(KEY_REQUIRED)
            else:start_analysis(d,key)

def open_insights(d):
    from marketlens.ui.product_experience_components import render_catalog,reset_filters
    from marketlens.ui.product_insights_mvp import sentiment_bar
    data=service.scoped_insights(d);data['mvp_selected_pins']=d['selected_posts']
    if st.session_state.get('consumer_analysis_scope')!=d['run_id']:
        reset_filters();st.session_state.pop('mvp_query',None);st.session_state.pop('mvp_brand_filter',None)
        st.session_state.consumer_analysis_scope=d['run_id']
    st.subheader('Product Insights')
    st.caption(f"本次分析：{d['category']} · 选中 {d['post_count']} 篇 · Analysis Run {d['run_id'][:8]}")
    st.caption('AI-generated / Not human-verified · 身份核验与观点审核分别记录')
    render_catalog(data,sentiment_bar)

def retry_failures(d,store,jobs):
    failures=[j for j in jobs if j['state'] in ('failed','failed_uncertain','retryable')]
    if not failures:return
    titles={r['帖子 ID']:r['帖子标题'] for r in safe_post_rows(d)}
    prefix='mvp_retry_'+d['run_id']+'_'
    st.markdown(f'**失败帖子与重试** · {len(failures)} 篇')
    st.caption('选择需要重新分析的帖子，已成功的结果保持不变。')
    if st.button('全选',key=prefix+'all'):
        select=not all(st.session_state.get(prefix+j['post_id'],False) for j in failures)
        for j in failures:st.session_state[prefix+j['post_id']]=select
    with st.container(height=260 if len(failures)>3 else 'content',border=True):
        chosen=[]
        for j in failures:
            if st.checkbox(titles.get(j['post_id'],j['post_id']),key=prefix+j['post_id']):chosen.append(j['post_id'])
            st.caption(analysis_views.STATES.get(j['state'],j['state']))
    uncertain=st.checkbox('我了解上次请求可能已经计费，并明确授权重试所选帖子。',key='mvp_unknown_'+d['run_id'])
    st.caption('仅重试勾选的失败项，沿用本任务原预算上限；不重新处理成功或复用的帖子。')
    with st.expander('查看技术记录'):
        st.dataframe(failures,hide_index=True)
    st.caption(f'已选 {len(chosen)} 篇失败帖子')
    left,right=st.columns([1,3])
    with left:
        if st.button('关闭',key=prefix+'close'):
            close_recovery_dialog();st.rerun()
    with right:
        needs_ack=any(j['state']=='failed_uncertain' and j['post_id'] in chosen for j in failures)
        if st.button('在原预算内重试所选帖子',disabled=not chosen or (needs_ack and not uncertain),type='primary'):
            try:
                key=current_key()
                if not key:st.warning('请先到 Settings 提供本会话的 Key。');return
                store.retry_selected(d['run_id'],chosen,accept_unknown_cost=uncertain)
                service.start(d,key,authorized=True)
                close_recovery_dialog();st.rerun()
            except Exception as error:st.error('恢复失败：'+service.safe_error(error))


def close_recovery_dialog():
    st.session_state.pop('analysis_recovery_run',None)


@st.dialog('本轮分析记录',width='large',on_dismiss=close_recovery_dialog)
def recovery_dialog(d):
    from marketlens.ui.consumer_views import e
    store,_,current=service.task(d['run_id'])
    v=service.stats(current);counts=v['counts'];states=counts['states']
    failed=sum(states.get(s,0) for s in ('failed','failed_uncertain','retryable'))
    st.html(analysis_views.STYLES+analysis_views.RECOVERY_STYLES)
    st.html('<div class="ml-analysis-eyebrow">Analysis record / recovery</div>')
    st.caption(d['category']+' · 部分帖子分析未成功' if failed else d['category']+' · 本轮处理记录')
    cards=[('本轮 API 请求',str(sum(counts['calls_by_stage'].values()))+' 次','calls'),
           ('目录价估算费用',f"¥{counts['estimated_list_cost_cny']:.4f}",'cost'),
           ('成功帖子',str(states.get('completed',0))+' 篇','success'),
           ('失败帖子',str(failed)+' 篇','failed'),('复用帖子',str(v['reused'])+' 篇','reused')]
    st.html('<div class="ml-recovery-cards">'+''.join(f'<div class="ml-recovery-card {kind}"><span>{e(label)}</span><strong>{e(value)}</strong></div>' for label,value,kind in cards)+'</div>')
    st.caption('费用为目录价估算，非实际账单。复用为独立处理指标，不与成功数直接相加。')
    metrics=v['report']['extraction'] if v['report'] else {}
    st.caption(f"原始 Mention {metrics.get('raw_mentions',0)} · 原始 Claim {metrics.get('raw_claims',0)} · 纳入汇总 {metrics.get('included_unique_claims',0)}")
    if v['report'] and v['report']['execution'].get('identity_routes',{}).get('deferred_identity_call_limit'):
        st.caption('已达到本任务二次身份识别调用上限，部分身份继续待核验。')
    if v['run']['owner']:
        st.info('任务正在处理中，请等待本轮处理完成。')
        return
    retry_failures(current,store,v['jobs'])
    if not failed and st.button('关闭',key='recovery_close'):
        close_recovery_dialog();st.rerun()


def recovery_banner(d):
    st.html(analysis_views.RECOVERY_STYLES)
    with st.container(key='analysis_recovery_banner'):
        if st.button('部分帖子未成功，洞察仅包含已完成的选中帖子。查看分析记录与重试',key='analysis_recovery_open',type='tertiary'):
            st.session_state.analysis_recovery_run=d['run_id']
    if st.session_state.get('analysis_recovery_run')==d['run_id']:recovery_dialog(d)


def analysis_cost_records(v,done,failed):
    counts=v['counts']
    with st.expander('本轮处理与成本记录'):
        st.write(f"成功 {done} · 失败 {failed} · 复用 {v['reused']}")
        st.write(f"API 请求 {sum(counts['calls_by_stage'].values())} · 目录价估算 ¥{counts['estimated_list_cost_cny']:.4f}（非实际账单）")
        metrics=v['report']['extraction'] if v['report'] else {}
        st.write(f"原始 Mention {metrics.get('raw_mentions',0)} · 原始 Claim {metrics.get('raw_claims',0)} · 纳入汇总 {metrics.get('included_unique_claims',0)}")
        if v['report'] and v['report']['execution'].get('identity_routes',{}).get('deferred_identity_call_limit'):
            st.caption('已达到本任务二次身份识别调用上限，部分身份继续待核验；没有强行确认为商品。')

def analysis_progress(d,initial_state,titles):
    v=service.stats(d);run=v['run']
    if (run['status'],bool(run['owner']))!=initial_state:
        # One full rerun switches controls/result view and removes the timer.
        st.rerun()
    st.html(analysis_views.progress_html(d,v,titles))


def analysis_page(rid, *, insights=None, fallback_navigation=None, show_recovery_banner=True):
    try:store,run,d=service.task(rid)
    except (ValueError,OSError):
        if fallback_navigation:fallback_navigation()
        st.error('分析任务不存在。')
        return
    v=service.stats(d);run=v['run'];counts=v['counts'];states=counts['states']
    done=states.get('completed',0);failed=states.get('failed',0)+states.get('failed_uncertain',0)
    if run['status'] in ('completed','completed_with_failures'):
        if not v['latest'] and fallback_navigation:fallback_navigation()
        if failed and (show_recovery_banner or not v['latest']):
            recovery_banner(d)
        if v['latest']:(insights or open_insights)(d)
        else:st.warning('尚无可读取的聚合结果。')
        if not failed:analysis_cost_records(v,done,failed)
        return
    if fallback_navigation:fallback_navigation()
    submitted=st.session_state.get('mvp_starting_run')==rid
    if insights and not submitted and run['status'] in ('prepared','ready') and not run['owner'] and not run['started'] and not run['error']:
        st.subheader(d['category']+' · 产品分析')
        confirmation(d)
        return
    refreshing=bool(run['owner']) or run['status']=='ready' or (submitted and run['status']=='prepared')
    titles={r['帖子 ID']:r['帖子标题'] for r in safe_post_rows(d)}
    st.fragment(run_every='3s' if refreshing else None)(analysis_progress)(d,(run['status'],bool(run['owner'])),titles)
    st.caption(f"可复用 {d['compatible_extractions']} / {d['post_count']} 篇 · 首次提取估算 ¥{d['estimated_extraction_cny']:.4f}")
    if run['error']:
        messages={'session_api_key_required':KEY_REQUIRED,
                  'budget_not_authorized':'本任务尚未授权付费请求。点击恢复分析可在现有预算下继续。',
                  'budget_exhausted_before_request':'剩余预算不足以发送下一请求；已保存当前进度。',
                  'pause_requested':'已按请求边界暂停，可从当前进度恢复。'}
        st.warning(messages.get(run['error'],run['error']))
    if not run['owner']:
        st.caption(f"点击后在本轮预算 ¥{d['budget_cny']:.2f} 内按需调用 Qwen。" if d['budget_cny'] else '预算为 ¥0.00，本次仅复用已有结果。')
        if st.button('启动／恢复分析',key='mvp_analysis_start'):
            try:key=analysis_key(d['budget_cny'],d['compatible_extractions'],d['post_count'])
            except ValueError:st.warning(KEY_REQUIRED)
            else:start_analysis(d,key)
    else:
        with st.container(key='analysis_stable_controls'):
            if st.button('暂停分析',key='analysis_pause'):store.control(rid,'pause');st.rerun()
            st.caption('进度区自动更新；不会重复启动或重新付费。')
    if failed:
        with st.expander('失败帖子'):st.dataframe([j for j in v['jobs'] if j['state'] in ('failed','failed_uncertain')],hide_index=True)
    if not run['owner']:st.caption('刷新只读取进度，不会重复启动或重新付费。')
