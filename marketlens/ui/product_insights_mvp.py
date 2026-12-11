"""Shared rendering and formal publication lookup."""
import json
import re
from pathlib import Path
import streamlit as st
from marketlens.annotation.product_catalog_view import load_data

@st.cache_data(max_entries=4,ttl=60)
def read_data(path,stamp):return load_data(path)


def sentiment_bar(card):
    counts=card['sentiments'];ratios=card['ratios']
    st.html('<div style="display:flex;height:8px;border-radius:6px;overflow:hidden;background:#e5e7eb;margin:8px 0">'+''.join(
        f'<span style="width:{ratios[k]*100:.2f}%;background:{color}"></span>' for k,color in [('positive','#20976c'),('neutral','#9ca3af'),('negative','#e87973')])+'</div>')
    st.caption(f"🟢 正面 {counts['positive']}　⚪ 中性 {counts['neutral']}　🔴 负面 {counts['negative']}")
    if not card['sentiment_denominator']:st.caption('暂无可纳入情感比例的评价观点')


def catalog_path():
    from marketlens.batch.store import mvp_root
    requested=st.query_params.get('batch_run','')
    path=None; official=False
    if re.fullmatch('[a-f0-9]{32}',requested):
        pointer=mvp_root()/requested/'published.json'
        if pointer.is_file():official=True
        if pointer.is_file():path=Path(json.loads(pointer.read_text(encoding='utf8'))['insights'])
    if path is None:
        pointer=mvp_root()/'active_insights.json'
        if pointer.is_file():
            active=json.loads(pointer.read_text(encoding='utf8'))
            if active.get('preview') is False:path=Path(active['insights']);official=True
    return path,official
