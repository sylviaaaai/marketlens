"""Stage A search-quality labels and frozen-text checks (guidelines v0.3).

No scoring algorithm, source mutation, or product-category-specific rules.
"""
SCHEMA = 'stage_a_search_v1'
CATEGORIES = ('review_test','experience','recommendation','warning','comparison',
              'collection','repurchase','purchase','question','other')
BODY_STATES = ('text_available','image_dependent','missing')
COMMENT_STATES = ('available','none_frozen','unreadable')
PROMOTION = ('present','not_found','uncertain')
BRANDS = ('zero','one_to_two','three_plus')


def score(value):
    return type(value) is int and value in (0,1,2)


def valid(kind,status,reason,a,note):
    """Exact JSON shapes; null is N/A, never an inferred zero/false."""
    if type(a) is not dict:return False
    if kind=='title':
        if set(a)!={'title_category','title_information_insufficient'}:return False
        if type(a['title_information_insufficient']) is not bool:return False
        if status=='assessed':return reason is None and a['title_category'] in CATEGORIES
        return (status=='not_assessable' and reason in ('missing_text','blank_text') and
                a['title_category'] is None and a['title_information_insufficient'] is True)
    if kind=='body':
        if set(a)!={'body_content_state','body_relevance_score','body_brand_count',
                    'body_has_product_evaluation','body_promotion_signal'}:return False
        state=a['body_content_state'];value=a['body_relevance_score']
        if state not in BODY_STATES or a['body_promotion_signal'] not in PROMOTION:return False
        if value is None:
            if (status!='not_assessable' or reason not in ('missing_text','blank_text','unable_to_assess') or
                state not in ('missing','image_dependent')):return False
            if state=='image_dependent' and reason!='unable_to_assess':return False
            if state=='missing' and a['body_promotion_signal']!='uncertain':return False
        elif not score(value) or status!='assessed' or reason is not None or state=='missing':return False
        if state=='image_dependent' and score(value) and not (isinstance(note,str) and note.strip()):return False
        if value==2 and type(value) is int:
            return a['body_brand_count'] in BRANDS and type(a['body_has_product_evaluation']) is bool
        return a['body_brand_count'] is None and a['body_has_product_evaluation'] is None
    if kind=='comments_section':
        if set(a)!={'comments_content_state','comments_relevance_score','selected_comment_refs'}:return False
        state=a['comments_content_state'];value=a['comments_relevance_score'];refs=a['selected_comment_refs']
        if state not in COMMENT_STATES or type(refs) is not list:return False
        if any(type(v) is not int or v<=0 for v in refs) or refs!=sorted(set(refs)):return False
        if state=='available':
            if not score(value) or status!='assessed' or reason is not None:return False
        elif value is not None or status!='not_assessable' or reason!='unable_to_assess':return False
        return bool(refs) if type(value) is int and value==2 else refs==[]
    return False


def validate_source(kind,a,text,comments,note):
    """Return a safe error code, or None. Called with verified frozen context."""
    readable=isinstance(text,str) and bool(text.strip())
    if kind=='title':
        if readable!=(a['title_category'] is not None):return 'assessment_source_mismatch'
    elif kind=='body':
        if not readable and a['body_content_state']!='missing':return 'assessment_source_mismatch'
        if readable and a['body_content_state']=='missing' and not (isinstance(note,str) and note.strip()):
            return 'assessment_explanation_required'
    elif kind=='comments_section':
        state=a['comments_content_state'];by_id={c.observation_id:c for c in comments}
        if (not comments)!=(state=='none_frozen'):return 'assessment_source_mismatch'
        usable={c.observation_id for c in comments if isinstance(c.content,str) and c.content.strip()}
        if state=='available' and not usable:return 'assessment_source_mismatch'
        if state=='unreadable' and usable and not (isinstance(note,str) and note.strip()):
            return 'assessment_explanation_required'
        if any(ref not in by_id or ref not in usable for ref in a['selected_comment_refs']):
            return 'comment_reference_invalid'
    return None


def frozen_scope_valid(kind,a,post):
    """SQLite-local guard: evidence belongs to this exact frozen Post scope."""
    if kind!='comments_section':return True
    ids=post['observation_ids']
    return ((not ids)==(a['comments_content_state']=='none_frozen') and
            set(a['selected_comment_refs']).issubset(ids))
