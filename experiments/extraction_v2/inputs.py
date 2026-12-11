"""Read frozen membership only; stable observation anchors and explicit omissions."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sqlite3
import re
from .validation import source_index


def load_posts(manifest_path, post_ids):
    from marketlens.annotation.context_reader import read_contexts
    path = Path(manifest_path).resolve(); raw = path.read_bytes(); manifest = json.loads(raw)
    db = Path(manifest['plan']['source']['database']).resolve()
    # External platform IDs and internal database IDs are deliberately separate.
    with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True) as conn:
        conn.execute('PRAGMA query_only=ON')
        ids = []
        for pid in post_ids:
            rows = conn.execute('SELECT post_id FROM posts WHERE source_post_id=?', (str(pid),)).fetchall()
            if len(rows) != 1: raise ValueError('platform_post_id_missing_or_ambiguous')
            ids.append(rows[0][0])
    contexts = read_contexts(db, manifest['dataset']['dataset_id'], ids,
        data_dir=manifest['plan']['source']['data_dir'], manifest_dir=path.parent,
        expected_manifest_sha256=hashlib.sha256(raw).hexdigest())
    items = []
    for context in contexts:
        p = context.post; sources = []; mapping = {}; missing = list(p.issues)
        # Read only the frozen snapshot/observations already bound by the reader.
        from marketlens.research.dataset_builder import _row_hash
        with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True) as conn:
            conn.row_factory = sqlite3.Row; conn.execute('PRAGMA query_only=ON'); conn.execute('BEGIN')
            snapshot = dict(conn.execute('SELECT * FROM post_snapshots WHERE snapshot_id=?', (p.snapshot_id,)).fetchone())
            pin = next(x for x in manifest['plan']['posts'] if x['post_id'] == p.post_id)
            if _row_hash(snapshot) != pin['snapshot_sha256']: raise ValueError('snapshot_changed')
            observations = {}
            for c in p.comments:
                row = dict(conn.execute('SELECT * FROM comment_observations WHERE observation_id=?', (c.observation_id,)).fetchone())
                pin = next(x for x in manifest['plan']['comments'] if x['observation_id'] == c.observation_id)
                if _row_hash(row) != pin['observation_sha256']: raise ValueError('observation_changed')
                observations[c.observation_id] = row
        for kind in ('title', 'body'):
            text = getattr(p, kind)
            if text is None: missing.append(kind + '_missing'); continue
            sid = f'post:{p.source_post_id}:{kind}'
            sources.append(dict(source_id=sid, source_type=kind, text=text))
            mapping[sid] = dict(post_id=p.post_id, snapshot_id=p.snapshot_id)
        # Only literal delimited hashtags; never infer topic labels.
        for n, tag in enumerate(re.findall(r'#[^#\s]+#', p.body or '')):
            sid = f'post:{p.source_post_id}:tag:{n}'
            sources.append(dict(source_id=sid, source_type='tag', text=tag))
            mapping[sid] = dict(snapshot_id=p.snapshot_id, origin='body_literal_hashtag')
        for c in p.comments:
            sid = f'observation:{c.observation_id}'
            # Retain a placeholder in audit mapping, never invent a text source.
            mapping[sid] = asdict(c)
            mapping[sid]['source_comment_id'] = None
            if c.comment_id is not None:
                with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True) as conn:
                    r = conn.execute('SELECT source_comment_id FROM comments WHERE comment_id=?', (c.comment_id,)).fetchone()
                    mapping[sid]['source_comment_id'] = r[0] if r else None
            if c.content is None: missing.append(sid + ':text_missing'); continue
            s = dict(source_id=sid, source_type='reply' if c.level == 2 else 'comment', text=c.content)
            if c.resolved_parent_observation_id: s['parent_source_id'] = f'observation:{c.resolved_parent_observation_id}'
            raw_comment = json.loads(observations[c.observation_id].get('comment_raw_json') or '{}')
            user = raw_comment.get('user_info', {}) if isinstance(raw_comment, dict) else {}
            uid = user.get('user_id') if isinstance(user, dict) else None
            author = snapshot.get('author_source_id')
            if uid and author:
                s['author_role'] = 'post_author' if str(uid) == str(author) else 'other'
            else: missing.append(sid + ':author_identity_missing')
            sources.append(s)
        if not any(s['source_type'] == 'tag' for s in sources): missing.append('literal_tags_missing_no_structured_tag_column')
        if not snapshot.get('author_source_id'): missing.append('post_author_identity_missing')
        original = dict(post_id=p.source_post_id, sources=sources, verified_identities=[])
        source_index(original)
        items.append(dict(input=original, dataset=asdict(context.dataset), snapshot_id=p.snapshot_id,
                          source_mapping=mapping, missing=missing))
    return items


POST_SOURCE_TYPES = ('title', 'body', 'tag')


def batch_record_is_active(record, batch):
    """Scope membership controls merging, independently of evidence validation."""
    active = batch.get('active_source_ids')
    return active is None or (isinstance(record, dict) and record.get('source_id') in active)


def batches(original, max_chars=24000, *, separate_post=False):
    """Pack whole trees, then ancestor-preserving branches if a tree is too big.

    Oversized single branches are rejected explicitly, never truncated.
    """
    index = source_index(original)
    if max_chars is None:
        if separate_post:
            raise ValueError('whole_post_input_cannot_be_split')
        sources = original['sources']
        return [original], dict(source_counts={k:sum(s['source_type']==k for s in sources) for k in
            ('title','body','tag','comment','reply')}, characters=sum(len(s['text']) for s in sources),
            batch_count=1, excluded=[])
    base = [s for s in original['sources'] if s['source_type'] in POST_SOURCE_TYPES]
    comments = [s for s in original['sources'] if s not in base]
    base_ids = [s['source_id'] for s in base]

    def pack(rows, active):
        batch = dict(original, sources=rows)
        if separate_post:
            batch.update(active_source_ids=active,
                         context_only_source_ids=[s['source_id'] for s in rows if s['source_id'] not in active],
                         extraction_scope='只为 active_source_ids 中的来源输出 Claim 和 Mention。'
                         'context_only_source_ids 仅提供上下文，可用其真实原文作为 Target 证据。')
        return batch

    def size(rows, active):
        return len(json.dumps(pack(rows, active), ensure_ascii=False))

    if size(base, base_ids) > max_chars: raise ValueError('post_context_exceeds_limit')
    groups = {}
    for s in comments:
        root = s
        while root.get('parent_source_id'): root = index[root['parent_source_id']]
        groups.setdefault(root['source_id'], []).append(s)
    units = []
    for group in groups.values():
        active = [s['source_id'] for s in group]
        if size(base + group, active) <= max_chars:
            units.append((group, active))
            continue
        for s in group:
            chain = [s]; parent = s.get('parent_source_id')
            while parent:
                chain.insert(0, index[parent]); parent = index[parent].get('parent_source_id')
            active = [s['source_id']]
            if size(base + chain, active) > max_chars: raise ValueError('source_branch_exceeds_limit:' + s['source_id'])
            units.append((chain, active))
    result = [pack(base, base_ids)] if separate_post and base else []
    current = list(base)
    active = []
    for unit, unit_active in units:
        extra = [s for s in unit if s not in current]
        if size(current + extra, active + unit_active) > max_chars:
            result.append(pack(current, active))
            current, active = list(base), []
            extra = [s for s in unit if s not in current]
        current += extra
        active += unit_active
    if active or (not separate_post and current) or not result:
        result.append(pack(current, active))
    included = {s['source_id'] for b in result for s in b['sources']}
    coverage = dict(source_counts={k:sum(s['source_type'] == k for s in original['sources']) for k in ('title','body','tag','comment','reply')},
        characters=sum(len(s['text']) for s in original['sources']), batch_count=len(result),
        excluded=[dict(source_id=s, reason='not_in_batches') for s in index if s not in included])
    return result, coverage
