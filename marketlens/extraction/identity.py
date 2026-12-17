"""Read-only candidate Identity v2 adapter. No catalogue confirmation or writes."""
from marketlens.annotation.ai.entity_resolution import resolve, norm, fingerprint,name_in_text


def match(mention, original):
    from .knowledge import confirmed_match
    sources = {s['source_id']: s for s in original['sources']}
    c = mention['identity_candidate']; src = sources[mention['source_id']]
    verified = confirmed_match(mention, original)
    if verified and name_in_text(mention['surface'],src['text']):
        return dict(status='user_confirmed', key=fingerprint(['experiment_confirmed', c]),
            level=mention['mention_scope'], candidate=c,
            resolver=dict(match_type='user_confirmed', evidence=verified), database_identity_confirmed=False)
    raw = dict(brand=c['brand'], product_name=c['family'] or c['model'],
        version=c['generation'], mention=mention['surface'],
        identity_level='brand_only' if mention['mention_scope'] == 'brand' else 'specific')
    # Only the actual source plus ancestors, never unrelated sibling comments.
    context = []; parent = src.get('parent_source_id')
    while parent:
        s = sources[parent]; context.append(dict(source_id=parent, text=s['text'], role='ancestor'))
        parent = s.get('parent_source_id')
    resolved = resolve(raw, src['text'], context_texts=context)
    status = 'unresolved'; key = None; level = mention['mention_scope']
    if resolved['match_type'] == 'possible_match': status = 'ambiguous'
    if resolved.get('candidate_id') and not resolved['needs_confirmation']:
        status = 'candidate_matched'
        # Every identity dimension remains in the key; unknown is never a wildcard.
        key = fingerprint([resolved['brand_candidate'], resolved['family_candidate'], c['model'],
                           c['generation'], c['variant'], c['category'], level])
    elif level == 'brand' and c['brand'] and norm(c['brand']) == norm(mention['surface']):
        status = 'candidate_matched'; key = fingerprint(['brand', norm(c['brand'])])
    return dict(status=status, key=key, level=level, candidate=c, resolver=resolved,
                database_identity_confirmed=False)
