"""Presentation of real analysis ledger states for the consumer MVP."""
from datetime import datetime, timezone

from marketlens.ui.consumer_views import e


STYLES = '''<style>
[data-testid="stDialog"] > div:has(.ml-confirm-state){width:min(780px,calc(100% - 32px));background:#fffefa;border:1px solid #dcded9;border-radius:18px}
[role="dialog"]:has(.ml-confirm-state) button[kind="primary"]{background:#405780;border-color:#405780;color:#fff}
.ml-confirm-section{border-top:1px solid #e3e3dd;padding-top:14px}
.ml-confirm-heading{margin:0;color:#242933;font-size:15px;font-weight:700}
.ml-confirm-heading span{margin-right:10px;font-variant-numeric:tabular-nums}
.ml-confirm-model{margin-left:9px;color:#657281;font-size:13px}
.ml-run{display:grid;grid-template-columns:minmax(260px,.9fr) minmax(0,2.1fr);gap:20px;color:#242933;font-family:system-ui,'Microsoft YaHei',sans-serif}
.ml-run section{border:1px solid #d4d9df;border-radius:15px;background:#fffefa;padding:24px 26px;min-width:0;min-height:430px}
.ml-run .ml-ring-panel{display:flex;flex-direction:column;justify-content:center;text-align:center;background:radial-gradient(circle at 50% 37%,#eef3f8 0%,#fffefa 75%)}
.ml-ring{width:min(100%,clamp(190px,18vw,226px));aspect-ratio:1;margin:16px auto;display:grid;place-items:center;position:relative}
.ml-ring,.ml-ring::before{border-radius:50%}
.ml-ring::before{content:'';position:absolute;inset:9px;background:#f7f9fb}.ml-ring>div{position:relative}
.ml-ring strong{font:400 53px Georgia,serif;color:#405780}.ml-ring small{display:block;color:#657281}
.ml-analysis-eyebrow{font-size:11px;font-weight:700;letter-spacing:2px;text-transform:uppercase;color:#405780}
.ml-run-hero{display:flex;justify-content:space-between;align-items:end;gap:18px;margin:0 0 24px}
.ml-run-hero h2{font:400 clamp(36px,4.3vw,61px)/1.04 Georgia,serif;letter-spacing:-.045em;margin:7px 0 8px}
.ml-run-hero p{margin:0;color:#657281;font-size:13px}.ml-run-hero .ml-run-lead{font-size:17px;color:#242933;font-weight:700;margin-bottom:4px}
.ml-run-steps{color:#657281;font-size:13px;white-space:normal}.ml-run-steps strong{color:#405780}
.ml-run-budget{height:5px;background:#e8edf4;border-radius:5px;overflow:hidden;margin-top:8px}.ml-run-budget span{display:block;height:100%;background:#405780}
.ml-run h3{margin:0 0 8px;font-size:22px}.ml-run p{margin:4px 0;color:#657281;font-size:13px}
.ml-jobs{max-height:clamp(320px,47vh,540px);overflow:auto;margin:8px 0 0;padding:0;list-style:none}
.ml-jobs li,.ml-confirm-list li{display:flex;gap:10px;align-items:center;padding:8px 0;border-bottom:1px solid #e5e7e4;overflow-wrap:anywhere}
.ml-jobs li b{flex:1;font-size:14px;font-weight:500}.ml-job-state{font-size:12px;border-radius:5px;padding:3px 8px;background:#e9edf4;color:#405780;white-space:nowrap}
.ml-job-state.completed{background:#e7efe8;color:#506f5a}.ml-job-state.failed,.ml-job-state.failed_uncertain,.ml-job-state.retryable{background:#f7ebe8;color:#895751}
.ml-confirm-list{max-height:clamp(160px,27vh,290px);overflow:auto;background:#fffefa;border:1px solid #d4d9df;border-radius:8px;margin:0;padding:0 12px;list-style:none}
.ml-confirm-list li span{color:#67788c;font-size:12px}.ml-confirm-list li:last-child{border-bottom:0}
.ml-confirm-state{display:inline-block;background:#eef1f6;color:#405780;padding:5px 9px;border-radius:6px;font-size:13px}
@media(max-width:720px){.ml-run{grid-template-columns:1fr}.ml-run section{min-height:0;padding:20px}.ml-run-hero{display:block}.ml-run-steps{margin-top:8px}}
</style>'''

RECOVERY_STYLES = '''<style>
.st-key-analysis_recovery_banner{background:linear-gradient(105deg,#fff7d5,#e5eddf);border-radius:9px;padding:10px 16px;margin:8px 0 18px}
.st-key-analysis_recovery_banner button{color:#946300!important;text-align:left;justify-content:flex-start;min-height:36px}
.st-key-analysis_recovery_banner button p{text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:4px}
.st-key-analysis_recovery_banner button:hover{color:#684400!important;background:#e9d99b33!important}
.st-key-analysis_recovery_banner button:focus-visible{outline:2px solid #a77c28;outline-offset:3px}
[role="dialog"]:has(.ml-recovery-cards){background:#fffefa;border-radius:18px}
.ml-recovery-cards{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px;margin:12px 0}
.ml-recovery-card{grid-column:span 2;padding:14px;border:1px solid #d5dce5;border-radius:9px;background:#edf1f7}
.ml-recovery-card.calls,.ml-recovery-card.cost{grid-column:span 3}
.ml-recovery-card span{display:block;font-size:12px;color:#74818c;margin-bottom:6px}
.ml-recovery-card strong{font-size:25px;color:#405780}
.ml-recovery-card.cost{background:#f5f1e6;border-color:#e3d9c2}
.ml-recovery-card.success{background:#eaf2eb;border-color:#d1e2d3}
.ml-recovery-card.success strong{color:#496e56}
.ml-recovery-card.failed{background:#f7eae5;border-color:#ebd2c9}
.ml-recovery-card.failed strong{color:#a46757}
@media(max-width:500px){.ml-recovery-card{padding:9px}.ml-recovery-card strong{font-size:19px}}
</style>'''

STATES = {'completed': '已完成', 'running': '处理中', 'failed': '失败',
          'failed_uncertain': '结果不确定', 'retryable': '待恢复', 'pending': '排队中', 'ready': '待处理'}


def post_list(rows):
    return '<ol class="ml-confirm-list">' + ''.join(
        f'<li><span>{i:02}</span>{e(row["帖子标题"])}</li>' for i,row in enumerate(rows,1)) + '</ol>'


def progress_html(descriptor, value, titles):
    run, counts = value['run'], value['counts']
    total = descriptor['post_count']
    done = counts['states'].get('completed', 0)
    pct = min(100, round(100*done/max(1,total)))
    jobs = {job['post_id']:job for job in value['jobs']}
    ids = [p['source_post_id'] for p in descriptor.get('selected_posts', [])] or list(jobs)
    rows = []
    for pid in ids:
        state = jobs.get(pid, {}).get('state', 'pending')
        error=jobs.get(pid, {}).get('error')
        rows.append(f'<li><b>{e(titles.get(pid) or pid)}</b><span class="ml-job-state {e(state)}" title="{e(error)}">{e(STATES.get(state,state))}</span></li>')
    elapsed = '尚未开始'
    if run.get('started'):
        end = datetime.now(timezone.utc) if run['owner'] else datetime.fromisoformat(run.get('updated') or run['started'])
        seconds = max(0,int((end-datetime.fromisoformat(run['started'])).total_seconds()))
        elapsed = f'{seconds//60:02}:{seconds%60:02}'
    amount = counts['estimated_list_cost_cny']
    budget = descriptor['budget_cny']
    budget_pct = min(100,round(100*amount/budget)) if budget else 0
    model = (descriptor.get('execution') or {}).get('model')
    stage = value['stage'] if run['owner'] else {'paused':'已暂停','budget_paused':'预算不足，已暂停',
        'prepared':'等待确认或启动','ready':'等待确认或启动'}.get(run['status'],run['status'])
    return STYLES+f'''<div class="ml-run-hero"><div><div class="ml-analysis-eyebrow">Consumer Intelligence / Extraction</div>
       <h2 lang="en">Making sense.</h2><p class="ml-run-lead">提取消费者观点</p><p>从帖子与评论中识别产品、评价属性和原文证据。</p></div>
       <div class="ml-run-steps">搜索采集 → 帖子选择 → <strong>AI 提取</strong> → 产品洞察</div></div>
       <div class="ml-run"><section class="ml-ring-panel"><h3>提取进度</h3>
       <div class="ml-ring" style="background:conic-gradient(#405780 {pct}%,#dce4ef {pct}%)" role="progressbar" aria-label="已完成帖子" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{pct}">
       <div><strong>{pct}%</strong><small>{done} / {total} 篇已完成</small></div></div>
       <p>{e(stage)} · {elapsed}</p><p>费用估算与预留 ¥{amount:.4f} / 预算 ¥{budget:.2f}</p>
       <div class="ml-run-budget" aria-hidden="true"><span style="width:{budget_pct}%"></span></div></section>
       <section><h3>帖子提取状态</h3><p>{e(model+' · ') if model else ''}最多两篇并行提取 · 已复用 {value['reused']} 篇</p><ul class="ml-jobs">{''.join(rows)}</ul></section></div>'''
