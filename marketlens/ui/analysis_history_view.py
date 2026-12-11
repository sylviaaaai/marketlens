"""Render saved brand-analysis runs for one collection job."""
from pathlib import Path

from marketlens.batch.store import read
from marketlens.ui.consumer_views import button, display_date, e, number


def saved_brand_count(run):
    """Use the same run's saved count of brand name groups as the results page."""
    try:
        pointer = read(Path(run['root']) / run['run_id'] / 'latest.json')
        report = read(Path(pointer['report']))
        if report.get('run_id') == run['run_id']:
            count = report['page']['brand_name_groups']
            if type(count) is int and count >= 0:
                return count
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def run_card(run, category, index, titles):
    run_id = run['run_id']
    name = f'{category}-{index:03d}'
    pins = run['selected_posts']
    post_list = ''.join(
        f'<li><span>{i:02d}</span>{e(titles.get((p["source_post_id"],p["snapshot_id"])) or "原标题暂不可用")}</li>'
        for i,p in enumerate(pins,1)
    )
    count = saved_brand_count(run)
    status = '部分完成' if run['status']=='completed_with_failures' else '已完成'
    updated = display_date(run.get('updated'))
    popover = f'analysis-posts-{index}'
    open_button = button('查看品牌分析 →','open-analysis-result',run_id,extra=f'aria-label="查看品牌分析：{e(name)}"')
    return f'''<article class="ml-run-card">
      <div class="ml-run-top">
        <div><div class="ml-run-kicker">品牌汇总 ID</div><h2>{e(category)}<b>-{index:03d}</b></h2>
        <p>{e(updated)} · 第 {index} 次分析</p></div><span class="ml-run-state">{status}</span>
      </div>
      <div class="ml-run-metrics">
        <div class="ml-post-preview">
          <button type="button" class="ml-run-metric" data-analysis-posts aria-expanded="false" aria-controls="{popover}">
            <span>选取帖子</span><span><b>{len(pins)}</b> 篇</span><small>查看帖子清单 ↓</small>
          </button>
          <div class="ml-preview-pop" id="{popover}"><div class="ml-preview-head">
            <strong>本次选取的帖子 · {len(pins)} 篇</strong><button type="button" data-analysis-post-close>收起</button>
          </div><ol tabindex="0" aria-label="本次选取的帖子清单">{post_list}</ol></div>
        </div>
        <div class="ml-run-metric ml-brand-metric"><span>获得品牌</span><span><b>{number(count) if count is not None else '—'}</b>{' 个' if count is not None else ''}</span>
          <small>{'含仅提及的品牌' if count is not None else '暂未读取到统计'}</small></div>
      </div>
      <footer class="ml-run-foot">{open_button}</footer>
    </article>'''


def render(job, runs, posts):
    titles = {(p['source_post_id'],p['snapshot_id']):p.get('title') for p in posts}
    category = job['config']['category']
    ordered = sorted(runs,key=lambda r:r['creation_order'])
    cards = [run_card(r,category,i,titles) for i,r in enumerate(ordered,1) if r['has_result']]
    listing = ''.join(reversed(cards)) or '<p class="ml-archive-empty">这轮搜索还没有品牌分析结果。返回搜索结果后可选择帖子开始分析。</p>'
    return f'''<main class="ml-insights ml-archive">
      <div class="ml-archive-back">{button('← 返回本轮搜索结果','return-job')}</div>
      <div class="ml-heading ml-discovery-heading">
        <div class="eyebrow" lang="en">Consumer Intelligence / Analysis Records</div>
        <h1 lang="en">Research archive.</h1>
        <p class="ml-discovery-lead">本轮分析记录</p>
        <p>查看同一次搜索下各轮选取的帖子和品牌发现。</p>
      </div>
      <div class="ml-archive-scope"><div><small>本轮目标产品</small><strong>{e(category)}</strong></div>
        <span>共 <b>{len(cards)}</b> 次分析</span></div>
      <div class="ml-archive-list">{listing}</div>
    </main>'''
