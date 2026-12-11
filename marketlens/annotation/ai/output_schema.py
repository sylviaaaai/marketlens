"""Qwen decoding constraints for stage_a_search_v1; not an answer normalizer.

Profile strict_schema_v1, based on Alibaba structured-output docs 2026-10-29.
No uniqueItems (unsupported by Qwen); sorted/unique evidence and semantic/source
checks remain enforced by the existing Validator after every response.
"""
from .. import search_labels as rules

PROFILE='strict_schema_v1'
DOCUMENTATION='https://www.alibabacloud.com/help/en/model-studio/qwen-structured-output'
NULL={'type':'null'}
TEXT={'type':['string','null']}
EXPLANATION={'type':'string','pattern':r'\S'}


def obj(properties):
    return dict(type='object',properties=properties,required=list(properties),additionalProperties=False)


def enum(values):
    return dict(enum=list(values))


def item(answers,status='assessed',reason=None,note=TEXT):
    return obj(dict(assessment_status=enum([status]),reason_code=enum([reason]),
        labels=obj(dict(schema_version=enum([rules.SCHEMA]),answers=obj(answers))),note=note))


def body_answers(state,score,brand=NULL,evaluation=NULL,promotion=None):
    return dict(body_content_state=enum([state]),body_relevance_score=enum([score]),
        body_brand_count=brand,body_has_product_evaluation=evaluation,
        body_promotion_signal=enum(rules.PROMOTION if promotion is None else [promotion]))


def schema_for(post):
    readable=lambda value:isinstance(value,str) and bool(value.strip())
    if readable(post.title):
        title=item(dict(title_category=enum(rules.CATEGORIES),title_information_insufficient={'type':'boolean'}))
    else:
        title=item(dict(title_category=NULL,title_information_insufficient=enum([True])),
            'not_assessable','missing_text' if post.title is None else 'blank_text')
    bodies=[]
    if readable(post.body):
        for state in ('text_available','image_dependent'):
            for score in (0,1,2):
                bodies.append(item(body_answers(state,score,
                    enum(rules.BRANDS) if score==2 else NULL,
                    {'type':'boolean'} if score==2 else NULL),note=EXPLANATION if state=='image_dependent' else TEXT))
        bodies.extend((item(body_answers('image_dependent',None),'not_assessable','unable_to_assess'),
                       item(body_answers('missing',None,promotion='uncertain'),'not_assessable','unable_to_assess',EXPLANATION)))
    else:
        bodies.append(item(body_answers('missing',None,promotion='uncertain'),'not_assessable',
                           'missing_text' if post.body is None else 'blank_text'))
    usable=sorted(c.observation_id for c in post.comments if readable(c.content))
    def comments(state,score,refs,status='assessed',reason=None,note=TEXT):
        return item(dict(comments_content_state=enum([state]),comments_relevance_score=enum([score]),
                         selected_comment_refs=refs),status,reason,note)
    empty=dict(type='array',items={'type':'integer'},maxItems=0)
    variants=[]
    if usable:
        variants.extend(comments('available',score,empty) for score in (0,1))
        variants.append(comments('available',2,dict(type='array',items=enum(usable),minItems=1,maxItems=len(usable))))
    if post.comments:
        variants.append(comments('unreadable',None,empty,'not_assessable','unable_to_assess',EXPLANATION if usable else TEXT))
    else:
        variants.append(comments('none_frozen',None,empty,'not_assessable','unable_to_assess'))
    return obj(dict(title=title,body={'anyOf':bodies},comments_section={'anyOf':variants}))


def response_format(post):
    return dict(type='json_schema',json_schema=dict(name=f'marketlens_{rules.SCHEMA}_{PROFILE}',strict=True,schema=schema_for(post)))


def comments_source_state(post):
    """AI availability is observed input metadata, not a model assessment."""
    if any(isinstance(c.content,str) and c.content.strip() for c in post.comments):return 'available'
    return 'unreadable' if post.comments else 'none_frozen'


def source_bound_comments(post):
    """New AI protocol only. Historical and Human exception rules stay intact."""
    state=comments_source_state(post)
    variants=schema_for(post)['properties']['comments_section']['anyOf']
    return {'anyOf':[v for v in variants if
        v['properties']['labels']['properties']['answers']['properties']['comments_content_state']['enum']==[state]]}


def validate_comments_source(item,post):
    if item['labels']['answers']['comments_content_state']!=comments_source_state(post):
        raise ValueError('ai_comments_source_state_mismatch')
