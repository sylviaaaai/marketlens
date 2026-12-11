"""Business comparison with explicit frozen-population gates."""
from marketlens.annotation.ai.entity_resolution import fingerprint
import json
import sqlite3
from pathlib import Path


def population(item):
    return fingerprint(dict(dataset=item['dataset'], snapshot_id=item['snapshot_id'], input=item['input']))


def metrics(item):
    v = item['validation']; claims = v['claims']; good = [c for c in claims if c['status'] != 'invalid']
    return dict(mentions=len(v['mentions']), atomic_claims=len(claims),
        evidence_valid_rate=len(good)/len(claims) if claims else None,
        pending_attribution=sum(c['status'] in ('unresolved','ambiguous') for c in good),
        comparisons=sum(c['record']['kind']=='comparison' for c in good),
        switches=sum((c['record']['relation'] or {}).get('action')=='switch' for c in good),
        identity_errors=None, non_title_product_attribution=None, single_sentence_multi_opinions=None,
        human_evaluation_required=True, telemetry=item.get('telemetry'))


def compare(candidate, baseline):
    # Baseline business metrics must be supplied by an explicit old-schema export.
    return dict(strictly_comparable=baseline.get('population_sha256') == population(candidate),
        candidate=metrics(candidate), baseline=baseline.get('business_metrics'),
        baseline_population_sha256=baseline.get('population_sha256'),
        candidate_population_sha256=population(candidate), winner=None)


def historical(database, attempt_ids, candidates):
    """Explicit historical attempts only. No sampling, writes, or baseline API."""
    from marketlens.annotation.ai.extraction import validate_extraction
    result = {}
    with sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True) as conn:
        conn.row_factory = sqlite3.Row; conn.execute('PRAGMA query_only=ON'); conn.execute('BEGIN')
        for aid in attempt_ids:
            r = conn.execute('SELECT p.input,p.snapshot,t.dataset,r.raw,r.telemetry FROM pi_attempts a '
                'JOIN pi_posts p ON p.run=a.run AND p.post=a.post JOIN pi_runs t ON t.id=a.run '
                'JOIN pi_results r ON r.attempt=a.id WHERE a.id=?', (aid,)).fetchone()
            if r is None or not r['raw']: raise ValueError('baseline_attempt_missing')
            original = json.loads(r['input']); pid = original['post']['id']
            if pid in result: raise ValueError('duplicate_baseline_post')
            raw = json.loads(r['raw']); v = validate_extraction(raw, original)
            opinions = [c for c in v['candidates'] if c['kind'] == 'opinions']
            valid = [c for c in opinions if not c.get('invalid_reasons')]
            candidate = next((c for c in candidates if c['input']['post_id'] == pid), None)
            same = False
            if candidate:
                sources = candidate['input']['sources']; mapping = candidate.get('source_mapping', {})
                reconstructed = dict(post=dict(id=pid,
                    title=next((s['text'] for s in sources if s['source_type']=='title'),None),
                    body=next((s['text'] for s in sources if s['source_type']=='body'),None)), comments=[])
                for s in sources:
                    if s['source_type'] not in ('comment','reply'): continue
                    def external(sid):
                        m = mapping.get(sid, {})
                        return m.get('source_comment_id') or sid
                    reconstructed['comments'].append(dict(id=external(s['source_id']),
                        parent_id=external(s['parent_source_id']) if s.get('parent_source_id') else None, text=s['text']))
                same = (reconstructed == original and candidate['dataset'] == json.loads(r['dataset']) and
                        candidate['snapshot_id'] == r['snapshot'] and not any(s['source_type']=='tag' for s in sources))
            result[pid] = dict(population_sha256=population(candidate) if same else None,
                historical_attempt=aid, business_metrics=dict(mentions=len(raw.get('products',[])),
                    atomic_claims=len(opinions), evidence_valid_rate=len(valid)/len(opinions) if opinions else None,
                    comparisons=len(raw.get('comparisons',[])), switches=len(raw.get('switches',[])),
                    identity_errors=None, pending_attribution=None, non_title_product_attribution=None,
                    single_sentence_multi_opinions=None, human_evaluation_required=True,
                    telemetry=json.loads(r['telemetry'])))
    return result
