
"""Versioned brand evidence on the existing Product Identity KB."""
from collections import defaultdict
import json
import re
import unicodedata

from .storage import canonical, connection, digest

VERSION = 'brand-evidence-v05-r1'
PREFIX = 'brand-canonical:v05:'
OFFICIAL_REVIEW = 'official-foundation-names-v1:'
# Reviewed for this offline scope from the supplied brand requirements and audit.
REVIEWED_BRANDS = {
    "L'Occitane": ("L'Occitane", '欧舒丹'),
    'Caudalie': ('Caudalie', '欧缇丽'),
    'Le Labo': ('Le Labo',),
}
CANONICAL_IDS = {
    "L'Occitane": 'entity_ba832a4043024701adbe664965b030cf',
    'Caudalie': 'entity_73d40188397f4f659122590c58cd0f47',
    'Le Labo': 'entity_288b4480acf94ff4a203e711c5a91da1',
}
REVIEW_REJECTION = {('Lelabo', "L'Occitane"), ('欧缇丽', "L'Occitane")}
# Verified names for grouping and searching brand cards in published insights.
REVIEWED_BRAND_DISPLAY_NAMES = (
    (('Dior', '迪奥', '迪奧'), 'entity_bfb0eb1001bb4981bc521d640ab3136b',
     'https://www.dior.cn/zh_cn/beauty/products/Y0294001'),
    (('Chanel', '香奈儿', '香奈兒'), 'entity_5c697f221dc1432d9083da643616fe29',
     'https://www.chanel.com/tw/makeup/face/c/5x1x6/'),
    (('Flower Knows', '花知晓', '花知曉'), 'entity_957f6a16a8694d899c73b5432c409819',
     'https://static.cninfo.com.cn/finalpage/2026-06-13/1225368798.PDF#page=2'),
)


def brand_key(value):
    """String normalization. A cross-language match still requires a KB alias."""
    return re.sub(r"[\s.'’‘ʼ·‐‑–-]+", '', unicodedata.normalize('NFKC', value or '').casefold()).strip()


def canonical_events(c):
    latest = {}
    for row in c.execute("SELECT id,payload FROM events WHERE operation_key LIKE ? ORDER BY id", (PREFIX+'%',)):
        event = json.loads(row['payload'])
        latest[event['source_id']] = dict(event, event_id=row['id'])
    return {uid: e for uid, e in latest.items() if e['action']=='active'}


def set_canonical_brand(kb, source, target, *, operation_key, evidence, active=True):
    """Append or retract a reviewed projection edge. Raw identities remain immutable."""
    with connection(kb.path, True) as c:
        return append_canonical_brand(kb, c, source, target, operation_key=operation_key,
                                      evidence=evidence, active=active)


def append_canonical_brand(kb, c, source, target, *, operation_key, evidence, active=True):
    if source == target or not evidence or not operation_key:
        raise ValueError('distinct_brand_roots_and_evidence_required')
    for uid in (source, target):
        row = c.execute("SELECT kind,parent_id FROM entities WHERE id=?", (uid,)).fetchone()
        if not row or row['kind'] != 'brand' or row['parent_id'] is not None:
            raise ValueError('canonical_mapping_requires_brand_roots')
    links = canonical_events(c)
    if active:
        if source in links and links[source]['target_id'] != target:
            raise ValueError('revoke_conflicting_brand_edge_before_replacement')
        current = target
        while current in links:
            current = links[current]['target_id']
            if current == source:
                raise ValueError('brand_mapping_cycle')
    elif source not in links or links[source]['target_id'] != target:
        prior = c.execute('SELECT payload FROM events WHERE operation_key=?', (PREFIX+operation_key,)).fetchone()
        if not prior or json.loads(prior['payload'])['target_id'] != target:
            raise ValueError('active_brand_mapping_required')
    payload = dict(source_id=source, target_id=target, action='active' if active else 'revoked',
                   rule_version=VERSION, evidence=evidence)
    return kb._event(c, PREFIX+operation_key, 'resolve', 'applied', payload)[0]


class BrandEvidence:
    def __init__(self, catalog, aliases, edges, deprecated):
        self.catalog, self.aliases, self.edges = catalog, aliases, edges
        self.deprecated_brand_names = {brand_key(catalog[uid]['name']) for uid in deprecated if catalog[uid]['kind']=='brand'}
        self.family_names_by_category = defaultdict(set)
        self.lookup = defaultdict(set)
        for alias in aliases:
            uid = alias['entity_id']
            if alias['status'] != 'confirmed' or uid in deprecated or self.canonical(uid) in deprecated:
                continue
            if catalog[uid]['kind'] == 'brand' and not alias['category_scope'] and not alias['brand_scope']:
                self.lookup[brand_key(alias['surface'])].add(self.canonical(uid))
            if catalog[uid]['kind'] == 'family' and alias['category_scope'] and alias['brand_scope']:
                self.family_names_by_category[alias['category_scope']].add(brand_key(alias['surface']))
        self.spellings = sorted(self.lookup, key=lambda key: (-len(key),key))

    @classmethod
    def from_kb(cls, kb):
        with connection(kb.path) as c:
            catalog = {r['id']: dict(r) for r in c.execute('SELECT * FROM entities')}
            aliases = [dict(r, status=kb._status(c,'alias',r['id'])) for r in c.execute('SELECT * FROM aliases')]
            deprecated = {r['entity_id'] for r in c.execute("""SELECT entity_id FROM events
                WHERE status='deprecated' AND kind='entity' AND id IN (
                    SELECT MAX(id) FROM events WHERE kind='entity' GROUP BY entity_id
                )""")}
            return cls(catalog, aliases, canonical_events(c), deprecated)

    def is_non_brand(self, label, category):
        key = brand_key(label)
        return not self.exact(label) and (key in self.deprecated_brand_names
                                         or key in self.family_names_by_category.get(category, ()))

    def canonical(self, uid):
        while uid in self.edges:
            uid = self.edges[uid]['target_id']
        return uid

    def root(self, uid):
        while uid in self.catalog:
            item = self.catalog[uid]
            if item['kind'] == 'brand':
                return self.canonical(uid)
            uid = item['parent_id']
        return None

    def exact(self, label):
        return set(self.lookup.get(brand_key(label), ()))

    def in_text(self, text):
        # Retain word boundaries for ASCII brands while tolerating separators between letters.
        text = unicodedata.normalize('NFKC', text or '').casefold()
        hits = set()
        for key in self.spellings:
            if not key or (key.isascii() and len(key)<3):
                continue
            if key.isascii():
                pattern = r"(?<![a-z])" + r"[\s.'’‘ʼ·‐‑–-]*".join(map(re.escape,key)) + r"(?![a-z])"
            else:
                pattern = re.escape(key)
            if re.search(pattern, text):
                hits.update(self.lookup[key])
        return hits

    def target(self, target, source, anchor):
        """The exact Target beats other brands in a multi-target comment."""
        target = target or {}
        surface = target.get('surface') or ''
        narrow = self.exact(surface) or self.in_text(surface)
        if narrow:
            return narrow
        quote = target.get('anchor_quote') or ''
        if quote and quote in anchor:
            narrow = self.in_text(quote)
            if narrow:
                return narrow
        stripped = unicodedata.normalize('NFKC', surface).strip()
        numbered = re.fullmatch(r'第?(\d{1,2})[号號]?', stripped)
        if numbered and anchor == source:
            sections = list(re.finditer(r'(?:^|[，。；、\n])\s*(?:第)?(\d{1,2})(?!\d)[号號]?\s*[.、:：]?\s*', source))
            for index, match in enumerate(sections):
                if match[1] == numbered[1]:
                    end = sections[index+1].start() if index+1 < len(sections) else len(source)
                    clause = re.split(r'[，,。；;！？!?\n]', source[match.end():end], maxsplit=1)[0]
                    return self.in_text(clause)
        return set()

    def proposal_allowed(self, surface, text, proposed):
        observed = self.target(dict(surface=surface), text, text)
        if not observed:
            return True
        suggested = self.exact(proposed)
        return len(observed) == 1 and observed == suggested

    def alias_inventory(self):
        rows = []
        candidates = defaultdict(set)
        for row in self.aliases:
            if row['status'] in ('candidate','confirmed'):
                candidates[brand_key(row['surface'])].add(self.root(row['entity_id']))
        for row in self.aliases:
            uid = row['entity_id']
            status = row['status']
            if len(self.exact(row['surface'])) > 1 and status == 'confirmed' or (status == 'candidate' and len(candidates[brand_key(row['surface'])]) > 1):
                status = 'ambiguous'
            rows.append(dict(alias_id=row['id'], surface=row['surface'], entity_id=uid,
                             brand_id=self.root(uid), status=status, event_status=row['status']))
        return rows


def seed_brand_aliases(kb, seed_paths):
    """Carry trusted brand aliases and explicitly reviewed identity events from pinned seeds."""
    latest = {}
    reviewed_entities = {}
    reviewed_edges = {}
    for path in seed_paths:
        with connection(path) as c:
            rows = c.execute("""
                SELECT h.alias_id, h.status, h.created, h.operation_key, h.payload_sha256
                FROM aliases a JOIN entities e ON e.id=a.entity_id
                JOIN events h ON h.id=(
                    SELECT id FROM events WHERE kind='alias' AND alias_id=a.id ORDER BY id DESC LIMIT 1
                )
                WHERE (e.kind='brand' AND a.brand_scope IS NULL AND a.category_scope IS NULL)
                   OR (e.kind='family' AND a.brand_scope IS NOT NULL AND a.category_scope IS NOT NULL
                       AND h.operation_key LIKE ?)
            """, (OFFICIAL_REVIEW+'%',))
            for row in rows:
                item = dict(row)
                latest[item['alias_id']] = max(latest.get(item['alias_id'],item), item,
                    key=lambda r:(r['created'],r['status']!='confirmed',r['operation_key']))
            for row in c.execute("SELECT entity_id,status,payload FROM events WHERE kind='entity' AND operation_key LIKE ? ORDER BY id", (OFFICIAL_REVIEW+'%',)):
                reviewed_entities[row['entity_id']] = (row['status'], json.loads(row['payload'])['evidence'])
            for source, edge in canonical_events(c).items():
                if isinstance(edge['evidence'],str) and OFFICIAL_REVIEW in edge['evidence']:
                    reviewed_edges[source] = edge
    for alias, item in sorted(latest.items()):
        if item['status'] == 'confirmed':
            evidence = canonical(dict(kind='confirmed_brand_alias_from_pinned_seed', seed_event=item))
            kb.confirm_alias(alias,operation_key=VERSION+':seed:'+digest(item),evidence=evidence)
    for uid, (status, evidence) in sorted(reviewed_entities.items()):
        kb.set_entity_status(uid,status,operation_key=OFFICIAL_REVIEW+'seed:'+digest([uid,status,evidence]),evidence=evidence)
    for uid, edge in sorted(reviewed_edges.items()):
        set_canonical_brand(kb,uid,edge['target_id'],operation_key=OFFICIAL_REVIEW+'seed:'+digest(edge),evidence=edge['evidence'])


def install_reviewed_brands(kb):
    """Apply only the scoped reviewed brand lexicon to this writable experiment."""
    directory = BrandEvidence.from_kb(kb)
    result = []
    for preferred, aliases in REVIEWED_BRANDS.items():
        proof = canonical(dict(kind='offline_reviewed_brand_alias', authority='user_scope_and_architecture_audit',
                               rule=VERSION, preferred=preferred, aliases=aliases))
        equivalents = [uid for uid, item in directory.catalog.items() if item['kind']=='brand'
                       and brand_key(item['name']) in {brand_key(label) for label in aliases}]
        exact = [uid for uid in equivalents if directory.catalog[uid]['name'] == preferred]
        preferred_id = CANONICAL_IDS[preferred]
        target = preferred_id if preferred_id in equivalents else min(exact) if exact else kb.register_candidate(
            preferred,'brand',evidence=proof,stable_id=preferred_id)
        kb.confirm_entity(target, operation_key=VERSION+':entity:'+target, evidence=proof)
        for label in aliases:
            alias = kb.register_alias(label,target,evidence=proof,rule_version=VERSION)
            kb.confirm_alias(alias,operation_key=VERSION+':alias:'+alias,evidence=proof)
        for source in sorted(equivalents):
            if source != target:
                key = digest([source,target])
                set_canonical_brand(kb,source,target,operation_key=key,evidence=proof)
        result.append(dict(display_name=preferred, canonical_brand_id=target,
                           merged_roots=sorted(uid for uid in equivalents if uid!=target), search_aliases=list(aliases)))
    directory = BrandEvidence.from_kb(kb)
    for item in directory.alias_inventory():
        for surface, wrong in REVIEW_REJECTION:
            if (brand_key(item['surface']) == brand_key(surface)
                    and item['brand_id'] in directory.exact(wrong)
                    and item['event_status'] in ('candidate','confirmed')):
                kb.set_alias_status(item['alias_id'],'rejected',operation_key=VERSION+':reject:'+item['alias_id'],
                                    evidence='Source brand evidence conflicts with the assigned brand')
    return result


def reviewed_brand_display_groups(directory):
    for names, stable_id, url in REVIEWED_BRAND_DISPLAY_NAMES:
        preferred, *_ = names
        spellings = {brand_key(name) for name in names}
        roots = {directory.canonical(uid) for uid, item in directory.catalog.items()
                 if item['kind'] == 'brand' and brand_key(item['name']) in spellings}
        if not roots or any(brand_key(directory.catalog[uid]['name']) not in spellings for uid in roots):
            continue
        target = stable_id if stable_id in roots else min(
            roots, key=lambda uid: (brand_key(directory.catalog[uid]['name']) != brand_key(preferred), uid))
        yield target, roots - {target}, names, url


def install_reviewed_brand_display_edges(kb):
    """Record verified brand groupings in the run KB before building its publication."""
    directory = BrandEvidence.from_kb(kb)
    for target, other_roots, names, url in reviewed_brand_display_groups(directory):
        proof = canonical(dict(kind='reviewed_brand_display_names', source_url=url, aliases=names))
        for source in sorted(other_roots):
            set_canonical_brand(kb, source, target, operation_key='display:'+digest([source,target]), evidence=proof)
