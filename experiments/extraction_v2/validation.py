"""Keep raw records; isolate failures at mention/claim granularity."""
import json
import re
import unicodedata
from marketlens.annotation.ai.entity_resolution import name_in_text
from .schema import VERSION, MENTION, CLAIM, errors


def source_index(original):
    sources = original['sources']
    index = {s['source_id']: s for s in sources}
    if len(index) != len(sources): raise ValueError('duplicate_source_id')
    for s in sources:
        if not isinstance(s['text'], str): raise ValueError('source_text_type')
        parent = s.get('parent_source_id'); seen = {s['source_id']}
        while parent:
            if parent not in index or parent in seen: raise ValueError('invalid_parent_tree')
            seen.add(parent); parent = index[parent].get('parent_source_id')
    return index


def target_linkage(source_id, anchor_id, sources):
    """Derive topology from one frozen post. This does not prove coreference."""
    if anchor_id == source_id:
        return 'direct'
    anchor = sources[anchor_id]
    if anchor['source_type'] in ('title', 'body', 'tag'):
        return anchor['source_type'] + '_context'
    parent = sources[source_id].get('parent_source_id')
    while parent:
        if parent == anchor_id:
            return 'parent_context'
        parent = sources[parent].get('parent_source_id')
    if anchor.get('author_role') == 'post_author' and anchor.get('parent_source_id') == source_id:
        return 'author_confirmation'
    return 'other_comment_context'


def c2_target_status(sid, target, sources):
    """Keep unsupported topology distinct from missing literal evidence."""
    from .fusion import C2_TARGET

    if issues := errors(target, C2_TARGET):
        return 'invalid', issues
    anchor_id = target['anchor_source_id']
    surface = target['surface']
    if not surface.strip() or surface not in sources.get(anchor_id, {}).get('text', ''):
        return 'invalid', ['anchor_evidence']
    if target_linkage(sid, anchor_id, sources) == 'other_comment_context':
        return 'unresolved', ['unrelated_comment_anchor']
    number_text = surface.replace('\ufe0f', '').replace('\u20e3', '')
    if re.fullmatch(r'第?\s*\d+\s*[号號]?', number_text.strip()):
        return 'unresolved', ['number_without_product_name']
    return 'valid', []


def validate(output, original, *, expected_version=None):
    from .fusion import ASPECT, ASPECT_VERSIONS, C2_CLAIM_CORE, C2_R1_MENTION, C2_R1_VERSION, C2_VERSIONS, FUSED_VERSIONS, MENTION_V05, CLAIM_V05, CLAIM_CORE
    if isinstance(output, str):
        try: output = json.loads(output)
        except (ValueError, TypeError): return dict(errors=['invalid_json'], mentions=[], claims=[])
    index = source_index(original)
    top = []
    if not isinstance(output, dict) or set(output) != {'schema_version', 'mentions', 'claims'}:
        return dict(errors=['top_level_fields'], mentions=[], claims=[])
    version = output['schema_version']
    fused = version in FUSED_VERSIONS
    current = version in ASPECT_VERSIONS
    c2 = version in C2_VERSIONS
    if version not in (VERSION, *FUSED_VERSIONS) or (expected_version is not None and version != expected_version):
        top.append('schema_version')
    if not all(isinstance(output[k], list) for k in ('mentions', 'claims')):
        return dict(errors=top + ['arrays_invalid'], mentions=[], claims=[])
    def evidence(sid, quote):
        return sid in index and isinstance(quote, str) and bool(quote.strip()) and quote in index[sid]['text']
    result = dict(errors=top, mentions=[], claims=[])
    claim_schema = C2_CLAIM_CORE if c2 else CLAIM_CORE if current else CLAIM_V05 if fused else CLAIM
    mention_schema = C2_R1_MENTION if version == C2_R1_VERSION else MENTION_V05 if fused and not c2 else MENTION
    for kind, schema in [('mentions', mention_schema), ('claims', claim_schema)]:
        for n, row in enumerate(output[kind]):
            core = {k:v for k,v in row.items() if k!='aspect'} if current and kind=='claims' and isinstance(row,dict) else row
            issues = errors(core, schema)
            target_checks = []
            aspect_issues = []
            if c2 and kind == 'claims' and isinstance(row, dict) and isinstance(row.get('targets'), list):
                sid = row.get('source_id')
                for target in row['targets']:
                    if isinstance(sid, str) and sid in index:
                        verdict, problems = c2_target_status(sid, target, index)
                    else:
                        verdict, problems = 'invalid', ['claim_source_unknown']
                    target_checks.append(dict(status=verdict, errors=problems))
            if not issues:
                if kind == 'mentions' and not c2:
                    located = name_in_text(row['surface'], index.get(row['source_id'], {}).get('text', ''))
                else:
                    located = evidence(row['source_id'], row['surface'] if kind == 'mentions' else row['quote'])
                if not located:
                    issues.append('source_evidence')
                if kind == 'mentions' and fused and not c2:
                    brand_surface = row['identity_candidate'].get('brand_surface')
                    if brand_surface is not None and not evidence(row['source_id'], brand_surface):
                        issues.append('brand_surface_evidence')
                if kind == 'mentions' and row['candidate_basis'] == 'verified_alias':
                    if not any(v.get('surface') == row['surface'] and v.get('identity_candidate') == row['identity_candidate'] for v in original.get('verified_identities', [])):
                        issues.append('verified_alias_not_supplied')
                if kind == 'claims':
                    if c2:
                        if 'aspect' not in row:
                            aspect_issues.append('aspect_missing')
                        elif row['kind'] != 'opinion' and row['aspect'] is not None:
                            aspect_issues.append('unexpected_aspect')
                        else:
                            aspect_issues.extend(errors(row['aspect'], ASPECT))
                        if row['kind'] == 'opinion' and row['evidence_nature'] == 'summary':
                            issues.append('summary_is_not_independent_opinion')
                        if row['kind'] != 'opinion' and row['sentiment'] is not None:
                            issues.append('unexpected_sentiment')
                        issues.extend(problem for check in target_checks if check['status'] == 'invalid'
                                      for problem in check['errors'])
                    for c in row['conditions']:
                        if not evidence(c['source_id'], c['quote']): issues.append('condition_evidence')
                    for t in ([] if c2 else row['targets']):
                        if t['anchor_source_id'] is None:
                            if t['anchor_quote'] is not None or t['surface'] is not None or t['linkage'] not in ('ambiguous', 'unresolved'): issues.append('anchor_missing')
                        elif not name_in_text(t['anchor_quote'],index.get(t['anchor_source_id'],{}).get('text','')) or (t['surface'] is not None and not name_in_text(t['surface'],t['anchor_quote'] or '')): issues.append('anchor_evidence')
                        for e in t['supporting_evidence']:
                            if not evidence(e['source_id'], e['quote']): issues.append('supporting_evidence')
                        anchor = index.get(t['anchor_source_id'], {})
                        linkage = t['linkage']
                        if linkage == 'direct' and t['anchor_source_id'] != row['source_id']: issues.append('direct_source_mismatch')
                        if linkage in ('title_context', 'body_context', 'tag_context') and anchor.get('source_type') != linkage.split('_')[0]: issues.append('context_type_mismatch')
                        if linkage == 'parent_context':
                            parent = index.get(row['source_id'], {}).get('parent_source_id'); ancestors = set()
                            while parent:
                                ancestors.add(parent); parent = index[parent].get('parent_source_id')
                            if t['anchor_source_id'] not in ancestors: issues.append('not_ancestor')
                        if linkage == 'author_confirmation':
                            refs = [anchor] + [index.get(e['source_id'], {}) for e in t['supporting_evidence']]
                            if not any(s.get('author_role') == 'post_author' and s.get('parent_source_id') in (row['source_id'], t['anchor_source_id']) for s in refs): issues.append('author_confirmation_unsupported')
                    relation = row['relation']; roles = {t['role'] for t in row['targets']}
                    if row['kind'] in ('comparison', 'behavior'):
                        if relation is None or relation['type'] != row['kind']: issues.append('relation_kind')
                        elif row['kind'] == 'comparison':
                            if not {'subject', 'object'} <= roles or relation['dimension'] is None or relation['direction'] is None or relation['action'] is not None: issues.append('comparison_roles_or_fields')
                        elif relation['action'] is None or relation['dimension'] is not None or relation['direction'] is not None: issues.append('behavior_fields')
                        elif relation['action'] == 'switch' and not {'from', 'to'} <= roles: issues.append('switch_roles')
                    elif relation is not None: issues.append('unexpected_relation')
                    opinion_fields = ('sentiment',) if current else ('aspect', 'sentiment') if fused else ('aspect', 'phenomenon', 'sentiment', 'summary')
                    if row['kind'] == 'opinion' and any(row[k] is None for k in opinion_fields):
                        issues.append('opinion_fields')
            status = 'invalid' if issues or top else 'valid'
            if c2 and kind == 'claims':
                if status == 'valid' and (not target_checks or any(t['status'] == 'unresolved' for t in target_checks)):
                    status = 'unresolved'
            elif status == 'valid' and kind == 'claims':
                links = [t['linkage'] for t in row['targets']]
                if 'ambiguous' in links: status = 'ambiguous'
                elif not links or any(t['surface'] is None or t['linkage'] in ('unresolved', 'other_comment_context') for t in row['targets']): status = 'unresolved'
            detail = dict(target_checks=target_checks, aspect_errors=aspect_issues) if c2 and kind == 'claims' else {}
            result[kind].append(dict(index=n, record=row, status=status, errors=issues, **detail))
    return result


EVIDENCE_ERRORS = {
    'source_evidence', 'condition_evidence', 'anchor_evidence', 'supporting_evidence',
    'brand_surface_evidence', 'verified_alias_not_supplied', 'anchor_missing',
    'direct_source_mismatch', 'context_type_mismatch', 'not_ancestor',
    'author_confirmation_unsupported',
}


def record_checks(issues, *, legacy_status, aspect_errors=()):
    """Expose distinct checks from an existing verdict without revalidating it."""
    evidence = sorted(set(issues) & EVIDENCE_ERRORS)
    structure = sorted(set(issues) - EVIDENCE_ERRORS)
    return dict(structure='invalid' if structure or aspect_errors else 'valid',
                structure_errors=sorted(set(structure) | set(aspect_errors)),
                evidence='invalid' if evidence else 'not_checked' if structure or legacy_status=='invalid' else 'valid',
                evidence_errors=evidence)


def validate_aspect(claim, supplied):
    """Validate a new model mapping, leaving the original Claim verdict intact."""
    from .fusion import ASPECT

    if claim.get('kind') != 'opinion':
        return None
    value = claim.get('aspect')
    result = dict(standard_aspect_id=None, label=None, candidate_label=None,
                  mapping_status='unclassified', kb_version=None)
    if value is None:
        return result
    if errors(value, ASPECT):
        return dict(result, mapping_status='invalid_fields')
    if value['status']=='candidate':
        label = value['label'].strip()
        normalize = lambda name: re.sub(r'\s+', '', unicodedata.normalize('NFKC', name).casefold())
        key = normalize(label)
        matches = {row['aspect_id']:row for row in supplied.values() if row.get('normalize_candidate_aliases')
                   and key in {normalize(name) for name in (row['canonical_name'], *row['aliases'])}}
        if len(matches)!=1:
            return dict(result, candidate_label=label, mapping_status='candidate' if label else 'invalid_fields')
        row = next(iter(matches.values()))
        return dict(result, standard_aspect_id=row['aspect_id'], label=row['canonical_name'],
                    mapping_status='reviewed_alias', kb_version=row['version'])
    row = supplied.get(value['id'])
    if row is None:
        return dict(result, mapping_status='unknown_or_unsupplied_id')
    return dict(result, standard_aspect_id=row['aspect_id'], label=row['canonical_name'],
                mapping_status='standard', kb_version=row['version'])
