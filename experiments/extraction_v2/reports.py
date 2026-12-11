"""Offline audit exports and cross-post candidate previews; never Gold."""
import csv
import json
from collections import defaultdict
from pathlib import Path
from .identity import match


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def aggregate(items):
    groups = defaultdict(list); unresolved = []; relations = []
    for item in items:
        original = item['input']; validation = item['validation']; identities = {}
        for m in validation['mentions']:
            if m['status'] == 'invalid': continue
            r = m['record']; identities[(r['source_id'], r['surface'])] = match(r, original)
        for c in validation['claims']:
            if c['status'] == 'invalid': continue
            row = dict(post_id=original['post_id'], claim_index=c['index'], claim=c['record'])
            if c['record']['kind'] in ('comparison', 'behavior'):
                relations.append(row); continue
            keys = set(); pending = not c['record']['targets']
            for t in c['record']['targets']:
                identity = identities.get((t['anchor_source_id'], t['surface']))
                if t['linkage'] in ('ambiguous', 'unresolved', 'other_comment_context') or not identity or not identity['key']:
                    pending = True; continue
                if identity['key'] not in keys:
                    groups[identity['key']].append(dict(row, identity=identity)); keys.add(identity['key'])
            if pending: unresolved.append(row)
    return dict(candidate_products=dict(groups), unresolved=unresolved, relations=relations)


def export(items, directory):
    directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
    sources = []; claims = []; identities = []
    def cell(v): return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
    for item in items:
        pid = item['input']['post_id']; v = item['validation']
        for s in item['input']['sources']:
            sources.append(dict(post_id=pid, **s,
                mentions=[m for m in v['mentions'] if isinstance(m['record'],dict) and m['record'].get('source_id') == s['source_id']],
                claims=[c for c in v['claims'] if isinstance(c['record'],dict) and c['record'].get('source_id') == s['source_id']], missing=item.get('missing', [])))
        for c in v['claims']: claims.append(dict(post_id=pid, **c))
        for m in v['mentions']:
            identities.append(dict(post_id=pid, **m, identity=match(m['record'], item['input']) if m['status'] != 'invalid' else None))
    for name, rows in [('source_review', sources), ('claim_review', claims), ('identity_review', identities)]:
        fields = sorted({k for r in rows for k in r}) + ['human_verdict', 'human_missing', 'human_notes']
        with (directory / (name + '.csv')).open('w', encoding='utf-8-sig', newline='') as f:
            w = csv.DictWriter(f, fields); w.writeheader()
            for row in rows:
                # Prevent spreadsheet formula interpretation of source text.
                values = {k:cell(v) for k,v in row.items()}
                w.writerow({k:("'" + v if isinstance(v,str) and v.startswith(('=', '+', '-', '@')) else v) for k,v in values.items()})
    preview = aggregate(items); write_json(directory / 'product_insights_preview.json', preview)
    (directory / 'product_insights_preview.md').write_text('# 候选产品汇总（未经人工确认）\n\n```json\n' + json.dumps(preview, ensure_ascii=False, indent=2) + '\n```\n', encoding='utf-8')
    (directory / 'validation_report.md').write_text('# 验证报告\n\n' + '\n'.join(f"- {i['input']['post_id']}: {len(i['validation']['claims'])} Claims；无效 {sum(c['status']=='invalid' for c in i['validation']['claims'])}；顶层错误 {i['validation']['errors']}" for i in items), encoding='utf-8')
