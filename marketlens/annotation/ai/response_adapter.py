"""Strict AI validation; v5 evidence ordering is canonicalized, never guessed."""
from copy import deepcopy
from .. import search_labels, storage
from ..service import validate_assessment
from ..context_reader import CommentContext, PostContext

KINDS=('title','body','comments_section')
BODY_POLICY='body_consistency_v1'
BODY_POLICY_MARKER='Validation policy: '+BODY_POLICY


def validation_policy(config):
    """Explicit immutable config opt-in; historical configs keep old semantics."""
    return BODY_POLICY if BODY_POLICY_MARKER in config['prompt'].splitlines() else None


def _validate_compact_body_note(item,config):
    from . import body_decisions as d
    if d.protocol(config)!=d.VERSION5 or d.COMPACT_BODY_MARKER not in config['prompt'].splitlines():return
    note=item['note'];state=item['labels']['answers']['body_content_state']
    if state=='text_available' and note is not None:raise ValueError('body_decision_unneeded_note')
    if state=='image_dependent' and (not isinstance(note,str) or not note.strip() or len(note)>60):
        raise ValueError('body_decision_image_note_required')


def _ordered_comment_evidence(item,post):
    """Order an already-valid ID set without dropping or inventing evidence.

    The caller retains raw JSON. Duplicate, foreign, unreadable or mistyped IDs
    are left untouched so the unchanged Human validator rejects them.
    """
    try:
        refs=item['labels']['answers']['selected_comment_refs']
    except (KeyError,TypeError):return item,[]
    usable={c.observation_id for c in post.comments if isinstance(c.content,str) and c.content.strip()}
    if (type(refs) is not list or any(type(i) is not int or i not in usable for i in refs)
            or len(refs)!=len(set(refs)) or refs==sorted(refs)):
        return item,[]
    ordered=deepcopy(item)
    ordered['labels']['answers']['selected_comment_refs']=sorted(refs)
    return ordered,[dict(code='comment_evidence_order_v1',path='comments_section.labels.answers.selected_comment_refs',
                         original=list(refs),ordered=sorted(refs))]


def validate_model_response(raw,post,config):
    from . import body_decisions
    if not body_decisions.enabled(config):return validate_response(raw,post,policy=validation_policy(config))
    version=body_decisions.protocol(config)
    try:
        final,decision=body_decisions.adapt(raw,post,version)
        _validate_compact_body_note(storage.parse(raw)['body'],config)
    except ValueError as e:
        return dict(json_parsed=str(e)!='body_decision_invalid_json',items_complete=False,item_results={},items=None,evidence_valid=None,
                    valid=False,errors=[dict(path='body',code=str(e))],protocol=version)
    normalizations=[]
    if version==body_decisions.VERSION5:
        final['comments_section'],normalizations=_ordered_comment_evidence(final['comments_section'],post)
    result=validate_response(storage.canonical(final),post,policy=validation_policy(config))
    if normalizations:result['normalizations']=normalizations
    if version==body_decisions.VERSION5 and result['item_results']['comments_section']['valid']:
        from .output_schema import validate_comments_source
        try:validate_comments_source(final['comments_section'],post)
        except ValueError as e:
            error=dict(path='comments_section',code=str(e))
            result['errors'].append(error);result['valid']=False
            result['item_results']['comments_section']=dict(valid=False,errors=[error])
    result['body_decision']=decision;result['protocol']=version
    return result
ITEM_FIELDS={'assessment_status','reason_code','labels','note'}


def validate_item_response(raw,post,config,kind):
    """Validate one isolated response using the same final Human validators."""
    result=dict(valid=False,json_parsed=False,items_complete=False,items=None,errors=[])
    try:
        if not isinstance(raw,str) or len(raw)>200000:raise ValueError('response_not_text_or_too_large')
        data=storage.parse(raw);result['json_parsed']=True
        if type(data) is not dict or set(data)!={kind} or kind not in KINDS:raise ValueError('exact_item_fields_required')
        item=data[kind]
        if type(item) is not dict or set(item)!=ITEM_FIELDS:raise ValueError('exact_item_fields_required')
        if item['note'] is not None and type(item['note']) is not str:raise ValueError('note_must_be_string_or_null')
        if kind=='body':
            from . import body_decisions
            final,_=body_decisions.adapt(storage.canonical(dict(title=None,body=item,comments_section=None)),post,body_decisions.protocol(config))
            _validate_compact_body_note(item,config)
            checked=final[kind]
        else:checked=item
        if (type(checked['labels']) is not dict or set(checked['labels'])!={'schema_version','answers'} or
            checked['labels']['schema_version']!=search_labels.SCHEMA or type(checked['labels']['answers']) is not dict or
            set(checked['labels']['answers'])!=set(output_spec()[kind]['labels']['answers'])):
            raise ValueError('exact_search_schema_fields_required')
        from . import body_decisions
        if kind=='comments_section' and body_decisions.protocol(config)==body_decisions.VERSION5:
            checked,normalizations=_ordered_comment_evidence(checked,post)
            data[kind]=checked
            if normalizations:result['normalizations']=normalizations
        validate_assessment(kind,checked['assessment_status'],checked['reason_code'],storage.canonical(checked['labels']),
                            checked['note'],post.title if kind=='title' else post.body,post.comments)
        from . import body_decisions
        if kind=='comments_section' and body_decisions.protocol(config)==body_decisions.VERSION5:
            from .output_schema import validate_comments_source
            validate_comments_source(checked,post)
        result.update(valid=True,items_complete=True,items=data)
    except (ValueError,TypeError,KeyError,RecursionError) as error:
        code=str(error) if isinstance(error,ValueError) else 'assessment_or_source_invalid'
        # Only known internal codes; never persist arbitrary exception text.
        safe=code if code.startswith('body_decision_') or code in (
            'response_not_text_or_too_large','exact_item_fields_required','note_must_be_string_or_null',
            'exact_search_schema_fields_required','assessment_source_mismatch','comment_reference_invalid',
            'assessment_explanation_required','ai_comments_source_state_mismatch') else 'assessment_or_source_invalid'
        result['errors']=[dict(path=kind,code=safe)]
    return result


SYNTHETIC_VERSION='foundation_synthetic_v1'


def synthetic_post():
    """Pure in-memory fixture. IDs are never registered in a Frozen Dataset."""
    texts=(
        '我也是混油皮，用了八小时之后鼻翼有明显脱妆，鼻子两侧还会卡粉。',
        '好看！', '请问多少钱？',
        '我使用另一款时氧化更明显，但这款在空调房里维持得更久。')
    comments=tuple(CommentContext(
        comment_id=oid,observation_id=oid,post_id=90000,content=text,
        level=2 if oid==90004 else 1,parent_comment_id=90001 if oid==90004 else None,
        parent_source_comment_id='synthetic_90001' if oid==90004 else None,
        original_parent_observation_id=90001 if oid==90004 else None,
        resolved_parent_observation_id=90001 if oid==90004 else None,
        parent_status='exact' if oid==90004 else 'not_applicable',collection_attempt_id=90000,
        observed_at='2026-01-01T00:00:00Z',source_path=f'synthetic/comments/{oid}',
        display_position=n,issues=()) for n,(oid,text) in enumerate(zip(range(90001,90005),texts),1))
    return PostContext(post_id=90000,snapshot_id=90000,source_platform='synthetic',
        source_post_id=SYNTHETIC_VERSION,title='混油皮粉底液一周使用测评',
        body='这款粉底液遮瑕不错，但下午鼻翼容易卡粉。我连续使用七天，通勤八小时后 T 区明显泛油。具体产品名称只出现在图片里。',
        published_at=None,published_at_raw=None,observed_at='2026-01-01T00:00:00Z',comments=comments,issues=())


def synthetic_input(post=None):
    post=synthetic_post() if post is None else post
    return dict(synthetic=True,input_version=SYNTHETIC_VERSION,
                research_target='粉底液消费者体验、产品表现、使用需求与比较依据',
                post_id=post.post_id,snapshot_id=post.snapshot_id,title=post.title,body=post.body,
                comments=[dict(observation_id=c.observation_id,level=c.level,
                    resolved_parent_observation_id=c.resolved_parent_observation_id,content=c.content) for c in post.comments])


def output_spec():
    """Field descriptions, not a pre-labelled example or expected prediction."""
    answers=dict(
        title=dict(title_category=[*search_labels.CATEGORIES,None],title_information_insufficient='boolean'),
        body=dict(body_content_state=list(search_labels.BODY_STATES),body_relevance_score=[0,1,2,None],
            body_brand_count=[*search_labels.BRANDS,None],body_has_product_evaluation=[True,False,None],
            body_promotion_signal=list(search_labels.PROMOTION)),
        comments_section=dict(comments_content_state=list(search_labels.COMMENT_STATES),
            comments_relevance_score=[0,1,2,None],selected_comment_refs='array of unique ascending integer observation_ids from the supplied comments'))
    return {kind:dict(assessment_status=['assessed','not_assessable'],
                     reason_code=[None,'missing_text','blank_text','unable_to_assess'],
                     labels=dict(schema_version=search_labels.SCHEMA,answers=answers[kind]),
                     note='string or null') for kind in KINDS}


def _diagnostics(kind,item):
    """Explanations only. The original Validator decides acceptance."""
    a=item['labels']['answers'];errors=[]
    def add(field,code):errors.append(dict(path=f'{kind}.labels.answers.{field}',code=code))
    if item['assessment_status'] not in ('assessed','not_assessable'):
        errors.append(dict(path=kind+'.assessment_status',code='invalid_assessment_status'))
    if item['reason_code'] not in (None,'missing_text','blank_text','unable_to_assess'):
        errors.append(dict(path=kind+'.reason_code',code='invalid_reason_code'))
    for field in ('body_relevance_score','comments_relevance_score'):
        if field in a and a[field] is not None and not search_labels.score(a[field]):add(field,'score_must_be_integer_0_1_2_or_null')
    if kind=='title':
        if a.get('title_category') not in (*search_labels.CATEGORIES,None):add('title_category','invalid_enum')
        if type(a.get('title_information_insufficient')) is not bool:add('title_information_insufficient','boolean_required')
    if kind=='body':
        if a.get('body_content_state') not in search_labels.BODY_STATES:add('body_content_state','invalid_enum')
        if a.get('body_promotion_signal') not in search_labels.PROMOTION:add('body_promotion_signal','invalid_enum')
        if a.get('body_relevance_score')==2:
            if a.get('body_brand_count') not in search_labels.BRANDS:add('body_brand_count','score_2_requires_brand_count')
            if type(a.get('body_has_product_evaluation')) is not bool:add('body_has_product_evaluation','score_2_requires_boolean')
        elif a.get('body_brand_count') is not None or a.get('body_has_product_evaluation') is not None:
            add('body_brand_count','non_2_conditional_fields_must_be_null')
        if (a.get('body_content_state')=='image_dependent' and search_labels.score(a.get('body_relevance_score'))
                and not (isinstance(item['note'],str) and item['note'].strip())):
            errors.append(dict(path=kind+'.note',code='image_dependent_numeric_score_requires_note'))
    if kind=='comments_section':
        if a.get('comments_content_state') not in search_labels.COMMENT_STATES:add('comments_content_state','invalid_enum')
        refs=a.get('selected_comment_refs')
        if a.get('comments_relevance_score')!=2 and refs!=[]:add('selected_comment_refs','non_2_evidence_must_be_empty')
        elif a.get('comments_relevance_score')==2 and not refs:add('selected_comment_refs','score_2_requires_evidence')
    return errors


def validate_response(raw, post=None, *, policy=None):
    """Never strips fences, coerces types, replaces IDs, or edits predictions."""
    post=synthetic_post() if post is None else post
    result=dict(json_parsed=False,items_complete=False,item_results={},items=None,
                evidence_valid=None,valid=False,errors=[])
    if not isinstance(raw,str) or len(raw)>200000:
        result['errors']=[dict(path='$',code='response_not_text_or_too_large')];return result
    try:data=storage.parse(raw)
    except (ValueError,TypeError,RecursionError):
        result['errors']=[dict(path='$',code='invalid_json')];return result
    result['json_parsed']=True
    if type(data) is not dict or set(data)!=set(KINDS):
        result['errors']=[dict(path='$',code='exactly_three_named_items_required')];return result
    result.update(items_complete=True,items=data)
    spec=output_spec()
    for kind in KINDS:
        item=data[kind];errors=[]
        if type(item) is not dict or set(item)!=ITEM_FIELDS:
            errors.append(dict(path=kind,code='exact_item_fields_required'))
        elif item['note'] is not None and type(item['note']) is not str:
            errors.append(dict(path=kind+'.note',code='note_must_be_string_or_null'))
        elif (type(item['labels']) is not dict or set(item['labels'])!={'schema_version','answers'} or
              item['labels']['schema_version']!=search_labels.SCHEMA or type(item['labels']['answers']) is not dict or
              set(item['labels']['answers'])!=set(spec[kind]['labels']['answers'])):
            errors.append(dict(path=kind+'.labels',code='exact_search_schema_fields_required'))
        else:
            try:
                validate_assessment(kind,item['assessment_status'],item['reason_code'],storage.canonical(item['labels']),
                                    item['note'],post.title if kind=='title' else post.body,post.comments)
            except (ValueError,TypeError,KeyError) as error:
                errors=_diagnostics(kind,item)
                if str(error)=='assessment_explanation_required':
                    errors.append(dict(path=kind+'.note',code='readable_source_requires_missing_or_unreadable_explanation'))
                elif str(error)=='assessment_source_mismatch':
                    errors.append(dict(path=kind+'.labels.answers',code='frozen_source_state_mismatch'))
                if not errors:errors=[dict(path=kind,code='assessment_or_source_invalid')]
            if kind=='comments_section':
                a=item['labels']['answers'];refs=a['selected_comment_refs']
                usable={c.observation_id for c in post.comments if isinstance(c.content,str) and c.content.strip()}
                valid_refs=(type(refs) is list and all(type(v) is int and v in usable for v in refs)
                            and refs==sorted(set(refs)) and (bool(refs) if search_labels.score(a['comments_relevance_score']) and a['comments_relevance_score']==2 else refs==[]))
                result['evidence_valid']=valid_refs
                if not valid_refs:errors.append(dict(path=kind+'.labels.answers.selected_comment_refs',code='invalid_frozen_evidence'))
        result['item_results'][kind]=dict(valid=not errors,errors=errors)
        result['errors'].extend(errors)
    result['valid']=not result['errors']
    if policy is not None:
        if policy!=BODY_POLICY:raise ValueError('ai_validation_policy_unknown')
        # Keep the unchanged Human/schema decision separate from the new AI
        # consistency gate. Never coerce a score or rewrite a model answer.
        result['schema_valid']=result['valid'];result['validation_policy']=policy
        result['policy_errors']=[]
        if result['item_results']['body']['valid']:
            b=data['body'];a=b['labels']['answers']
            if a['body_relevance_score']==2:
                if a['body_has_product_evaluation'] is not True:
                    result['policy_errors'].append(dict(path='body.labels.answers.body_has_product_evaluation',code='body_policy_score2_requires_product_evaluation'))
                if not isinstance(b['note'],str) or not b['note'].strip():
                    result['policy_errors'].append(dict(path='body.note',code='body_policy_score2_requires_explanation'))
        result['errors'].extend(result['policy_errors'])
        if result['policy_errors']:
            result['item_results']['body']['valid']=False
            result['item_results']['body']['errors'].extend(result['policy_errors'])
            result['valid']=False
    return result
