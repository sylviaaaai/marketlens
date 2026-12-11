
"""Add canonical brand and aspect projections to the existing published facts."""
from collections import defaultdict
import re

from experiments.extraction_v2.fusion import aspect_index
from experiments.extraction_v2.validation import validate_aspect
from experiments.product_identity_kb.brand_evidence import BrandEvidence, VERSION, reviewed_brand_display_groups
from experiments.product_identity_kb.cross_post_insights import summarize
from marketlens.annotation.product_catalog_view import (
    EXPERIENCES, apply_publication_scope, aspect_groups, countable, eligible, opinion_statistics,
)

SAFE_IDENTITY_REASONS = {'identity_unresolved', 'target_unlinked', 'conflicting_candidates'}


def brand_reason(directory, fact, sources):
    target = fact.get('raw_target') or {}
    anchor_id = target.get('anchor_source_id')
    if anchor_id not in sources:
        return set()
    source = fact.get('source', {}).get('text', '')
    anchor = sources[anchor_id]['text']
    if 'linkage' not in target:
        # A C2 literal name belongs to this target, unlike brands elsewhere in the claim.
        binding = fact.get('target') or {}
        linkage = binding.get('linkage')
        if linkage == 'direct' or (binding.get('status') == 'linked' and linkage in {
                'title_context', 'body_context', 'tag_context', 'parent_context', 'author_confirmation'}):
            return directory.target(target, source, anchor)
        return set()
    linkage = target.get('linkage')
    if linkage == 'direct' and anchor_id == fact['source_id']:
        return directory.target(target, source, anchor)
    if linkage in {'title_context', 'body_context', 'tag_context', 'parent_context', 'author_confirmation'} and (fact.get('target') or {}).get('status') == 'linked':
        # An explicit conflicting child source takes precedence over inherited identity.
        if source_brands := directory.in_text(fact.get('quote')):
            return source_brands
        return directory.target(target, source, anchor)
    return set()


def partition(raw_facts, entities, directory, data, *, mappings, recheck_identity=True):
    facts = []
    for old in raw_facts:
        fact = dict(old)
        claim = old['claim']
        uid = old.get('entity_id')
        old_brand = directory.root(uid)
        if not old_brand and uid in entities:
            old_brand = directory.root(entities[uid]['parent_id'])
        sources = data.get('all_sources', {}).get(old['post_id'], {})
        observed = brand_reason(directory, old, sources) if recheck_identity else set()
        reasons = list(old['reasons'])
        surface = (old.get('raw_target') or {}).get('surface') or ''
        effect = 'unchanged'
        if len(observed) > 1:
            reasons.append('explicit_brand_ambiguous')
            effect = 'brand_ambiguity_quarantined'
        elif observed:
            brand = next(iter(observed))
            conflict = bool(old_brand and brand != old_brand)
            brand_only = bool(directory.exact(surface) or re.fullmatch(r'第?[0-9]{1,2}[号號]?', surface.strip()))
            if conflict or (claim['kind'] == 'opinion' and (not old_brand or (brand_only and entities.get(uid,{}).get('kind') != 'brand')) and uid != brand):
                if (old['validator_status'] == 'valid' and claim['kind'] == 'opinion'
                        and (conflict or not reasons or set(reasons) <= SAFE_IDENTITY_REASONS)):
                    uid, old_brand = brand, brand
                    reasons = [r for r in reasons if r not in SAFE_IDENTITY_REASONS]
                    effect = 'brand_conflict_safe_fallback' if conflict else 'brand_only_fallback'
                    fact['target'] = dict(old.get('target') or {}, status='linked', reason=effect)
                    fact['identity_status'] = 'brand_evidence_only'
                    fact['resolution'] = dict(old.get('resolution') or {}, status='candidate', entity_id=brand)
                elif conflict:
                    reasons.append('explicit_brand_conflict')
                    effect = 'brand_conflict_quarantined'
        if uid in entities and entities[uid]['kind'] == 'brand':
            uid = directory.canonical(uid)
        aspect = mappings.get(old['claim_key'])
        sentiment_ok = countable(old)
        fact.update(entity_id=uid, canonical_brand_id=old_brand, brand_projection_status=effect,
                    brand_evidence_ids=sorted(observed), previous_projected_entity_id=old.get('entity_id'),
                    aspect_mapping=aspect, sentiment_countable=sentiment_ok, reasons=sorted(set(reasons)),
                    bucket='quarantine' if reasons else 'candidate_preview' if effect!='unchanged' else old['bucket'])
        facts.append(fact)
    return facts


def project_fusion(kb, data, *, aspect_context=(), mappings=None, recheck_identity=True):
    if mappings is None:
        supplied = aspect_index(aspect_context)
        claims = {f['claim_key']:f['claim'] for f in data['facts']}
        mappings = {key:validate_aspect(claim,supplied) for key,claim in claims.items()}
    directory = BrandEvidence.from_kb(kb)
    reviewed_labels = {target:names for target,other_roots,names,_ in reviewed_brand_display_groups(directory)
                       if not other_roots}
    catalog = directory.catalog
    entities = dict(catalog)
    for product in data['products']:
        uid = product['entity_id']
        if uid not in entities:
            entities[uid] = dict(product, id=uid, kind=product['level'])
    facts = partition(data['facts'], entities, directory, data, mappings=mappings, recheck_identity=recheck_identity)
    appearances = []
    for old in data.get('mention_occurrences', []):
        uid = old.get('entity_id')
        if uid in entities and entities[uid]['kind'] == 'brand':
            uid = directory.canonical(uid)
        root = directory.root(uid)
        if not root and uid in entities:
            root = directory.root(entities[uid]['parent_id'])
        source_record = data.get('all_sources', {}).get(old['post_id'], {}).get(old['source_id'], {})
        text = source_record.get('text', old.get('text') or '')
        observed = directory.target(dict(surface=old.get('surface')), text, text) if recheck_identity else set()
        if old.get('identity_status')=='deprecated' or (root and observed and observed != {root}):
            uid,root = None,None
        appearances.append(dict(old, entity_id=uid, canonical_brand_id=root))
    data = apply_publication_scope(dict(data, facts=facts, mention_occurrences=appearances))
    facts, appearances = data['facts'], data['mention_occurrences']
    public_appearances = [m for m in appearances if not m['publication_excluded'] and not m['non_independent_source']]
    products = summarize([f for f in facts if eligible(f)], entities, public_appearances, include_legacy_aspects=False)
    roots = defaultdict(list)
    appearances_by_brand = defaultdict(list)
    facts_by_product = defaultdict(list)
    for fact in facts:
        if eligible(fact):
            facts_by_product[fact['entity_id']].append(fact)
            if fact['canonical_brand_id']:
                roots[fact['canonical_brand_id']].append(fact)
    for appearance in public_appearances:
        if appearance['canonical_brand_id']:
            appearances_by_brand[appearance['canonical_brand_id']].append(appearance)
    aliases = directory.alias_inventory()
    global_aliases = {a['id'] for a in directory.aliases if catalog[a['entity_id']]['kind']=='brand'
                      and not a['brand_scope'] and not a['category_scope']}
    labels = {}
    for uid,entity in catalog.items():
        if entity['kind'] != 'brand':
            continue
        names = [a['surface'] for a in aliases if a['alias_id'] in global_aliases and a['status']=='confirmed' and a['brand_id']==uid]
        first = [entity['name'], *reviewed_labels.get(uid, ()), *names]
        labels[uid] = dict(zh=next((n for n in first if re.search(r'[\u3400-\u9fff]',n)),None),
                           en=next((n for n in first if re.search(r'[A-Za-z]',n) and not re.search(r'[\u3400-\u9fff]',n)),None),
                           search_aliases=sorted(set(first)))
    for product in products:
        uid = product['entity_id']
        product['brand_id'] = directory.canonical(product['brand_id'])
        label = labels[product['brand_id']]
        product['brand'] = label['en'] or label['zh'] or product['brand']
        product['aliases'] = sorted(set(product['aliases']) | set(label['search_aliases']))
        counts = opinion_statistics(facts_by_product[uid])
        product['aspects'] = [g for g in counts['discussion_groups'] if g['section']==EXPERIENCES]
        product['sentiments'] = counts['sentiments']
        old_product = next((p for p in data['products'] if p['entity_id']==uid), {})
        for key in ('member_entity_ids', 'is_tentative_group'):
            if key in old_product:
                product[key] = old_product[key]
    summaries = []
    for uid in sorted(set(roots) | set(appearances_by_brand)):
        counts = opinion_statistics(roots[uid], appearances_by_brand[uid])
        label = labels[uid]
        summaries.append(dict(brand_id=uid, display_name=label['en'] or label['zh'] or catalog[uid]['name'],
            search_aliases=label['search_aliases'], source_count=counts['comment_count'], post_count=counts['post_count'],
            claim_count=counts['claim_count'], opinion_count=counts['opinion_count'],
            brand_only_claim_count=len({f['claim_key'] for f in roots[uid] if f['entity_id']==uid}),
            sentiments=counts['sentiments'],
            aspects=[g for g in counts['discussion_groups'] if g['section']==EXPERIENCES]))
    return dict(data, facts=facts, products=products, mention_occurrences=appearances,
        v05_projection=dict(version=VERSION, canonical_brand_edges=directory.edges, brands=summaries,
                            alias_statuses=aliases, standard_aspects=aspect_groups(f for f in facts if eligible(f))),
        brand_labels=labels, identity_catalog=catalog,
        confirmed_identity_aliases=[a for a in directory.aliases if a['status']=='confirmed'],
        identity_aliases=directory.aliases, identity_statuses={})
