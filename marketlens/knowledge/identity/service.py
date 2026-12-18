"""Local resolution and reversible rematch. No provider or production DB access."""
from datetime import datetime,timezone
import json
import re
import uuid
from marketlens.annotation.ai.entity_resolution import norm,load_rules,name_in_text,name_normalize,VERSION as IDENTITY_V2_VERSION
from .storage import connection,create,create_experiment,database_mode,canonical,digest

RULE_VERSION='product_identity_kb_phase21_v3_bounded_brand_context'


def generic_identity_surface(surface):
    return bool(re.match(r'^(这个|那个|这款|那款|这支|那支|这瓶|那瓶|这家|它家|他家|她家|该产品|它|第?\d{1,2}(?:[号號]|$))',norm(surface)))


def candidate_from_namespace(evidence, namespace):
    try:proof = json.loads(evidence)
    except (TypeError,ValueError):return False
    return isinstance(proof,dict) and proof.get('namespace')==namespace


class KnowledgeBase:
    def __init__(self,path):
        self.path=path
        with connection(path) as c:self.mode=database_mode(c)

    @classmethod
    def create(cls,path,*,synthetic=False):return cls(create(path,synthetic=synthetic))

    @classmethod
    def create_experiment(cls,path,*,provenance):return cls(create_experiment(path,provenance=provenance))

    def _namespace(self,namespace):
        if not namespace.startswith(self.mode+':'):raise ValueError(self.mode+'_namespace_and_exact_evidence_required')

    def _event(self,c,key,kind,status,payload,**refs):
        token=digest(dict(kind=kind,status=status,payload=payload,refs=refs));old=c.execute('SELECT * FROM events WHERE operation_key=?',(key,)).fetchone()
        if old:
            if old['payload_sha256']!=token:raise ValueError('operation_key_payload_conflict')
            return old['id'],False
        eid=c.execute('INSERT INTO events(operation_key,payload_sha256,kind,status,payload,created,entity_id,alias_id,plan_id) VALUES(?,?,?,?,?,?,?,?,?)',
            (key,token,kind,status,canonical(payload),datetime.now(timezone.utc).isoformat(),refs.get('entity_id'),refs.get('alias_id'),refs.get('plan_id'))).lastrowid
        return eid,True

    def _status(self,c,kind,uid,default='candidate'):
        field='entity_id' if kind=='entity' else 'alias_id'
        r=c.execute(f'SELECT status FROM events WHERE kind=? AND {field}=? ORDER BY id DESC LIMIT 1',(kind,uid)).fetchone()
        return r[0] if r else default

    def register_candidate(self,name,kind,*,parent_id=None,category=None,model=None,generation=None,variant=None,evidence,stable_id=None):
        if not name.strip() or not evidence.strip():raise ValueError('name_and_evidence_required')
        if stable_id is not None and (kind != 'brand' or not re.fullmatch(r'entity_[0-9a-f]{32}', stable_id)):
            raise ValueError('invalid_stable_brand_id')
        category=norm(category) or None
        with connection(self.path,True) as c:
            parent=c.execute('SELECT * FROM entities WHERE id=?',(parent_id,)).fetchone() if parent_id else None
            if kind not in ('brand','family','product') or (kind=='brand' and parent_id) or (kind=='family' and (not parent or parent['kind']!='brand')) or (kind=='product' and (not parent or parent['kind'] not in ('brand','family'))):raise ValueError('invalid_identity_hierarchy')
            if parent and parent['category'] and category and parent['category']!=category:raise ValueError('category_conflict')
            if kind!='product' and any((model,generation,variant)):raise ValueError('specific_dimensions_require_product')
            key=digest([kind,parent_id,norm(name),category,norm(model),norm(generation),norm(variant)])
            old=c.execute('SELECT id FROM entities WHERE entity_key=?',(key,)).fetchone()
            if old:return old[0]
            proposed=dict(name=name,kind=kind,parent_id=parent_id,category=category,model=model,generation=generation,variant=variant)
            signature=self._candidate_signature(c,proposed)
            for group in self._candidate_groups(c).values():
                if group['action']!='active' or group['signature']!=signature:continue
                try:self._group_proof(c,group['members'])
                except ValueError:continue
                reusable=[uid for uid in group['members'] if (lambda e:e['kind']==kind and e['parent_id']==parent_id)(c.execute('SELECT * FROM entities WHERE id=?',(uid,)).fetchone())]
                if len(reusable)==1:
                    self._event(c,'candidate-reuse:'+digest([group['group_id'],key,evidence]),'resolve','applied',dict(kind='candidate_group_reuse',group_id=group['group_id'],original_name=name,evidence=evidence,entity_id=reusable[0]))
                    return reusable[0]
            uid=stable_id or 'entity_'+uuid.uuid4().hex
            c.execute('INSERT INTO entities VALUES(?,?,?,?,?,?,?,?,?,?)',(uid,key,name,kind,parent_id,category,model,generation,variant,evidence));return uid

    def confirm_entity(self,entity_id,*,operation_key,evidence):
        return self.set_entity_status(entity_id,'confirmed',operation_key=operation_key,evidence=evidence)

    def set_entity_status(self,entity_id,status,*,operation_key,evidence):
        if status not in ('candidate','confirmed','deprecated') or not evidence.strip():raise ValueError('invalid_entity_confirmation')
        with connection(self.path,True) as c:
            if not c.execute('SELECT 1 FROM entities WHERE id=?',(entity_id,)).fetchone():raise ValueError('entity_missing')
            return self._event(c,operation_key,'entity',status,dict(evidence=evidence),entity_id=entity_id)[0]

    def register_alias(self,surface,entity_id,*,brand_scope=None,category_scope=None,evidence,rule_version):
        if not surface.strip() or not evidence.strip() or not rule_version:raise ValueError('invalid_alias')
        with connection(self.path,True) as c:
            entity=c.execute('SELECT * FROM entities WHERE id=?',(entity_id,)).fetchone()
            if not entity:raise ValueError('entity_missing')
            if brand_scope:
                brand=c.execute('SELECT kind FROM entities WHERE id=?',(brand_scope,)).fetchone()
                if not brand or brand[0]!='brand' or self._brand(c,entity_id)!=brand_scope:raise ValueError('alias_brand_conflict')
            category_scope=norm(category_scope) or None
            if category_scope and entity['category'] and category_scope!=entity['category']:raise ValueError('alias_category_conflict')
            key=digest([norm(surface),entity_id,brand_scope,category_scope,rule_version])
            old=c.execute('SELECT id FROM aliases WHERE alias_key=?',(key,)).fetchone()
            if old:return old[0]
            uid='alias_'+uuid.uuid4().hex;c.execute('INSERT INTO aliases VALUES(?,?,?,?,?,?,?,?,?)',(uid,key,surface,norm(surface),entity_id,brand_scope,category_scope,evidence,rule_version));return uid

    def confirm_alias(self,alias_id,*,operation_key,evidence):return self.set_alias_status(alias_id,'confirmed',operation_key=operation_key,evidence=evidence)

    def set_alias_status(self,alias_id,status,*,operation_key,evidence):
        if status not in ('candidate','confirmed','rejected','revoked') or not evidence.strip():raise ValueError('invalid_alias_confirmation')
        with connection(self.path,True) as c:
            if not c.execute('SELECT 1 FROM aliases WHERE id=?',(alias_id,)).fetchone():raise ValueError('alias_missing')
            return self._event(c,operation_key,'alias',status,dict(evidence=evidence),alias_id=alias_id)[0]

    def import_legacy(self,legacy_id,identity,entity_id):
        with connection(self.path,True) as c:
            old=c.execute('SELECT identity FROM pi_products WHERE id=?',(legacy_id,)).fetchone()
            if old and old[0]!=canonical(identity):raise ValueError('legacy_identity_changed')
            if not old:c.execute('INSERT INTO pi_products VALUES(?,?)',(legacy_id,canonical(identity)))
            old=c.execute('SELECT entity_id FROM legacy_links WHERE legacy_id=?',(legacy_id,)).fetchone()
            if old and old[0]!=entity_id:raise ValueError('legacy_link_changed')
            if not old:c.execute('INSERT INTO legacy_links VALUES(?,?)',(legacy_id,entity_id))

    def import_mention(self,namespace,origin_ref,source_id,surface,source_text,*,claim_ref=None,claim_sha256=None,role='subject',brand_id=None,family_id=None,category=None,generation=None,model=None,variant=None,candidate_metadata=None):
        self._namespace(namespace)
        if not name_in_text(surface,source_text):raise ValueError(self.mode+'_namespace_and_exact_evidence_required')
        if not all((origin_ref,source_id)) or (claim_ref is not None and (not claim_ref or not isinstance(claim_sha256,str) or not re.fullmatch('[0-9a-f]{64}',claim_sha256))):raise ValueError('stable_reference_and_sha256_required')
        constraints=dict(brand_id=brand_id,family_id=family_id,category=norm(category) or None,generation=generation,model=model,variant=variant)
        if candidate_metadata is not None:constraints['candidate_metadata']=candidate_metadata
        mid='mention_'+digest([namespace,origin_ref]);cid='claim_'+digest([namespace,claim_ref])
        with connection(self.path,True) as c:
            for uid,kind in [(brand_id,'brand'),(family_id,'family')]:
                if uid and not c.execute('SELECT 1 FROM entities WHERE id=? AND kind=?',(uid,kind)).fetchone():raise ValueError('invalid_known_identity')
            if brand_id and family_id and self._brand(c,family_id)!=brand_id:raise ValueError('known_identity_conflict')
            values=(mid,namespace,origin_ref,source_id,surface,source_text,canonical(constraints))
            old=c.execute('SELECT * FROM mentions WHERE id=?',(mid,)).fetchone()
            if old and tuple(old)!=values:raise ValueError('immutable_mention_conflict')
            if not old:c.execute('INSERT INTO mentions VALUES(?,?,?,?,?,?,?)',values)
            if claim_ref is not None:
                self._claim_reference(c,namespace,claim_ref,source_id,claim_sha256)
                if not c.execute('SELECT 1 FROM targets WHERE mention_id=? AND claim_id=? AND role=?',(mid,cid,role)).fetchone():c.execute('INSERT INTO targets VALUES(?,?,?)',(mid,cid,role))
            self._record_resolution(c,mid)
        return mid

    def _claim_reference(self,c,namespace,origin_ref,source_id,sha256):
        self._namespace(namespace)
        if not origin_ref or not source_id or not isinstance(sha256,str) or not re.fullmatch('[0-9a-f]{64}',sha256):raise ValueError('stable_reference_and_sha256_required')
        uid='claim_'+digest([namespace,origin_ref]);values=(uid,namespace,origin_ref,source_id,sha256)
        old=c.execute('SELECT * FROM claim_refs WHERE id=?',(uid,)).fetchone()
        if old and tuple(old)!=values:raise ValueError('immutable_claim_reference_conflict')
        if not old:c.execute('INSERT INTO claim_refs VALUES(?,?,?,?,?)',values)
        return uid

    def register_claim_reference(self,namespace,origin_ref,source_id,sha256):
        with connection(self.path,True) as c:return self._claim_reference(c,namespace,origin_ref,source_id,sha256)

    def link_claim(self,namespace,claim_ref,mention_id,role):
        self._namespace(namespace)
        with connection(self.path,True) as c:
            cid='claim_'+digest([namespace,claim_ref])
            m=c.execute('SELECT namespace FROM mentions WHERE id=?',(mention_id,)).fetchone()
            if not m or m[0]!=namespace or not c.execute('SELECT 1 FROM claim_refs WHERE id=? AND namespace=?',(cid,namespace)).fetchone():raise ValueError('claim_mention_namespace_mismatch')
            if not c.execute('SELECT 1 FROM targets WHERE mention_id=? AND claim_id=? AND role=?',(mention_id,cid,role)).fetchone():c.execute('INSERT INTO targets VALUES(?,?,?)',(mention_id,cid,role))

    def _brand(self,c,uid):
        while uid:
            r=c.execute('SELECT * FROM entities WHERE id=?',(uid,)).fetchone()
            if r['kind']=='brand':return uid
            uid=r['parent_id']

    def _entity_state(self,c,uid):
        states=[]
        while uid:
            states.append(self._status(c,'entity',uid))
            uid=c.execute('SELECT parent_id FROM entities WHERE id=?',(uid,)).fetchone()[0]
        return 'deprecated' if 'deprecated' in states else 'confirmed' if states and all(s=='confirmed' for s in states) else 'candidate'

    def _candidate_signature(self,c,e):
        if e['kind']=='brand':return None
        brand=self._brand(c,e['parent_id']);b=c.execute('SELECT name FROM entities WHERE id=?',(brand,)).fetchone()
        stem=norm(e['name']);category=norm(e['category'])
        for prefix in [norm(b[0])]:
            if stem.startswith(prefix):
                tail=stem[len(prefix):].strip()
                if tail and not (prefix[-1:].isascii() and tail[:1].isascii() and tail[:1].isalnum()):stem=tail
        if category and stem.endswith(category) and stem!=category:stem=stem[:-len(category)].strip()
        if not stem or not category:return None
        model=norm(e['model'])
        if model==stem:model=''  # exact redundant model label, never fuzzy matching
        dims=[norm(e['generation']),model,norm(e['variant'])]
        parent=c.execute('SELECT * FROM entities WHERE id=?',(e['parent_id'],)).fetchone()
        parent_stem=norm(parent['name'])
        if category and parent_stem.endswith(category) and parent_stem!=category:parent_stem=parent_stem[:-len(category)].strip()
        family=parent_stem if parent['kind']=='family' and parent_stem!=stem else ''
        return [brand,category,stem,*dims,family]

    def _candidate_groups(self,c):
        result={}
        for r in c.execute("SELECT payload FROM events WHERE operation_key LIKE 'candidate-group:%' ORDER BY id"):
            p=json.loads(r[0]);result[p['group_id']]=p
        return result

    def candidate_groups(self):
        with connection(self.path) as c:return list(self._candidate_groups(c).values())

    def _group_proof(self,c,members):
        if len(set(members))<2:raise ValueError('multiple_candidates_required')
        rows=[c.execute('SELECT * FROM entities WHERE id=?',(uid,)).fetchone() for uid in members]
        if any(r is None for r in rows):raise ValueError('candidate_missing')
        if any(self._status(c,'entity',r['id']) in ('confirmed','deprecated') or self._entity_state(c,r['id'])=='deprecated' for r in rows):raise ValueError('confirmed_or_deprecated_entity_protected')
        signatures=[self._candidate_signature(c,r) for r in rows]
        if not signatures[0] or any(s!=signatures[0] for s in signatures):raise ValueError('brand_category_model_generation_or_family_conflict')
        aliases=[];common=None
        for row in rows:
            own=[dict(a) for a in c.execute('SELECT * FROM aliases WHERE entity_id=?',(row['id'],)) if self._status(c,'alias',a['id']) not in ('rejected','revoked')]
            names={a['normalized'] for a in own};common=names if common is None else common&names
            aliases.extend(dict(alias_id=a['id'],entity_id=row['id'],surface=a['surface'],evidence=a['evidence']) for a in own)
        if not common:raise ValueError('shared_alias_evidence_required')
        return signatures[0],dict(shared_aliases=sorted(common),alias_records=aliases),('family' if any(r['kind']=='family' for r in rows) else 'product')

    def register_candidate_group(self,members,*,operation_key,evidence):
        if not operation_key or not str(evidence).strip():raise ValueError('group_evidence_required')
        with connection(self.path,True) as c:
            signature,proof,level=self._group_proof(c,members)
            gid='candidate_group_'+digest(signature)
            payload=dict(kind='candidate_group',group_id=gid,action='active',members=sorted(set(members)),signature=signature,
                level=level,proof=proof,evidence=evidence,rule_version='candidate_group_v1',human_confirmed=False)
            self._event(c,'candidate-group:'+operation_key,'resolve','applied',payload)
            return payload

    def revoke_candidate_group(self,group_id,*,operation_key,evidence):
        with connection(self.path,True) as c:
            group=self._candidate_groups(c).get(group_id)
            if not group:raise ValueError('candidate_group_missing')
            self._event(c,'candidate-group:'+operation_key,'resolve','applied',dict(group,action='revoked',revocation_evidence=evidence))

    def discover_candidate_groups(self):
        with connection(self.path) as c:
            buckets={}
            for e in c.execute("SELECT * FROM entities WHERE kind!='brand'"):
                if self._status(c,'entity',e['id']) in ('confirmed','deprecated'):continue
                sig=self._candidate_signature(c,e)
                if sig:buckets.setdefault(canonical(sig),[]).append(e['id'])
            previous=self._candidate_groups(c)
        result=[]
        for signature,members in buckets.items():
            if len(members)<2:continue
            gid='candidate_group_'+digest(json.loads(signature))
            if gid in previous:continue  # revoked groups never reactivate implicitly
            try:result.append(self.register_candidate_group(members,operation_key='auto:'+digest(sorted(members)),evidence='exact structured identity + shared saved alias; AI provisional only'))
            except ValueError:continue
        return result

    def _classify_candidates(self,c,ids):
        ids=sorted(set(ids));groups=self._candidate_groups(c)
        matches=[]
        for g in groups.values():
            if g['action']!='active' or not set(ids)<=set(g['members']):continue
            try:self._group_proof(c,g['members'])
            except ValueError:continue
            matches.append(g)
        if len(matches)==1:
            g=matches[0];return dict(classification='tentative_group',candidate_ids=ids,display_group_id=g['group_id'],
                entity_id=self._common_ancestor(c,ids),assignment_level=g['level'],human_confirmed=False)
        ancestor=self._common_ancestor(c,ids)
        level=c.execute('SELECT kind FROM entities WHERE id=?',(ancestor,)).fetchone()[0] if ancestor else None
        return dict(classification='unique_candidate' if len(ids)==1 else 'partial_identity' if level in ('brand','family') else 'conflicting_candidates',
            candidate_ids=ids,display_group_id=None,entity_id=ids[0] if len(ids)==1 else ancestor,
            assignment_level=c.execute('SELECT kind FROM entities WHERE id=?',(ids[0],)).fetchone()[0] if len(ids)==1 else level,human_confirmed=False)

    def classify_mention(self,mention_id):
        with connection(self.path) as c:
            m=c.execute('SELECT * FROM mentions WHERE id=?',(mention_id,)).fetchone()
            if not m:raise ValueError('mention_missing')
            r=self._resolve_raw(c,m)
            if r['status']=='confirmed':return dict(classification='confirmed',entity_id=r['entity_id'],candidate_ids=[r['entity_id']],display_group_id=None,assignment_level=c.execute('SELECT kind FROM entities WHERE id=?',(r['entity_id'],)).fetchone()[0])
            ids=[uid for uid in r['evidence'] if isinstance(uid,str) and uid.startswith('entity_')] if isinstance(r['evidence'],dict) else []
            if not ids and r['entity_id']:ids=[r['entity_id']]
            decision=self._classify_candidates(c,ids) if ids else dict(classification='unknown',entity_id=None,candidate_ids=[],display_group_id=None,assignment_level=None)
            if r['status']=='unresolved' and decision.get('assignment_level') in ('brand','family'):
                decision['classification']='partial_identity'
            decision['resolver_reason']=r['reason']
            return decision

    def _knowledge(self,c):
        return digest([RULE_VERSION,IDENTITY_V2_VERSION,load_rules()['generation_pattern'],[r[0] for r in c.execute('SELECT id FROM entities ORDER BY id')],[r[0] for r in c.execute('SELECT id FROM aliases ORDER BY id')],
            [tuple(r) for r in c.execute("SELECT id,status,entity_id,alias_id FROM events WHERE kind IN ('entity','alias') ORDER BY id")],
            [tuple(r) for r in c.execute("SELECT id,payload_sha256 FROM events WHERE operation_key LIKE 'candidate-group:%' ORDER BY id")]])

    def _resolve(self,c,m):
        result=self._resolve_raw(c,m)
        if result['status']=='confirmed':return result
        ids=[uid for uid in result['evidence'] if isinstance(uid,str) and uid.startswith('entity_')] if isinstance(result['evidence'],dict) else []
        if not ids and result.get('entity_id') and result['status']=='candidate':ids=[result['entity_id']]
        if not ids:return result
        decision=self._classify_candidates(c,ids)
        if decision['classification']=='tentative_group':
            result=dict(result,status='candidate',reason='tentative_candidate_group',
                evidence=dict(original_evidence=result['evidence'],**decision))
        return result

    def _post_brand_reference(self,c,m,q):
        """A bounded referent proposes a brand, never a concrete product."""
        metadata=q.get('candidate_metadata',{})
        contexts=metadata.get('bounded_identity_context',[])
        formal=metadata.get('formal_identity_scope')
        text=m.get('source_text','') if isinstance(m,dict) else m['source_text']
        pointer=r'他家|她家|它家|这家|这个牌子|这个品牌|这款|这块|这盘|这支|这瓶|这个|这腮红|它|该产品'
        if not contexts or q['brand_id'] or q['family_id'] or not re.search(pointer,text):return None
        # A named target such as NARS大白饼 is not a pronoun, even if the
        # surrounding multi-product comment also contains a pronoun.
        surface=norm(m['surface'])
        categories={norm(r[0]) for r in c.execute('SELECT category FROM entities WHERE category IS NOT NULL')}
        if not re.search(pointer,surface) and surface not in categories:return None
        names=[]
        for e in c.execute("SELECT * FROM entities WHERE kind='brand'"):
            if self._entity_state(c,e['id'])!='deprecated' and not (formal and generic_identity_surface(e['name'])):
                names.append((e['name'],e['id']))
        for a in c.execute('SELECT * FROM aliases'):
            status=self._status(c,'alias',a['id'])
            if status in ('rejected','revoked') or (formal and (status!='confirmed' or generic_identity_surface(a['surface'])
                    or a['category_scope'] not in (None,formal))):continue
            e=c.execute('SELECT * FROM entities WHERE id=?',(a['entity_id'],)).fetchone()
            if e['kind']=='brand' and self._entity_state(c,e['id'])!='deprecated':names.append((a['surface'],e['id']))
        def hits(value):return {uid for name,uid in names if name_in_text(name,value)}
        own=hits(text)
        parent=[x for x in contexts if x.get('role')=='ancestor']
        post=[x for x in contexts if x.get('role') in ('title','body')]
        # Explicit own/ancestor references outrank post context, but ambiguous
        # ancestors never fall through to the title. Siblings/tags are excluded.
        tier=([dict(source_id=m['source_id'],role='own',text=text)] if own else
              [x for x in parent if hits(x['text'])] or ([] if formal else post))
        ids=set().union(*(hits(x['text']) for x in tier)) if tier else set()
        if len(ids)!=1:return None
        uid=next(iter(ids))
        # Product aliases in this comment can name competing brands (e.g. DW).
        for a in c.execute('SELECT * FROM aliases'):
            if self._status(c,'alias',a['id'])!='confirmed':continue
            if norm(a['surface']) not in categories and self._brand(c,a['entity_id'])!=uid and name_in_text(a['surface'],text):return None
        proof=[dict(source_id=x['source_id'],role=x['role'],basis='explicit_brand_in_bounded_context') for x in tier if uid in hits(x['text'])]
        return dict(status='candidate',entity_id=uid,reason='bounded_post_brand_context',evidence={uid:proof})

    def _resolve_raw(self,c,m):
        q=json.loads(m['constraints_json']);surface=norm(m['surface']);full_surface=surface;gen=q['generation']
        metadata=q.get('candidate_metadata',{})
        formal=metadata.get('formal_identity_scope')
        grounded=metadata.get('formal_grounded_candidate')
        inherited=self._post_brand_reference(c,m,q)
        if inherited:return inherited
        if formal and generic_identity_surface(full_surface):
            return dict(status='unresolved',entity_id=None,reason='generic_reference_needs_anchored_identity',evidence=[])
        if q.get('candidate_metadata',{}).get('category_origin')=='post_topic_only':q['category']=None
        if formal:q['category']=formal
        # Reuse v2 generation vocabulary, never treat purchase count as a generation.
        match=self._generation_suffix(surface)
        if match and not gen and q['model'] and norm(q['model'])==norm(match.group()):match=None
        if match and surface[:match.start()].strip():
            if gen and norm(gen)!=norm(match.group()):return dict(status='unresolved',entity_id=q['family_id'] or q['brand_id'],reason='generation_conflict',evidence=[])
            gen=match.group();surface=surface[:match.start()].strip()
        if re.search(r'和|与|/|\bvs\b',full_surface):return dict(status='unresolved',entity_id=None,reason='composite_mention_requires_individual_targets',evidence=[])
        # A category word is not a globally identifying alias. The existence of
        # just one saved candidate must never supply a missing brand/family.
        categories={norm(r[0]) for r in c.execute("SELECT category FROM entities WHERE category IS NOT NULL UNION SELECT category_scope FROM aliases WHERE category_scope IS NOT NULL")}
        if q.get('category'):categories.add(norm(q['category']))
        if full_surface in categories and not q['family_id']:
            known=q['brand_id']
            return dict(status='confirmed' if known and self._entity_state(c,known)=='confirmed' else 'unresolved',
                        entity_id=known,reason='generic_category_requires_identity_context',evidence=[])
        aliases=[]
        for a in c.execute('SELECT * FROM aliases ORDER BY id'):
            entity=c.execute('SELECT * FROM entities WHERE id=?',(a['entity_id'],)).fetchone()
            category=a['category_scope'] or entity['category']
            if a['normalized'] in (surface,full_surface) or (category and a['normalized']+norm(category) in (surface,full_surface)):aliases.append(dict(a))
        # Confirmed canonical names use this same resolver, not a second matcher.
        for entity in c.execute('SELECT * FROM entities'):
            if self._entity_state(c,entity['id'])=='confirmed' and norm(entity['name']) in (surface,full_surface):
                parent=c.execute('SELECT name,kind FROM entities WHERE id=?',(entity['parent_id'],)).fetchone() if entity['parent_id'] else None
                if entity['kind']=='product' and parent and parent['kind']=='family' and norm(parent['name'])==norm(entity['name']) and not any((gen,q['model'],q['variant'])):continue
                aliases.append(dict(id='canonical:'+entity['id'],entity_id=entity['id'],category_scope=entity['category'],rule_version=RULE_VERSION,evidence=entity['evidence'],canonical=True))
        hits={};candidates={};confirmed_candidates={};reasons=[];ambiguous_specific={}
        context_evidence={}
        # Attribute-only references may use explicit frozen post/ancestor names.
        # Siblings are not accepted by the adapter and never supply Claim text.
        if not any(self._status(c,'alias',a['id'])=='confirmed' for a in aliases) and gen and full_surface==norm(gen):
            contexts=q.get('candidate_metadata',{}).get('bounded_identity_context',[])
            for a in c.execute("SELECT a.* FROM aliases a JOIN entities e ON e.id=a.entity_id WHERE e.kind='family'"):
                if self._status(c,'alias',a['id'])!='confirmed':continue
                refs=[dict(source_id=ctx['source_id'],role=ctx['role'],basis='confirmed_alias_in_bounded_context')
                      for ctx in contexts if ctx.get('role') in ('title','body','tag','ancestor') and
                      re.search(r'(?<![a-z0-9])'+re.escape(a['normalized'])+r'(?![a-z0-9])',norm(ctx['text']))]
                if refs:aliases.append(dict(a));context_evidence[a['id']]=refs
        for a in aliases:
            status='confirmed' if a.get('canonical') else self._status(c,'alias',a['id'])
            if status in ('rejected','revoked'):continue
            entity=c.execute('SELECT * FROM entities WHERE id=?',(a['entity_id'],)).fetchone()
            if self._entity_state(c,entity['id'])=='deprecated':continue
            if q['brand_id'] and self._brand(c,entity['id'])!=q['brand_id']:reasons.append('brand_conflict');continue
            cat=a['category_scope'] or entity['category']
            if q['category'] and cat and q['category']!=cat:reasons.append('category_conflict');continue
            if (formal and status=='candidate' and entity['id']!=grounded
                    and not (entity['kind']=='brand' and norm(entity['name'])==full_surface)
                    and not candidate_from_namespace(a['evidence'],m['namespace'])):
                reasons.append('unreviewed_alias_outside_source');continue
            if q['family_id'] and entity['id']!=q['family_id'] and entity['parent_id']!=q['family_id']:reasons.append('family_conflict');continue
            target=entity
            dims=dict(generation=gen,model=q['model'],variant=q['variant'])
            if any(dims.values()) and entity['kind']=='family':
                children=[r for r in c.execute("SELECT * FROM entities WHERE parent_id=? AND kind='product'",(entity['id'],)) if all(not value or norm(r[k])==norm(value) for k,value in dims.items()) and self._entity_state(c,r['id'])!='deprecated']
                if len(children)!=1:
                    if len(children)>1:ambiguous_specific.update({r['id']:dict(alias_id=a['id'],rule_version=a['rule_version']) for r in children})
                    reasons.append('specific_identity_ambiguous' if children else 'specific_identity_missing');continue
                target=children[0]
            elif any(value and norm(target[k])!=norm(value) for k,value in dims.items()):reasons.append('generation_or_variant_conflict');continue
            if q['category'] and target['category'] and q['category']!=target['category']:reasons.append('category_conflict');continue
            bucket=hits if status=='confirmed' and self._entity_state(c,target['id'])=='confirmed' else confirmed_candidates if status=='confirmed' else candidates
            proof=dict(alias_id=a['id'],rule_version=a['rule_version'],evidence=a['evidence'])
            if a['id'] in context_evidence:proof['identity_context']=context_evidence[a['id']]
            bucket.setdefault(target['id'],[]).append(proof)
        if ambiguous_specific:return dict(status='ambiguous',entity_id=q['family_id'] or q['brand_id'] or self._common_ancestor(c,ambiguous_specific),reason='specific_identity_ambiguous',evidence=ambiguous_specific)
        if len(set(hits)|set(confirmed_candidates))>1:return dict(status='ambiguous',entity_id=q['family_id'] or q['brand_id'] or self._common_ancestor(c,dict(hits,**confirmed_candidates)),reason='multiple_confirmed_targets',evidence=dict(hits,**confirmed_candidates))
        if len(hits)==1:
            uid=next(iter(hits));return dict(status='confirmed',entity_id=uid,reason='confirmed_scoped_alias',evidence=hits[uid])
        candidates=confirmed_candidates or candidates
        if candidates:
            return dict(status='candidate' if len(candidates)==1 else 'ambiguous',entity_id=next(iter(candidates)) if len(candidates)==1 else q['family_id'] or q['brand_id'] or self._common_ancestor(c,candidates),reason='unconfirmed_knowledge',evidence=candidates)
        # Canonical-name retrieval only proposes candidates; it never certifies a
        # real product and never uses similarity to merge names or generations.
        exact={}
        if not aliases:
            for entity in c.execute('SELECT * FROM entities'):
                if norm(entity['name'])!=full_surface or self._entity_state(c,entity['id'])=='deprecated':continue
                if entity['id'] in (q['brand_id'],q['family_id']):continue
                if q['brand_id'] and self._brand(c,entity['id'])!=q['brand_id']:continue
                if q['family_id'] and entity['id']!=q['family_id'] and entity['parent_id']!=q['family_id']:continue
                if q['category'] and entity['category'] and q['category']!=entity['category']:continue
                if formal and entity['kind']!='brand' and entity['id']!=grounded and not candidate_from_namespace(entity['evidence'],m['namespace']):continue
                if any(value and norm(entity[k])!=norm(value) for k,value in dict(generation=gen,model=q['model'],variant=q['variant']).items()):continue
                exact[entity['id']]=dict(evidence=entity['evidence'],basis='exact_canonical_name_only')
        if exact:return dict(status='candidate' if len(exact)==1 else 'ambiguous',entity_id=next(iter(exact)) if len(exact)==1 else q['family_id'] or q['brand_id'] or self._common_ancestor(c,exact),reason='canonical_name_needs_alias_confirmation',evidence=exact)
        known=q['family_id'] or q['brand_id']
        if known:
            known_entity=c.execute('SELECT * FROM entities WHERE id=?',(known,)).fetchone()
            if q['category'] and known_entity['category'] and q['category']!=known_entity['category']:reasons.append('category_conflict')
            if self._entity_state(c,known)=='deprecated':reasons.append('known_identity_deprecated')
        return dict(status='unresolved' if reasons or gen else ('confirmed' if known and self._entity_state(c,known)=='confirmed' else 'unresolved'),entity_id=known,reason=','.join(sorted(set(reasons))) or ('known_family_generation_unknown' if q['family_id'] else 'known_brand_family_unknown' if q['brand_id'] else 'no_alias_match'),evidence=[])

    def _current(self,c,mid):
        row=c.execute('SELECT * FROM resolutions WHERE mention_id=? ORDER BY id DESC LIMIT 1',(mid,)).fetchone()
        return dict(row) if row else None

    def _generation_suffix(self,surface):
        match=re.search('('+load_rules()['generation_pattern']+')$',surface)
        # v2 vocabulary also includes finish/skin-type variants. Phase 1 does
        # not reinterpret those as generations; supply explicit variant fields.
        return match if match and (match.group().endswith('代') or re.fullmatch('[1-9]\\.0',match.group())) else None

    def _common_ancestor(self,c,entity_ids):
        paths=[]
        for uid in entity_ids:
            path=[]
            while uid:
                path.append(uid)
                uid=c.execute('SELECT parent_id FROM entities WHERE id=?',(uid,)).fetchone()[0]
            paths.append(path)
        return next((uid for uid in paths[0] if all(uid in path for path in paths)),None) if paths else None

    def _append(self,c,mid,result,event,knowledge):
        previous=self._current(c,mid)
        c.execute('INSERT INTO resolutions(mention_id,entity_id,status,reason,knowledge_hash,evidence,event_id,supersedes) VALUES(?,?,?,?,?,?,?,?)',
            (mid,result['entity_id'],result['status'],result['reason'],knowledge,canonical(result['evidence']),event,previous['id'] if previous else None))

    def resolve_mention(self,mention_id):
        with connection(self.path,True) as c:
            return self._record_resolution(c,mention_id)

    def _record_resolution(self,c,mention_id):
        m=c.execute('SELECT * FROM mentions WHERE id=?',(mention_id,)).fetchone()
        if not m:raise ValueError('mention_missing')
        result=self._resolve(c,m);knowledge=self._knowledge(c);current=self._current(c,mention_id)
        if current and current['knowledge_hash']==knowledge:return current
        event,new=self._event(c,'resolve:'+mention_id+':'+knowledge,'resolve','applied',result)
        if new:self._append(c,mention_id,result,event,knowledge)
        return self._current(c,mention_id)

    def get_resolution(self,mention_id):
        with connection(self.path) as c:return self._current(c,mention_id)

    def preview_name(self,surface,*,brand_id=None,family_id=None,category=None,model=None,generation=None,variant=None):
        """Read-only knowledge query; callers separately validate source evidence."""
        constraints=dict(brand_id=brand_id,family_id=family_id,category=category,model=model,generation=generation,variant=variant)
        with connection(self.path) as c:
            return self._resolve(c,dict(surface=surface,constraints_json=canonical(constraints)))

    def get_unresolved_mentions(self):
        with connection(self.path) as c:return [dict(m,resolution=self._current(c,m['id'])) for m in map(dict,c.execute('SELECT * FROM mentions')) if not self._current(c,m['id']) or self._current(c,m['id'])['status']!='confirmed']

    def get_product_mentions(self,*,entity_id=None):
        """Mentions are queried independently of targets and Claim existence."""
        with connection(self.path) as c:
            rows=[dict(m,resolution=self._current(c,m['id'])) for m in map(dict,c.execute('SELECT * FROM mentions'))]
            return [m for m in rows if entity_id is None or (m['resolution'] and m['resolution']['entity_id']==entity_id)]

    def preview_source_mentions(self,namespace,sources,*,alias_ids):
        """Find missing literal occurrences in registered frozen sources only.

        This is confirmed-knowledge lookup, not model extraction or a Claim
        generator. Overlapping spellings prefer the longest actual source span.
        Ambiguous targets are preserved for the existing Resolver to decide.
        """
        self._namespace(namespace)
        if self.mode!='experiment':raise ValueError('frozen_source_scan_requires_experiment')
        with connection(self.path) as c:
            aliases=[dict(a) for a in c.execute('SELECT * FROM aliases') if a['id'] in alias_ids and self._status(c,'alias',a['id'])=='confirmed' and self._entity_state(c,a['entity_id'])!='deprecated']
            existing={(m['source_id'],name_normalize(m['surface'])) for m in c.execute('SELECT * FROM mentions WHERE namespace=?',(namespace,))}
            rows=[]
            for source in sources:
                if source['source_type'] not in ('comment','reply'):continue
                sid=source['source_id'];text=source['text']
                frozen=c.execute('SELECT text_sha256 FROM experiment_sources WHERE namespace=? AND source_id=?',(namespace,sid)).fetchone()
                import hashlib
                if not frozen or frozen[0]!=hashlib.sha256(text.encode()).hexdigest():raise ValueError('unregistered_or_changed_frozen_source')
                matches=[];folded=name_normalize(text)
                for alias in aliases:
                    needle=name_normalize(alias['surface']);start=0
                    while needle and (position:=folded.find(needle,start))>=0:
                        end=position+len(needle);start=end
                        if needle[0].isascii() and needle[0].isalnum() and position and folded[position-1].isascii() and folded[position-1].isalnum():continue
                        if needle[-1].isascii() and needle[-1].isalnum() and end<len(text) and folded[end].isascii() and folded[end].isalnum():continue
                        matches.append((position,end,alias['id']))
                spans=[]
                for start,end,aid in sorted(matches,key=lambda x:(-(x[1]-x[0]),x[0],x[2])):
                    exact=next((s for s in spans if s['start']==start and s['end']==end),None)
                    if exact:exact['alias_ids'].append(aid);continue
                    if any(start<s['end'] and end>s['start'] for s in spans):continue
                    spans.append(dict(start=start,end=end,alias_ids=[aid]))
                seen=set()
                for span in sorted(spans,key=lambda s:s['start']):
                    surface=text[span['start']:span['end']];key=name_normalize(surface)
                    if key in seen or (sid,key) in existing:continue
                    seen.add(key)
                    ref='confirmed-source:'+digest([namespace,sid,frozen[0],key])
                    rows.append(dict(origin_ref=ref,source_id=sid,surface=surface,source_text=text,text_sha256=frozen[0],span=span))
            return dict(namespace=namespace,knowledge_hash=self._knowledge(c),rows=rows)

    def apply_source_mentions(self,preview,*,confirmation):
        with connection(self.path) as c:
            if self._knowledge(c)!=preview['knowledge_hash']:raise ValueError('knowledge_changed_preview_again')
        mids=[]
        for row in preview['rows']:
            with connection(self.path) as c:
                frozen=c.execute('SELECT text_sha256 FROM experiment_sources WHERE namespace=? AND source_id=?',(preview['namespace'],row['source_id'])).fetchone()
                import hashlib
                if not frozen or frozen[0]!=row['text_sha256'] or hashlib.sha256(row['source_text'].encode()).hexdigest()!=frozen[0]:raise ValueError('frozen_source_changed')
            mids.append(self.import_mention(preview['namespace'],row['origin_ref'],row['source_id'],row['surface'],row['source_text'],
                candidate_metadata=dict(origin='confirmed_alias_backfill',confirmation=confirmation,source_span=row['span'],text_sha256=row['text_sha256'])))
        return mids

    def import_catalog(self,source):
        """Reuse immutable entity/alias IDs from an isolated KB, never its data."""
        with connection(source) as previous:
            entities=[tuple(r) for r in previous.execute('SELECT * FROM entities ORDER BY rowid')]
            aliases=[tuple(r) for r in previous.execute('SELECT * FROM aliases ORDER BY rowid')]
        with connection(self.path,True) as c:
            for table,rows in [('entities',entities),('aliases',aliases)]:
                for row in rows:
                    old=c.execute('SELECT * FROM '+table+' WHERE id=?',(row[0],)).fetchone()
                    if old and tuple(old)!=row:raise ValueError('catalog_id_conflict')
                    if not old:c.execute('INSERT INTO '+table+' VALUES('+','.join('?' for _ in row)+')',row)

    def preview_rematch(self,*,operation_key,alias_id=None):
        with connection(self.path,True) as c:
            old=c.execute('SELECT plan_json FROM plans WHERE operation_key=?',(operation_key,)).fetchone()
            if old:
                plan=json.loads(old[0])
                if plan['alias_id']!=alias_id:raise ValueError('operation_key_payload_conflict')
                return plan
            alias=c.execute('SELECT * FROM aliases WHERE id=?',(alias_id,)).fetchone() if alias_id else None
            if alias_id and not alias:raise ValueError('alias_missing')
            changes=[]
            for m in c.execute('SELECT * FROM mentions ORDER BY id'):
                # Exact local alias lookup; include matches with a generation suffix.
                surface=norm(m['surface']);match=self._generation_suffix(surface)
                base=surface[:match.start()].strip() if match else surface
                if alias and alias['normalized'] not in (surface,base):continue
                before=self._current(c,m['id']);after=self._resolve(c,m)
                if before and (before['entity_id'],before['status'],before['reason'],json.loads(before['evidence']))==(after['entity_id'],after['status'],after['reason'],after['evidence']):continue
                changes.append(dict(mention_id=m['id'],before=before,after=after,source_id=m['source_id'],namespace=m['namespace']))
            plan=dict(id='rematch_'+uuid.uuid4().hex,knowledge_hash=self._knowledge(c),alias_id=alias_id,changes=changes)
            c.execute('INSERT INTO plans VALUES(?,?,?,?)',(plan['id'],operation_key,plan['knowledge_hash'],canonical(plan)));return plan

    def apply_rematch(self,plan_id):
        with connection(self.path,True) as c:
            row=c.execute('SELECT plan_json FROM plans WHERE id=?',(plan_id,)).fetchone()
            if not row:raise ValueError('plan_missing')
            plan=json.loads(row[0])
            old=c.execute("SELECT status FROM events WHERE plan_id=? AND kind='rematch' ORDER BY id DESC LIMIT 1",(plan_id,)).fetchone()
            if old:return old[0]
            if self._knowledge(c)!=plan['knowledge_hash']:raise ValueError('knowledge_changed_preview_again')
            for change in plan['changes']:
                current=self._current(c,change['mention_id'])
                if (current['id'] if current else None)!=(change['before']['id'] if change['before'] else None):raise ValueError('association_changed_preview_again')
            event,_=self._event(c,'apply:'+plan_id,'rematch','applied',plan,plan_id=plan_id)
            for change in plan['changes']:self._append(c,change['mention_id'],change['after'],event,plan['knowledge_hash'])
            return 'applied'

    def revert_rematch(self,plan_id):
        with connection(self.path,True) as c:
            row=c.execute("SELECT * FROM events WHERE plan_id=? AND kind='rematch' ORDER BY id DESC LIMIT 1",(plan_id,)).fetchone()
            if not row:raise ValueError('rematch_not_applied')
            if row['status']=='reverted':return 'reverted'
            plan=json.loads(c.execute('SELECT plan_json FROM plans WHERE id=?',(plan_id,)).fetchone()[0])
            for change in plan['changes']:
                if self._effective_event(c,self._current(c,change['mention_id']))!=row['id']:raise ValueError('newer_association_exists_revert_in_reverse_order')
            event,_=self._event(c,'revert:'+plan_id,'rematch','reverted',dict(reverts_event=row['id']),plan_id=plan_id)
            for change in plan['changes']:
                before=change['before'];result=dict(status=before['status'],entity_id=before['entity_id'],reason=before['reason'],evidence=json.loads(before['evidence'])) if before else dict(status='unresolved',entity_id=None,reason='reverted_to_unassigned',evidence=[])
                self._append(c,change['mention_id'],result,event,self._knowledge(c))
            return 'reverted'

    def _effective_event(self,c,resolution):
        """Walk undone events without editing the historical resolution chain."""
        while resolution:
            event=c.execute('SELECT * FROM events WHERE id=?',(resolution['event_id'],)).fetchone()
            if event['kind']!='rematch' or event['status']!='reverted':return event['id']
            reverted=json.loads(event['payload'])['reverts_event']
            applied=c.execute('SELECT supersedes FROM resolutions WHERE event_id=? AND mention_id=?',(reverted,resolution['mention_id'])).fetchone()
            resolution=c.execute('SELECT * FROM resolutions WHERE id=?',(applied[0],)).fetchone() if applied else None
        return None

    def claim_groups(self,*,ancestor_id=None):
        with connection(self.path) as c:
            groups={};claims=set()
            for t in c.execute('SELECT * FROM targets'):
                r=self._current(c,t['mention_id'])
                if not r:continue
                uid=r['entity_id'];e=c.execute('SELECT * FROM entities WHERE id=?',(uid,)).fetchone() if uid else None
                if ancestor_id:
                    node=uid
                    while node and node!=ancestor_id:node=c.execute('SELECT parent_id FROM entities WHERE id=?',(node,)).fetchone()[0]
                    if node!=ancestor_id:continue
                m=c.execute('SELECT constraints_json FROM mentions WHERE id=?',(t['mention_id'],)).fetchone();category=(e['category'] if e else None) or json.loads(m[0])['category']
                bucket='unresolved' if r['status']!='confirmed' else 'unknown_family' if e['kind']=='brand' else 'unknown_generation' if e['kind']=='family' else 'specific'
                key=canonical([uid,category,bucket]);groups.setdefault(key,set()).add(t['claim_id']);claims.add(t['claim_id'])
            return dict(groups={k:sorted(v) for k,v in groups.items()},distinct_claim_count=len(claims))
