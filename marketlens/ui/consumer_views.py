"""Escaped HTML presentation of existing collection records; no network or writes."""
from datetime import datetime, timezone, timedelta
from html import escape
from pathlib import Path
import base64
import mimetypes
from types import SimpleNamespace
from marketlens.research import mvp_collection as collection
from marketlens.ui.annotation_display import ordered_comments

ASSETS=Path(__file__).with_name('consumer_assets')
ACTIVE={'starting','running'}
STATUS={'prepared':'等待开始','starting':'正在启动','running':'采集中','completed':'采集完成','blocked':'需要处理','paused':'已暂停','error':'任务异常'}
def e(value): return escape(str(value if value is not None else ''),quote=True)
def number(value): return '未知' if value is None else f'{value:,}'
def display_date(value):
    if value in (None,''):return ''
    try:
        if str(value).isdigit():
            seconds=float(value)/(1000 if len(str(value))>10 else 1)
            return datetime.fromtimestamp(seconds,timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')
        return datetime.fromisoformat(str(value).replace('Z','+00:00')).astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')
    except (ValueError,OverflowError,OSError):return str(value)
def button(label,action,value='',*,primary=False,disabled=False,extra=''):
    return f'<button type="button" class="{"primary" if primary else "outline"}" data-action="{e(action)}" data-value="{e(value)}" {"disabled" if disabled else ""} {extra}>{e(label)}</button>'

def validate_config(config):
    if not isinstance(config,dict):raise ValueError('请填写搜索配置。')
    category=config.get('category','')
    indices=config.get('keywords',[]);sorts=config.get('sorts',[])
    if not isinstance(category,str) or not category.strip() or len(category)>60:raise ValueError('产品名称应为 1～60 个字符。')
    if not isinstance(indices,list) or not isinstance(sorts,list):raise ValueError('搜索选项无效。')
    collection.SearchConfig(category=category.strip(),keyword_indices=tuple(indices),selected_sorts=tuple(collection.SORTS.get(s,s) for s in sorts))
    if any(s not in collection.SORTS for s in sorts):raise ValueError('搜索排序无效。')
    return dict(category=category.strip(),keywords=sorted(indices),sorts=sorts)

def sort_posts(posts,metric='default',descending=True):
    if metric=='default':return list(posts)
    if metric not in ('comments_count','likes_count','favorites_count'):raise ValueError('无效排序')
    present=[p for p in posts if p.get(metric) is not None]
    missing=[p for p in posts if p.get(metric) is None]
    return sorted(present,key=lambda p:p[metric],reverse=descending)+missing

def page_posts(posts,page):
    total=max(1,(len(posts)+19)//20);page=max(1,min(total,int(page)))
    return posts[(page-1)*20:page*20],page,total

def header(active='home'):
    html=(ASSETS/'header.html').read_text(encoding='utf-8')
    html=html.replace('class="navlink active" href="index.html" aria-current="page"', 'class="navlink" href="index.html"')
    for filename,route,target in [('index.html','home','?'),('history.html','history','?view=history'),
                                  ('settings.html','settings','?view=settings')]:
        if route==active:
            css='outline' if route=='settings' else 'navlink'
            html=html.replace(f'class="{css}" href="{filename}"', f'class="{css} active" href="{filename}" aria-current="page"')
        html=html.replace(f'href="{filename}"',f'href="{target}" data-nav="{route}"')
    return html
def footer():return '<footer class="footer"><span>MarketLens / AI Consumer Research</span><span>基于公开讨论 · AI 洞察需核验</span></footer>'
def decoration():
    # Approved default palette, with the largest blue ring capped at 720px.
    shapes=[(720,5,140,'#8297b5',False,.7),(560,96,650,'#c69f9c',False,.65),(72,18,165,'#bccbe0',True,.75),(28,88,260,'#d4b1ac',True,.85),(110,99,1110,'#ded0b9',True,.65),(42,2,1430,'#b8c8df',True,.75)]
    return '<div class="decor" aria-hidden="true">'+''.join(f'<i class="background-circle" style="width:{size}px;height:{size}px;left:{x}%;top:{y}px;opacity:{opacity};border:1.5px solid {color};background:{color if fill else "transparent"}"></i>' for size,x,y,color,fill,opacity in shapes)+'</div>'

def shell(content,*,message='',error=False,home=False,dialog='',active='home'):
    notice=f'<div class="live-message {"error" if error else ""}" role="status">{e(message)}</div>' if message else ''
    return f'<div class="canvas">{decoration() if not home else ""}{header(active)}{notice}{content}{footer()}{dialog}</div>'

def login_dialog():
    return '<dialog class="dialog" data-open aria-labelledby="login-heading"><h2 id="login-heading">请先登录小红书</h2><p>搜索与采集需要连接小红书。前往设置完成扫码登录后，可继续本次搜索，已填写的配置会保留。</p><div class="dialog-actions">'+button('暂不登录','close-dialog')+button('前往设置登录','nav','settings',primary=True)+'</div></dialog>'

def phase(label,done,total,*,waiting=False,suffix=''):
    pct=min(100,max(0,round(done/total*100))) if total else 0
    note='等待搜索完成' if waiting else f'{done} / {total}'+suffix
    return f'<div class="phase"><strong>{e(label)}</strong><small>{note}</small><div class="bar" role="progressbar" aria-label="{e(label)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{pct}"><span style="width:{pct}%"></span></div></div>'

def unsuccessful_posts_html(errors, *, active):
    posts=[row for row in errors if row['task_type']=='feed_detail']
    if not posts:
        return '', ''
    rows=[]
    for row in posts:
        title=row.get('post_title') or (f'帖子 {row["source_post_id"]}' if row.get('source_post_id') else '帖子名称暂不可用')
        http=row.get('http_status')
        reason=row.get('error_type')
        label={'source_deleted':'原帖已删除','banned_or_restricted':'原帖访问受限',
               'Timeout':'请求超时，结果待核对','TimeoutError':'请求超时，结果待核对',
               'HTTPError':'服务返回错误','ConnectionError':'采集服务连接失败'}.get(reason)
        if label is None:
            label=reason or '未记录错误原因'
        error=f'{label} · HTTP {http}' if http else label
        state=row.get('task_status') or row['status']
        retryable=not active and state=='failed' and row['status']=='failed' and http in (500,502,503,504)
        if retryable:
            action=button('重试这篇','retry',row['task_id'])
        else:
            action='当前采集仍在运行' if active else ('已跳过' if state=='cancelled' else '暂不可重试')
        rows.append(f'<tr><th scope="row">{e(title)}</th><td>{e(error)}</td><td>{action}</td></tr>')
    trigger=(f'<button type="button" class="unsuccessful-link" data-open-unsuccessful aria-haspopup="dialog" '
             f'aria-label="查看未成功帖子（{len(posts)} 篇）"><span class="unsuccessful-link-label">查看未成功帖子</span>'
             f'<span class="unsuccessful-link-count" aria-hidden="true">{len(posts)}</span>'
             '<span aria-hidden="true">→</span></button>')
    dialog=f'''<dialog class="unsuccessful-dialog" aria-labelledby="unsuccessful-title">
      <div class="unsuccessful-heading"><h3 id="unsuccessful-title">未成功帖子</h3><button type="button" class="outline" data-close-unsuccessful autofocus>关闭</button></div>
      <div class="table-scroll"><table><thead><tr><th scope="col">帖子名称</th><th scope="col">错误原因</th><th scope="col">重试</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>
    </dialog>'''
    return trigger,dialog


def progress_html(job,p):
    config=job['config'];groups=len(config.get('keyword_indices',[8]))*len(config.get('selected_sorts',['综合']))
    search_total=p.get('search_total',0) or groups
    total=p.get('details_total',0)
    settled=p.get('details_settled',p['details_done']+p['details_failed'])
    search_complete=p['search_done']==search_total
    active=job['status'] in ACTIVE
    outstanding=total-settled
    status=STATUS.get(job['status'],e(job['status']))
    if job['status']=='completed' and (p['details_failed'] or p.get('details_cancelled',0) or outstanding or job.get('reason')):
        status='本轮结束 · 部分未成功'
    if not active:
        current=job.get('reason') or ('本轮采集已结束，等待选择帖子。' if job['status']=='completed' else STATUS.get(job['status'],'等待处理'))
    elif p.get('waiting'):
        wait=p['waiting'];label={'before':'请求前间隔','after':'请求后间隔','batch':'批次休息'}.get(wait['phase'],'采集间隔')
        current=f'{label}，还需约 {wait["seconds"]} 秒；等待期间不发送请求。'
    elif p.get('current'):
        current='搜索「'+p['current']['keyword']+'」 / '+p['current']['sort_method']
    elif p.get('running') and p['running']['task_type']=='feed_detail':current='正在采集帖子 '+str(p['running'].get('source_post_id') or '')+' 的详情与评论。'
    elif job['status']=='starting':current='正在启动采集并检查连接。'
    elif not search_complete:current='准备下一个搜索组合。'
    elif outstanding:current='准备下一篇帖子；详情进度按实际处理结果更新。'
    else:current='详情请求已处理，正在完成图片保存与任务收尾。'
    seconds=max(0,int((datetime.fromisoformat(collection.utc_now() if active else job.get('finished_at') or collection.utc_now())-datetime.fromisoformat(job['created_at'])).total_seconds()))
    elapsed=f'{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}'
    stats=''.join(f'<div class="metric"><strong>{p[key]}</strong> <small>{unit}</small><p>{label}</p></div>' for key,unit,label in [('hits','条','原始纳入命中'),('unique','篇','去重发现帖子'),('details_done','篇','成功采集详情')])
    interrupted=job['status'] in ('blocked','paused','error')
    partial=job['status']=='completed' and status=='本轮结束 · 部分未成功'
    individual=active and bool(p['details_failed'] or p.get('details_review'))
    attention=interrupted or partial or individual
    errors=p.get('errors',[])
    failure_button,failure_dialog=unsuccessful_posts_html(errors,active=active) if attention else ('','')
    recovery=''
    interruption=''
    if interrupted:
        status='已中断 · 待处理' if job['status']!='paused' else '已暂停 · 待继续'
        http=next((r.get('http_status') for r in reversed(errors) if r.get('http_status')),None)
        login=http in (401,403) or '登录' in str(job.get('reason',''))
        title='连接或登录需要检查' if login else ('搜索请求暂时中断' if not search_complete else '帖子详情采集暂时中断')
        description='请检查小红书连接与登录状态，再恢复当前任务。' if login else '采集服务返回异常，当前任务需要检查后继续。'
        if job['status']=='paused':
            title='当前采集已暂停';description='已保留当前进度，可以继续本轮采集。'
        retained=(f'已发现 <strong>{p["unique"]} 篇</strong>帖子，尚未开始详情采集；无需重新开始本轮搜索。'
                  if not search_complete and not settled else
                  f'已成功采集 <strong>{p["details_done"]} 篇</strong>帖子；恢复后沿用已有进度，成功帖子不重采。')
        code=f'<span class="interruption-code">HTTP {e(http)}</span>' if http else ''
        interruption=f'<aside class="interruption" role="status"><span class="interruption-icon" aria-hidden="true">!</span><div class="interruption-content"><div class="interruption-heading"><h3>{title}</h3>{code}</div><p>{description}</p><p>{retained}</p><div class="interruption-actions">'+button('恢复当前任务','resume',primary=True)+button('小红书连接 / 登录','nav','settings')+failure_button+'</div></div></aside>'
    elif partial or individual:
        title='本轮采集结束，部分帖子未成功' if partial else '个别帖子未成功，其余采集仍在继续'
        description=(f'已保留 {p["details_done"]} 篇成功帖子的采集内容，可继续选择帖子进行分析。' if partial else
                     '已保留成功内容；当前任务仍在运行，请等待采集结束后检查未成功项。')
        retained='跳过、待检查与失败分别统计；超时等结果不确定的请求需要先核对，不能直接按普通失败重试。'
        retry_actions=f'<div class="interruption-actions">{failure_button}</div>' if failure_button else ''
        interruption=f'<aside class="interruption" role="status"><span class="interruption-icon" aria-hidden="true">!</span><div class="interruption-content"><div class="interruption-heading"><h3>{title}</h3></div><p>{description}</p><p>{retained}</p>{retry_actions}</div></aside>'
    if job['status'] in ACTIVE:
        recovery='<details class="recovery"><summary>长时间没有进展？</summary><p>检查 Worker 状态，采集器仍在运行时不会中断或重发请求。</p>'+button('检查是否已中断','recover-worker')+'</details>'
    elif job['status']=='prepared':
        recovery='<div class="recovery">'+button('恢复当前任务','resume')+button('小红书连接 / 登录','nav','settings')+'</div>'
    counts=f'成功 {p["details_done"]} · 失败 {p["details_failed"]} · 跳过 {p.get("details_cancelled",0)} · 待处理 {max(0,outstanding)}'
    if p.get('details_review'):counts+=f'（含待检查 {p["details_review"]}）'
    phase_note=' · 已中断' if interrupted and not search_complete else ''
    task_note='<strong>帖子详情采集状态</strong>' if interrupted or partial else f'<span>当前任务：{e(current)}</span>'
    progress_classes='paper progress' + (' is-interrupted' if attention else '') + (' is-stopped' if interrupted else '')
    return f'<section class="{progress_classes}"><div class="section-head"><div><h2>搜索与采集进度</h2><p class="meta">{e(config["category"])} · {groups} 个搜索组合 · 每组合最多纳入 20 条命中</p></div><div><div class="status"><i></i>{status}</div><div class="elapsed">{"已用时" if active else "总耗时"} {elapsed}</div></div></div><div class="progress-body"><div class="phases">{phase("01 搜索组合",p["search_done"],search_total,suffix=phase_note)}{phase("02 帖子详情采集",settled,total,waiting=not search_complete,suffix=" · 已处理")}</div><div class="metrics">{stats}</div></div>{interruption}<div class="progress-note">{task_note}<span>{e(counts)} · 仅成功帖子可选</span></div>{recovery}{failure_dialog}</section>'

def results_html(job,posts,chosen,*,metric,page,descending):
    ordered=sort_posts(posts,metric,descending);visible,page,pages=page_posts(ordered,page)
    keys={collection.post_key(p) for p in posts};selected=keys&set(chosen)
    page_selected=sum(collection.post_key(p) in selected for p in visible)
    rows=''
    for i,p in enumerate(visible):
        key=collection.post_key(p)
        title_button=button(p['title'] or '未提供标题','preview',key,extra='style="background:transparent;border:0;padding:0;text-align:left;color:var(--ink)"')
        rows+=f'<tr class="{"selected" if key in selected else ""}"><td><input type="checkbox" data-action="choose" data-value="{key}" aria-label="选择{e(p["title"])}" {"checked" if key in selected else ""}></td><td class="idx">{(page-1)*20+i+1:02}</td><td>{title_button}</td><td>{number(p.get("likes_count"))}</td><td>{number(p.get("favorites_count"))}</td><td>{number(p.get("comments_count"))}</td></tr>'
    if not rows:rows='<tr><td colspan="6" class="empty">尚无成功采集的帖子。采集开始后，点击「更新帖子列表」。</td></tr>'
    options=''.join(f'<option value="{n}" {"selected" if n==page else ""}>第 {n} 页</option>' for n in range(1,pages+1))
    sorts=''.join(button(label+(' ↓' if descending else ' ↑') if key==metric and key!='default' else label,'sort',key,extra=f'aria-pressed="{str(key==metric).lower()}"') for key,label in [('default','采集顺序'),('comments_count','评论量'),('likes_count','点赞量'),('favorites_count','收藏量')])
    active=job['status'] in ACTIVE
    return f'''<main class="wrap" id="results-view"><div class="intro results-intro"><div><div class="eyebrow">Consumer intelligence</div><h1>Looking closer.</h1><p>收集真实消费者讨论，选择值得进一步分析的帖子。</p></div><div class="steps"><strong>搜索采集</strong><span>→</span><strong>帖子选择</strong><span>→</span><span>AI 提取</span><span>→</span><span>产品洞察</span></div></div>
    <div id="live-progress"></div><div class="refresh-row"><span id="new-posts" class="refresh-info"></span>{button('更新帖子列表','refresh')}</div>
    <section class="paper posts"><div class="section-head"><div><h2 id="post-title">本轮已采集帖子</h2><p class="meta">点击标题阅读正文与评论；排序和翻页不会改变已选状态。</p></div><span>共 {len(posts)} 篇</span></div><div class="controls"><div class="selection-tools">{button('全选全部帖子','select-all',disabled=not posts or len(selected)==len(posts))}{button('取消全选','select-none',disabled=not selected)}</div><div class="sort-tools"><span>排序方式</span>{sorts}</div></div>
    <div class="table-scroll"><table aria-label="本轮已采集帖子"><thead><tr><th><input id="page-all" type="checkbox" aria-label="全选当前页" {"checked" if visible and page_selected==len(visible) else ""} {"disabled" if not visible else ""}></th><th>序号</th><th>帖子标题</th><th>点赞量</th><th>收藏量</th><th>评论量</th></tr></thead><tbody>{rows}</tbody></table></div>
    <div class="pagination"><span class="muted small">显示 {(page-1)*20+1 if posts else 0}–{min(page*20,len(posts))} / {len(posts)} 篇 · 每页 20 篇</span><div class="page-buttons">{button('上一页','page',page-1,disabled=page==1)}<label class="page-picker">页码 <select id="page-select" aria-label="选择帖子列表页码" {"disabled" if not posts else ""}>{options}</select>共 {pages} 页</label>{button('下一页','page',page+1,disabled=page==pages)}</div></div></section>
    <section class="paper bottom"><div class="selection-summary"><div>已选择 <strong>{len(selected)}</strong> 篇帖子 <span class="muted">/ {len(posts)} 篇可选</span></div><span class="caption">包含其他分页中的选择</span></div>{button('采集完成后进入产品提取' if active else '进入产品提取','extract',primary=True,disabled=active or not selected,extra='data-requires-finished style="width:100%"')}<p class="hint">仅处理已选帖子；进入后核对范围和预算，再单独授权模型调用。</p>{button('查看本轮分析记录','analysis-history')}</section></main>'''

def verified_images(job,post,rows):
    root=Path(job['data_dir']).resolve();images=[]
    for media in rows.get('media',[]):
        if media['snapshot_id']!=post['snapshot_id'] or not media.get('verified_local') or not media.get('relative_path'):continue
        path=(root/media['relative_path']).resolve()
        if path.is_relative_to(root) and path.is_file():images.append(path)
    return images

def image_data(path):
    mime=mimetypes.guess_type(str(path))[0] or 'image/jpeg'
    if mime not in ('image/jpeg','image/png','image/webp','image/gif'):return None
    return f'data:{mime};base64,'+base64.b64encode(path.read_bytes()).decode('ascii')

def detail_html(job,post,rows,chosen,ordered,index=0,*,evidence_only=False,back_action='back-list'):
    images=verified_images(job,post,rows);index=max(0,min(index,len(images)-1))
    gallery='<div class="media-note">此快照没有已验证的本地图片。</div>'
    if images:
        src=image_data(images[index])
        gallery=f'<section class="post-gallery"><div class="image-stage"><img src="{e(src)}" alt="原帖配图，第 {index+1} 张"></div><div class="image-controls">{button("上一张","image",index-1,disabled=index==0)}<span>{index+1} / {len(images)}</span>{button("下一张","image",index+1,disabled=index==len(images)-1)}</div></section>'
    comments=[SimpleNamespace(**r,level=r['comment_level'],resolved_parent_observation_id=r['parent_observation_id']) for r in rows['comments'] if r['snapshot_id']==post['snapshot_id']]
    discussion=''.join(f'<div class="comment" style="margin-left:{min(depth,5)*18}px"><div class="comment-body"><div class="comment-meta"><strong>{"子回复" if depth else "一级评论"}</strong><small>{e(display_date(getattr(comment,"created_at",None) or getattr(comment,"created_at_raw",None)))}</small></div><p class="comment-text">{e(comment.content or "未提供文本")}</p></div></div>' for comment,depth in ordered_comments(SimpleNamespace(comments=comments)))
    if not discussion:discussion='<p class="muted">此快照没有采集到评论。</p>'
    key=collection.post_key(post);position=next(i for i,p in enumerate(ordered) if collection.post_key(p)==key)
    metrics=''.join(f'<div><strong>{number(post.get(k))}</strong><small>{label}</small></div>' for k,label in [('likes_count','点赞量'),('favorites_count','收藏量'),('comments_count','平台评论量')])
    back=button('← 返回',back_action)
    introduction='查看分析引用的采集快照和原始讨论。' if evidence_only else '回到消费者的原始讨论，阅读后决定是否纳入分析。'
    body=f'''<main class="wrap" id="detail-view"><div class="detail-top">{back}<span class="detail-crumb">{e(job['config']['category'])}研究 / 帖子详情</span></div><div class="detail-heading"><div class="eyebrow">Consumer intelligence / Source view</div><h1>Closer to the source.</h1><p>{introduction}</p></div><div class="paper detail-layout"><article class="detail-card"><div class="detail-label">原始帖子</div><h2 class="detail-title">{e(post['title'] or '未提供标题')}</h2><div class="post-metrics">{metrics}</div><p class="detail-body">{e(post.get('description') or '未提供正文')}</p>{gallery}</article><section class="detail-card detail-comments"><div class="detail-label">评论与回复</div><h2>消费者讨论</h2><div class="comment-note">实际采集 {len(comments)} 条评论和回复，不等于平台评论总量。</div>{discussion}</section></div>'''
    if not evidence_only:
        body+=f'''<section class="paper detail-selection"><div><label><input type="checkbox" data-action="choose" data-value="{key}" {"checked" if key in chosen else ""}>将此帖子纳入本轮分析</label><p class="small muted">本轮已选择 {len(chosen)} / {len(ordered)} 篇帖子</p></div><nav class="detail-pager" aria-label="帖子连续浏览">{button('上一篇','step-post',-1,disabled=position==0)}<span class="detail-position">{position+1} / {len(ordered)} 篇</span>{button('下一篇','step-post',1,disabled=position==len(ordered)-1)}</nav></section>'''
    return body+'</main>'

def login_settings_dialog(*, qr=None, confirmed=False, has_job=False, error=''):
    close = button('关闭', 'dismiss-login-result')
    if confirmed:
        heading = '已登录，无需扫码'
        body = '<p>小红书已连接，可以直接搜索。</p>'
        action = button('返回任务', 'return-job', primary=True) if has_job else button('返回搜索', 'nav', 'home', primary=True)
    elif qr:
        heading = '小红书扫码登录'
        remaining = max(0, int(qr['expires_at'] - __import__('time').time()))
        if remaining:
            image = base64.b64encode(qr['image']).decode()
            body = f'<img class="qr" src="data:image/png;base64,{image}" alt="小红书扫码登录二维码"><p>请用小红书 App 扫码，并在手机上确认。二维码约 {remaining} 秒后到期。</p>'
            action = button('我已扫码，检查登录', 'login-check', primary=True)
        else:
            body = '<p>二维码已到期，请重新获取。</p>'
            action = button('重新获取二维码', 'login-qr', primary=True)
    else:
        return ''
    notice = f'<div class="live-message error" role="alert">{e(error)}</div>' if error else ''
    return f'''<dialog class="dialog settings-login-dialog" data-open aria-labelledby="settings-login-title">
        <h2 id="settings-login-title">{heading}</h2>{body}
        {notice}
        <div class="dialog-actions">{close}{action}</div>
    </dialog>'''


def settings_html(state, *, pending=False, key_saved=False, key_status='unset', key_draft=False):
    labels={'logged_in':'已登录','not_logged_in':'尚未登录','check_failed':'检查失败','unavailable':'服务未连接'}
    key_labels = {'unset': '未配置', 'untested': '已保存 · 待测试', 'verified': '已成功配置', 'failed': '配置失败'}
    key_placeholder = '已测试，点击「保存设置」保留' if key_draft else '••••••••（已保存，可输入新 Key 替换）' if key_saved else '输入 API Key'
    prompt='<div class="login-context"><strong>登录后继续本次搜索</strong><p>已保留产品名称、排序和关键词，请扫码并在手机上确认。</p></div>' if pending else ''
    return f'''<main class="page settings-page"><section class="subpage"><div class="heading-row"><div><div class="eyebrow">Connection settings</div><h1>设置</h1><p class="lead">管理数据来源和 AI 服务的连接。</p></div></div>{prompt}<div class="panel settings-card"><div class="eyebrow">01 / 数据来源</div><h2>小红书登录</h2><p>连接本机小红书采集服务。使用手机扫码确认，无需输入密码。</p><div class="settings-actions"><span class="status">{labels.get(state,'尚未检查')}</span><div class="buttons">{button('检查登录并继续搜索' if pending else '检查登录状态','login-check')}{button('获取 / 更新登录二维码','login-qr',primary=True)}</div></div></div>
    <div class="panel settings-card"><div class="eyebrow">02 / AI 服务</div><h2>Qwen API Key</h2><p>阿里云百炼 · 用于产品观点提取与身份解析。</p><label for="live-api-key">API Key</label><div class="key-field"><input id="live-api-key" type="password" autocomplete="off" placeholder="{e(key_placeholder)}">{button('显示','show-key')}</div><p class="mini">保存后在本次服务器运行期间有效。搜索、采集与浏览已有结果无需 Key，付费分析需单独确认。</p><div class="settings-actions"><span class="status" data-key-status="{e(key_status)}" role="status">{key_labels[key_status]}</span><div class="buttons">{button('测试连接','test-key')}{button('保存设置','save-key',primary=True)}</div></div></div></section></main>'''

def history_html(jobs):
    rows = []
    sorts = {value: label for label, value in collection.SORTS.items()}
    for job in jobs:
        status = job['status']
        config = job['config']
        sort_names = '、'.join(sorts.get(value, value) for value in config.get('selected_sorts', ['综合']))
        keyword_count = len(config.get('keyword_indices', [8]))
        collected = job.get('collected_count')
        collection_note = '采集数量暂不可用' if collected is None else f'已采集 {collected} 篇'
        analysis = job.get('latest_analysis')
        analysis_note = '尚未分析'
        if job.get('analysis_unavailable'):
            analysis_note = '分析记录暂不可用'
        elif analysis:
            analysis_note = f'最近分析 {analysis["completed_count"]} 篇'
        action_label = '继续分析' if status == 'completed' and collected and not (analysis and analysis['has_result']) else '查看任务'
        rows.append(f'''
            <div class="history-row">
                <div><strong>{e(config["category"])}</strong><small>{e(display_date(job.get("created_at", "")))}</small></div>
                <div>{keyword_count} 个关键词 · {e(sort_names)}</div>
                <div>{collection_note}<small>{analysis_note}</small></div>
                <div>
                    <span class="status" data-status="{e(status)}">{STATUS.get(status, e(status))}</span>
                    <button type="button" class="linkbtn history-action" data-action="open-job" data-value="{e(job["key"])}">{action_label} →</button>
                </div>
            </div>''')
    search = '''
        <div class="searchbox history-search">
            <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="10.7" cy="10.7" r="6.7"/><path d="m16 16 5 5" stroke-linecap="round"/></svg>
            <input id="history-search" type="search" aria-label="按产品名称搜索历史" placeholder="搜索产品名称，例如耳机、腮红" autocomplete="off">
        </div>
        <p class="empty" id="history-no-match" role="status" hidden>没有找到匹配的历史搜索。</p>
    ''' if jobs else ''
    records = (
        '<div class="history-list" role="region" aria-label="历史任务列表" tabindex="0">'
        '<div class="history-row heading"><span>产品品类 / 时间</span><span>搜索配置</span><span>任务数据</span><span>状态 / 操作</span></div>'
        + ''.join(rows) + '</div>'
        if rows else '<div class="empty">还没有搜索任务。</div>'
    )
    return f'''
        <main class="page history-page">
            <section class="subpage">
                <div class="heading-row">
                    <div><div class="eyebrow">Research history</div><h1>历史搜索</h1><p class="lead">查看之前的研究任务，继续选择帖子或阅读产品洞察。</p></div>
                    {button("＋ 新建搜索", "new-search", primary=True)}
                </div>
                <div class="panel">{search}{records}</div>
            </section>
            <dialog class="history-loading" aria-labelledby="history-loading-title">
                <div class="history-loading-spinner" aria-hidden="true"></div>
                <div id="history-loading-title" role="status">正在加载任务…</div>
            </dialog>
        </main>'''
