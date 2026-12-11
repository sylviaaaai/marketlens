"""Versioned AI-only Body wire protocol and deterministic score derivation.

Never edits Human schemas or old predictions. The raw wire JSON is preserved;
only this explicit protocol is converted to the existing final label contract.
"""
from copy import deepcopy
import json
import re
from .. import storage as human_storage,search_labels
from . import output_schema

VERSION='body_decision_v1'
MARKER='Output protocol: '+VERSION
VERSION2='body_decision_v2'
MARKER2='Output protocol: '+VERSION2
VERSION3='body_decision_v3'
MARKER3='Output protocol: '+VERSION3
VERSION4='body_decision_v4'
MARKER4='Output protocol: '+VERSION4
VERSION5='body_decision_v5'
MARKER5='Output protocol: '+VERSION5
EVIDENCE_RULE_MARKER='Request revision: required_segment_evidence_v1'
COMPACT_BODY_MARKER='Output notes: body_minimal_v1'
TARGET_PRESENCE_MARKER='Body semantics: target_presence_v1'
FIELDS={'body_content_state','target_related','detailed_evaluation','target_evidence',
        'evaluation_evidence','body_brand_count','body_promotion_signal'}


def protocol(config):
    lines=config['prompt'].splitlines()
    versions=[v for v in (VERSION,VERSION2,VERSION3,VERSION4,VERSION5) if 'Output protocol: '+v in lines]
    if len(versions)>1:raise ValueError('body_decision_protocol_ambiguous')
    return versions[0] if versions else None


def enabled(config):return protocol(config) is not None


def score(target_related,detailed_evaluation):
    if type(target_related) is not bool or type(detailed_evaluation) is not bool:
        raise ValueError('body_decision_booleans_required')
    return 0 if not target_related else 2 if detailed_evaluation else 1


def prompt(base,version=VERSION):
    if version==VERSION5:
        result=prompt(base,VERSION4).replace(VERSION4,VERSION5)
        start=result.index('两份 evidence 为原文片段数组：')
        end=result.index('\n',start)
        return result[:start]+('target_evidence、evaluation_evidence 只返回 body_segments 中的 segment_id 数组，'
            '不要抄写、改写或拼接原文。相应判断 true 时选择 1–3 个支持该判断的片段编号；false 时返回 []。'
            '编号只用于定位正文，不是评分提示；普通分享标签不证明目标产品关联，产品名或标签不证明详细评价。'
            '程序会按编号从本篇冻结 body 提取原文，不能选择其他帖子或评论的编号。'
            'text_available 时 note 固定为 JSON null；image_dependent 时 note 只用一句话说明未读图片的局限，最多60字符。'
            '不复述判断、分数、品牌或原文；程序按判断与证据编号生成解释。来源匹配不代表语义已经正确。')+result[end:]+'\n'+EVIDENCE_RULE_MARKER+'\n'+COMPACT_BODY_MARKER
    if version==VERSION4:
        result=_prompt_v3(base).replace(VERSION3,VERSION4)
        return result.replace('品牌数量、推广线索和原文依据按固定输出结构填写，不能反向决定上述两个判断。',
            '先独立填写 target_related 和 detailed_evaluation，再填写原文依据、内容状态、品牌数量和推广线索。'
            '品牌识别独立返回 zero、one_to_two 或 three_plus，未知品牌为 zero；不要为了附加字段改变两个判断。'
            '程序只在最终正文分数为 2 时采纳品牌数量，其他分数记为不适用。推广线索在所有分数下独立保留。'
            'note 只解释已填写的判断，不以备注文字替代布尔字段或声称修改已填字段。')
    if version==VERSION3:return _prompt_v3(base)
    if version not in (VERSION,VERSION2):raise ValueError('body_decision_protocol_unknown')
    # Replace the Body section; the model no longer emits a Body score or the
    # conditional evaluation flag. Title/comments sections remain verbatim.
    start=base.index('三、Body\n');end=base.index('四、正文品牌',start)
    section='''三、Body：只作判断，不输出最终评分
Body 的 labels.schema_version 使用 body_decision_v1；answers 只能有 body_content_state、target_related、detailed_evaluation、target_evidence、evaluation_evidence、body_brand_count、body_promotion_signal。
target_related：是否与目标品类的使用体验、产品表现或适配需求研究相关。纯价格促销、拼单求购、渠道真假、包装辨认、口号或无关分享为 false；目标使用需求或评价为 true。品牌或 Tag 只说明产品身份，不证明体验价值。
detailed_evaluation：是否确实有明确产品表现、使用体验、优缺点、比较依据或方法及效果；只有品牌、Tag、数字、笼统好评或需求为 false。两个判断只依据 body 及其中 Tag，不借 title/comments。即使不属于目标品类，也可如实识别其中是否有详细产品评价；target_related=false 时最终分数仍由程序算为 0。
target_evidence、evaluation_evidence：相应判断为 true 时各引用 body 字段中简短、连续、原样的文字；不能解释性改写或引用评论。为 false 时可为 null，note 可简述原因。证据能核对来源，不自动证明语义正确。
可评价时两个判断必须是真正 boolean。缺失或不可评价时两个判断和两份证据都为 null，assessment_status/reason_code/body_content_state 按原缺失及图片规则填写。
品牌识别仍统计正文及 Tag 的不同目标品牌。两判断都 true 时填写 zero/one_to_two/three_plus；其他情况可为 null，程序最终不保存非 2 分的品牌数量。不要为了品牌数改变判断。
不要返回 body_relevance_score 或 body_has_product_evaluation。Python 固定计算：target_related=false 为 0；true/false 为 1；true/true 为 2；false/true 也为 0，不拒收。不可评价保留 N/A。程序按分数派生条件字段，不让模型再次打分。

'''
    result=base[:start]+section+base[end:]
    result=result.replace('Body=2/产品评价/note 是否一致','Body 两个判断及其原文依据是否完整，最终分数由程序计算')
    if version==VERSION2:
        result=result.replace(VERSION,VERSION2)
        start=result.index('target_evidence、evaluation_evidence：')
        end=result.index('品牌识别仍统计',start)
        result=result[:start]+'''target_evidence、evaluation_evidence：返回原文片段数组。判断 true 时各选 1–3 段短原文，每段必须在 body 中连续、逐字出现（每段不超过180字符）。多处依据拆成多个数组元素，不用“...”或“…”代替被删文字，不拼接、不改写、不引用评论。无需摘录全部体验，足以支持本判断即可。判断 false 时数组为 []，note 可简述原因。证据校验只确认来源，不自动证明语义。
可评价时两个判断必须为 boolean；不可评价时都为 null，两份证据数组均为 []。两判断都 true 时，品牌必须为 zero/one_to_two/three_plus，未知品牌填 zero 而不是 null；其他组合及不可评价时品牌为 null。只填写实际判断，不为满足字段而改变判断。
'''+result[end:]
        result=result.replace('其他情况可为 null','其他情况必须为 null')
    return result+'\nOutput protocol: '+version


def _prompt_v3(base):
    """One complete Body policy; do not stack historical Body amendments."""
    start=base.index('三、Body\n');end=base.index('四、正文品牌',start)
    section='''三、Body：独立回答两个是／否问题，不使用 N/A
只依据本次 body 及其中可读 Tag；不借用 title、comments、图片或外部知识补全正文。
第一项 target_related：正文描述或提及的产品是否属于 target_category。正文叙述或可读 Tag 明确涉及目标品类产品，就返回 true；只涉及其他品类，或没有文字依据确认涉及目标品类，返回 false。不要求品牌、型号、使用经历、评价或分析价值。即使内容只是价格、促销、拼单、求购、渠道真伪、包装辨认或宣传，只要涉及目标品类产品，这一项仍为 true；不能因为没有体验或内容价值低而改为 false。
第二项 detailed_evaluation：正文是否包含针对目标品类产品的具体使用评价或产品评价，包括使用表现、属性优缺点、适配反馈、比较依据或方法及效果。明确说用了卡粉、起皮、持妆变化等即可，不要求长文或多个条件同时满足。只有产品身份、品牌、型号、Tag、价格、购买意向、拼单交易、渠道真假、纯包装辨认、笼统好评或使用需求，没有具体目标产品评价时为 false。即使第一项为 true，若详细评价仅针对其他品类，这一项仍为 false。
两个判断都必须返回 boolean，不返回数字评分、空判断或 N/A。无有效文字依据时返回 false，不猜测未读取图片中的内容。
Body 的 assessment_status 固定 assessed，reason_code 固定 JSON null；labels.schema_version 为 body_decision_v3。answers 恰好包含 body_content_state、target_related、detailed_evaluation、target_evidence、evaluation_evidence、body_brand_count、body_promotion_signal。body_content_state 仅 text_available 或 image_dependent；不得用 missing 表示低信息量。
两份 evidence 为原文片段数组：相应判断 true 时选 1–3 段短原文，每段不超过180字符，必须在 body 中连续、逐字出现；false 时为 []。分段引用，不拼接、不翻译、不改写，不用省略号代替删去文字。note 简要说明判断；标为 image_dependent 时还要说明未读图片的局限。引用在原文中出现只证明来源，不证明判断语义正确。
品牌数量、推广线索和原文依据按固定输出结构填写，不能反向决定上述两个判断。

'''
    result=base[:start]+section+base[end:]
    scope_start=result.index('一、范围与来源\n');scope_end=result.index('二、Title',scope_start)
    result=result[:scope_start]+'''一、范围与来源
目标品类由本次固定 target_category 指定，研究问题由 research_question 提供。依据正文实际描述及可读 Tag 判断产品是否属于目标品类，不另设排除品类清单。每个对象独立判断：Title 仅看 title；Body 仅看 body 及其中可读 Tag；Comments 看提供的 comments 和已验证父子上下文。标题或评论的产品体验不能补给 Body，评论丰富不能改变正文判断。

'''+result[scope_end:]
    result=result.replace('仅 Body=2 保存计数：0 个 zero，1–2 个 one_to_two，3+ 个 three_plus；非 2 为 null。Tag 可影响品牌数，不能单独提高评分。',
        '品牌数量枚举：0 个 zero，1–2 个 one_to_two，3+ 个 three_plus；字段是否适用遵守输出结构。Tag 可用于品牌识别，不能单独证明有具体产品评价。')
    # Replace the separate historical image paragraph too, so the saved prompt
    # contains no competing Body N/A instruction. Title/comments stay intact.
    image_start=result.index('提到图号不自动为 image_dependent。')
    image_end=result.index('\n',image_start)
    result=result[:image_start]+('提到图号不自动为 image_dependent。只按可见文字作两项判断；'
        '若关键身份或效果依赖未读图片，标记 image_dependent 并在 note 说明局限，但两个判断仍必须是 boolean。'
        '品牌未知不自动意味着图片依赖。')+result[image_end:]
    result=result.replace('Body=2/产品评价/note 是否一致','Body 两项判断及其原文引用是否准确')
    return result+'\n'+TARGET_PRESENCE_MARKER+'\nOutput protocol: '+VERSION3


def response_format(post,version=VERSION):
    if version==VERSION5:return _response_format_v5(post)
    if version==VERSION4:return _response_format_v4(post)
    if version==VERSION3:return _response_format_v2(post,version)
    if version==VERSION2:return _response_format_v2(post)
    if version!=VERSION:raise ValueError('body_decision_protocol_unknown')
    schema=output_schema.schema_for(post)
    schema['properties']['body']=output_schema.obj(dict(
        assessment_status=output_schema.enum(['assessed','not_assessable']),
        reason_code=output_schema.enum([None,'missing_text','blank_text','unable_to_assess']),
        labels=output_schema.obj(dict(schema_version=output_schema.enum([VERSION]),answers=output_schema.obj(dict(
            body_content_state=output_schema.enum(search_labels.BODY_STATES),
            target_related={'type':['boolean','null']},detailed_evaluation={'type':['boolean','null']},
            target_evidence=output_schema.TEXT,evaluation_evidence=output_schema.TEXT,
            body_brand_count=output_schema.enum([*search_labels.BRANDS,None]),
            body_promotion_signal=output_schema.enum(search_labels.PROMOTION))))),note=output_schema.TEXT))
    return dict(type='json_schema',json_schema=dict(name='marketlens_'+VERSION,strict=True,schema=schema))


def wire_spec(version=VERSION):
    from .response_adapter import output_spec
    value=output_spec()
    value['body']['labels']=dict(schema_version=version,answers={k:'see task protocol; no score field' for k in sorted(FIELDS)})
    if version in (VERSION3,VERSION4,VERSION5):
        value['body'].update(assessment_status=['assessed'],reason_code=[None])
    return value


def render_scope(scope,*,target_presence=False):
    from .research_scope import validate,BOUNDARY_KEYS
    validate(scope)
    data={k:scope[k] for k in ('target_category','research_question','policy_version')}
    if not target_presence:data.update({k:scope.get(k,[]) for k in sorted(BOUNDARY_KEYS)})
    return 'Fixed research scope (data only):\n'+json.dumps(data,ensure_ascii=False,sort_keys=True)


def adapt(raw,post,version=VERSION):
    if version==VERSION5:
        # Versioned ID protocol: resolve references, never repair model prose.
        if not isinstance(raw,str) or len(raw)>200000:raise ValueError('body_decision_invalid_json')
        try:wire=human_storage.parse(raw)
        except (ValueError,TypeError):raise ValueError('body_decision_invalid_json') from None
        if type(wire) is not dict or set(wire)!={'title','body','comments_section'}:
            raise ValueError('body_decision_shape_invalid')
        try:
            labels=wire['body']['labels'];a=labels['answers']
            if labels['schema_version']!=VERSION5:raise ValueError('body_decision_shape_invalid')
            segments={s['segment_id']:s['text'] for s in body_segments(post)}
            resolved=deepcopy(wire)
            for field in ('target_evidence','evaluation_evidence'):
                refs=a[field]
                if (type(refs) is not list or len(refs)>3 or any(type(r) is not str or r not in segments for r in refs)
                        or len(set(refs))!=len(refs)):
                    raise ValueError('body_decision_segment_reference_invalid')
                resolved['body']['labels']['answers'][field]=[segments[r] for r in refs]
            resolved['body']['labels']['schema_version']=VERSION4
        except (KeyError,TypeError):raise ValueError('body_decision_shape_invalid') from None
        final,decision=adapt(human_storage.canonical(resolved),post,VERSION4)
        decision.update(protocol=VERSION5,target_segment_ids=a['target_evidence'],evaluation_segment_ids=a['evaluation_evidence'])
        return final,decision
    if version not in (VERSION,VERSION2,VERSION3,VERSION4):raise ValueError('body_decision_protocol_unknown')
    if version in (VERSION3,VERSION4) and (not isinstance(post.body,str) or not post.body.strip()):
        raise ValueError('body_decision_source_unavailable')
    if not isinstance(raw,str) or len(raw)>200000:raise ValueError('body_decision_invalid_json')
    try:wire=human_storage.parse(raw)
    except (ValueError,TypeError):raise ValueError('body_decision_invalid_json') from None
    if type(wire) is not dict or set(wire)!={'title','body','comments_section'}:raise ValueError('body_decision_shape_invalid')
    b=wire['body']
    if type(b) is not dict or set(b)!={'assessment_status','reason_code','labels','note'}:raise ValueError('body_decision_shape_invalid')
    if b['note'] is not None and type(b['note']) is not str:raise ValueError('body_decision_shape_invalid')
    labels=b['labels']
    if type(labels) is not dict or set(labels)!={'schema_version','answers'} or labels['schema_version']!=version:
        raise ValueError('body_decision_shape_invalid')
    a=labels['answers']
    if type(a) is not dict or set(a)!=FIELDS:raise ValueError('body_decision_shape_invalid')
    if version in (VERSION3,VERSION4) and (b['assessment_status']!='assessed' or b['reason_code'] is not None or
                             a['body_content_state'] not in ('text_available','image_dependent')):
        raise ValueError('body_decision_na_not_allowed')
    if a['body_brand_count'] not in (*search_labels.BRANDS,None):raise ValueError('body_decision_brand_invalid')
    if version==VERSION4:
        if a['body_brand_count'] not in search_labels.BRANDS:raise ValueError('body_decision_brand_invalid')
        if a['body_promotion_signal'] not in search_labels.PROMOTION:raise ValueError('body_decision_promotion_invalid')
        if a['body_content_state']=='image_dependent' and not (isinstance(b['note'],str) and b['note'].strip()):
            raise ValueError('body_decision_image_note_required')
    if b['assessment_status']=='assessed':
        value=score(a['target_related'],a['detailed_evaluation'])
        for flag,field in [('target_related','target_evidence'),('detailed_evaluation','evaluation_evidence')]:
            evidence=a[field]
            if version in (VERSION2,VERSION3,VERSION4):
                if type(evidence) is not list or len(evidence)>3:raise ValueError('body_decision_evidence_array_required')
                if a[flag] and not evidence:raise ValueError('body_decision_evidence_required')
                if not a[flag] and evidence:raise ValueError('body_decision_false_evidence_must_be_empty')
                for fragment in evidence:
                    if (not isinstance(fragment,str) or not fragment.strip() or len(fragment)>180 or
                        not isinstance(post.body,str) or fragment not in post.body):
                        raise ValueError('body_decision_evidence_not_in_body')
                continue
            if evidence is not None and (not isinstance(evidence,str) or not evidence.strip() or not isinstance(post.body,str) or evidence not in post.body):
                raise ValueError('body_decision_evidence_not_in_body')
            if a[flag] and not evidence:raise ValueError('body_decision_evidence_required')
    elif b['assessment_status']=='not_assessable':
        if any(a[k] is not None for k in ('target_related','detailed_evaluation','target_evidence','evaluation_evidence')):
            if version!=VERSION2 or any(a[k] is not None for k in ('target_related','detailed_evaluation')) or any(a[k]!=[] for k in ('target_evidence','evaluation_evidence')):
                raise ValueError('body_decision_na_requires_null')
        value=None
    else:raise ValueError('body_decision_shape_invalid')
    if version in (VERSION2,VERSION3) and ((value==2 and a['body_brand_count'] not in search_labels.BRANDS) or
                             (value!=2 and a['body_brand_count'] is not None)):
        raise ValueError('body_decision_brand_condition_invalid')
    final=deepcopy(wire)
    final['body']['labels']=dict(schema_version=search_labels.SCHEMA,answers=dict(
        body_content_state=a['body_content_state'],body_relevance_score=value,
        body_brand_count=a['body_brand_count'] if value==2 else None,
        body_has_product_evaluation=True if value==2 else None,body_promotion_signal=a['body_promotion_signal']))
    if value is not None:
        yesno=lambda v:'是' if v else '否'
        final['body']['note']='目标研究相关：'+yesno(a['target_related'])+'；详细产品评价：'+yesno(a['detailed_evaluation'])+'；程序计算分数：'+str(value)
        for label,key in [('相关性依据','target_evidence'),('评价依据','evaluation_evidence')]:
            if a[key]:final['body']['note']+='\n'+label+'：'+('；'.join(a[key]) if version in (VERSION2,VERSION3,VERSION4) else a[key])
        if b['note']:final['body']['note']+='\n模型备注：'+b['note']
    return final,dict(protocol=version,target_related=a['target_related'],detailed_evaluation=a['detailed_evaluation'],
        target_evidence=a['target_evidence'],evaluation_evidence=a['evaluation_evidence'],derived_score=value)


def _response_format_v2(post,version=VERSION2):
    if version==VERSION3 and (not isinstance(post.body,str) or not post.body.strip()):
        raise ValueError('body_decision_source_unavailable')
    schema=output_schema.schema_for(post);variants=[]
    def variant(state,target,detailed,status='assessed',reason=None):
        fragments=lambda required:dict(type='array',items=dict(type='string',minLength=1,maxLength=180),minItems=1 if required else 0,maxItems=3 if required else 0)
        answers=dict(body_content_state=output_schema.enum([state]),target_related=output_schema.enum([target]),
            detailed_evaluation=output_schema.enum([detailed]),target_evidence=fragments(target is True),
            evaluation_evidence=fragments(detailed is True),body_brand_count=output_schema.enum(search_labels.BRANDS) if target is True and detailed is True else output_schema.NULL,
            body_promotion_signal=output_schema.enum(['uncertain'] if state=='missing' else search_labels.PROMOTION))
        return output_schema.obj(dict(assessment_status=output_schema.enum([status]),reason_code=output_schema.enum([reason]),
            labels=output_schema.obj(dict(schema_version=output_schema.enum([version]),answers=output_schema.obj(answers))),
            note=output_schema.EXPLANATION if state=='image_dependent' and status=='assessed' else output_schema.TEXT))
    if isinstance(post.body,str) and post.body.strip():
        for state in ('text_available','image_dependent'):
            for target,detailed in ((False,False),(False,True),(True,False),(True,True)):
                variants.append(variant(state,target,detailed))
        if version==VERSION2:
            variants.extend(variant(state,None,None,'not_assessable','unable_to_assess') for state in ('image_dependent','missing'))
    else:variants.append(variant('missing',None,None,'not_assessable','missing_text' if post.body is None else 'blank_text'))
    schema['properties']['body']={'anyOf':variants}
    return dict(type='json_schema',json_schema=dict(name='marketlens_'+version,strict=True,schema=schema))


def _response_format_v4(post):
    """Flat independent model fields. Applicability is a later Python concern.

    No anyOf/condition ties a brand/promotion/evidence choice to the booleans.
    Literal source checks and final Human-contract applicability remain in adapt.
    """
    if not isinstance(post.body,str) or not post.body.strip():raise ValueError('body_decision_source_unavailable')
    fragments=dict(type='array',items=dict(type='string',minLength=1,maxLength=180),maxItems=3)
    answers=output_schema.obj(dict(target_related=dict(type='boolean'),detailed_evaluation=dict(type='boolean'),
        target_evidence=deepcopy(fragments),evaluation_evidence=deepcopy(fragments),
        body_content_state=output_schema.enum(['text_available','image_dependent']),
        body_brand_count=output_schema.enum(search_labels.BRANDS),body_promotion_signal=output_schema.enum(search_labels.PROMOTION)))
    body=output_schema.obj(dict(assessment_status=output_schema.enum(['assessed']),
        labels=output_schema.obj(dict(schema_version=output_schema.enum([VERSION4]),answers=answers)),
        reason_code=output_schema.NULL,note=output_schema.TEXT))
    schema=output_schema.schema_for(post);schema['properties']['body']=body
    return dict(type='json_schema',json_schema=dict(name='marketlens_'+VERSION4,strict=True,schema=schema))


def body_segments(post):
    """Stable v5 offsets into Body only; lossless text, no semantic rewriting."""
    if not isinstance(post.body,str) or not post.body.strip():raise ValueError('body_decision_source_unavailable')
    result=[]
    for match in re.finditer(r'[^\n。！？!?]+[。！？!?]?|[。！？!?]',post.body):
        for start in range(match.start(),match.end(),160):
            end=min(start+160,match.end());text=post.body[start:end]
            if text.strip():
                result.append(dict(segment_id=f'b{post.snapshot_id}_{len(result)+1}',start=start,end=end,text=text))
    return result


def _response_format_v5(post):
    result=_response_format_v4(post)
    result['json_schema']['name']='marketlens_'+VERSION5
    body=result['json_schema']['schema']['properties']['body']
    labels=body['properties']['labels']['properties']
    labels['schema_version']=output_schema.enum([VERSION5])
    fields=labels['answers']['properties']
    for field in ('target_evidence','evaluation_evidence'):
        fields[field]=dict(type='array',items=output_schema.enum(s['segment_id'] for s in body_segments(post)),maxItems=3)
    result['json_schema']['schema']['properties']['comments_section']=output_schema.source_bound_comments(post)
    return result


def require_segment_evidence(schema):
    """Opt-in decoder constraints; old frozen requests retain their schema.

    Each Boolean only controls its own evidence references. All four Boolean
    combinations retain identical independent brand and promotion choices.
    """
    result=deepcopy(schema);body=result['properties']['body'];variants=[]
    for target,detailed in ((False,False),(False,True),(True,False),(True,True)):
        variant=deepcopy(body)
        fields=variant['properties']['labels']['properties']['answers']['properties']
        for flag,field,value in (('target_related','target_evidence',target),('detailed_evaluation','evaluation_evidence',detailed)):
            fields[flag]=output_schema.enum([value])
            fields[field]['minItems']=1 if value else 0
            fields[field]['maxItems']=3 if value else 0
        variants.append(variant)
    result['properties']['body']={'anyOf':variants}
    return result
