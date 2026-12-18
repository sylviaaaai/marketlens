"""Explicit user-confirmed experiment knowledge, not model-inferred aliases."""
from copy import deepcopy
from .schema import IDENTITY, errors


def attach(original, identities):
    out = deepcopy(original)
    for row in identities:
        if (not isinstance(row, dict) or not isinstance(row.get('surface'), str)
                or not row['surface'] or errors(row.get('identity_candidate'), IDENTITY)
                or not row.get('confirmation')):
            raise ValueError('verified_identity_invalid')
    surfaces = {r['surface'] for r in out.get('verified_identities', [])}
    for row in identities:
        if any(row['surface'] in s['text'] for s in out['sources']):
            if row['surface'] not in surfaces:
                out.setdefault('verified_identities', []).append(deepcopy(row))
                surfaces.add(row['surface'])
    return out


def confirmed_match(mention, original):
    rows = [v for v in original.get('verified_identities', [])
            if v.get('surface') == mention['surface']
            and v.get('identity_candidate') == mention['identity_candidate']]
    return rows[0] if len(rows) == 1 else None
