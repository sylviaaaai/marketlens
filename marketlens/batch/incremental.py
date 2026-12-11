"""Disposable snapshot caches. Raw extraction and KB remain the authority."""
import json
from collections import defaultdict
from pathlib import Path
from .store import read,dump
from experiments.product_identity_kb.storage import connection,digest
from experiments.product_identity_kb.v03_adapter import file_sha,namespace


class IncrementalSnapshot:
    VERSION='snapshot-cache-v3'

    def __init__(self,folder,kb,cfg,enabled=True):
        self.folder=folder/'snapshot_cache';self.kb=kb;self.cfg=cfg;self.enabled=enabled
        self.code_sha=file_sha(Path(__file__))
        self.metrics=dict(reused_inputs=0,rebuilt_inputs=0,reused_resolutions=0,rebuilt_resolutions=0,
                          reused_classifications=0,rebuilt_classifications=0,seeded_resolutions=0)
        self.memo={};self.refresh()

    def refresh(self):
        with connection(self.kb.path) as c:
            self.entities={r['id']:dict(r) for r in c.execute('SELECT * FROM entities')}
            self.mentions={r['id']:dict(r) for r in c.execute('SELECT * FROM mentions')}
            self.saved_resolutions={r['mention_id']:dict(r) for r in c.execute('SELECT * FROM resolutions ORDER BY id')}
            self.knowledge=self.kb._knowledge(c)
            aliases=[dict(r) for r in c.execute('SELECT * FROM aliases')]
            events=[dict(r) for r in c.execute("SELECT * FROM events WHERE kind IN ('entity','alias','rematch') OR operation_key LIKE 'candidate-group:%' ORDER BY id")]
            self.bindings=defaultdict(list)
            for table in ('mentions','experiment_records','experiment_sources','experiment_targets'):
                for r in c.execute('SELECT * FROM '+table):
                    r=dict(r);self.bindings[r['namespace']].append([table,r])
        def brand(uid):
            seen=set()
            while uid in self.entities and uid not in seen:
                seen.add(uid);e=self.entities[uid]
                if not e['parent_id']:return uid
                uid=e['parent_id']
            return None
        parts=defaultdict(list)
        for uid,e in self.entities.items():parts[brand(uid)].append(['entity',e])
        alias_brands={}
        for a in aliases:
            owners={brand(a['entity_id']),a.get('brand_scope')}-{None}
            alias_brands[a['id']]=owners
            for b in owners:parts[b].append(['alias',a])
        for e in events:
            if e['kind']=='entity':owners={brand(e['entity_id'])}
            elif e['kind']=='alias':owners=alias_brands.get(e['alias_id'],{None})
            else:
                payload=json.loads(e['payload'])
                owners={brand(uid) for uid in payload.get('members',[])} or {None}
            for b in owners:parts[b].append(['event',e])
        # Include resolver source/rules: a code change can never reuse old decisions.
        from pathlib import Path
        from experiments.product_identity_kb import service
        from marketlens.annotation.ai.entity_resolution import load_rules
        rules=digest([file_sha(Path(service.__file__)),load_rules(),self.VERSION,self.code_sha])
        self.global_key=digest([rules,sorted(parts.items(),key=lambda row:str(row[0]))])
        self.brand_keys={b:digest([rules,rows,parts.get(None,[])]) for b,rows in parts.items()}
        from marketlens.annotation.ai.entity_resolution import norm
        self.names=[(norm(e['name']),brand(uid),None,False) for uid,e in self.entities.items()]
        self.names += [(a['normalized'],brand(a['entity_id']),a['category_scope'] or self.entities[a['entity_id']]['category'],True) for a in aliases]
        self.roots={uid:brand(uid) for uid in self.entities}
        self.empty_key=digest([rules,parts.get(None,[])])
        self.memo={}

    def input(self,job,load,adapt):
        path=self.folder/'inputs'/(digest(job['post_id'])+'.json')
        key=digest([self.VERSION,self.code_sha,file_sha(job['result']),self.cfg])
        cached=self.cached(path)
        if cached and cached['key']==key and cached['bindings']==digest(sorted(self.bindings[cached['namespace']],key=digest)):
            self.metrics['reused_inputs']+=1
            for field,entries in cached.get('tuple_maps',{}).items():cached['item'][field]={tuple(k):v for k,v in entries}
            return cached['item'],cached['adapted']
        item=load();a=adapt(item);ns=namespace(item)
        # The adapter may have created bindings, so read this namespace after it.
        with connection(self.kb.path) as c:
            rows=[]
            for table in ('mentions','experiment_records','experiment_sources','experiment_targets'):
                rows.extend([table,dict(r)] for r in c.execute('SELECT * FROM '+table+' WHERE namespace=?',(ns,)))
        if self.enabled:
            tuple_maps={k:[[list(key),value] for key,value in item[k].items()] for k in
                        ('_locations','_batch_checks','_correction_locations') if k in item}
            packed={k:v for k,v in item.items() if k not in tuple_maps}
            dump(path,dict(key=key,namespace=ns,bindings=digest(sorted(rows,key=digest)),item=packed,tuple_maps=tuple_maps,adapted=a))
        self.metrics['rebuilt_inputs']+=1
        return item,a

    def decision(self,mid,kind,compute):
        m=self.mentions[mid];q=json.loads(m['constraints_json'])
        # This is an OVER-inclusive dependency index, never an identity matcher.
        # Re-scan names each snapshot so a NEW alias in a different brand also
        # invalidates old ambiguous/unknown mentions. Resolver still decides.
        from marketlens.annotation.ai.entity_resolution import norm
        surface=norm(m['surface']);alternatives={surface}
        suffix=self.kb._generation_suffix(surface)
        if suffix and suffix.start():alternatives.add(surface[:suffix.start()].strip())
        generation_only=(suffix and suffix.start()==0) or (q.get('generation') and surface==norm(q['generation']))
        contexts=[norm(x.get('text','')) for x in q.get('candidate_metadata',{}).get('bounded_identity_context',[])] if generation_only else []
        owners={self.roots.get(q.get(k)) for k in ('brand_id','family_id')}-{None}
        owners.update(b for name,b,category,is_alias in self.names if name and
            (name in alternatives or (is_alias and category and name+norm(category) in alternatives)
             or (is_alias and any(name in text for text in contexts))))
        knowledge=digest([self.empty_key,[(b,self.brand_keys.get(b,self.global_key)) for b in sorted(owners,key=str)]])
        key=digest([self.VERSION,m,knowledge,kind])
        path=self.folder/kind/(mid+'.json')
        old=self.cached(path)
        if old and old['key']==key:
            self.metrics['reused_'+kind]+=1;return old['value']
        saved=self.saved_resolutions.get(mid) if kind=='resolutions' else None
        if self.enabled and saved and saved['knowledge_hash']==self.knowledge:self.metrics['seeded_resolutions']+=1
        result=saved if self.enabled and saved and saved['knowledge_hash']==self.knowledge else compute(mid)
        if self.enabled:dump(path,dict(key=key,value=result))
        self.metrics['rebuilt_'+kind]+=1
        return result

    def cached(self,path):
        if not self.enabled or not path.is_file():return None
        try:return read(path)
        except (OSError,ValueError):return None
