"""Read-only user projection of the existing Phase 2.3 evidence, no new identities."""
from collections import Counter,defaultdict
import json
from pathlib import Path
import unicodedata
from urllib.parse import urlparse
from marketlens.knowledge.aspects.aspect_kb import ASPECT_REVIEW_MIN_PENDING, ASPECT_REVIEW_MIN_SOURCES

EXPERIENCES = '消费者体验与评价'
PURCHASE_INFO = '购买、版本与产品信息'
OTHER_INFO = '其他信息'
SECTIONS = (EXPERIENCES, PURCHASE_INFO, OTHER_INFO)
KIND_LABELS = {'behavior':'行为记录','comparison':'比较记录','observation':'描述',
               'product_fact':'产品信息','demand':'消费者需求','marketing_claim':'宣传主张'}


def countable(fact):
    return (fact['claim']['kind']=='opinion' and fact.get('sentiment_countable',True)
            and not fact.get('non_independent_source')
            and fact['claim'].get('evidence_nature') != 'summary')


def aspect_label(fact):
    mapping = fact.get('aspect_mapping') or {}
    if not countable(fact):
        return KIND_LABELS.get(fact['claim']['kind'],'其他记录')
    identifier = mapping.get('standard_aspect_id')
    return (mapping.get('label') or identifier) if identifier else '其他属性 · 待分类'


def aspect_groups(facts, *, include_records=False):
    """One aggregation for a product or a reporting scope, preserving two denominators."""
    groups = defaultdict(dict)
    names = {}
    for fact in facts:
        if fact.get('non_independent_source'):
            continue
        if countable(fact):
            mapping = fact.get('aspect_mapping') or {}
            identifier = mapping.get('standard_aspect_id')
            key = (EXPERIENCES, 'standard:'+identifier if identifier else 'open')
            label = aspect_label(fact)
        elif include_records:
            kind = fact['claim']['kind']
            section = PURCHASE_INFO if kind in {'behavior','comparison','product_fact','observation'} else OTHER_INFO
            key = (section, 'record:'+kind)
            label = KIND_LABELS.get(kind, '其他记录')
            identifier = None
        else:
            continue
        names[key] = (label, identifier)
        groups[key][fact['claim_key']] = fact
    result = []
    for key, claims in groups.items():
        label, identifier = names[key]
        sources = {(f['post_id'],f['source_id']) for f in claims.values()}
        signals = {(f['post_id'],f['source_id'],f['claim'].get('sentiment')) for f in claims.values() if countable(f)}
        counts = Counter(signal for _,_,signal in signals if signal is not None)
        result.append(dict(section=key[0],key=key[1],label=label,standard_aspect_id=identifier,
                           claim_count=len(claims),source_count=len(sources),sentiments=dict(sorted(counts.items())),
                           claim_keys=sorted(claims)))
    return sorted(result,key=lambda g:(SECTIONS.index(g['section']),g['key']=='open',-g['source_count'],g['label'],g['key']))


def latest_catalog_path(path):
    """Consumer view follows its selected run; experiment snapshot readers stay fixed."""
    path=Path(path)
    if path.parent.parent.name!='publications':return path
    root=path.parents[2];pointer=root/'latest.json'
    if not pointer.is_file():return path
    candidate=Path(json.loads(pointer.read_text(encoding='utf8'))['insights']).resolve()
    if candidate.is_relative_to((root/'publications').resolve()) and candidate.is_file():return candidate
    return path


def trusted_link(url):
    if not isinstance(url,str):return None
    p=urlparse(url);host=(p.hostname or '').lower()
    return url if p.scheme=='https' and (host=='xiaohongshu.com' or host.endswith('.xiaohongshu.com') or host=='xhslink.com' or host.endswith('.xhslink.com')) else None


def eligible(f,confirmed_only=False):
    if f.get('publication_excluded') or f['bucket']=='quarantine' or f['validator_status']!='valid' or not f.get('entity_id'):return False
    if confirmed_only and f['bucket']!='confirmed_identity_preview':return False
    r=f.get('resolution') or {}
    # A common ancestor can be shown only at its existing brand/family ID;
    # conflicting product alternatives never become multiple product cards.
    if r.get('status')=='ambiguous' and (f.get('grouping_decision') or {}).get('classification') not in ('tentative_group','partial_identity','unique_candidate'):return False
    if not f.get('target') or f['target'].get('status')!='linked':return False
    return True


def apply_publication_scope(data, *, non_independent_sources=None, publication_policy=None):
    """Apply recorded source decisions and the configured display policy to a read view."""
    excluded = data.get('non_independent_sources', {}) if non_independent_sources is None else non_independent_sources
    policy = publication_policy or data.get('publication_policy', 'candidate_preview')
    keys = {(post, sid) for post, ids in excluded.items() for sid in ids}
    facts = []
    for fact in data['facts']:
        summary = ((fact['post_id'], fact['source_id']) in keys or
                   fact['claim'].get('evidence_nature') == 'summary')
        reason = ('non_independent_summary' if summary else
                  'publication_requires_confirmed_identity'
                  if policy=='confirmed_only' and fact['bucket']!='confirmed_identity_preview' else None)
        facts.append(dict(fact, non_independent_source=summary, publication_excluded=reason))
    appearances = [
        dict(f, non_independent_source=(f['post_id'], f['source_id']) in keys,
             publication_excluded=policy=='confirmed_only' and f.get('identity_status')!='human_confirmed_identity')
        for f in data.get('mention_occurrences', [])
    ]
    return dict(data, facts=facts, mention_occurrences=appearances, non_independent_sources=excluded,
                publication_policy=policy)


def opinion_statistics(facts, appearances=(), *, confirmed_only=False):
    """Compute one set of denominators for any product, brand, run or filtered view."""
    facts = list(facts)
    shown = {f['claim_key']:f for f in facts if not f.get('non_independent_source') and eligible(f, confirmed_only)}
    opinions = {k:f for k,f in shown.items() if countable(f)}
    appearances = [f for f in appearances if f.get('entity_id') and not f.get('publication_excluded') and not f.get('non_independent_source')
                   and (not confirmed_only or f.get('identity_status')=='human_confirmed_identity')]
    def source_keys(rows):
        return {(f['post_id'],f['source_id']) for f in rows if f.get('source_id')}

    sources = source_keys([*shown.values(), *appearances])
    evaluation_sources = source_keys(opinions.values())
    extracted = {f['claim_key']:f for f in facts if countable(f)}
    reviewable = {f['claim_key']:f for f in facts if countable(f)
                  and f['validator_status'] in ('valid','unresolved','ambiguous')}
    def unclassified(rows):
        return sum(not (f.get('aspect_mapping') or {}).get('standard_aspect_id') for f in rows)

    pending_identity = {
        f['claim_key'] for f in facts
        if countable(f) and f['claim_key'] not in opinions and f['validator_status'] in ('valid','unresolved','ambiguous')
        and (not f.get('entity_id') or not f.get('target') or f['target'].get('status')!='linked'
             or (f.get('resolution') or {}).get('status')=='ambiguous')
    }
    aspects = aspect_groups(shown.values(), include_records=True)
    counts = Counter(f['claim'].get('sentiment') for f in opinions.values())
    sentiments = {s:counts[s] for s in ('positive','neutral','negative')}
    denominator = sum(sentiments.values())
    return dict(independent_discussion_sources=len(sources), independent_opinion_sources=len(evaluation_sources),
                extracted_opinion_claims=len(extracted),
                displayable_opinion_claims=len(opinions),
                standard_aspect_count=sum(bool(g['standard_aspect_id']) for g in aspects),
                pending_identity_opinion_claims=len(pending_identity),
                unclassified_opinion_claims=unclassified(reviewable.values()),
                displayable_unclassified_opinion_claims=unclassified(opinions.values()),
                source_keys=sources, comment_count=len(sources), post_count=len({p for p,_ in sources}),
                claim_count=len(shown), opinion_count=len(opinions), behavior_count=len(shown)-len(opinions),
                opinion_sentiments=dict(sorted((s or 'not_provided', n) for s, n in counts.items())),
                sentiments=sentiments, sentiment_denominator=denominator,
                ratios={s:n/denominator if denominator else 0 for s,n in sentiments.items()},
                discussion_groups=aspects)


def catalog_statistics(data, *, confirmed_only=False):
    counts = opinion_statistics(data['facts'], data.get('mention_occurrences', []), confirmed_only=confirmed_only)
    del counts['source_keys']
    counts['aspect_discovery_review'] = dict(
        ready_for_review=counts['displayable_unclassified_opinion_claims'] >= ASPECT_REVIEW_MIN_PENDING,
        min_displayable_unclassified_claims=ASPECT_REVIEW_MIN_PENDING,
        min_independent_sources_per_aspect=ASPECT_REVIEW_MIN_SOURCES,
    )
    return counts


def projection(data,query='',confirmed_only=False):
    facts=[f for f in data['facts'] if eligible(f,confirmed_only)]
    byproduct=defaultdict(list)
    for f in facts:byproduct[f['entity_id']].append(f)
    cards=[];q=query.strip().casefold()
    for p in data['products']:
        rows=byproduct[p['entity_id']]
        appearances=[m for m in data.get('mention_occurrences',[]) if m.get('entity_id')==p['entity_id']
                     and not m.get('publication_excluded') and not m.get('non_independent_source')]
        if confirmed_only:appearances=[m for m in appearances if m.get('identity_status')=='human_confirmed_identity']
        pending=[f for f in data['facts'] if f.get('entity_id')==p['entity_id'] and not eligible(f,False)]
        if not rows and not appearances:continue
        if confirmed_only and not rows and not appearances:continue
        searchable=' '.join(str(v or '') for v in [p['brand'],p['name'],p['category'],p['model'],p['generation'],p['variant'],*p['aliases']]).casefold()
        if q and q!=str(data.get('target_category','')).casefold() and q not in searchable:continue
        # One Claim / product, while retaining ALL original Target roles.
        grouped=defaultdict(list)
        for f in rows:grouped[f['claim_key']].append(f)
        evidence=[dict(v[0],target_records=[dict(raw_target=f['raw_target'],target=f['target']) for f in v]) for v in grouped.values()]
        counts = opinion_statistics([*evidence, *pending], appearances, confirmed_only=confirmed_only)
        cards.append(dict(p,evidence=evidence,pending_records=pending,appearances=appearances,
            **counts,
            brand_zh=data.get('brand_labels',{}).get(p['brand_id'],{}).get('zh'),
            brand_en=data.get('brand_labels',{}).get(p['brand_id'],{}).get('en'),
            verified_identity=all(f['bucket']=='confirmed_identity_preview' for f in evidence) if evidence else 'human_confirmed_identity' in p.get('identity_states',[]),
            display_name=p['name'] if p['name'].startswith(p['brand']) else p['brand']+' · '+p['name']))
        if p['generation'] and p['generation'] not in cards[-1]['display_name']:
            cards[-1]['display_name']+='（'+p['generation']+'）'
        elif p['level']=='family' and any(child.get('parent_id')==p['entity_id'] and child.get('generation') for child in data['products']):
            cards[-1]['display_name']+='（代际未明确）'
    return sorted(cards,key=lambda p:(-p['comment_count'],p['entity_id']))


def view_totals(cards):
    return dict(products=len(cards),comments=len(set().union(*(p.get('source_keys',set()) for p in cards))) if cards else 0,
        claims=len({f['claim_key'] for p in cards for f in p['evidence']}))


def main_product_projection(data,query='',confirmed_only=False):
    """Display-only rollup along saved identity ancestry. Never changes entity IDs."""
    leaves=projection(data,'',confirmed_only)
    catalog=dict(data.get('identity_catalog',{}))
    catalog.update({p['entity_id']:dict(p,id=p['entity_id'],kind=p['level']) for p in data['products']})
    grouped_parents={uid:g['group_id'] for g in data.get('provisional_groups',[]) if g['level']=='family' for uid in g['members']}
    def product_stem(value,category):
        text=str(value or '').strip().casefold()
        for suffix in (category,'系列','版'):
            if suffix and text.endswith(str(suffix).casefold()):text=text[:-len(suffix)].strip()
        return text
    groups=defaultdict(list)
    for leaf in leaves:
        root=leaf['entity_id'];seen={root}
        while leaf['level']!='brand':
            parent_id=catalog[root].get('parent_id')
            parent=catalog.get(grouped_parents.get(parent_id,parent_id))
            if not parent or parent['kind']=='brand':break
            if parent['id'] in seen:raise ValueError('identity_parent_cycle')
            if parent.get('category') and leaf.get('category') and parent['category']!=leaf['category']:break
            root=parent['id'];seen.add(root)
        # Do not amplify a model mistake such as treating another known family
        # name as a generation. Preserve it at brand scope for identity review.
        if leaf['level']!='brand' and not leaf['verified_identity'] and leaf['brand_id'] in catalog:
            other_names={product_stem(e['name'],e.get('category')) for e in catalog.values()
                if e['kind']=='family' and e.get('parent_id')==leaf['brand_id'] and e['id']!=root}
            own=product_stem(catalog[root]['name'],catalog[root].get('category'))
            conflicts={product_stem(leaf.get(k),leaf.get('category')) for k in ('generation','model','variant')} & (other_names-{own,''})
            if conflicts:
                root=leaf['brand_id'];leaf=dict(leaf,rollup_warning='身份层级与其他主产品冲突，保留品牌级待复核')
        groups[root].append(leaf)
    # Bridge separately rooted identities at the main-product DISPLAY level.
    # Exact structured names or confirmed aliases provide evidence; never fuzzy
    # similarity, a shared brand alone, or a candidate's unverified alias.
    buckets=defaultdict(list)
    for uid,children in groups.items():
        root=catalog[uid];base=children[0]
        if root['kind']=='brand' or not root.get('category'):
            continue
        names={root['name']}
        members=next((g['members'] for g in data.get('provisional_groups',[]) if g['group_id']==uid),[uid])
        for member in members:
            names.update(a['surface'] for a in data.get('confirmed_identity_aliases',[]) if a['entity_id']==member)
        brand_names={base['brand'],base.get('brand_zh'),base.get('brand_en')}-{None,''}
        for name in names:
            name=unicodedata.normalize('NFKC',str(name)).strip().casefold()
            for brand_name in sorted(brand_names,key=len,reverse=True):
                prefix=unicodedata.normalize('NFKC',brand_name).strip().casefold()
                rest=name[len(prefix):] if name.startswith(prefix) else ''
                if rest and not (prefix[-1].isascii() and prefix[-1].isalpha() and rest[0].isascii() and rest[0].isalpha()):
                    name=rest.lstrip(' ·・-');break
            stem=product_stem(name,root['category'])
            if stem:buckets[(base['brand_id'],root['category'],stem)].append(uid)
    # Ambiguous bridges must not transitively join conflicting known products.
    # A node can join only one exact main-name cohort. Different names connected
    # by confirmed aliases may share that cohort, provided it has one anchor.
    candidates=defaultdict(set)
    for signature,uids in buckets.items():
        if len(set(uids))<2:continue
        for uid in uids:candidates[uid].update(uids)
    remap={};proofs={}
    visited=set()
    for start in sorted(candidates):
        if start in visited:continue
        component=set();pending=[start]
        while pending:
            uid=pending.pop()
            if uid in component:continue
            component.add(uid);pending.extend(candidates[uid]-component)
        visited.update(component)
        anchors=[uid for uid in component if data.get('identity_statuses',{}).get(uid)=='confirmed'
            or any('human_confirmed_identity' in c.get('identity_states',[]) for c in groups[uid] if c['entity_id']==uid)]
        # Separate confirmed identities are not silently equated by their name.
        if len(anchors)>1:continue
        canonical=min(component,key=lambda uid:(
            any(catalog[uid].get(k) for k in ('generation','model','variant')),
            uid not in anchors,catalog[uid]['kind']!='family',uid))
        signatures=[list(s) for s,uids in buckets.items() if len(set(uids)&component)>1]
        proofs[canonical]=dict(rule='exact_main_identity_or_confirmed_alias_v1',
            original_root_ids=sorted(component),signatures=signatures,human_confirmation_inherited=False)
        remap.update({uid:canonical for uid in component})
    merged=defaultdict(list)
    for uid,children in groups.items():merged[remap.get(uid,uid)].extend(children)
    groups=merged
    result=[];q=query.strip().casefold()
    for uid,children in groups.items():
        root=catalog[uid];base=next((p for p in children if p['entity_id']==uid),children[0])
        evidence=defaultdict(list)
        for child in children:
            for f in child['evidence']:evidence[f['claim_key']].append(f)
        combined=[dict(rows[0],assigned_entity_ids=sorted({f['entity_id'] for f in rows}),
            target_records=[t for f in rows for t in f['target_records']]) for rows in evidence.values()]
        appearances = [m for p in children for m in p['appearances']]
        pending = [f for p in children for f in p['pending_records']]
        counts = opinion_statistics([*combined, *pending], appearances, confirmed_only=confirmed_only)
        subitems=[]
        for child in children:
            parts=[str(child[k]) for k in ('generation',) if child.get(k)]
            if child.get('model'):parts.append('型号／色号：'+str(child['model']))
            if child.get('variant'):parts.append('颜色／变体：'+str(child['variant']))
            label='身份层级待复核' if child.get('rollup_warning') else ('系列／品类未明确' if child['level']=='brand' else (' · '.join(parts) or '代际／版本／颜色未明确'))
            subitems.append(dict(child,subitem_label=label))
        name=root['name'];brand=base['brand']
        card=dict(base,entity_id=uid,display_group_id='main:'+uid,name=name,level=root['kind'],
            parent_id=root.get('parent_id'),model=root.get('model'),generation=root.get('generation'),variant=root.get('variant'),
            display_name=name if name.startswith(brand) else brand+' · '+name,
            evidence=combined,subitems=subitems,member_entity_ids=[p['entity_id'] for p in children],
            appearances=appearances,pending_records=pending,**counts,
            verified_identity=all(p['verified_identity'] for p in children),
            aliases=sorted({a for p in children for a in p['aliases']}))
        if uid in proofs:
            card['main_grouping']=proofs[uid]
            card['is_tentative_group']=True
        searchable=' '.join(str(v or '') for p in children for v in (p['brand'],p['name'],p['model'],p['generation'],p['variant'],*p['aliases'])).casefold()
        if q and q!=str(data.get('target_category','')).casefold() and q not in (searchable+' '+name.casefold()):continue
        result.append(card)
    return sorted(result,key=lambda p:(-p['comment_count'],p['entity_id']))


def brand_projection(cards, *, canonical=False):
    """Brand NAME display groups only; never merge or rename KB Brand IDs."""
    groups=defaultdict(list)
    for p in cards:
        groups[p['display_brand_id'] if canonical else (p['brand_zh'] or p['brand']).strip().casefold()].append(p)
    brands=[]
    for key,children in groups.items():
        evidence={f['claim_key']:f for p in children for f in p['evidence']}
        counts=opinion_statistics([*evidence.values(), *(f for p in children for f in p['pending_records'])],
                                  [m for p in children for m in p['appearances']])
        brands.append(dict(brand_key=key,display_name=children[0]['brand_zh'] or children[0]['brand'],children=children,
            verified_identity=all(p['verified_identity'] for p in children), **counts))
    return sorted(brands,key=lambda b:(-b['comment_count'],b['brand_key']))


def load_data(path):
    data=json.loads(Path(path).read_text(encoding='utf8'))
    if data.get('format')!='phase23_v03_evidence_preview_v1':raise ValueError('incompatible_insights')
    if data.get('v05_projection'):
        required = {'identity_catalog', 'brand_labels', 'confirmed_identity_aliases', 'identity_aliases', 'identity_statuses'}
        if not required <= set(data):
            raise ValueError('incomplete_fused_insights')
        return data
    from experiments.product_identity_kb.storage import connection
    import re
    labels={};catalog={};confirmed_aliases={};all_aliases={};entity_states={}
    for run in {p['identity_run'] for p in data['posts']}:
        with connection(Path(run)/'experiment.db') as c:
            for e in c.execute('SELECT * FROM entities'):catalog[e['id']]=dict(e)
            aliases=[dict(r) for r in c.execute("SELECT a.* FROM aliases a JOIN entities e ON a.entity_id=e.id WHERE e.kind='brand'")]
            states={r['alias_id']:r['status'] for r in c.execute("SELECT alias_id,status FROM events WHERE kind='alias' ORDER BY id")}
            entity_states.update({r['entity_id']:r['status'] for r in c.execute("SELECT entity_id,status FROM events WHERE kind='entity' ORDER BY id")})
            for a in c.execute('SELECT * FROM aliases'):
                all_aliases[a['id']]=dict(a,status=states.get(a['id'],'candidate'))
                if states.get(a['id'])=='confirmed':confirmed_aliases[a['id']]=dict(a)
            for e in c.execute("SELECT * FROM entities WHERE kind='brand'"):
                names=[e['name']]+[a['surface'] for a in aliases if a['entity_id']==e['id'] and states.get(a['id'])=='confirmed']
                labels[e['id']]=dict(zh=next((n for n in names if re.search('[\u4e00-\u9fff]',n)),None),
                    en=next((n for n in names if n.isascii() and any(ch.isalpha() for ch in n)),None))
    data['brand_labels']=labels
    data['identity_catalog']=catalog
    data['confirmed_identity_aliases']=list(confirmed_aliases.values())
    data['identity_statuses']=entity_states
    data['identity_aliases']=list(all_aliases.values())
    return data
