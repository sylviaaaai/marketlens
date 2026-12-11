"""Explicit MCP login UI. QR images are session-only, never written to disk."""
import base64,os,re,time
import streamlit as st
from marketlens.adapters.xiaohongshu_mcp import XiaohongshuMCP,load_auth
from marketlens.research.mvp_collection import ROOT,locations
from scripts.phase1d_baseline_collect import single_writer

class OfflineMCP:
    def preflight(self):
        return dict(ready=False), None

    def login_qrcode(self):
        raise ValueError('离线环境暂未启用小红书连接')


def client():
    if os.environ.get('MARKETLENS_V05_OFFLINE') == '1':
        return OfflineMCP()
    return XiaohongshuMCP(load_auth(),timeout=30)

def parse_qr(response):
    if not response.ok:raise ValueError('获取二维码失败，请检查 MCP 连接后重试。')
    data=response.payload.get('data') or {}
    if data.get('is_logged_in') is True:return dict(logged_in=True)
    encoded=data.get('img')
    if not isinstance(encoded,str) or len(encoded)>4_000_000:raise ValueError('服务未返回有效二维码。')
    if encoded.startswith('data:image/'):
        _,encoded=encoded.split(',',1)
    try:picture=base64.b64decode(encoded,validate=True)
    except ValueError:raise ValueError('二维码编码无效。') from None
    if not picture.startswith((b'\x89PNG\r\n\x1a\n',b'\xff\xd8',b'GIF8',b'RIFF')):raise ValueError('服务未返回可显示的二维码图片。')
    timeout=data.get('timeout','4m')
    match=re.fullmatch(r'(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?',str(timeout))
    seconds=(int(match[1] or 0)*60+float(match[2] or 0)) if match else 240
    return dict(logged_in=False,image=picture,expires_at=time.time()+min(max(seconds,1),600))

def status():
    info,_=client().preflight()
    health=info.get('health',{});login=info.get('login',{})
    state=('logged_in' if info['ready'] else 'not_logged_in' if login.get('http_status')==200 and not login.get('error_type')
           else 'check_failed' if health.get('http_status')==200 and not health.get('error_type') else 'unavailable')
    # Keep only transport metadata for diagnostics; no QR/account/cookie payload.
    st.session_state.xhs_check_metadata={k:info.get(k) for k in ('health','login')}
    st.session_state.xhs_status=state;st.session_state.xhs_checked_at=time.time()
    if state=='logged_in':st.session_state.pop('xhs_qr',None)
    return state

@st.fragment(run_every='5s')
def render():
    st.subheader('连接小红书')
    st.write('使用小红书手机 App 扫码，在手机上确认登录。登录的是本机采集服务，与普通浏览器的登录状态分开。')
    st.caption('登录信息由原 MCP 服务保存在原有本机数据卷；MarketLens 不收集密码。二维码仅保留在当前页面会话。')
    # Login operations and collection share the original lock. Do not replace a
    # session while the collector is making calls against the same MCP service.
    data,_=locations()
    try:
        with single_writer(data):pass
    except OSError:
        st.info('采集正在运行，暂不切换登录。请等待当前请求完成或任务停止后再操作。');return
    if st.button('检查小红书连接',key='xhs_check'):
        with single_writer(data),st.spinner('检查连接和登录状态…'):status()
    if st.button('获取／更新登录二维码',key='xhs_get_qr'):
        st.session_state.pop('xhs_qr',None)
        try:
            with single_writer(data),st.spinner('正在向现有 MCP 获取二维码…'):
                qr=parse_qr(client().login_qrcode())
            st.session_state.xhs_status='logged_in' if qr['logged_in'] else 'not_logged_in'
            if not qr['logged_in']:st.session_state.xhs_qr=qr
        except (OSError,ValueError) as exc:st.error(str(exc))
    qr=st.session_state.get('xhs_qr')
    if qr:
        remaining=int(qr['expires_at']-time.time())
        if remaining<=0:
            st.session_state.pop('xhs_qr',None);st.warning('本次二维码已到期，请点击上方按钮重新获取。')
        else:
            st.image(qr['image'],width=280,alt='小红书 MCP 登录二维码')
            st.caption(f'约 {remaining} 秒后到期；更新二维码可能使之前的码失效。')
            auto=st.checkbox('自动检查扫码结果',value=True,key='xhs_auto_check')
            if st.button('我已扫码，检查登录',key='xhs_scanned') or (auto and time.time()-st.session_state.get('xhs_checked_at',0)>=8):
                with single_writer(data):status()
    current=st.session_state.get('xhs_status')
    if current=='logged_in':st.success('小红书已登录。返回搜索后，可恢复之前未完成的任务。')
    elif current=='not_logged_in':st.info('采集服务当前未登录，请获取二维码并在手机上确认。')
    elif current=='check_failed':st.warning('MCP 服务正常，但最近一次登录检查失败，暂时无法确认扫码结果。请点击“检查小红书连接”重试，无需立即更新二维码。')
    elif current=='unavailable':st.warning('服务未连接或健康检查失败，请确认本机 MCP 服务正在运行；这不等于账号未登录。')
    if st.session_state.get('xhs_checked_at'):
        st.caption('上次登录状态检查：'+time.strftime('%H:%M:%S',time.localtime(st.session_state.xhs_checked_at)))
    if current in ('check_failed','unavailable'):
        with st.expander('连接检查详情'):
            st.json(st.session_state.get('xhs_check_metadata',{}))
    st.caption('本页不会自动启动搜索、重新采集或调用 Qwen。')
