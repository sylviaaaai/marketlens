"""Pure Phase 2B candidate validation. Never writes human data or calls a model.

The five-array model response is retained verbatim. Structural validity does
not establish semantic accuracy or Gold. AI Insights applies its own explicitly
unverified aggregation policy; trusted_counts here remain human-trust gates.
"""
from collections import Counter,defaultdict
from copy import deepcopy

from ..storage import canonical

ARRAYS=('products','post_opinions','comments','comparisons','switches')
VALIDATOR_VERSION='phase2b_candidates_v1'
SENTIMENTS=('positive','negative','neutral','uncertain')
RELATIONS=('more','less','better','worse','similar','different')
LINKAGES=('direct','context','unresolved')


def text(value):return type(value) is str and bool(value.strip())
def optional_text(value):return value is None or text(value)


def matching_offsets(original,fragment):
    if not isinstance(original,str) or not text(fragment):return []
    result=[];start=0
    while (start:=original.find(fragment,start))>=0:
        result.append(start);start+=1
    return result


def source_index(original):
    """Source type is part of identity even when title and body share post_id."""
    if type(original) is not dict or set(original)!={'post','comments'}:raise ValueError('input_shape_invalid')
    post=original['post'];comments=original['comments']
    if type(post) is not dict or set(post)!={'id','title','body'} or not text(post['id']):raise ValueError('input_post_invalid')
    if not all(post[k] is None or isinstance(post[k],str) for k in ('title','body')):raise ValueError('input_post_invalid')
    if type(comments) is not list:raise ValueError('input_comments_invalid')
    sources={('title',post['id']):post['title'],('body',post['id']):post['body']};ids=set();parents={}
    for c in comments:
        if (type(c) is not dict or set(c)!={'id','parent_id','text'} or not text(c['id']) or
            c['id'] in ids or not optional_text(c['parent_id']) or not isinstance(c['text'],str)):
            raise ValueError('input_comment_invalid')
        ids.add(c['id']);parents[c['id']]=c['parent_id'];sources[('comment',c['id'])]=c['text']
    for cid,parent in parents.items():
        if parent is not None and parent not in ids:raise ValueError('input_parent_invalid')
        seen={cid}
        while parent is not None:
            if parent in seen:raise ValueError('input_parent_cycle')
            seen.add(parent);parent=parents[parent]
    return sources,ids


def validate_extraction(output,original):
    sources,expected=source_index(original)
    issues=[];candidates=[];by_path={};product_rows=defaultdict(list)
    def issue(path,code,severity='invalid'):
        if not any(i['path']==path and i['code']==code for i in issues):
            issues.append(dict(path=path,code=code,severity=severity))
    def add(path,kind,raw,record=None,parents=()):
        candidate=dict(path=path,kind=kind,raw_record=deepcopy(raw),record=deepcopy(raw if record is None else record),
                       parent_paths=list(parents),matching_starts=[],semantic_review_required=True,
                       eligible_for_statistics=False)
        candidates.append(candidate);by_path[path]=candidate
        return candidate
    def shape(value,required,optional=''):
        required=set(required.split())
        return type(value) is dict and required<=set(value)<=required|set(optional.split())
    def fields(value,required,path,optional=''):
        if not shape(value,required,optional):issue(path,'record_fields_invalid');return False
        return True
    def quote(row,path,field='evidence',allowed=('title','body','comment')):
        kind=row.get('source_type');sid=row.get('source_id')
        if kind not in allowed or not text(sid):issue(path,'source_reference_invalid');return None
        original_text=sources.get((kind,sid))
        starts=matching_offsets(original_text,row.get(field))
        if not starts:
            issue(path,'source_or_'+field+'_invalid')
            # Diagnostic hints only: retain the declared source unchanged.
            by_path[path]['other_matching_sources']=[dict(source_type=t,source_id=i)
                for (t,i),value in sources.items() if (t,i)!=(kind,sid) and matching_offsets(value,row.get(field))]
        by_path[path]['matching_starts']=starts
        return original_text
    def phrase(value,original_text,path,field):
        if not optional_text(value):issue(path,'product_mention_invalid')
        elif value is not None and (not isinstance(original_text,str) or value not in original_text):
            issue(path,field+'_outside_source')

    if type(output) is not dict or set(output)!=set(ARRAYS):issue('$','output_fields_invalid')
    root=output if isinstance(output,dict) else {}
    arrays={}
    for kind in ARRAYS:
        if type(root.get(kind)) is not list:issue('$','output_collection_invalid');arrays[kind]=[]
        else:arrays[kind]=root[kind]
    for i,p in enumerate(arrays['products']):
        path=f'products[{i}]';add(path,'products',p)
        if not fields(p,'product_id brand product_name version identity_level mention source_type source_id',path):continue
        pid=p['product_id']
        if not text(pid):issue(path,'product_id_invalid')
        else:product_rows[pid].append(path)
        quote(p,path,'mention')
        brand,name,version=(p[k] for k in ('brand','product_name','version'))
        level=p['identity_level']
        valid=all(optional_text(v) for v in (brand,name,version)) and (
            level=='specific' and text(name) or level=='series_only' and text(name) and version is None or
            level=='brand_only' and text(brand) and name is None and version is None or
            level=='unknown' and all(v is None for v in (brand,name,version)))
        if not valid:issue(path,'identity_level_fields_invalid')
    for paths in product_rows.values():
        if len(paths)>1:
            for path in paths:issue(path,'product_id_invalid')
    def invalid(path):return any(i['severity']=='invalid' and i['path'] in (path,'$') for i in issues)
    def reference(pid,path,required=False):
        if pid is None:
            if required:issue(path,'product_reference_invalid')
        elif not text(pid) or pid not in product_rows:issue(path,'product_reference_invalid')
        elif len(product_rows[pid])!=1:issue(path,'product_reference_ambiguous')
        elif invalid(product_rows[pid][0]):issue(path,'product_reference_to_invalid_entity')

    def opinion(row,path,raw=None,parents=(),post=False):
        add(path,'opinions',row if raw is None else raw,row,parents)
        required='product_id product_mention aspect sentiment opinion_type evidence source_type source_id'
        if not fields(row,required,path,'linkage linkage_basis'):return
        original_text=quote(row,path)
        if post and row['source_type'] not in ('title','body'):issue(path,'post_opinion_source_type_invalid')
        reference(row['product_id'],path)
        phrase(row['product_mention'],original_text,path,'product_mention')
        if not text(row['aspect']):issue(path,'aspect_invalid')
        if row['sentiment'] not in SENTIMENTS:issue(path,'sentiment_invalid')
        if row['opinion_type']!='explicit':issue(path,'non_explicit_opinion')
        linkage=row.get('linkage')
        if post and 'linkage' not in row:issue(path,'post_linkage_protocol_gap','protocol_gap')
        elif linkage not in LINKAGES:issue(path,'linkage_missing_or_invalid')
        if linkage in ('direct','context') and row['product_id'] is None:issue(path,'linkage_target_missing')
        if linkage=='unresolved' and row['product_id'] is not None:issue(path,'unresolved_has_target')
        if not optional_text(row.get('linkage_basis')):issue(path,'linkage_basis_invalid')

    for i,op in enumerate(arrays['post_opinions']):
        opinion(deepcopy(op),f'post_opinions[{i}]',post=True)
    given=[]
    for i,c in enumerate(arrays['comments']):
        path=f'comments[{i}]';add(path,'comments',c)
        if not fields(c,'comment_id links',path) or not text(c.get('comment_id')):issue(path,'comment_invalid');continue
        given.append(c['comment_id'])
        if c['comment_id'] not in expected:issue(path,'comment_extra')
        if type(c['links']) is not list:issue(path,'links_invalid');continue
        has_opinion=False
        for j,link in enumerate(c['links']):
            lp=f'{path}.links[{j}]';add(lp,'links',link,parents=(path,))
            if not fields(link,'product_id product_mention linkage basis opinions',lp):continue
            if type(link['opinions']) is not list:issue(lp,'opinions_invalid');continue
            if link['linkage'] not in LINKAGES:issue(lp,'linkage_missing_or_invalid')
            if link['basis'] is not None and not isinstance(link['basis'],str):issue(lp,'linkage_basis_invalid')
            if not link['opinions']:issue(lp,'empty_link','protocol_gap')
            for k,op in enumerate(link['opinions']):
                opath=f'{lp}.opinions[{k}]';has_opinion=True
                if not shape(op,'aspect sentiment opinion_type evidence'):
                    add(opath,'opinions',op,parents=(path,lp));issue(opath,'record_fields_invalid');continue
                # Only this comment supplies ownership. Never overwrite source
                # fields supplied illegally in the child or fill an entity alias.
                row=dict(op,product_id=link['product_id'],product_mention=link['product_mention'],
                         linkage=link['linkage'],linkage_basis=link['basis'] or None,
                         source_type='comment',source_id=c['comment_id'])
                opinion(row,opath,raw=op,parents=(path,lp))
        if c['links'] and not has_opinion:issue(path,'empty_opinion_links_should_be_empty')
    counts=Counter(given)
    for cid in sorted(expected-set(given)):issue('comments/'+cid,'comment_missing')
    for path,candidate in list(by_path.items()):
        if candidate['kind']=='comments' and isinstance(candidate['record'],dict):
            cid=candidate['record'].get('comment_id')
            if isinstance(cid,str) and counts[cid]>1:issue(path,'comment_duplicate')

    for kind in ('comparisons','switches'):
        for i,row in enumerate(arrays[kind]):
            path=f'{kind}[{i}]';add(path,kind,row)
            required=('subject_id subject_mention object_id object_mention aspect relation' if kind=='comparisons'
                      else 'from_product_id from_mention to_product_id to_mention')+' source_type source_id evidence'
            if not fields(row,required,path):continue
            original_text=quote(row,path)
            if kind=='comparisons':
                for side in ('subject','object'):
                    reference(row[side+'_id'],path)
                    phrase(row[side+'_mention'],original_text,path,side+'_mention')
                    if row[side+'_id'] is None and not text(row[side+'_mention']):issue(path,'unknown_target_mention_required')
                if row['subject_id'] is not None and row['subject_id']==row['object_id']:issue(path,'self_comparison')
                if not text(row['aspect']):issue(path,'aspect_invalid')
                if row['relation'] not in RELATIONS:issue(path,'relation_invalid')
            else:
                reference(row['from_product_id'],path);reference(row['to_product_id'],path,required=True)
                if row['to_product_id'] is not None and row['from_product_id']==row['to_product_id']:issue(path,'self_switch')
                phrase(row['from_mention'],original_text,path,'from_mention')
                phrase(row['to_mention'],original_text,path,'to_mention')
                if not text(row['to_mention']) or not isinstance(row['evidence'],str) or row['to_mention'] not in row['evidence']:
                    issue(path,'switch_target_outside_evidence')
    # Detect possible repeated facts across arrays even when one malformed copy
    # is invalid. Suppress only fully identical, structurally valid opinions.
    facts=defaultdict(list);exact={}
    for c in candidates:
        path=c['path'];parents=c['parent_paths']
        reasons=[i['code'] for i in issues if i['severity']=='invalid' and i['path'] in (path,'$',*parents)]
        c.update(status='invalid' if reasons else 'needs_review',invalid_reasons=list(dict.fromkeys(reasons)))
        if c['kind']!='opinions' or not isinstance(c['record'],dict):continue
        row=c['record']
        core={k:row.get(k) for k in ('source_type','source_id','product_id','product_mention','aspect','sentiment','opinion_type','evidence')}
        fact=canonical(core);facts[fact].append(path)
        signature=canonical(dict(core,linkage=row.get('linkage'),linkage_basis=row.get('linkage_basis')))
        if c['status']=='invalid':continue
        # Unknown targets or repeated textual occurrences cannot be proven to
        # denote the same semantic event without extra human disambiguation.
        if row.get('product_id') is None or len(c['matching_starts'])!=1:continue
        if signature in exact:
            c.update(status='duplicate',duplicate_of=exact[signature])
            issue(path,'opinion_duplicate_in_output','duplicate')
        else:exact[signature]=path
    duplicate_groups=[paths for paths in facts.values() if len(paths)>1]
    for paths in duplicate_groups:
        for path in paths[1:]:issue(path,'possible_duplicate_opinion','review')
    kinds=('products','opinions','comparisons','switches')
    summary={kind:{status:sum(c['kind']==kind and c['status']==status for c in candidates)
                   for status in ('invalid','duplicate','needs_review')} for kind in kinds}
    rows=[c for c in candidates if c['kind'] in ('opinions','comparisons','switches')]
    coverage=dict(expected=len(expected),returned=len(given),missing=sorted(expected-set(given)),
                  extra=sorted(set(given)-expected),duplicates=sorted(cid for cid,n in counts.items() if n>1))
    coverage['complete']=not any(coverage[k] for k in ('missing','extra','duplicates')) and len(given)==len(expected)
    return dict(validation_version=VALIDATOR_VERSION,model_output=deepcopy(output),issues=issues,
                issue_counts=dict(Counter(i['code'] for i in issues)),candidates=candidates,rows=rows,coverage=coverage,
                possible_duplicate_groups=duplicate_groups,summary=summary,
                structurally_valid_counts={k:summary[k]['needs_review'] for k in kinds},
                trusted_counts={k:0 for k in kinds},gold_eligible=False,
                preflight_passed=coverage['complete'] and not any(i['severity']=='invalid' for i in issues))
