"""Explicit portable text packages. Never opens Human Annotation databases.

Run the export command only in a separately authorized source environment. Dev
imports packages, not database paths. Digests detect corruption, not forgery.
"""
from dataclasses import asdict, replace
import json
from pathlib import Path
import re

from ..context_reader import CommentContext, DatasetContext, PostContext, read_contexts
from ..storage import parse
from .service import canonical, digest

PACKAGE_VERSION = 'text_sample_v1'
MIN_POSTS = 5
MAX_POSTS = 50
MAX_BYTES = 20_000_000
PATTERNS = (
    (r'sk-[A-Za-z0-9_-]{12,}', '[CREDENTIAL]'),
    (r'https?://\S+', '[URL]'),
    (r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[EMAIL]'),
    (r'(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)', '[PHONE]'),
    (r'@[\w\u4e00-\u9fff.-]+', '[MENTION]'),
)


def minimize(text):
    if text is None:
        return None
    for pattern, replacement in PATTERNS:
        text = re.sub(pattern, replacement, text)
    return text


def post_from_dict(value):
    data = dict(value)
    data['comments'] = tuple(CommentContext(**dict(c, issues=tuple(c['issues']))) for c in data['comments'])
    data['issues'] = tuple(data['issues'])
    return PostContext(**data)


def model_input(post):
    """Exact outbound source payload; no names, paths, timestamps or Human labels."""
    return dict(post_id=post.post_id, snapshot_id=post.snapshot_id, title=post.title, body=post.body,
                comments=[dict(observation_id=c.observation_id, level=c.level,
                               resolved_parent_observation_id=c.resolved_parent_observation_id,
                               content=c.content) for c in post.comments])


def _portable(post):
    comments = tuple(replace(c, content=minimize(c.content), parent_source_comment_id=None,
                            source_path=f'frozen/observation/{c.observation_id}', observed_at='')
                     for c in post.comments)
    return replace(post, title=minimize(post.title), body=minimize(post.body),
                   source_post_id=f'frozen/post/{post.post_id}', published_at=None,
                   published_at_raw=None, observed_at='', comments=comments)


def make_package(contexts):
    """Reader-verified Contexts in, minimized package out. No IO here."""
    if not MIN_POSTS <= len(contexts) <= MAX_POSTS or len({c.post.post_id for c in contexts}) != len(contexts):
        raise ValueError('sample_requires_5_to_50_unique_posts')
    dataset = asdict(contexts[0].dataset)
    if any(asdict(c.dataset) != dataset for c in contexts):
        raise ValueError('sample_dataset_mismatch')
    posts = []
    for context in contexts:
        post = _portable(context.post)
        posts.append(dict(post=asdict(post), source_text_sha256=digest(canonical(model_input(context.post))),
                          input_sha256=digest(canonical(model_input(post)))))
    synthetic = all(c.post.source_platform == 'synthetic' for c in contexts)
    payload = dict(package_version=PACKAGE_VERSION, dataset=dataset, posts=posts,
                   privacy_policy='minimized_v1_manual_review_required',
                   verification='synthetic_fixture' if synthetic else 'reader_post_text')
    return dict(payload=payload, sha256=digest(canonical(payload)))


def validate_package(value):
    """Reject extra fields (including accidentally exported Human answers)."""
    try:
        if type(value) is not dict or set(value) != {'payload', 'sha256'}:
            raise ValueError()
        p = value['payload']
        if set(p) != {'package_version','dataset','posts','privacy_policy','verification'}:
            raise ValueError()
        if (p['package_version'] != PACKAGE_VERSION or p['verification'] not in ('reader_post_text','synthetic_fixture') or
                p['privacy_policy'] != 'minimized_v1_manual_review_required' or
                value['sha256'] != digest(canonical(p)) or not MIN_POSTS <= len(p['posts']) <= MAX_POSTS):
            raise ValueError()
        DatasetContext(**p['dataset'])
        ids = set()
        observations = set()
        for entry in p['posts']:
            if set(entry) != {'post','source_text_sha256','input_sha256'}:
                raise ValueError()
            post = post_from_dict(entry['post'])
            if p['verification'] == 'synthetic_fixture' and (post.source_platform != 'synthetic' or
                    p['dataset']['selection_rule_version'] != 'synthetic'):
                raise ValueError()
            if type(post.post_id) is not int or post.post_id <= 0 or type(post.snapshot_id) is not int or post.snapshot_id <= 0:
                raise ValueError()
            if post.post_id in ids or canonical(asdict(_portable(post))) != canonical(entry['post']):
                raise ValueError()
            ids.add(post.post_id)
            for comment in post.comments:
                if (comment.observation_id <= 0 or comment.observation_id in observations or
                        type(comment.level) is not int or type(comment.collection_attempt_id) is not int):
                    raise ValueError()
                observations.add(comment.observation_id)
            if (entry['input_sha256'] != digest(canonical(model_input(post))) or
                    not re.fullmatch('[0-9a-f]{64}', entry['source_text_sha256'])):
                raise ValueError()
        return value
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise ValueError('sample_package_invalid') from None


def load_package(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ValueError('sample_package_too_large')
    try:
        return validate_package(parse(raw.decode('utf-8')))
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError('sample_package_invalid') from None


def redact_package(package, terms):
    """Optional local review redactions. Preserve original evidence hash/IDs.

    Replacement terms themselves are never saved; only resulting source text and
    its new input digest are stored. No source database is consulted or changed.
    """
    validate_package(package)
    if (type(terms) is not list or len(terms)>100 or
            any(type(t) is not str or not 1<=len(t)<=200 for t in terms)):
        raise ValueError('sample_redactions_invalid')
    result = json.loads(canonical(package))
    def clean(text):
        if text is not None:
            for term in sorted(set(terms), key=len, reverse=True):
                text = text.replace(term, '[REDACTED]')
        return text
    for entry in result['payload']['posts']:
        p = entry['post']
        p['title'] = clean(p['title']); p['body'] = clean(p['body'])
        for c in p['comments']:
            c['content'] = clean(c['content'])
        entry['input_sha256'] = digest(canonical(model_input(post_from_dict(p))))
    result['sha256'] = digest(canonical(result['payload']))
    return validate_package(result)


def export_package(database, dataset_id, post_ids, *, data_dir, manifest_dir,
                   expected_manifest_sha256):
    """Explicit 5–50 IDs only; Reader uses mode=ro and verifies frozen rows."""
    if not MIN_POSTS <= len(post_ids) <= MAX_POSTS or len(set(post_ids)) != len(post_ids):
        raise ValueError('sample_requires_5_to_50_unique_posts')
    contexts = read_contexts(database, dataset_id, post_ids, data_dir=data_dir,
                             manifest_dir=manifest_dir,
                             expected_manifest_sha256=expected_manifest_sha256)
    return validate_package(make_package(contexts))


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Explicit read-only Frozen text export; no Human labels or API calls.')
    for name in ('database','data-dir','manifest-dir','manifest-sha256','output'):
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--dataset-id', type=int, required=True)
    parser.add_argument('--post-ids', nargs='+', type=int, required=True)
    parser.add_argument('--confirm-local-export', action='store_true', required=True)
    args = parser.parse_args()
    output = Path(args.output).resolve()
    # Keep real text in the repository's ignored local data tree, never source.
    if '/local_data/annotation/exports/' not in output.as_posix():
        parser.error('output must be inside local_data/annotation/exports/')
    package = export_package(args.database, args.dataset_id, args.post_ids, data_dir=args.data_dir,
                             manifest_dir=args.manifest_dir, expected_manifest_sha256=args.manifest_sha256)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8') as f:
        f.write(canonical(package))
    print('Local package exported. Manually review remaining personal information before import or transmission.')


if __name__ == '__main__':
    main()
