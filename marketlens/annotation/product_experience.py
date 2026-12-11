"""Consumer display projections. No inference, database writes or identity promotion."""
from collections import defaultdict
import re,unicodedata
from .product_catalog_view import main_product_projection,brand_projection,opinion_statistics
from experiments.product_identity_kb.storage import digest
from experiments.product_identity_kb.brand_evidence import brand_key


def normalized(value):
    return ' '.join(unicodedata.normalize('NFKC',str(value or '')).casefold().split())


def brand_mapping(data):
    if fusion := data.get('v05_projection'):
        links = fusion['canonical_brand_edges']
        mapping = {}
        for uid, edge in links.items():
            target = edge['target_id']
            seen = {uid}
            while target in links:
                if target in seen:
                    raise ValueError('fused_brand_cycle')
                seen.add(target)
                target = links[target]['target_id']
            mapping[uid] = target
        proof = defaultdict(list)
        for uid, edge in links.items():
            proof[mapping[uid]].append(str(edge['event_id']))
        return mapping, dict(proof), []
    catalog=data.get('identity_catalog',{});aliases=defaultdict(set);proof=defaultdict(list)
    for a in data.get('confirmed_identity_aliases',[]):
        if catalog.get(a['entity_id'],{}).get('kind')=='brand':
            aliases[normalized(a['surface'])].add(a['entity_id']);proof[a['entity_id']].append(a['id'])
    mapping={};pending=[]
    for uid,e in catalog.items():
        if e['kind']!='brand':continue
        targets=aliases.get(normalized(e['name']),set())
        if len(targets)==1:
            target=next(iter(targets))
            if target!=uid and data.get('identity_statuses',{}).get(uid)=='confirmed':
                pending.append(dict(kind='brand_conflict',entity_id=uid,candidates=sorted(targets)))
            else:mapping[uid]=target
        elif len(targets)>1:pending.append(dict(kind='ambiguous_confirmed_brand_alias',entity_id=uid,candidates=sorted(targets)))
        elif data.get('identity_statuses',{}).get(uid)!='confirmed':
            pending.append(dict(kind='unverified_brand',entity_id=uid,name=e['name']))
    links=dict(mapping);mapping={}
    for uid in links:
        seen=set();target=uid
        while target in links and links[target]!=target:
            if target in seen:
                pending.append(dict(kind='brand_mapping_cycle',entity_id=uid));break
            seen.add(target);target=links[target]
        else:mapping[uid]=target
    return mapping,dict(proof),pending


def combine_cards(cards):
    """Combine a selected subset, preserving original per-target evidence references."""
    base=cards[0];rows=defaultdict(list)
    for card in cards:
        for f in card['evidence']:rows[f['claim_key']].append(f)
    evidence=[dict(fs[0],assigned_entity_ids=sorted({uid for f in fs for uid in f.get('assigned_entity_ids',[f['entity_id']])}),
                   target_records=[t for f in fs for t in f['target_records']]) for fs in rows.values()]
    appearances = [a for c in cards for a in c['appearances']]
    pending = [f for c in cards for f in c['pending_records']]
    return dict(base,evidence=evidence,appearances=appearances,pending_records=pending,
                verified_identity=all(c['verified_identity'] for c in cards),
                **opinion_statistics([*evidence, *pending], appearances))


def experience_projection(data,query='',confirmed_only=False):
    mapping,proof,pending=brand_mapping(data);cards=main_product_projection(data,'',confirmed_only)
    for c in cards:
        c['display_brand_id']=mapping.get(c['brand_id'],c['brand_id'])
        label=data.get('brand_labels',{}).get(c['display_brand_id'],{})
        c['v05_brand_projection'] = bool(data.get('v05_projection'))
        preferred = (label.get('en') or label.get('zh')) if c['v05_brand_projection'] else label.get('zh')
        c['display_brand']=preferred or data.get('identity_catalog',{}).get(c['display_brand_id'],{}).get('name') or c['brand']
        c['display_brand_en']=label.get('en')
        c['brand_mapping_evidence']=proof.get(c['display_brand_id'],[])
    buckets=defaultdict(list)
    for c in cards:
        name=normalized(c['name'])
        for suffix in (c.get('category'),'系列'):
            if suffix and name.endswith(normalized(suffix)):name=name[:-len(normalized(suffix))].strip()
        buckets[(c['display_brand_id'],c['category'],name,c['level']=='brand')].append(c)
    out=[]
    for key,items in buckets.items():
        # Only cross-brand-ID copies with an existing verified brand mapping.
        anchors=[c for c in items if data.get('identity_statuses',{}).get(c['entity_id'])=='confirmed']
        groups=[items] if len({c['brand_id'] for c in items})>1 and len(anchors)<=1 else [[c] for c in items]
        for group in groups:
            group.sort(key=lambda c:(c not in anchors,c['entity_id']))
            card=combine_cards(group)
            card['subitems']=[sub for c in group for sub in c['subitems']]
            card['display_group_id']='experience:'+digest([key,card['entity_id'] if len(groups)>1 else None])
            card['display_name']=(card['display_brand']+' · 未明确产品') if card['level']=='brand' else card['display_brand']+' · '+card['name']
            q=normalized(query);search=' '.join(normalized(v) for c in group for v in
                (c['name'],c['brand'],card['display_brand'],card.get('display_brand_en'),c['category'],*c['aliases']))
            if q==normalized(data.get('target_category')) and card['category'] and normalized(card['category'])!=q:continue
            v05_aliases = data.get('brand_labels',{}).get(card['display_brand_id'],{}).get('search_aliases',[])
            key_query = brand_key(query) if card.get('v05_brand_projection') else ''
            alias_match = bool(key_query and any(key_query in brand_key(alias) for alias in v05_aliases))
            if not q or q==normalized(data.get('target_category')) or q in search or alias_match:
                out.append(card)
    return sorted(out,key=lambda c:(-c['comment_count'],c['display_group_id']))


def version_options(card):
    return sorted({version_label(c) for c in card['subitems']})


def experience_brands(cards):
    """Reuse brand-name rollups over canonical display labels, preserving real IDs."""
    brands=brand_projection([dict(c,brand_zh=c['display_brand']) for c in cards],
                            canonical=any(c.get('v05_brand_projection') for c in cards))
    for brand in brands:
        brand['brand_ids']=sorted({c['brand_id'] for c in brand['children']})
        brand['brand_en']=' / '.join(sorted({c['display_brand_en'] for c in brand['children'] if c.get('display_brand_en')}))
        brand['evidence']=list({f['claim_key']:f for c in brand['children'] for f in c['evidence']}.values())
    return brands


def experience_statistics(cards):
    return opinion_statistics(
        (f for card in cards for f in card['evidence']),
        (m for card in cards for m in card['appearances']),
    )


def version_label(child):
    value=str(child.get('generation') or '')
    if not value:return '代际未明确'
    if re.fullmatch(r'(第?[一二三四五六七八九十0-9]+代|初代|新版|旧版|老版|老款|[1-9]\.0)',value):return value
    return '版本信息待核验'


def version_slice(card,version='全部版本'):
    children=[c for c in card['subitems'] if version=='全部版本' or version_label(c)==version]
    return combine_cards(children) if children else None


def review_inventory(data):
    _,_,pending=brand_mapping(data);buckets=defaultdict(set)
    for a in data.get('identity_aliases',[]):
        entity=data.get('identity_catalog',{}).get(a['entity_id'],{})
        if entity.get('kind')=='brand':continue
        buckets[(entity.get('parent_id'),entity.get('category'),normalized(a['surface']))].add(a['entity_id'])
    for (parent,category,surface),ids in buckets.items():
        if len(ids)>1:pending.append(dict(kind='shared_alias_pending_verification',surface=surface,parent_id=parent,category=category,
            entities=[dict(entity_id=uid,name=data['identity_catalog'][uid]['name']) for uid in sorted(ids)],
            reason='共享未核验称呼不证明身份等价；需要同一主产品或系列的可靠映射证据'))
    return pending


def evidence_groups(facts):
    groups=defaultdict(list)
    for f in facts:groups[(f['post_id'],f['source_id'])].append(f)
    return list(groups.values())
