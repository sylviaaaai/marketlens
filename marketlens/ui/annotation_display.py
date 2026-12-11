"""Shared annotation labels/order and read-only prediction display.

No Session State, service submission, database access, or model calls. The view
accepts an actual PostContext, a prediction and its validation result.
"""
import re
import json
import streamlit as st
from marketlens.annotation import search_labels as contract
from marketlens.annotation.context_reader import CommentContext,PostContext
from marketlens.annotation.storage import canonical
from marketlens.annotation.ai.response_adapter import validate_response

CATEGORIES=list(contract.CATEGORIES)
NAMES=dict(zip(CATEGORIES,['测评 / 测试','使用体验','推荐','避雷','对比','合集 / 盘点','回购','购买','提问','其他']))
STATUS={'assessed':'可以评价','not_assessable':'无法评价'}
REASONS={'missing_text':'内容缺失','blank_text':'内容空白','unable_to_assess':'无法判断（请备注）'}
BODY_STATES=dict(zip(contract.BODY_STATES,['可由现有文字判断','关键信息依赖图片','正文缺失或读取失败']))
COMMENT_STATES=dict(zip(contract.COMMENT_STATES,['可用','无冻结评论','内容缺失或无法读取']))
SCORES={0:'0 · 不相关／无目标信息',1:'1 · 相关但不具体',2:'2 · 具体、可分析的消费信息','not_assessable':'不可评价'}
SEARCH_BRANDS=dict(zip(contract.BRANDS,['0','1–2','3+']))
PROMOTION=dict(zip(contract.PROMOTION,['存在明确线索','未发现明确线索','无法判断']))


def markdown_text(value):
    return re.sub(r'([\\`*_{}\[\]()#+.!<>|~])',r'\\\1',str(value))


def ordered_comments(post):
    out=[]
    for root in post.comments:
        if root.level!=1:continue
        out.append((root,0))
        out.extend((reply,1) for reply in post.comments if reply.level==2 and reply.resolved_parent_observation_id==root.observation_id)
    if len(out)!=len(post.comments) or len({c.observation_id for c,_ in out})!=len(post.comments):
        raise ValueError('context_members_invalid')
    return out


def post_from_snapshot(value):
    """Reconstitute a captured dataclass snapshot, never regenerate source text."""
    if isinstance(value,PostContext):return value
    data=dict(value)
    data['issues']=tuple(data['issues'])
    data['comments']=tuple(CommentContext(**dict(c,issues=tuple(c['issues']))) for c in data['comments'])
    return PostContext(**data)


def _value(value,mapping=None):
    if value is None:return 'N/A'
    if type(value) is bool:return '是' if value else '否'
    return mapping.get(value,'未知值（无效）') if mapping else str(value)


def _field(label,value,mapping=None):
    st.markdown(f'**{label}**　{markdown_text(_value(value,mapping))}')


def _source_text(value):
    text='内容缺失' if value is None else ('内容空白' if not value.strip() else value)
    st.markdown(markdown_text(text).replace('\n','  \n'))


def render_source(post,evidence_ids=(),*,key='prediction',human_evidence_ids=None):
    st.subheader('原始文本')
    st.caption('仅展示本次模型输入；证据高亮按 Observation ID 匹配。')
    with st.container(border=True):
        st.caption('标题');_source_text(post.title)
    with st.container(border=True):
        st.caption('正文');_source_text(post.body)
    st.markdown(f'**评论 · {len(post.comments)} 条**')
    if not post.comments:st.caption('无冻结评论。')
    for n,(comment,depth) in enumerate(ordered_comments(post),1):
        host=st.columns([1,25],gap='small')[1] if depth else st.container()
        selected=comment.observation_id in evidence_ids
        with host:
            with st.container(border=True,key=f"ai-{'evidence' if selected else 'comment'}-{key}-{comment.observation_id}"):
                label='↳ 回复' if depth else '评论'
                st.caption(f'{label} {n:02d} · Observation {comment.observation_id}')
                if selected:st.caption(':green[✓ AI 已选证据]')
                if human_evidence_ids is not None:
                    human_selected=comment.observation_id in human_evidence_ids
                    if selected and human_selected:st.caption(':green[共同证据]')
                    elif selected:st.caption('AI 独有证据')
                    elif human_selected:st.caption(':blue[✓ Human 独有证据]')
                _source_text(comment.content)


def render_labels(prediction):
    for kind,title in (('title','标题'),('body','正文'),('comments_section','评论区整体')):
        item=prediction[kind];a=item['labels']['answers']
        with st.container(border=True):
            st.subheader(title)
            if kind=='title':
                _field('标题类别',a['title_category'],NAMES)
                _field('标题信息不足',a['title_information_insufficient'])
            elif kind=='body':
                _field('正文内容状态',a['body_content_state'],BODY_STATES)
                _field('研究价值',a['body_relevance_score'],SCORES)
                _field('品牌数量',a['body_brand_count'],SEARCH_BRANDS)
                _field('包含产品评价',a['body_has_product_evaluation'])
                _field('推广线索',a['body_promotion_signal'],PROMOTION)
            else:
                _field('评论内容状态',a['comments_content_state'],COMMENT_STATES)
                _field('整体研究价值',a['comments_relevance_score'],SCORES)
                refs=a['selected_comment_refs']
                _field('AI 选择的证据 ID','、'.join(map(str,refs)) if refs else None)
            _field('评价状态',item['assessment_status'],STATUS)
            _field('原因',item['reason_code'],REASONS)
            _field('备注',item['note'])


ERROR_NAMES={
    'body_decision_evidence_array_required':'正文依据必须是原文片段数组，每项是一段独立原文。',
    'body_decision_false_evidence_must_be_empty':'判断为“否”时，依据数组必须为空。',
    'body_decision_brand_condition_invalid':'正文两判断都为“是”时品牌数量必填，未知品牌用 zero；其他组合品牌为 N/A。',
    'body_decision_promotion_invalid':'推广线索不符合枚举要求，与正文分数独立。',
    'body_decision_image_note_required':'图片依赖状态需要说明可见文字依据与未读图片的局限。',
    'body_decision_unneeded_note':'本次精简协议要求可读正文的模型备注为 null；判断与依据由程序展示。',
    'body_decision_booleans_required':'正文两个判断必须是 true/false，不能用数字或字符串代替。',
    'body_decision_evidence_required':'正文判断为“是”，但缺少原文依据。',
    'body_decision_evidence_not_in_body':'正文判断依据不在本篇 body 中，可能引用了评论或改写了原文。',
    'body_decision_segment_reference_invalid':'正文证据编号不属于本篇冻结正文，或出现重复编号；未自动修补。',
    'ai_comments_source_state_mismatch':'输入包含可读评论，但模型错误标记了评论可读状态；这不是数据库读取失败。',
    'body_decision_shape_invalid':'正文判断协议字段不完整或含模型自行输出的评分。',
    'body_decision_na_requires_null':'正文不可评价时，两个判断和依据必须为空。',
    'body_decision_na_not_allowed':'本次正文规则不接受 N/A：请依据可见文字返回两个是／否判断。',
    'body_decision_source_unavailable':'正文输入未加载或为空，未生成正文评分，请检查样本来源。',
    'steps_pending':'本篇独立请求尚未全部完成，已验证的步骤已保存；请手动继续剩余步骤。',
    'body_decision_brand_invalid':'正文品牌数量不符合枚举要求。',
    'body_decision_invalid_json':'正文判断响应不是合法 JSON。',
    'body_policy_score2_requires_product_evaluation':'AI 正文策略冲突：2 分必须有具体产品评价，但模型填写了“否”。原始结果保留，未自动改分。',
    'body_policy_score2_requires_explanation':'AI 正文策略冲突：2 分缺少正文评价依据备注，不能作为已验收预测。',
    'non_2_conditional_fields_must_be_null':'正文目标信息价值为 0、1 分或 N/A 时，“品牌数量”和“是否评价品牌或商品”都必须为 N/A（JSON null），不能填 0 或 false。这与人工标注使用同一校验规则。',
    'score_2_requires_brand_count':'正文为 2 分时，必须填写品牌数量。',
    'score_2_requires_boolean':'正文为 2 分时，必须填写是否评价品牌或商品。',
    'non_2_evidence_must_be_empty':'评论区不是 2 分时，重要评论证据必须为空。',
    'score_2_requires_evidence':'评论区为 2 分时，必须引用至少一条本篇冻结评论证据。',
    'invalid_json':'响应不是合法 JSON，或包含重复字段／非法数值。',
    'exactly_three_named_items_required':'标题、正文、评论区三项缺失或包含额外对象。',
    'exact_item_fields_required':'标注项的必需字段缺失或包含额外字段。',
    'exact_search_schema_fields_required':'标签字段或规范版本不符合要求。',
    'score_must_be_integer_0_1_2_or_null':'研究价值必须为整数 0、1、2 或 N/A。',
    'image_dependent_numeric_score_requires_note':'图片依赖且保留数字评分时，必须填写依据与局限备注。',
    'invalid_frozen_evidence':'评论证据不存在、不可读、重复、顺序错误或不适用于当前评分。',
    'invalid_enum':'存在不合法的选项值。',
    'note_must_be_string_or_null':'备注必须为文本或 N/A。',
    'assessment_or_source_invalid':'评价状态、条件字段或来源关系不符合规则。',
    'frozen_source_state_mismatch':'内容状态与本次输入来源不一致。',
}


def stored_output_complete(result):
    """Transport completion is independent of schema acceptance and Run status."""
    if not result:return False
    try:meta=json.loads(result.get('telemetry_json') or '{}')
    except (ValueError,TypeError):return False
    return bool(meta.get('finish_reason')=='stop' and meta.get('output_complete',True) is True
                and isinstance(result.get('raw_output'),str) and result['raw_output'].strip())


def render_prediction(post,prediction,validation,*,complete=True,eligible=True,key='prediction'):
    """Fail closed: incomplete or invalid predictions never get accepted cards."""
    checked=None
    try:
        if prediction is not None:checked=validate_response(canonical(prediction),post)
    except (ValueError,TypeError):pass
    accepted=bool(eligible and complete and validation and validation.get('valid') and validation.get('json_parsed')
                  and validation.get('items_complete') and validation.get('items')==prediction
                  and checked and checked['valid'])
    if accepted:st.success('AI 预测通过技术校验；尚未经过人工语义复核。')
    else:st.error('结果未通过验收，不能作为有效 AI 标注。')
    evidence=prediction['comments_section']['labels']['answers']['selected_comment_refs'] if accepted else ()
    # Scoped styles do not change the Human editor or global page geometry.
    st.html('<style>[class*="st-key-ai-evidence-"]{border-left:4px solid #168566!important;background:#eef8f3;}'
            '[class*="st-key-ai-source-"] p{overflow-wrap:anywhere;white-space:pre-wrap;}</style>')
    left,right=st.columns([688,390],gap='medium')
    with left:
        with st.container(height=650,border=True,key='ai-source-'+key,autoscroll=False):
            render_source(post,evidence,key=key)
    with right:
        with st.container(height=650,border=True,key='ai-result-'+key,autoscroll=False):
            if accepted:render_labels(prediction)
            else:
                st.subheader('失败详情')
                if not complete:st.warning('输出未正常完成或被截断；不会把可见片段判为完整预测。')
                errors=(validation or {}).get('errors',[])
                if not errors and checked and not checked['valid']:errors=checked['errors']
                for error in errors:
                    st.write(ERROR_NAMES.get(error.get('code'),'字段类型、必填条件或来源校验未通过。'))
                if not errors:st.write('没有可验收的完整三项标注。详细校验信息可在开发调试区查看。')
    return accepted
