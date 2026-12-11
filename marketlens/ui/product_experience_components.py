"""Flat product browsing and on-demand frozen evidence inside the existing app."""
from html import escape
import json,math,os
from pathlib import Path
import streamlit as st
from marketlens.annotation.product_experience import experience_projection,experience_brands,experience_statistics,version_options,version_slice
from marketlens.annotation.product_catalog_view import EXPERIENCES, KIND_LABELS, SECTIONS, countable, trusted_link


def reset_filters():
    st.session_state.mvp_selected=None;st.session_state.mvp_page=1
    st.session_state.mvp_selected_brand=None;st.session_state.mvp_brand_page=1
    reset_detail()


def reset_detail():
    for key in ('mvp_version','mvp_aspect','mvp_section','mvp_evidence_source','mvp_evidence_claim'):
        st.session_state.pop(key,None)


def open_product(uid):
    reset_detail();st.session_state.mvp_selected=uid


def open_brand(brand_key):
    open_product(None)
    st.session_state.mvp_selected_brand=brand_key
    if brand_key is not None:st.session_state.mvp_page=1


def choose_evidence(post_id,source_id,claim_key):
    st.session_state.mvp_evidence_source=(post_id,source_id)
    st.session_state.mvp_evidence_claim=claim_key

def open_collection_source(job,pin):
    st.session_state.return_analysis=st.query_params.get('analysis')
    st.query_params.pop('analysis',None);st.query_params['job']=job
    st.session_state.preview_post=f"{pin['post_id']}:{pin['snapshot_id']}"


def conditions_text(conditions):
    return ' · '.join(str(c.get('name') or '使用条件')+'：'+str(c['value']) for c in conditions or []
                     if isinstance(c,dict) and c.get('value') is not None)


def clear_evidence():
    st.session_state.pop('mvp_evidence_source',None)
    st.session_state.pop('mvp_evidence_claim',None)


def source_links(data):
    links=dict(data.get('source_links') or {})
    configured=os.environ.get('MARKETLENS_EXPERIENCE_BUNDLE')
    if configured and Path(configured).is_file():
        bundle=json.loads(Path(configured).read_text(encoding='utf8'))
        hashes={p.get('dataset',{}).get('manifest_sha256') for p in data['posts']}
        if bundle.get('dataset_manifest_sha256') in hashes:
            for pid,entry in bundle.get('source_links',{}).items():
                if not trusted_link(links.get(pid,{}).get('url')) and trusted_link(entry.get('url')):links[pid]=entry
    return links


def stats(card,bar):
    st.write(f"**{card['independent_discussion_sources']}** 个独立讨论来源 · "
             f"**{card['independent_opinion_sources']}** 个独立评价来源 · **{card['post_count']}** 篇帖子")
    bar(card)


def source_panel(facts,data,links):
    chosen=st.session_state.get('mvp_evidence_source')
    rows=[f for f in facts if (f['post_id'],f['source_id'])==chosen]
    if not rows:return
    selected=next((f for f in rows if f['claim_key']==st.session_state.get('mvp_evidence_claim')),rows[0])
    with st.container(border=True):
        label={'title':'原始帖子标题','body':'原始帖子正文','tag':'原始标签'}.get(selected['source'].get('source_type'),'原始评论')
        st.markdown('#### '+label)
        st.text(selected['source']['text'])
        quote=selected['claim'].get('quote')
        if quote==selected['source']['text']:st.caption('原文证据：与上方全文相同。')
        elif quote:st.caption('该观点对应的原文证据');st.text(quote)
        else:st.caption('原始提取未提供 quote。')
        title=next((p.get('title') for p in data['posts'] if p['post_id']==selected['post_id']),None)
        if title:st.caption('原帖：'+title)
        if selected.get('parent_source'):
            st.caption('父评论上下文（不是当前回复自己的证据）');st.text(selected['parent_source']['text'])
        if len(rows)>1:
            st.caption('该评论在当前范围内的其他观点')
            for f in rows:
                if f['claim_key']!=selected['claim_key']:st.write('· '+str(f['claim'].get('summary') or '未提供'))
        st.caption('来源 '+selected['source_id']+' · Post '+selected['post_id'])
        if data.get('mvp_collection_job'):
            pin=next((p for p in data.get('mvp_selected_pins',[]) if p['source_post_id']==selected['post_id']),None)
            if pin:st.button('在应用内查看完整帖子',key='collection_source_'+selected['claim_key'],on_click=open_collection_source,args=(data['mvp_collection_job'],pin))
        url=trusted_link(links.get(selected['post_id'],{}).get('url'))
        if url:st.link_button('查看小红书原帖',url,icon=':material/open_in_new:')
        else:st.caption('未保存可核验原帖链接，暂无法跳转；完整原文与来源 ID 已保留。')
        with st.popover('数据与审核信息'):
            st.caption('AI-generated / Not human-verified · 身份确认与观点审核分别记录')
            st.json({k:selected.get(k) for k in ('claim_key','claim','entity_id','validator_status','record_checks',
                'identity_status','aspect_mapping','publication_status','publication_reasons','semantic_review','target_records')})


def detail(card,data,bar):
    st.button('← 返回品牌下的产品',key='mvp_back',on_click=open_product,args=(None,))
    st.subheader(card['display_name']);st.caption(' / '.join(x for x in (card['display_brand'],card.get('display_brand_en'),card['category']) if x))
    options=['全部版本']+version_options(card)
    if st.session_state.get('mvp_version') not in options:st.session_state.pop('mvp_version',None)
    version=st.selectbox('查看代际或版本',options,key='mvp_version',on_change=clear_evidence)
    scope=version_slice(card,version)
    if version!='全部版本':st.caption(f"产品整体有 {card['comment_count']} 个独立讨论来源、{card['claim_count']} 条记录。下方仅统计 {version}。")
    stats(scope,bar)
    st.caption(f"{scope['opinion_count']} 条评价 · {scope['behavior_count']} 条行为、比较及其他记录 · 观点数≠评论数≠消费者人数")
    if not scope['evidence']:st.info('已有产品提及，暂无可统计评价。')
    section=st.radio('讨论内容',SECTIONS,horizontal=True,key='mvp_section',on_change=clear_evidence)
    groups={g['key']:g for g in scope['discussion_groups'] if g['section']==section}
    options=['全部属性',*groups]
    if st.session_state.get('mvp_aspect') not in options:st.session_state.pop('mvp_aspect',None)
    aspect=st.selectbox('评价属性',options,format_func=lambda key:groups[key]['label'] if key in groups else key,
                       key='mvp_aspect',on_change=clear_evidence)
    if not groups:st.caption('当前范围内暂无此类信息，可切换上方讨论内容。')
    evidence={f['claim_key']:f for f in scope['evidence']}
    for key, group in groups.items():
        if aspect!='全部属性' and key!=aspect:continue
        sent=group['sentiments']
        sentiment = (f" · 正面 {sent.get('positive',0)} / 中性 {sent.get('neutral',0)} / 负面 {sent.get('negative',0)}"
                     if sent else '')
        exp=st.expander(f"{group['label']} · {group['claim_count']} 条观点 · {group['source_count']} 个来源{sentiment}",
                        expanded=aspect==key,key='mvp_attr_'+str(card['entity_id'])+'_'+key,on_change='rerun')
        if exp.open:
            with exp:
                for claim_key in group['claim_keys']:
                    f=evidence[claim_key]
                    c=f['claim'];label={'positive':'正面','neutral':'中性','negative':'负面'}.get(c.get('sentiment'),'情感未明确')
                    if not countable(f):label=KIND_LABELS.get(c['kind'],'其他记录')
                    st.button(label+' · '+str(f.get('quote') or '原始观点未提供'),key='mvp_claim_'+f['claim_key'],
                        on_click=choose_evidence,args=(f['post_id'],f['source_id'],f['claim_key']),width='stretch')
                    conditions=conditions_text(c.get('conditions'))
                    st.caption(f['source_id']+(' · '+conditions if conditions else ''))
                    if f['claim_key']==st.session_state.get('mvp_evidence_claim'):
                        source_panel(scope['evidence'],data,source_links(data))
    technical=st.expander('产品数据与审核信息',key='mvp_technical',on_change='rerun')
    if technical.open:
        with technical:
            st.caption('AI-generated / Not human-verified · 身份已核验' if scope['verified_identity'] else 'AI-generated / Not human-verified · 含待核验身份')
            st.json(dict(display_group_id=card['display_group_id'],entity_id=card['entity_id'],main_grouping=card.get('main_grouping'),
                         brand_mapping_evidence=card.get('brand_mapping_evidence'),versions=[dict(entity_id=c['entity_id'],model=c.get('model'),generation=c.get('generation'),variant=c.get('variant')) for c in card['subitems']]))
            if scope.get('pending_records'):st.caption(f"另保留 {len(scope['pending_records'])} 条待复核记录，不计入普通情感比例。")
            if scope.get('appearances'):
                st.caption('原始产品提及')
                for m in scope['appearances']:
                    st.caption(m['post_id']+' · '+m['source_id']);st.text(m.get('text') or m['surface'])


def render_catalog(data,bar):
    query=st.text_input('搜索品类、品牌、产品或已有别名',value=data.get('target_category','粉底液'),key='mvp_query',on_change=reset_filters)
    confirmed=st.checkbox('仅已确认身份',key='mvp_confirmed',on_change=reset_filters)
    cards=experience_projection(data,query,confirmed)
    brands={c['display_brand_id']:c['display_brand'] for c in cards}
    options=['全部品牌']+sorted(brands,key=lambda uid:(brands[uid],uid))
    if st.session_state.get('mvp_brand_filter') not in options:st.session_state.pop('mvp_brand_filter',None)
    brand=st.selectbox('品牌筛选',options,format_func=lambda uid:brands.get(uid,uid),key='mvp_brand_filter',on_change=reset_filters)
    if brand!='全部品牌':cards=[c for c in cards if c['display_brand_id']==brand]
    totals=experience_statistics(cards)
    st.caption(f"{len(cards)} 个产品或未明确产品集合 · {totals['independent_discussion_sources']} 个独立讨论来源 · "
               f"{totals['independent_opinion_sources']} 个独立评价来源")
    brand_groups=experience_brands(cards)
    selected_brand=next((b for b in brand_groups if b['brand_key']==st.session_state.get('mvp_selected_brand')),None)
    if selected_brand is None:
        st.session_state.mvp_selected_brand=None
        st.session_state.mvp_selected=None
        if not brand_groups:
            st.info('没有名称匹配结果。可以尝试“粉底液”、品牌或已有产品别名。');return
        st.subheader('讨论中的品牌')
        st.caption(f"{len(brand_groups)} 个品牌名称组 · 按独立讨论来源数排序")
        pages=list(range(1,math.ceil(len(brand_groups)/12)+1))
        if st.session_state.get('mvp_brand_page',1) not in pages:st.session_state.mvp_brand_page=1
        page=st.selectbox('品牌页码',pages,key='mvp_brand_page',persist_state='page')
        for b in brand_groups[(page-1)*12:page*12]:
            with st.container(border=True):
                with st.container(horizontal=True,vertical_alignment='center'):
                    st.markdown('#### '+escape(b['display_name']))
                    st.button('查看品牌下的产品',key='mvp_brand_open_'+b['brand_key'],on_click=open_brand,args=(b['brand_key'],))
                st.caption(' · '.join(x for x in (b.get('brand_en'),f"{len(b['children'])} 个主产品或未明确产品集合",'身份已核验' if b['verified_identity'] else '含 AI 候选') if x))
                stats(b,bar)
                labels=[g['label'] for g in b['discussion_groups'] if g['section']==EXPERIENCES]
                st.caption(' · '.join(labels[:3]) or '暂无可统计的使用体验')
        return
    cards=selected_brand['children']
    st.button('← 返回品牌列表',key='mvp_back_brands',on_click=open_brand,args=(None,))
    st.caption('品牌：'+selected_brand['display_name']+' · 产品详情内可继续查看代际与版本')
    chosen=st.session_state.get('mvp_selected');card=next((c for c in cards if c['entity_id']==chosen),None)
    if card:detail(card,data,bar);return
    if chosen:st.session_state.mvp_selected=None
    if not cards:st.info('没有名称匹配结果。可以尝试“粉底液”、品牌或已有产品别名。');return
    st.subheader(selected_brand['display_name']+' · 主产品')
    st.caption('按去重相关评论数展示，不是推荐排名。')
    pages=list(range(1,math.ceil(len(cards)/12)+1))
    if st.session_state.get('mvp_page',1) not in pages:st.session_state.mvp_page=1
    page=st.selectbox('页码',pages,key='mvp_page',persist_state='page')
    for card in cards[(page-1)*12:page*12]:
        with st.container(border=True):
            with st.container(horizontal=True,vertical_alignment='center'):
                st.markdown('#### '+escape(card['display_name']))
                st.button('查看评价',key='mvp_open_'+card['entity_id'],on_click=open_product,args=(card['entity_id'],))
            st.caption(' / '.join(x for x in (card.get('display_brand_en'),card['category']) if x)+(' · 身份已核验' if card['verified_identity'] else ' · 含 AI 候选'))
            stats(card,bar)
            labels=[g['label'] for g in card['discussion_groups'] if g['section']==EXPERIENCES]
            st.caption(' · '.join(labels[:3]) or '暂无可统计的使用体验')
            if len(version_options(card))>1:st.caption('包含多个版本，可在详情筛选')
