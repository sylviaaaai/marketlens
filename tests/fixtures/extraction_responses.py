"""Synthetic C2-R1 response builders used by release tests."""
from marketlens.extraction.schema import VERSION

def mention(surface='DW粉底液', **changes):
    c=dict(brand='DW',family='粉底液',model=None,generation=None,variant=None,category='粉底液'); c.update(changes)
    return dict(source_id='s',surface=surface,mention_scope='specific_product',identity_candidate=c,candidate_basis='explicit')


def target(surface='DW粉底液', sid='s', linkage='direct', role='subject'):
    return dict(surface=surface,anchor_source_id=sid,anchor_quote=surface,linkage=linkage,role=role,supporting_evidence=[])


def claim(quote='不斑驳', **changes):
    c=dict(source_id='s',quote=quote,kind='opinion',aspect='妆面',phenomenon='斑驳',phenomenon_state='absent',sentiment='positive',summary='不斑驳',evidence_nature='unspecified',conditions=[],targets=[target()],relation=None)
    c.update(changes); return c


def output(claims=None, mentions=None):
    return dict(schema_version=VERSION,mentions=[mention()] if mentions is None else mentions,claims=[claim()] if claims is None else claims)
