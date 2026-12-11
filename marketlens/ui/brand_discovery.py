"""Consumer discovery and detail views over the existing published projections."""
from collections import defaultdict

from experiments.product_identity_kb.brand_evidence import brand_key
from marketlens.annotation.ai.entity_resolution import load_rules
from marketlens.annotation.product_catalog_view import (
    KIND_LABELS, aspect_groups, aspect_label, countable, opinion_statistics,
)
from marketlens.annotation.product_experience import experience_brands, experience_projection, version_options, version_slice
from marketlens.ui.consumer_views import button, e
from marketlens.ui.product_experience_components import conditions_text


SENTIMENTS = {'positive': '正面', 'negative': '负面', 'neutral': '中性', 'uncertain': '不确定'}
SORTS = {'opinions': '有效评价最多', 'sources': '讨论来源最多', 'posts': '覆盖帖子最多', 'name': '品牌名称'}
SORT_KEYS = {'opinions': 'opinion_count', 'sources': 'independent_discussion_sources', 'posts': 'post_count'}
REVIEW = 'AI 提取 · 未经人工核验'


def control(label, action, value='', selected=None):
    extra = '' if selected is None else f'aria-pressed="{str(selected).lower()}"'
    return button(label, action, value, extra=extra)


def bar(counts, legend=True):
    """Width reflects only the three sentiments used by the official denominator."""
    values = [(key, counts.get(key, 0)) for key in ('positive', 'negative', 'neutral')]
    total = sum(n for _, n in values)
    label = ' · '.join(f'{SENTIMENTS[k]} {n}' for k, n in values)
    spans = ''.join(f'<i class="{k}" style="flex-grow:{n}"></i>' for k, n in values if n)
    chart = f'<div class="ml-stack" role="img" aria-label="{label}">{spans}</div>'
    return chart + (f'<div class="ml-legend">{label if total else "暂无可纳入情感分布的评价"}</div>' if legend else '')


def stat(value, label):
    return f'<div class="ml-stat"><strong>{value:,}</strong><span>{label}</span></div>'


def product_tab_count(scope, aspect, sentiment):
    if not aspect and not sentiment:return scope['opinion_count']
    rows=[f for f in scope['evidence'] if countable(f) and (not sentiment or f['claim'].get('sentiment')==sentiment)]
    if not aspect:return opinion_statistics(rows)['opinion_count']
    return next((g['claim_count'] for g in aspect_groups(rows) if g['key']==aspect['key']),0)


def brand_card(brand):
    aspects = sorted((g for g in brand['discussion_groups'] if g['key'].startswith('standard:')),
                     key=lambda g: (-g['source_count'], g['label']))[:3]
    ranks = ''.join(f'<div class="ml-rank"><span>{e(g["label"])}</span>{bar(g["sentiments"], False)}'
                    f'<b title="独立评价来源">{g["source_count"]}</b></div>' for g in aspects)
    ranking = f'<div class="ml-ranks">{ranks}</div>' if ranks else '<p>暂无已分类的评价属性</p>'
    name = brand['display_name']
    alias = brand.get('brand_en') or ''
    note = alias if alias and alias.casefold() != name.casefold() else ('身份已核验' if brand['verified_identity'] else '')
    note_html = f'<p>{e(note)}</p>' if note else ''
    open_brand = button('查看品牌洞察','insight-brand',brand['brand_key'],extra=f'aria-label="查看品牌洞察：{e(name)}"')
    return f'''<article class="ml-brand">
      <div class="ml-card-head"><div><h3>{e(name)}</h3>{note_html}</div>
        <div class="ml-card-stats">{stat(brand['opinion_count'],'有效评价')}{stat(brand['post_count'],'覆盖帖子')}</div></div>
      <div class="ml-card-mid"><div><h4>评价情感分布</h4>{bar(brand['sentiments'])}</div>
        <div><h4>讨论最多的评价属性</h4>{ranking}</div></div>
      <footer class="ml-card-foot">{open_brand}</footer></article>'''


def discovery(data, brands, state):
    category = data.get('target_category', '')
    query = state.get('query', '')
    if query:
        matched = {c['display_group_id'] for c in experience_projection(data, query)}
        visible = [b for b in brands if any(c['display_group_id'] in matched for c in b['children'])]
    else:
        visible = brands
    sort = state.get('sort', 'opinions')
    visible = sorted(visible, key=lambda b: (-b[SORT_KEYS[sort]] if sort in SORT_KEYS else 0, b['display_name'].casefold(), b['brand_key']))
    totals = opinion_statistics(data['facts'], data.get('mention_occurrences', []))
    options = ''.join(f'<option value="{k}" {"selected" if k == sort else ""}>{v}</option>' for k,v in SORTS.items())
    cards = ''.join(map(brand_card, visible)) or '<p class="ml-empty">没有匹配的品牌。</p>'
    return f'''<section aria-label="品牌发现"><div class="ml-heading ml-discovery-heading">
      <div class="eyebrow" lang="en">Consumer Intelligence / Discovery</div>
      <h1 lang="en">Beyond the surface.</h1>
      <p class="ml-discovery-lead">发现消费者眼中的品牌。</p>
      <p>从讨论中发现品牌，并深入每一条评价的原文证据。</p><p><small>{REVIEW}</small></p></div>
      <div class="ml-research"><div class="ml-category"><small>目标研究产品</small><strong>{e(category or '未指定')}</strong></div>
      {stat(len(brands),'品牌数')}{stat(totals['opinion_count'],'有效评价')}{stat(len(data['posts']),'研究帖子')}</div>
      <div class="ml-toolbar"><h2>品牌列表 <small>{len(visible)}</small></h2><form data-insight-search>
        <input name="query" type="search" maxlength="100" value="{e(query)}" aria-label="搜索品牌或别名" placeholder="搜索品牌或别名">
        <button type="submit" class="outline">搜索</button>
        <select data-insight-sort aria-label="品牌排序">{options}</select></form></div>
      <div class="ml-brand-grid">{cards}</div></section>'''


def source_navigation(data):
    return {pin['source_post_id']: pin for pin in data.get('mvp_selected_pins', [])}


def evidence_card(fact, *, title, children, can_open):
    claim = fact['claim']
    sentiment = claim.get('sentiment') if countable(fact) else None
    label = SENTIMENTS.get(sentiment, '情感未明确') if countable(fact) else KIND_LABELS.get(claim['kind'], '其他记录')
    conditions = conditions_text(claim.get('conditions'))
    condition = f'<div class="ml-condition">使用条件 · {e(conditions)}</div>' if conditions else ''
    candidate = (fact.get('aspect_mapping') or {}).get('candidate_label')
    attribute = f'{aspect_label(fact)} · {candidate}' if candidate else aspect_label(fact)
    source = fact.get('source') or {}
    parent = fact.get('parent_source')
    text = f'<p class="ml-context-text">{e(source.get("text") or "未保存来源文本")}</p>'
    if parent:
        text += f'<p class="ml-context-text"><b>父评论</b> {e(parent.get("text"))}</p>'
    text += ''.join(f'<p class="ml-context-text"><b>子回复</b> {e(reply.get("text"))}</p>' for reply in children)
    link = ''
    if can_open:
        link = control('查看采集快照 →', 'insight-source', fact['post_id'])
    return f'''<article class="ml-evidence {e(sentiment)}"><div class="ml-evidence-meta"><span class="ml-sentiment-label">{e(label)}</span><span>{e(attribute)}</span></div>
      <blockquote>{e(fact.get('quote') or claim.get('quote') or '未提供引文')}</blockquote>{condition}
      <div class="ml-source-id">{e(fact['source_id'])} · {'身份已核验' if fact['bucket']=='confirmed_identity_preview' else '候选身份待核验'}</div>
      <details><summary>展开原文与上下文</summary><div class="ml-context"><div class="ml-context-head"><strong>{e(title or '原始帖子')}</strong>{link}</div>
      {text}</div></details></article>'''


def brand_detail(data, brand, state):
    product = state.get('product', '')
    selected = next((c for c in brand['children'] if c['display_group_id'] == product), None)
    versions = version_options(selected) if selected else []
    version = state.get('version','')
    scope = version_slice(selected,version) if version in versions else selected or brand
    base = scope['evidence']
    opinions = [f for f in base if countable(f)]
    groups = aspect_groups(opinions)
    aspect = next((g for g in groups if g['key'] == state.get('aspect')), None)
    keys = set(aspect['claim_keys']) if aspect else None
    by_aspect = [f for f in opinions if keys is None or f['claim_key'] in keys]
    sentiment = state.get('sentiment', '')
    by_sentiment = [f for f in opinions if not sentiment or f['claim'].get('sentiment') == sentiment]
    filtered = [f for f in by_aspect if not sentiment or f['claim'].get('sentiment') == sentiment]
    appearances = [m for c in (brand['children'] if selected is None else [scope]) for m in c['appearances']]
    metrics = opinion_statistics(filtered if aspect or sentiment else base, [] if aspect or sentiment else appearances)
    tabs = control(f'全部产品 {product_tab_count(brand,aspect,sentiment)}', 'insight-product', '', selected is None)
    tabs += ''.join(control(f'{"品牌级 · 未明确产品" if c["level"] == "brand" else c["name"]} {product_tab_count(c,aspect,sentiment)}',
                            'insight-product', c['display_group_id'], c is selected) for c in brand['children'])
    version_tabs = ''
    if len(versions)>1:
        version_tabs = '<div class="ml-products"><strong>代际或版本</strong><div>' + control('全部版本','insight-version','',not version)
        version_tabs += ''.join(control(v,'insight-version',v,v==version) for v in versions) + '</div></div>'
    filtered_groups = {g['key']:g for g in aspect_groups(by_sentiment)}
    aspects = control('全部属性', 'insight-aspect', '', aspect is None)
    for g in groups:
        counts = filtered_groups.get(g['key'], {})
        aspects += f'''<div class="ml-aspect-row">{control(g['label'],'insight-aspect',g['key'],g is aspect)}
          <div>{bar(counts.get('sentiments', {}), False)}<small>{counts.get('source_count',0)} 个来源 · {counts.get('claim_count',0)} 条评价</small></div></div>'''
    polarity_counts = opinion_statistics(by_aspect)['opinion_sentiments']
    polarity = control(f'全部 {len(by_aspect)}', 'insight-sentiment', '', not sentiment)
    polarity += ''.join(control(f'{label} {polarity_counts.get(k,0)}', 'insight-sentiment', k, k == sentiment)
                        for k,label in SENTIMENTS.items())
    titles = {p['post_id']:p.get('title') for p in data['posts']}
    children = defaultdict(list)
    for post_id, sources in data.get('all_sources', {}).items():
        for source in sources.values():
            if parent := source.get('parent_source_id'):
                children[post_id,parent].append(source)
    for fact in data['facts']:
        source = fact.get('source') or {}
        if parent := source.get('parent_source_id'):
            rows = children[fact['post_id'],parent]
            if not any(r.get('source_id') == fact['source_id'] for r in rows):
                rows.append(dict(source, source_id=fact['source_id']))
    pins = source_navigation(data)

    def card(f):
        pid = f['post_id']
        return evidence_card(f, title=titles.get(pid), children=children[pid,f['source_id']],
                             can_open=pid in pins and bool(data.get('mvp_collection_job')))

    evidence = ''.join(map(card, filtered)) or '<p class="ml-empty">当前筛选范围没有可展示的评价。</p>'
    records = [f for f in base if not countable(f)]
    other = (f'<details class="ml-other"><summary>购买行为与其他信息 · {len(records)} 条 · 当前产品范围</summary>'
             + ''.join(map(card,records)) + '</details>') if records else ''
    mentions = ''
    if not base and appearances:
        mentions = '<details class="ml-other"><summary>查看原始产品提及</summary>' + ''.join(
            f'<p>{e(m.get("text") or m.get("surface"))} <small>{e(m["source_id"])}</small></p>' for m in appearances) + '</details>'
    return f'''<section aria-label="品牌详情">
      <div class="ml-heading ml-detail-head"><h1>{e(brand['display_name'])}</h1><p>{REVIEW}</p></div>
      <section class="ml-panel ml-overview"><div class="ml-products"><strong>产品及系列</strong><div>{tabs}</div></div>{version_tabs}
      <div class="ml-overview-stats">{stat(metrics['opinion_count'],'有效评价')}{stat(metrics['independent_opinion_sources'],'独立评价来源')}{stat(metrics['post_count'],'覆盖帖子')}
      <div><h4>评价情感分布</h4>{bar(metrics['sentiments'])}</div></div></section>
      <div class="ml-detail-grid"><aside class="ml-panel"><h2>评价属性</h2><p>属性情感按来源分别去重</p>{aspects}</aside>
      <section class="ml-panel"><h2>原文证据</h2><div class="ml-polarity">{polarity}</div>{evidence}{other}{mentions}</section></div></section>'''


def scoped_brand_names(data):
    """Keep scoped product aliases out of brand headings on saved publications."""
    catalog = data.get('identity_catalog', {})
    alias_roots = {a['alias_id']: a['brand_id'] for a in
                   data.get('v05_projection', {}).get('alias_statuses', []) if a['status']=='confirmed'}
    brand_names = defaultdict(set)
    product_names = defaultdict(set)
    owners = defaultdict(set)
    for alias in data.get('confirmed_identity_aliases', []):
        root = alias_roots.get(alias['id'])
        if not root:
            continue
        name = brand_key(alias['surface'])
        entity = catalog.get(alias['entity_id'], {})
        if entity.get('kind')=='brand' and not (alias.get('category_scope') or alias.get('brand_scope')):
            brand_names[root].add(name)
        elif entity.get('kind') in ('family','product'):
            product_names[root].add(name)
            if (alias.get('category_scope') or entity.get('category')) == data.get('target_category'):
                owners[name].add(root)

    labels = dict(data.get('brand_labels', {}))
    for root, names in product_names.items():
        label = labels.get(root, {})
        excluded = names - brand_names[root] - {brand_key(catalog.get(root, {}).get('name'))}
        labels[root] = dict(label, **{key: label.get(key) if brand_key(label.get(key)) not in excluded else None
                                     for key in ('en','zh')},
                            search_aliases=[name for name in label.get('search_aliases', []) if brand_key(name) not in excluded])
    # The shared identity rules record product abbreviations observed in the brand field.
    mistaken_brand_names = {brand_key(name) for rule in load_rules()['family_aliases']
                            for name in rule.get('raw_brands', [])} if owners else set()
    wrong_roots = set()
    for uid, entity in catalog.items():
        name = brand_key(entity['name'])
        if name not in mistaken_brand_names:
            continue
        matches = owners.get(name, set())
        if (entity['kind']=='brand' and len(matches)==1 and uid not in matches and not brand_names.get(uid)
                and data.get('identity_statuses', {}).get(uid)!='confirmed'):
            wrong_roots.add(uid)
    if not wrong_roots:
        return dict(data, brand_labels=labels) if product_names else data

    def unassigned(row):
        return row.get('entity_id') in wrong_roots or row.get('canonical_brand_id') in wrong_roots

    return dict(data, brand_labels=labels,
                facts=[dict(f, entity_id=None, bucket='quarantine', identity_status='unresolved')
                       if unassigned(f) else f for f in data['facts']],
                mention_occurrences=[dict(m, entity_id=None) if unassigned(m) else m for m in data.get('mention_occurrences', [])])


def render(data, state, *, analysis_back=''):
    data = scoped_brand_names(data)
    brands = experience_brands(experience_projection(data, data.get('target_category', '')))
    brand = next((b for b in brands if b['brand_key'] == state.get('brand')), None)
    if brand:
        back = control('← 返回品牌列表', 'insight-brand')
    else:
        back = control(analysis_back, 'leave-analysis') if analysis_back else ''
    navigation = f'<nav class="ml-insight-back" aria-label="返回导航">{back}</nav>' if back else ''
    body = brand_detail(data, brand, state) if brand else discovery(data, brands, state)
    return f'<main class="ml-insights">{navigation}{body}</main>'
