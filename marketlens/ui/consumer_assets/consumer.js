const historyObservers = new WeakMap();
const historyRows = '.history-row:not(.heading)';
const visibleHistoryLimit = 6;

// Streamlit can unmount the entire component during a route/fragment switch.
// Own this transient overlay outside that tree so it survives those switches.
const historyLoadingId = 'marketlens-history-loading-overlay';
function showHistoryLoading(root, jobKey) {
    if (document.getElementById(historyLoadingId)) return false;
    const template = root.querySelector('.history-loading');
    if (!template) return false;
    const portal = document.createElement('div');
    portal.id = historyLoadingId;
    portal.dataset.jobKey = jobKey;
    const shadow = portal.attachShadow({mode:'open'});
    const colors = getComputedStyle(template);
    const style = document.createElement('style');
    style.textContent = `
        dialog {width:min(280px,calc(100% - 48px));padding:32px 24px;
            border:1px solid ${colors.borderTopColor};border-radius:16px;
            background:${colors.backgroundColor};color:${colors.color};
            text-align:center;font:600 16px/1.5 system-ui,'Microsoft YaHei',sans-serif;
            box-shadow:0 14px 50px #263b5d24;}
        dialog::backdrop {background:#263b5d29;}
        .history-loading-spinner {width:32px;height:32px;margin:0 auto 14px;
            border:3px solid #dce7f5;border-top-color:${colors.color};
            border-radius:50%;animation:spin .8s linear infinite;}
        @keyframes spin {to {transform:rotate(360deg)}}
        @media(prefers-reduced-motion:reduce){.history-loading-spinner{animation:none}}
    `;
    const dialog = template.cloneNode(true);
    dialog.removeAttribute('open');
    dialog.oncancel = event => event.preventDefault();
    shadow.append(style,dialog);
    document.body.append(portal);
    dialog.showModal();
    return true;
}

function finishHistoryLoading(data) {
    const portal = document.getElementById(historyLoadingId);
    if (!portal) return;
    // The action transport also redraws the old history screen before Python
    // dispatches navigation. That redraw is not a result-ready acknowledgement.
    if (!(data.screen === 'results' && !data.restore_needed && data.job_key === portal.dataset.jobKey)
        && data.screen !== 'error' && !data.navigation_error) return;
    // Wait until replacement content has had a chance to paint.
    requestAnimationFrame(() => requestAnimationFrame(() => {
        if (document.getElementById(historyLoadingId) === portal) {
            portal.shadowRoot.querySelector('dialog')?.close();
            portal.remove();
        }
    }));
}

function resizeHistory(list) {
    const rows = [...list.querySelectorAll(historyRows + ':not([hidden])')];
    if (rows.length <= visibleHistoryLimit) {
        list.style.maxHeight = '';
        return;
    }
    const heading = list.querySelector('.heading');
    const height = rows.slice(0, visibleHistoryLimit).reduce(
        (total, row) => total + row.getBoundingClientRect().height,
        heading.getBoundingClientRect().height,
    );
    list.style.maxHeight = height + 'px';
}

export default function(component) {
    const {parentElement, data, setTriggerValue} = component;
    const root = parentElement.querySelector('#ml-app');
    const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    if(data.screen==='results' && data.restore_needed) {
        let saved={};
        try {saved=JSON.parse(sessionStorage.getItem('marketlens-live-view:'+data.job_key))||{};} catch {}
        setTriggerValue('action',{action:'restore-view',value:saved,nonce:crypto.randomUUID()});
        // Preserve the loading animation through the state-restoration rerun.
        if (document.getElementById(historyLoadingId)) return;
    } else if(data.job_key && data.view_state) {
        try {sessionStorage.setItem('marketlens-live-view:'+data.job_key,JSON.stringify(data.view_state));} catch {}
    }
    if (root.dataset.token !== data.token) {
        const previousScroll = window.scrollY;
        historyObservers.get(root)?.disconnect();
        historyObservers.delete(root);
        root.innerHTML = data.html;
        root.className = data.detail ? 'detail-open' : data.screen === 'native' ? 'native-mode' : '';
        root.dataset.token = data.token;
        if (data.screen === 'home') initializeSearch();
        const historyList = root.querySelector('.history-list');
        if (historyList) {
            resizeHistory(historyList);
            const observer = new ResizeObserver(() => resizeHistory(historyList));
            observer.observe(historyList);
            historyObservers.set(root, observer);
        }
        requestAnimationFrame(() => {
            const bar = root.querySelector('.detail-selection');
            if (bar) root.style.setProperty('--detail-bar-height', bar.getBoundingClientRect().height + 'px');
            let nextScroll=data.scroll === 'top' ? 0 : previousScroll;
            if(data.scroll==='list') {
                try {nextScroll=Number(sessionStorage.getItem('marketlens-live-list-scroll:'+data.job_key))||0;} catch {}
            }
            window.scrollTo({top:nextScroll, behavior:'instant'});
        });
    }
    const live = root.querySelector('#live-progress');
    if (live && data.progress) {
        const open = live.querySelector('.unsuccessful-dialog[open]');
        const scroll = open?.querySelector('.table-scroll').scrollTop;
        live.innerHTML = data.progress;
        const replacement = live.querySelector('.unsuccessful-dialog');
        if (open && replacement) {
            replacement.showModal();
            replacement.querySelector('.table-scroll').scrollTop = scroll;
        }
    }
    // Keep the snapshot list stable while the fragment polls real progress.
    const fresh = root.querySelector('#new-posts');
    if (fresh && data.new_posts != null) fresh.textContent = data.new_posts > 0 ? `有 ${data.new_posts} 篇新增帖子，点击更新列表后查看。` : '列表已更新，仅显示成功采集的帖子。';
    root.querySelectorAll('[data-requires-finished]').forEach(button => button.disabled = !!data.active || !data.selected_count);
    finishHistoryLoading(data);
    function config() {
        const category = root.querySelector('#category');
        if (!category) return null;
        return {category:category.value.trim(), sorts:[...root.querySelectorAll('[data-kind="sort"]:checked')].map(n=>n.value), keywords:[...root.querySelectorAll('[data-kind="word"]:checked')].map(n=>Number(n.value))};
    }
    function emit(action, value = null, extra = {}) {
        setTriggerValue('action', {action,value,config:config(),nonce:crypto.randomUUID(),...extra});
    }
    function closePostPreviews(except = null) {
        root.querySelectorAll('.ml-post-preview [aria-expanded="true"]').forEach(control => {
            if (!except?.contains(control)) control.setAttribute('aria-expanded','false');
        });
    }
    function dismissPostPreview(preview) {
        const control = preview.querySelector('[data-analysis-posts]');
        control.setAttribute('aria-expanded','false');
        preview.dataset.dismissed = '';
        control.focus();
    }
    root.onpointerout = event => {
        const preview = event.target.closest('.ml-post-preview[data-dismissed]');
        if (preview && !preview.contains(event.relatedTarget)) delete preview.dataset.dismissed;
    };
    root.onkeydown = event => {
        const preview = event.target.closest('.ml-post-preview');
        if (event.key === 'Escape' && preview) dismissPostPreview(preview);
    };
    root.onclick = event => {
        const preview = event.target.closest('.ml-post-preview');
        if (data.screen === 'analysis-history') closePostPreviews(preview);
        if (event.target.closest('[data-analysis-post-close]')) {
            dismissPostPreview(preview);
            return;
        }
        const postControl = event.target.closest('[data-analysis-posts]');
        if (postControl) {
            if (postControl.getAttribute('aria-expanded') === 'true') dismissPostPreview(preview);
            else {
                delete preview.dataset.dismissed;
                postControl.setAttribute('aria-expanded','true');
            }
            return;
        }
        const nav = event.target.closest('a[href]');
        if (nav && !nav.hasAttribute('data-external')) {
            const route = nav.dataset.nav;
            if (route && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) { event.preventDefault(); emit('nav',route); return; }
        }
        const failureTrigger = event.target.closest('[data-open-unsuccessful]');
        if (failureTrigger) {
            failureTrigger.closest('.progress').querySelector('.unsuccessful-dialog').showModal();
            return;
        }
        const failureClose = event.target.closest('[data-close-unsuccessful]');
        if (failureClose) {
            const dialog = failureClose.closest('.unsuccessful-dialog');
            dialog.close();
            dialog.closest('.progress').querySelector('[data-open-unsuccessful]').focus();
            return;
        }
        const button = event.target.closest('button[data-action]');
        if (!button || button.disabled) return;
        const action = button.dataset.action;
        if (action === 'insight-source') {
            button.textContent = '正在打开快照…';
            button.disabled = true;
        }
        if (action === 'open-job') {
            if (document.getElementById(historyLoadingId)) return;
            if (showHistoryLoading(root,button.dataset.value)) {
                // Give the browser a paint before starting the server round trip.
                requestAnimationFrame(() => requestAnimationFrame(() => emit(action,button.dataset.value)));
                return;
            }
        }
        if(action==='preview') {
            try {sessionStorage.setItem('marketlens-live-list-scroll:'+data.job_key,String(window.scrollY));} catch {}
        }
        if (action === 'close-dialog') { root.querySelector('dialog').close(); emit('cancel-pending'); return; }
        if (action === 'dismiss-login-result') {
            button.closest('dialog').close();
            emit(action);
            return;
        }
        if (action === 'show-key') {
            const key=root.querySelector('#live-api-key'); key.type=key.type==='password'?'text':'password';
            button.textContent=key.type==='password'?'显示':'隐藏'; return;
        }
        if (action === 'save-key' || action === 'test-key') {
            root.querySelectorAll('[data-action="test-key"], [data-action="save-key"]')
                .forEach(control => control.disabled = true);
            button.textContent = action === 'test-key' ? '正在测试…' : '正在保存…';
            emit(action, null, {api_key:root.querySelector('#live-api-key').value});
            return;
        }
        if (action === 'login-qr' || action === 'login-check') {
            root.querySelectorAll('[data-action="login-qr"], [data-action="login-check"]')
                .forEach(control => control.disabled = true);
            button.textContent = '正在检查登录…';
        }
        emit(action,button.dataset.value);
        if (['start','resume','retry'].includes(action)) button.disabled=true;
    };
    root.onchange = event => {
        const input=event.target;
        if (input.matches('[data-insight-sort]')) emit('insight-sort',input.value);
        if (input.matches('[data-action="choose"]')) emit('choose',input.dataset.value,{checked:input.checked});
        if (input.id==='page-all') emit('choose-page',null,{checked:input.checked});
        if (input.id==='page-select') emit('page',Number(input.value));
    };
    root.oninput = event => {
        if (event.target.id !== 'history-search') return;
        const query = event.target.value.trim().normalize('NFKC').toLowerCase();
        let found = false;
        root.querySelectorAll(historyRows).forEach(row => {
            const product = row.querySelector('strong').textContent.normalize('NFKC').toLowerCase();
            row.hidden = !product.includes(query);
            if (!row.hidden) found = true;
        });
        root.querySelector('#history-no-match').hidden = found;
        const list = root.querySelector('.history-list');
        list.hidden = !found;
        resizeHistory(list);
        list.scrollTop = 0;
    };
    root.onsubmit = event => {
        event.preventDefault();
        if (event.target.matches('[data-insight-search]')) {
            emit('insight-query',event.target.elements.query.value);
        } else if (root.querySelector('#start') && !root.querySelector('#start').disabled) emit('start');
    };
    const dialog=root.querySelector('dialog[data-open]');
    if (dialog?.classList.contains('settings-login-dialog')) {
        dialog.oncancel = () => emit('dismiss-login-result');
    }
    if (dialog && !dialog.open) dialog.showModal();
    function initializeSearch() {
        const draft=data.draft;
        const category=root.querySelector('#category');
        category.value=draft.category;
        const options=(kind,values,selected)=>values.map((text,i)=>`<label class="option"><input type="checkbox" data-kind="${kind}" value="${kind==='sort'?esc(text):i}" ${selected.includes(kind==='sort'?text:i)?'checked':''}><span>${esc(text)}</span></label>`).join('');
        root.querySelector('#sort-options').innerHTML=options('sort',data.sorts,draft.sorts);
        root.querySelector('#word-options').innerHTML=options('word',data.suffixes.map(s=>(category.value||'产品')+s),draft.keywords);
        function update() {
            const state=config(), w=state.keywords.length,s=state.sorts.length;
            root.querySelector('#word-count').textContent=w;
            root.querySelector('#sort-count').textContent=s;
            root.querySelector('#combo-count').textContent=w*s;
            root.querySelector('#hit-limit').textContent=w*s*20;
            root.querySelector('#start').disabled=!(state.category&&w&&s);
            root.querySelector('#search-helper').textContent=!state.category?'请输入产品名称。':!w||!s?'请至少选择一种排序和一个关键词。':'搜索与采集阶段不调用 AI 模型。';
            root.querySelectorAll('#word-options span').forEach((node,i)=>node.textContent=(category.value.trim()||'产品')+data.suffixes[i]);
            root.querySelector('#clear-category').hidden=!category.value;
            root.querySelectorAll('[data-select]').forEach(button=>{
                const inputs=[...root.querySelectorAll(`[data-kind="${button.dataset.select}"]`)];
                button.textContent=inputs.every(n=>n.checked)?'取消全选':'全选';
            });
        }
        category.oninput=update;
        root.querySelector('#clear-category').onclick=()=>{category.value='';update();category.focus();};
        root.querySelectorAll('[data-kind]').forEach(input=>input.addEventListener('change',update));
        root.querySelectorAll('[data-select]').forEach(button=>button.onclick=()=>{
            const inputs=[...root.querySelectorAll(`[data-kind="${button.dataset.select}"]`)];
            const checked=!inputs.every(input=>input.checked);inputs.forEach(input=>input.checked=checked);update();
        });
        update();
    }
}
