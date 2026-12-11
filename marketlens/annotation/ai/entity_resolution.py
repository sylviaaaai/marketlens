"""Pure, candidate-only product resolution. No database, provider or brand catalogue.

Identity assertions are not semantic verification. Names are never fuzzy-unioned;
unknown generation is never a wildcard. Domain knowledge lives in optional rules.
"""
from copy import deepcopy
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import re

VERSION = 'product_entity_resolution_v2_phase21'
RULES = Path(__file__).with_name('identity_v2_rules.json')


def norm(value):
    return ' '.join(name_normalize(value).split())


def name_normalize(value):
    """Only ASCII letters fold; Chinese, digits and Unicode forms stay intact."""
    return (value or '').translate(str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'))


def name_in_text(name,text):
    return isinstance(name,str) and bool(name.strip()) and name_normalize(name) in name_normalize(text)


def compact(value):
    return re.sub(r'\s+', '', norm(value))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def stable_id(kind, value):
    return kind + '_' + fingerprint(value)[:20]


def load_rules(aliases=True):
    rules = json.loads(RULES.read_text(encoding='utf-8'))
    if not aliases:
        rules['brand_aliases'] = []
        rules['family_aliases'] = []
    return rules


def classify(name, mention, rules):
    """Category is independent of brand and never inferred from a post's topic."""
    for rule in rules.get('category_conflicts', []):
        if (rule['name_token'] in name and rule['mention_token'] in mention
                and not any(x in mention for x in rule.get('exceptions', []))):
            return 'conflict', 'conflict', rule['reason']
    for category in rules.get('categories', []):
        for status in ('boundary_review', 'non_target', 'target'):
            if any(compact(t) in compact(name) for t in category.get(status, [])):
                return category['id'] if status == 'target' else status, status, 'category rule: ' + category['id']
    return 'unknown', 'unknown', 'no explicit category; brand does not establish category'


def _aliases(brand, name, rules):
    brands = [a for a in rules.get('brand_aliases', [])
              if compact(brand) in {compact(x) for x in a['aliases']}]
    canonical = {norm(a['canonical']) for a in brands}
    if len(canonical) > 1:
        return None, None, [], brands, 'ambiguous_brand_alias'
    normalized_brand = brands[0]['canonical'] if brands else brand
    spellings = [brand] + [x for a in brands for x in a['aliases']]
    families = [a for a in rules.get('family_aliases', [])
                if ((not a.get('only_raw_brands') and compact(normalized_brand) == compact(a['brand']))
                    or compact(brand) in {compact(x) for x in a.get('raw_brands', [])})
                and compact(name) in {compact(x) for x in a['names']}]
    if len({(norm(a['brand']), norm(a['family'])) for a in families}) > 1:
        return None, None, spellings, brands + families, 'ambiguous_family_alias'
    if families:
        return families[0]['brand'], families[0]['family'], spellings, brands + families, None
    # A typed family abbreviation cannot silently become a brand of a new line.
    if any(compact(brand) in {compact(x) for x in a.get('raw_brands', [])}
           for a in rules.get('family_aliases', [])):
        return normalized_brand, name, spellings, brands, 'typed_family_alias_out_of_scope'
    return normalized_brand, name, spellings, brands, None


def _attributes(raw, source, rules, category_id):
    version = raw.get('version') or ''
    attrs = {}
    warnings = []
    # Extensible caller-supplied attributes retain their source assertions.
    supplied = dict(raw.get('variant_attributes', {}))
    supplied.update({k: raw[k] for k in ('generation', 'model', 'formula') if raw.get(k)})
    for key, value in supplied.items():
        attrs[key] = {'value': value, 'raw': value, 'origin': 'variant_attributes',
                      'source_attested': compact(str(value)) in compact(source)}
        if not attrs[key]['source_attested']:
            warnings.append('declared_' + key + '_not_in_entity_source')
    for rule in rules.get('attributes', []):
        if rule.get('categories') and category_id not in rule['categories']:
            continue
        matches = list(re.finditer(rule['pattern'], version, re.I))
        if matches:
            values = [m.group(0) for m in matches]
            value = values[0] if len(values) == 1 else values
            attested = all(compact(v) in compact(source) for v in values)
            normalized = [v.upper() for v in values] if rule.get('normalize') == 'upper' else values
            normalized = normalized[0] if len(normalized) == 1 else normalized
            attrs[rule['key']] = dict(value=normalized, raw=value, origin='version', source_attested=attested)
            if not attested:
                warnings.append('declared_' + rule['key'] + '_not_in_entity_source')
    generation = None
    if attrs.get('generation', {}).get('source_attested'):
        generation = attrs['generation']['value']
    pattern = rules.get('generation_pattern', r'(?!)')
    match = re.search(pattern, version + ' ' + (raw.get('product_name') or ''), re.I)
    if match and generation is None:
        if compact(match.group()) in compact(source):
            generation = match.group()
        else:
            warnings.append('declared_generation_not_in_entity_source')
    if version and not match and not attrs:
        warnings.append('unclassified_version_text:' + version)
    return attrs, generation, warnings


def resolve(record, source_text, *, rules=None, original_status='needs_review',
            provenance=None, context_texts=(), other_brand_names=()):
    rules = load_rules() if rules is None else rules
    raw = deepcopy(record)
    brand = raw.get('brand') or ''
    name = raw.get('product_name') or ''
    mention = raw.get('mention') or ''
    out = dict(provenance or {}, original=raw, original_status=original_status,
               rule_version=VERSION, knowledge_version=rules.get('version'),
               brand_candidate=brand or None, family_candidate=name or None,
               candidate_id=None, proposed_id=None, specific_id=None,
               generation_candidate=None, shade_candidate=None, package_candidate={},
               variant_attributes={}, identity_dimensions={}, category='unknown', category_status='unknown',
               match_type='unresolved', needs_confirmation=True,
               eligible_family_statistics=False, eligible_specific_statistics=False,
               reasons=[], evidence_refs=[], identity_context_sources=[], attribute_warnings=[])
    if original_status != 'needs_review':
        out['reasons'] = ['invalid/duplicate remains isolated; no promotion by resolver']
        return out
    # Defense in depth even when caller supplies a status without the validator.
    if not name_in_text(mention,source_text):
        out['match_type'] = 'conflict'
        out['reasons'] = ['mention not present in declared source']
        return out
    cb, family, spellings, applied, error = _aliases(brand, name, rules)
    out['evidence_refs'] = [dict(rule_id=a['id'], source=a['source'], version=rules['version']) for a in applied]
    if error:
        out['match_type'] = 'possible_match'
        out['reasons'].append(error)
        out['possible_targets'] = [dict(brand=a.get('canonical', a.get('brand')), family=a.get('family')) for a in applied]
        return out
    out['brand_candidate'] = cb or None
    out['category'], out['category_status'], why = classify(family, mention, rules)
    out['reasons'].append(why)
    if out['category_status'] == 'conflict':
        out['match_type'] = 'conflict'
        return out
    attrs, gen, warnings = _attributes(raw, source_text, rules, out['category'])
    out.update(variant_attributes=attrs, generation_candidate=gen, attribute_warnings=warnings)
    dimensions = {k: a['value'] for k, a in attrs.items()
                  if k in ('generation', 'model', 'formula') and a['source_attested']}
    if gen:
        dimensions['generation'] = gen
    out['identity_dimensions'] = dimensions
    out['shade_candidate'] = attrs.get('shade', {}).get('value')
    out['package_candidate'] = {k: v for k, v in attrs.items() if k in ('size', 'package')}
    # Only explicitly configured generation tokens may be removed from the family.
    family = re.sub(rules.get('generation_pattern', r'(?!)'), '', family, flags=re.I).strip()
    family = re.sub(rules.get('family_attribute_suffix', r'(?!)'), '', family, flags=re.I).strip()
    out['family_candidate'] = family or None
    generic = {compact(x) for x in rules.get('generic_names', [])}
    for category in rules.get('categories', []):
        generic.update(compact(x) for status in ('target', 'non_target', 'boundary_review')
                       for x in category.get(status, []))
    if not brand or not family or compact(family) in generic or compact(family) == compact(brand) or raw.get('identity_level') in ('brand_only', 'unknown'):
        out['reasons'].append('brand + generic/unknown identity is not a specific product line')
        return out
    out['proposed_id'] = stable_id('family', [norm(cb), norm(family)])
    # Identity support is bounded to this source or explicit same-post ancestors.
    family_rules = [a for a in applied if 'family' in a]
    tokens = [x for a in family_rules for x in a.get('tokens', [])]
    if not tokens:
        token = family
        for word in sorted(rules.get('category_words', []), key=len, reverse=True):
            token = token.replace(word, '')
        tokens = [token.strip()] if token.strip() else []
    src = compact(source_text)
    brand_ok = any(compact(s) and compact(s) in src for s in spellings)
    token_ok = any(compact(t) and compact(t) in src for t in tokens)
    # An attribute-only mention can refer to an explicitly named family in ancestors.
    ver = raw.get('version') or ''
    attribute_ref = bool(ver and compact(mention) == compact(ver) and (attrs or gen))
    named_ref = any(compact(t) and compact(t) in compact(mention) for t in tokens)
    foreign = [b for b in other_brand_names if compact(b) in src
               and compact(b) not in {compact(s) for s in spellings}]
    if (attribute_ref or named_ref) and not foreign:
        for ctx in context_texts:
            t = compact(ctx['text'])
            if (any(compact(s) and compact(s) in t for s in spellings)
                    and any(compact(k) and compact(k) in t for k in tokens)):
                out['identity_context_sources'].append({k: v for k, v in ctx.items() if k != 'text'})
    if out['identity_context_sources']:
        brand_ok = token_ok = True
        if out['category_status'] == 'unknown':
            for ctx in context_texts:
                category, status, _ = classify(ctx['text'], '', rules)
                if status == 'target':
                    out['category'], out['category_status'] = category, status
                    break
    if not brand_ok or not token_ok:
        out['match_type'] = 'possible_match'
        out['reasons'].append('normalized name not attested by current source or bounded identity context')
        return out
    out['candidate_id'] = out['proposed_id']
    out['match_type'] = 'family_match'
    out['eligible_family_statistics'] = True  # category filtering happens separately
    if dimensions and not warnings:
        out['specific_id'] = stable_id('specific', [out['candidate_id'],
                                      {k: norm(str(v)) for k, v in dimensions.items()}])
        out['match_type'] = 'exact_match'
        out['eligible_specific_statistics'] = True
    out['needs_confirmation'] = bool(warnings) or out['category_status'] in ('unknown', 'boundary_review')
    out['reasons'].append('source-supported family candidate; unknown generation does not match a known version')
    return out


def possible_neighbors(entities):
    """Fuzzy retrieval only: never changes IDs, status, opinions or memberships."""
    groups = {e['candidate_id']: e for e in entities if e['candidate_id']}
    result = []
    for e in entities:
        if e['original_status'] != 'needs_review':
            continue
        for fid, other in sorted(groups.items()):
            if fid == e['candidate_id'] or norm(e['brand_candidate']) != norm(other['brand_candidate']):
                continue
            a, b = compact(e['family_candidate']), compact(other['family_candidate'])
            if a and b and (SequenceMatcher(None, a, b).ratio() >= .72 or a in b or b in a):
                result.append(dict(attempt=e.get('attempt'), path=e.get('entity_path'),
                                   candidate=fid, match_type='possible_match', reason='name similarity only; no automatic union'))
    return result


def same_specific(a, b):
    return bool(a.get('specific_id') and a['specific_id'] == b.get('specific_id'))
