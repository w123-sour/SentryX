/* ============================================================
   颐养小伴 · 统一 SPA · Hash 路由
   ------------------------------------------------------------
   单入口 / 登录页 → 按角色跳 dashboard → 所有菜单可点
   未实现功能 → 渲染 .under-construction 占位组件
   ============================================================ */

// ===================== API 层 =====================
const API_BASE = location.origin;

function token() { return localStorage.getItem('token') || ''; }
function setToken(t) { localStorage.setItem('token', t); }

async function api(path, options = {}) {
    // POST/PATCH/PUT 幂等端点后端强制要求 Idempotency-Key header
    const method = (options.method || 'GET').toUpperCase();
    const needsIdempotency = ['POST', 'PATCH', 'PUT'].includes(method);
    const headers = {
        'Content-Type': 'application/json',
        ...(token() ? { Authorization: `Bearer ${token()}` } : {}),
        ...(needsIdempotency ? { 'Idempotency-Key': `${method}-${path}-${Date.now()}-${Math.random().toString(36).slice(2,8)}` } : {}),
        ...(options.headers || {}),
    };
    const res = await fetch(API_BASE + path, { ...options, headers });
    if (res.status === 401) { localStorage.clear(); location.hash = '#/login'; throw new Error('未授权'); }
    const json = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(json.error?.message || json.detail || `HTTP ${res.status}`);
    return json.data ?? json;
}
const http = {
    get:   (p, q) => api(p + (q ? '?' + new URLSearchParams(q).toString() : '')),
    post:  (p, b) => api(p, { method: 'POST', body: JSON.stringify(b) }),
    patch: (p, b) => api(p, { method: 'PATCH', body: JSON.stringify(b) }),
    del:   (p, b) => api(p, { method: 'DELETE', body: b ? JSON.stringify(b) : undefined }),
};

// ===================== Mock 数据 =====================
const MOCK = {
    orders: [
        { order_id:'order_001', elder_id:'elder_demo_a', kind:'missed_dose', status:'open', assignee_id:null, detail:'降压药 08:00 未确认，已重试 2 次', created_at:Date.now()-15*60000 },
        { order_id:'order_002', elder_id:'elder_demo_b', kind:'sensitive_event', status:'open', assignee_id:null, detail:'System One 检测到"头晕、站不稳"', created_at:Date.now()-5*60000 },
        { order_id:'order_003', elder_id:'elder_demo_c', kind:'health_alert', status:'in_progress', assignee_id:'staff_demo_a', detail:'昨夜血压 178/105，超过 yellow 阈值', created_at:Date.now()-2*3600000 },
    ],
    plans: [
        { plan_id:'plan_001', elder_id:'elder_demo_a', medication_label:'苯磺酸氨氯地平片 5mg', schedule_times:['08:00','20:00'], starts_on:'2026-12-01', status:'active', version:2 },
        { plan_id:'plan_002', elder_id:'elder_demo_a', medication_label:'二甲双胍 0.5g', schedule_times:['08:00','12:00','18:00'], starts_on:'2026-12-01', status:'active', version:1 },
    ],
    healthRecords: [
        { record_id:'hr_001', elder_id:'elder_demo_a', recorded_at:Date.now()-86400000, systolic:142, diastolic:88, sleep_hours:7.5, mood:'良好', chief_complaint:null, grade:'green', review_state:'none' },
        { record_id:'hr_002', elder_id:'elder_demo_a', recorded_at:Date.now()-172800000, systolic:178, diastolic:105, sleep_hours:5, mood:'一般', chief_complaint:'头晕', grade:'red', review_state:'pending_staff' },
        { record_id:'hr_003', elder_id:'elder_demo_a', recorded_at:Date.now()-259200000, systolic:138, diastolic:82, sleep_hours:8, mood:'良好', chief_complaint:null, grade:'green', review_state:'none' },
    ],
    elders: [
        { elder_id:'elder_demo_a', display_name:'王奶奶', status:'active', version:1 },
        { elder_id:'elder_demo_b', display_name:'李爷爷', status:'active', version:1 },
        { elder_id:'elder_demo_c', display_name:'张奶奶', status:'active', version:1 },
    ],
    media: [
        { media_id:'media_opera_01', media_type:'opera', title:'红楼梦·天上掉下个林妹妹', genre:'越剧', era:'1980s', duration_seconds:280, license_ref:'public_domain', status:'published', version:1 },
        { media_id:'media_movie_01', media_type:'movie', title:'地道战', genre:'抗战', era:'1965', duration_seconds:5820, license_ref:'public_domain', status:'published', version:1 },
    ],
};
const KIND_LABEL = { missed_dose:'漏服提醒', sensitive_event:'敏感事件', health_alert:'健康告警', help_request:'求助', identity_verify:'身份验证' };

// ===================== 状态 =====================
let state = { role: '', displayName: '', actorId: '' };

// ===================== 登录 =====================
async function doLogin(username, password) {
    const data = await http.post('/api/v1/auth/login', { username, password });
    setToken(data.access_token);
    // 登录接口只返回 token，再调 me 拿完整 actor（role/actor_id/elder_id）
    const me = await http.get('/api/v1/auth/me');
    state.role = me.role;
    state.displayName = username;
    state.actorId = me.actor_id;
    state.elderId = me.elder_id || null;
    localStorage.setItem('role', me.role);
    localStorage.setItem('name', username);
    localStorage.setItem('actor', me.actor_id);
    return roleHome(me.role);
}
function roleHome(role) {
    return ({
        staff:    '#/nurse/orders',
        doctor:   '#/doctor/health',
        operator: '#/operator/elders',
        family:   '#/family/report',
    })[role] || '#/login';
}
function logout() { localStorage.clear(); location.hash = '#/login'; }

// ===================== 守卫 =====================
async function ensureAuth() {
    if (!token()) return '#/login';
    try {
        const ctx = await http.get('/api/v1/auth/me');
        state.role = ctx.role;
        state.displayName = ctx.display_name || ctx.actor_id;
        state.actorId = ctx.actor_id;
        state.elderId = ctx.elder_id || null; // ★ 刷新恢复也要带 elder_id，否则家属日报页拿不到绑定长者
        localStorage.setItem('role', ctx.role);
        localStorage.setItem('name', state.displayName);
        localStorage.setItem('actor', state.actorId);
        return null;
    } catch { localStorage.clear(); return '#/login'; }
}

// ===================== 路由表 =====================
// { hash: [允许角色, 页面渲染函数, 页面标题] }
const ROUTES = {
    'login':    [null,       renderLogin,          '登录'],
    // 护工
    'nurse/orders':   [['staff'],            renderNurseOrders,   '工单看板'],
    'nurse/meds':     [['staff'],            renderNurseMeds,     '用药计划'],
    'nurse/health':   [['staff'],            renderNurseHealth,   '健康异常'],
    'nurse/profile':  [['staff'],            renderNurseProfile,  '我的'],
    // 医生
    'doctor/health':  [['doctor'],           renderDoctorHealth,  '健康趋势'],
    'doctor/meds':    [['doctor'],           renderDoctorMeds,    '用药管理'],
    'doctor/review':  [['doctor'],           renderDoctorReview,  '变更审批'],
    'doctor/hitl':    [['doctor'],           renderDoctorHITL,    '健康复核'],
    // 运营
    'operator/elders':   [['operator'],  renderOperatorElders,   '长者'],
    'operator/rooms':    [['operator'],  renderOperatorRooms,    '房间'],
    'operator/devices':  [['operator'],  renderOperatorDevices,  '设备'],
    'operator/personas': [['operator'],  renderOperatorPersonas, '人设'],
    'operator/access':   [['operator'],  renderOperatorAccess,   '权限绑定'],
    'operator/media':    [['operator'],  renderOperatorMedia,    '媒体资源'],
    'operator/voiceprints':[['operator','staff'], renderOperatorVoiceprints, '声纹管理'],
    // 家属
    'family/report': [['family'],            renderFamilyReport,    '每日日报'],
};

// ===================== 路由引擎 =====================
async function route() {
    let hash = location.hash.replace(/^#\//, '').replace(/\/$/, '');
    if (!hash) hash = 'login';

    // 登录页无需守卫
    if (hash === 'login') { renderLogin(); return; }

    // 认证守卫
    const redirect = await ensureAuth();
    if (redirect) { location.hash = '#/login'; return; }

    // 查路由
    const entry = ROUTES[hash];
    if (!entry) { location.hash = roleHome(state.role); return; }

    const [allowedRoles, renderer, title] = entry;

    // 角色守卫
    if (allowedRoles && !allowedRoles.includes(state.role)) {
        location.hash = roleHome(state.role); return;
    }

    // 渲染
    document.title = `颐养小伴 · ${title}`;
    renderShell(title, hash, renderer);
}

window.addEventListener('hashchange', route);

// ES module 作用域：onclick 内联处理函数必须显式挂 window
// 否则 `onclick="claimOrder()"` 会报 ReferenceError
Object.assign(window, {
    claimOrder, closeOrder,          // 护工：健康异常 认领/关闭工单
    showOrderDetail, closeOrderModal, // 护工：工单详情真接口弹窗
    // requestChange / submitChange 以 window.requestChange= 形式定义并挂载，无需在此重复引用
    reviewChange, doctorRequestChange, // 医生：变更审批 审批通过/发起申请
    resolveHealthRecord, openHitlReview, // 医生：健康复核 HITL
});

// ===================== Shell 布局 =====================
function renderShell(pageTitle, currentHash, contentFn) {
    // 侧边栏配置：按角色分组
    const nav = {
        staff: [
            { g:'工单', items:[
                { t:'工单看板', h:'nurse/orders', i:'📋' },
                { t:'用药计划', h:'nurse/meds', i:'💊' },
                { t:'健康异常', h:'nurse/health', i:'❤️' },
            ]},
            { g:'配置', items:[
                { t:'声纹管理', h:'operator/voiceprints', i:'🎤' },
            ]},
            { g:'设置', items:[
                { t:'我的', h:'nurse/profile', i:'👤' },
            ]},
        ],
        doctor: [
            { g:'临床', items:[
                { t:'健康趋势', h:'doctor/health', i:'📈' },
                { t:'用药管理', h:'doctor/meds', i:'💊' },
                { t:'变更审批', h:'doctor/review', i:'📝' },
                { t:'健康复核', h:'doctor/hitl', i:'🩺' },
            ]},
        ],
        operator: [
            { g:'资源', items:[
                { t:'长者', h:'operator/elders', i:'👴' },
                { t:'房间', h:'operator/rooms', i:'🏠' },
                { t:'设备', h:'operator/devices', i:'📱' },
                { t:'人设', h:'operator/personas', i:'🎭' },
            ]},
            { g:'配置', items:[
                { t:'权限绑定', h:'operator/access', i:'🔐' },
                { t:'媒体资源', h:'operator/media', i:'🎬' },
                { t:'声纹管理', h:'operator/voiceprints', i:'🎤' },
            ]},
        ],
        family: [
            { g:'家庭', items:[
                { t:'每日日报', h:'family/report', i:'📮' },
            ]},
        ],
    }[state.role] || [];

    document.body.className = 'role-' + state.role;

    const app = document.getElementById('app');
    app.innerHTML = `
<div class="app">
    <aside class="sidebar">
        <div class="sidebar-logo">颐养小伴</div>
        ${nav.map(g => `
            <div class="nav-group">
                <div class="nav-group-title">${g.g}</div>
                ${g.items.map(it => `
                    <div class="nav-item ${currentHash === it.h ? 'active' : ''}" data-h="${it.h}">
                        <span>${it.i}</span>${it.t}
                    </div>
                `).join('')}
            </div>
        `).join('')}
    </aside>
    <main class="main">
        <div class="topbar">
            <div>
                <div class="page-title">${pageTitle}</div>
                <div class="page-sub">角色：${roleLabel(state.role)} · ${state.displayName}</div>
            </div>
            <div class="user-badge">
                <span class="role-pill">${state.role}</span>
                <span>${state.displayName}</span>
                <button class="btn btn-outline btn-sm" id="btn-logout">退出</button>
            </div>
        </div>
        <div id="page-content"></div>
    </main>
</div>
<div class="modal-backdrop" id="order-modal" style="display:none;"></div>`;

    // 绑定 nav 点击
    app.querySelectorAll('.nav-item').forEach(n => {
        n.onclick = () => { location.hash = '#/' + n.dataset.h; };
    });
    document.getElementById('btn-logout').onclick = logout;

    // 渲染具体页面内容
    contentFn();
}

function roleLabel(r) { return ({ staff:'护工', doctor:'医生', operator:'运营', family:'家属' })[r] || r; }

// ===================== 登录页 =====================
function renderLogin() {
    document.title = '颐养小伴 · 登录';
    document.body.className = '';
    const app = document.getElementById('app');
    app.innerHTML = `
<div class="login-wrap">
    <div class="login-card">
        <div class="login-logo">🏥</div>
        <div class="login-title">颐养小伴</div>
        <div class="login-sub">3D 数字人语音陪伴工单智能体 · 管理后台</div>
        <div class="form-group">
            <label class="form-label">账号</label>
            <input id="inp-user" class="form-input" placeholder="如 staff_demo_a">
        </div>
        <div class="form-group">
            <label class="form-label">密码</label>
            <input id="inp-pass" class="form-input" type="password" placeholder="如 teach-staff-a">
        </div>
        <button class="btn btn-primary" id="btn-login">登录</button>
        <div class="error-msg" id="err"></div>
        <div class="login-hint">
            <strong>演示账号（见 platform/seed.py）：</strong><br>
            · 护工 <code>staff_demo_a</code> / <code>teach-staff-a</code> · building_a 权限<br>
            · 医生 <code>doctor_demo_a</code> / <code>teach-doctor</code> · elder_demo_a 权限<br>
            · 家属 <code>family_demo_a</code> / <code>teach-family</code> · elder_demo_a 权限<br>
            · 运营 <code>operator_demo_a</code> / <code>teach-operator</code> · 全局权限<br>
            <br>
            长者平板端独立入口：<a href="/pad/" target="_blank">/pad/</a>（设备自动登录，不走此页）
        </div>
    </div>
</div>`;

    const $u = document.getElementById('inp-user');
    const $p = document.getElementById('inp-pass');
    const $b = document.getElementById('btn-login');
    const $e = document.getElementById('err');

    async function submit() {
        const u = $u.value.trim(), p = $p.value.trim();
        if (!u || !p) { $e.textContent = '请填写账号密码'; return; }
        $b.disabled = true; $e.textContent = '';
        try {
            const target = await doLogin(u, p);
            location.hash = target;
        } catch (err) { $e.textContent = err.message; }
        finally { $b.disabled = false; }
    }
    $b.onclick = submit;
    $p.addEventListener('keydown', e => { if (e.key === 'Enter') submit(); });
    $u.focus();
}

// ===================== 占位页 =====================
function underConstr(feature) {
    document.getElementById('page-content').innerHTML = `
<div class="under-construction">
    <div class="uc-icon">🚧</div>
    <div class="uc-title">${feature}</div>
    <div class="uc-desc">页面骨架已搭好，后端功能还在开发中。<br>菜单按钮全可点，点进来就是这里～</div>
</div>`;
}

// ===================== 护工：工单 =====================
function renderNurseOrders() {
    const pc = document.getElementById('page-content');
    pc.innerHTML = `
<div class="stats-grid">
    <div class="stat-card"><div class="stat-label">待处理</div><div class="stat-value danger" id="s-open">0</div></div>
    <div class="stat-card"><div class="stat-label">处理中</div><div class="stat-value warning" id="s-prog">0</div></div>
    <div class="stat-card"><div class="stat-label">今日已关闭</div><div class="stat-value success" id="s-close">0</div></div>
    <div class="stat-card"><div class="stat-label">敏感事件</div><div class="stat-value danger" id="s-sens">0</div></div>
</div>
<div class="card">
    <div class="card-header">
        <div class="card-title">工单列表</div>
        <select class="form-input select" style="width:160px;" id="f-status">
            <option value="">全部状态</option><option value="open">待处理</option>
            <option value="in_progress">处理中</option><option value="closed">已关闭</option>
        </select>
    </div>
    <table><thead><tr>
        <th>类型</th><th>长者</th><th>详情</th><th>状态</th><th>创建时间</th><th>操作</th>
    </tr></thead><tbody id="orders-body"></tbody></table>
</div>`;
    loadOrders();
    document.getElementById('f-status').onchange = loadOrders;
}

async function loadOrders() {
    let orders = [];
    let fromApi = false;
    try {
        const page = await http.get('/api/v1/work-orders');
        if (page.items?.length) { orders = page.items; fromApi = true; }
        else if (Array.isArray(page) && page.length) { orders = page; fromApi = true; }
    } catch (e) {
        console.warn('[loadOrders] API 失败，用离线 mock:', e.message);
        orders = MOCK.orders;
    }
    const f = document.getElementById('f-status')?.value || '';
    const filtered = f ? orders.filter(o => o.status === f) : orders;

    document.getElementById('s-open').textContent = orders.filter(o => o.status==='open').length;
    document.getElementById('s-prog').textContent = orders.filter(o => o.status==='in_progress').length;
    document.getElementById('s-close').textContent = orders.filter(o => o.status==='closed').length;
    document.getElementById('s-sens').textContent = orders.filter(o => o.kind==='sensitive_event' && o.status!=='closed').length;

    const tbody = document.getElementById('orders-body');
    if (!filtered.length) { tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--text-muted);padding:40px;">暂无工单</td></tr>`; return; }
    tbody.innerHTML = filtered.map(o => `
        <tr>
            <td><span class="badge ${o.kind==='sensitive_event'?'badge-danger':'badge-info'}">${KIND_LABEL[o.kind]||o.kind}</span></td>
            <td>${o.elder_id||'—'}</td>
            <td style="max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${o.detail||'—'}</td>
            <td><span class="badge ${o.status==='open'?'badge-danger':o.status==='in_progress'?'badge-warning':'badge-success'}">${o.status}</span></td>
            <td style="color:var(--text-muted);">${fmtTime(o.created_at)}</td>
            <td>
                <button class="btn btn-sm btn-outline" data-act="show" data-id="${o.order_id}">详情</button>
                ${o.status==='open'?`<button class="btn btn-sm btn-success" data-act="claim" data-id="${o.order_id}" data-v="${o.version||1}">认领</button>`:''}
            </td>
        </tr>`).join('');
    tbody.querySelectorAll('[data-act]').forEach(b => b.onclick = () => handleOrder(b.dataset.act, b.dataset.id, b.dataset.v));
}

// ✅ 已接入：GET /api/v1/work-orders/{order_id} 真接口详情弹窗
async function showOrderDetail(id) {
    const box = document.getElementById('order-modal');
    if (!box) return alert(`工单 ${id} 详情（详情弹窗节点缺失）`);
    box.innerHTML = '<div class="modal"><h3>工单详情</h3><div style="padding:12px 0;color:var(--text-muted);">加载中…</div></div>';
    box.style.display = 'flex';
    try {
        const o = await http.get(`/api/v1/work-orders/${id}`);
        const kv = [
            ['工单 ID', o.order_id], ['类型', KIND_LABEL[o.kind] || o.kind || '—'],
            ['长者', o.elder_id || '—'], ['楼栋', o.building_id || '—'],
            ['状态', o.status || '—'], ['负责人', o.assignee_id || '未认领'],
            ['详情', o.detail || '—'], ['创建时间', fmtTime(o.created_at)],
            ['关闭时间', o.closed_at ? fmtTime(o.closed_at) : '—'],
            ['处理结果', o.resolution || '—'], ['版本', 'v' + (o.version ?? 1)],
        ];
        box.innerHTML = `
<div class="modal">
    <h3>工单详情</h3>
    <table>${kv.map(([k, v]) => `<tr><th style="width:110px;text-align:left;color:var(--text-muted);">${k}</th><td>${escapeHtml(v)}</td></tr>`).join('')}</table>
    <div style="margin-top:20px;text-align:right;">
        ${o.status === 'open' ? `<button class="btn btn-success btn-sm" onclick="closeOrderModal();claimOrder('${escapeAttr(o.order_id)}',${o.version || 1})">认领</button>` : ''}
        <button class="btn btn-outline btn-sm" onclick="closeOrderModal()">关闭</button>
    </div>
</div>`;
    } catch (e) {
        box.innerHTML = `<div class="modal"><h3>工单详情</h3><div class="error-msg">加载失败：${escapeHtml(e.message)}</div><div style="margin-top:16px;text-align:right;"><button class="btn btn-outline btn-sm" onclick="closeOrderModal()">关闭</button></div></div>`;
    }
}
function closeOrderModal() {
    const box = document.getElementById('order-modal');
    if (box) { box.style.display = 'none'; box.innerHTML = ''; }
}
async function handleOrder(act, id, ver) {
    if (act === 'show') return showOrderDetail(id);
    if (act === 'claim') {
        try { await http.post(`/api/v1/work-orders/${id}/claim`, { expected_version: Number(ver) }); await loadOrders(); }
        catch (e) { alert('认领失败：' + e.message); }
    }
    if (act === 'close') {
        const res = prompt('关闭原因：', '已处理'); if (!res) return;
        try { await http.post(`/api/v1/work-orders/${id}/close`, { expected_version: Number(ver), resolution: res }); await loadOrders(); }
        catch (e) { alert('关闭失败：' + e.message); }
    }
}

// ===================== 护工：用药计划 =====================
function renderNurseMeds() {
    const pc = document.getElementById('page-content');
    pc.innerHTML = `
<div class="card">
    <div class="card-header"><div class="card-title">本楼栋用药计划</div></div>
    <table><thead><tr><th>长者</th><th>药品</th><th>频次</th><th>状态</th><th>版本</th><th>操作</th></tr></thead><tbody id="meds-body"></tbody></table>
</div>`;
    loadMeds();
}
async function loadMeds() {
    let plans = [];
    let fromApi = false;
    try {
        const page = await http.get('/api/v1/elders/elder_demo_a/medications');
        if (page.items?.length) { plans = page.items; fromApi = true; }
        else if (Array.isArray(page) && page.length) { plans = page; fromApi = true; }
    } catch (e) {
        console.warn('[loadMeds] API 失败，用离线 mock:', e.message);
        plans = MOCK.plans;
    }
    document.getElementById('meds-body').innerHTML = plans.map(p => `
        <tr>
            <td>${p.elder_id||'elder_demo_a'}</td>
            <td>${p.medication_label}</td>
            <td>${(p.schedule_times||[]).join('、')}</td>
            <td><span class="badge ${p.status==='active'?'badge-success':'badge-muted'}">${p.status}</span></td>
            <td>v${p.version}</td>
            <td><button class="btn btn-sm btn-outline" onclick="requestChange('${p.elder_id||'elder_demo_a'}','${p.plan_id}',${p.version||1})">申请变更</button></td>
        </tr>`).join('');
}
// ✅ 已接入：POST /medication-plan-changes 真表单（药品名/频次/起止/状态/原因）
window.requestChange = (elderId, planId, ver) => {
    const box = document.getElementById('order-modal');
    if (!box) return;
    box.innerHTML = `
<div class="modal">
    <h3>申请变更用药计划</h3>
    <div class="form-group"><label class="form-label">药品名称（保持不变可留空）</label><input class="form-input" id="chg-label" placeholder="如 阿司匹林 100mg"></div>
    <div class="form-group"><label class="form-label">服用时间（HH:MM，逗号分隔；保持不变可留空）</label><input class="form-input" id="chg-times" placeholder="如 08:00,20:00"></div>
    <div class="form-group"><label class="form-label">起始日（YYYY-MM-DD，可留空）</label><input class="form-input" id="chg-start" placeholder="2026-12-01"></div>
    <div class="form-group"><label class="form-label">状态（可留空）</label>
        <select class="form-input select" id="chg-status"><option value="">保持不变</option><option value="active">启用</option><option value="paused">暂停</option></select>
    </div>
    <div class="form-group"><label class="form-label">变更原因（必填）</label><input class="form-input" id="chg-reason" placeholder="如 医生要求调整剂量"></div>
    <div class="error-msg" id="chg-err"></div>
    <div style="margin-top:12px;text-align:right;">
        <button class="btn btn-outline btn-sm" onclick="closeOrderModal()">取消</button>
        <button class="btn btn-primary btn-sm" id="chg-submit" onclick="submitChange('${escapeAttr(elderId)}','${escapeAttr(planId)}',${Number(ver)||1})">提交申请</button>
    </div>
</div>`;
    box.style.display = 'flex';
};
window.submitChange = async (elderId, planId, ver) => {
    const $ = (id) => document.getElementById(id);
    const reason = $('chg-reason').value.trim();
    const err = $('chg-err');
    if (!reason) { err.textContent = '请填写变更原因'; return; }
    const changes = {};
    const label = $('chg-label').value.trim();
    const times = $('chg-times').value.trim();
    const start = $('chg-start').value.trim();
    const status = $('chg-status').value;
    if (label) changes.medication_label = label;
    if (times) changes.schedule_times = times.split(',').map(s => s.trim()).filter(Boolean);
    if (start) changes.starts_on = start;
    if (status) changes.status = status;
    if (!Object.keys(changes).length) { err.textContent = '至少填写一项变更内容'; return; }
    if (changes.schedule_times?.some(t => !/^([01]\d|2[0-3]):[0-5]\d$/.test(t))) {
        err.textContent = '时间格式应为 HH:MM，如 08:00,20:00'; return;
    }
    $('chg-submit').disabled = true;
    err.textContent = '提交中…';
    try {
        await http.post('/api/v1/medication-plan-changes', { elder_id:elderId, plan_id:planId, base_plan_version:ver, changes, reason });
        closeOrderModal();
        alert('已提交变更申请，等待医生审批');
        await loadMeds();
    } catch (e) {
        err.textContent = '提交失败：' + (e.message || '请稍后重试');
        $('chg-submit').disabled = false;
    }
};

// ===================== 护工：健康异常 =====================
function renderNurseHealth() {
    const pc = document.getElementById('page-content');
    pc.innerHTML = `
<div class="stats-grid">
    <div class="stat-card"><div class="stat-label">待处理告警</div><div class="stat-value danger" id="h-open">0</div></div>
    <div class="stat-card"><div class="stat-label">敏感事件</div><div class="stat-value warning" id="h-sens">0</div></div>
    <div class="stat-card"><div class="stat-label">健康告警</div><div class="stat-value" id="h-hAlert">0</div></div>
    <div class="stat-card"><div class="stat-label">今日已关闭</div><div class="stat-value success" id="h-close">0</div></div>
</div>
<div class="card">
    <div class="card-header"><div class="card-title">健康异常告警列表（真 API work-orders）</div>
        <select class="form-input select" style="width:160px;" id="f-kind">
            <option value="">全部类型</option>
            <option value="health_alert">健康告警</option>
            <option value="sensitive_event">敏感事件</option>
        </select>
        <select class="form-input select" style="width:140px;" id="f-status">
            <option value="">全部状态</option>
            <option value="open">待处理</option>
            <option value="in_progress">处理中</option>
            <option value="closed">已关闭</option>
        </select>
    </div>
    <table><thead><tr><th>类型</th><th>长者</th><th>详情</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead>
    <tbody id="h-body"></tbody></table>
</div>`;
    loadNurseHealth();
    ['f-kind','f-status'].forEach(id => document.getElementById(id).onchange = loadNurseHealth);
}
async function loadNurseHealth() {
    let orders = [];
    try {
        const page = await http.get('/api/v1/work-orders');
        orders = (page.items || []).filter(o => o.kind === 'health_alert' || o.kind === 'sensitive_event');
    } catch {}
    const kf = document.getElementById('f-kind')?.value || '';
    const sf = document.getElementById('f-status')?.value || '';
    let filtered = orders;
    if (kf) filtered = filtered.filter(o => o.kind === kf);
    if (sf) filtered = filtered.filter(o => o.status === sf);

    document.getElementById('h-open').textContent = orders.filter(o => o.status === 'open').length;
    document.getElementById('h-sens').textContent = orders.filter(o => o.kind === 'sensitive_event' && o.status !== 'closed').length;
    document.getElementById('h-hAlert').textContent = orders.filter(o => o.kind === 'health_alert' && o.status !== 'closed').length;
    document.getElementById('h-close').textContent = orders.filter(o => o.status === 'closed').length;

    const tbody = document.getElementById('h-body');
    if (!filtered.length) { tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--text-muted);padding:40px;">暂无健康异常告警</td></tr>`; return; }
    tbody.innerHTML = filtered.map(o => `
        <tr>
            <td><span class="badge ${o.kind==='sensitive_event'?'badge-danger':'badge-warning'}">${KIND_LABEL[o.kind]||o.kind}</span></td>
            <td>${o.elder_id||'—'}</td>
            <td style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${o.detail||''}">${o.detail||'—'}</td>
            <td><span class="badge ${o.status==='open'?'badge-danger':o.status==='in_progress'?'badge-warning':'badge-success'}">${o.status}</span></td>
            <td style="color:var(--text-muted);">${fmtTime(o.created_at)}</td>
            <td>
                ${o.status==='open'?`<button class="btn btn-sm btn-success" onclick="claimOrder('${o.order_id}',${o.version||1})">认领处理</button>`:'—'}
                ${o.status!=='closed'?`<button class="btn btn-sm btn-outline" onclick="closeOrder('${o.order_id}',${o.version||1})">标记关闭</button>`:'—'}
            </td>
        </tr>`).join('');
}
async function claimOrder(id, ver) {
    // POST /api/v1/work-orders/{order_id}/claim  body: {expected_version}
    try { await http.post(`/api/v1/work-orders/${id}/claim`, { expected_version: ver }); }
    catch(e) { alert('认领失败: ' + (e.message||e)); return; }
    await loadNurseHealth();
}
async function closeOrder(id, ver) {
    const resolution = prompt('关闭原因：', '已前往核对，正常');
    if (!resolution) return;
    // POST /api/v1/work-orders/{order_id}/close  body: {expected_version, resolution}
    try { await http.post(`/api/v1/work-orders/${id}/close`, { expected_version: ver, resolution }); }
    catch(e) { alert('关闭失败: ' + (e.message||e)); return; }
    await loadNurseHealth();
}

// ===================== 护工：我的 =====================
function renderNurseProfile() {
    const pc = document.getElementById('page-content');
    const me = state;
    pc.innerHTML = `
<div class="card">
    <div class="card-header"><div class="card-title">工牌信息（auth/me 真 API）</div></div>
    <table>
        <tr><th style="width:160px;">字段</th><th>值</th></tr>
        <tr><td>Actor ID</td><td><code>${me.actorId||'—'}</code></td></tr>
        <tr><td>角色</td><td><span class="badge badge-info">${me.role||'—'}</span></td></tr>
        <tr><td>显示名</td><td>${me.displayName||'—'}</td></tr>
        <tr><td>身份状态</td><td><span class="badge badge-success">${me.identityMode||'generic'}</span></td></tr>
    </table>
    <p style="margin-top:20px;color:var(--text-muted);font-size:12px;">⚠️ 护工绑定 building 范围查询（PlatformStore.get_active_binding_for），后端已返回但前端未展示 scope 字段。</p>
</div>
<div class="card">
    <div class="card-header"><div class="card-title">快速入口</div></div>
    <div style="display:flex;gap:12px;flex-wrap:wrap;">
        <button class="btn btn-primary" onclick="location.hash='#/nurse/orders'">📋 查看工单</button>
        <button class="btn btn-outline" onclick="location.hash='#/nurse/meds'">💊 用药计划</button>
        <button class="btn btn-outline" onclick="location.hash='#/nurse/health'">❤️ 健康异常</button>
    </div>
</div>`;
}

// ===================== 医生：变更审批 =====================
function renderDoctorReview() {
    const pc = document.getElementById('page-content');
    pc.innerHTML = `
<div class="card">
    <div class="card-header"><div class="card-title">护工变更申请审批（真 API medication-plan-changes）</div></div>
    <table><thead><tr><th>变更 ID</th><th>长者</th><th>药品</th><th>申请</th><th>申请原因</th><th>状态</th><th>时间</th><th>操作</th></tr></thead>
    <tbody id="review-body">加载中...</tbody></table>
    <div style="margin-top:16px;">
        <button class="btn btn-outline btn-sm" onclick="doctorRequestChange()">🔧 发起一条测试申请（request_plan_change API）</button>
    </div>
</div>`;
    loadDoctorReview();
}
async function loadDoctorReview() {
    let items = [];
    try {
        const page = await http.get('/api/v1/medication-plan-changes');
        items = page.items || page || [];
    } catch {}
    const tbody = document.getElementById('review-body');
    if (!items.length) { tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--text-muted);padding:40px;">暂无变更申请（点下方按钮可发起测试）</td></tr>`; return; }
    tbody.innerHTML = items.map(c => `
        <tr>
            <td style="color:var(--text-muted);font-size:12px;">${c.change_id}</td>
            <td>${c.elder_id||'—'}</td>
            <td>${c.plan_id||'—'}</td>
            <td style="max-width:160px;">${formatChange(c.proposed_changes)}</td>
            <td>${c.reason||'—'}</td>
            <td><span class="badge ${c.status==='approved'?'badge-success':c.status==='rejected'?'badge-danger':'badge-warning'}">${c.status}</span></td>
            <td style="color:var(--text-muted);">${fmtTime(c.requested_at)}</td>
            <td>${c.status==='pending'?`
                <button class="btn btn-sm btn-success" onclick="reviewChange('${c.change_id}','approved')">通过</button>
                <button class="btn btn-sm btn-outline" onclick="reviewChange('${c.change_id}','rejected')">驳回</button>`:'—'}
            </td>
        </tr>`).join('');
}
function formatChange(c) {
    if (!c) return '—';
    try { return Object.entries(c).map(([k,v]) => `${k}=${v}`).join(', '); }
    catch { return JSON.stringify(c).slice(0,40); }
}
async function reviewChange(id, decision) {
    const apiDecision = decision === 'approved' ? 'approve' : 'reject';
    const note = prompt(apiDecision === 'approve'
        ? '审批备注（可选）：'
        : '驳回理由：',
        apiDecision === 'approve' ? '同意，药剂量调整合理' : '建议先观察再调整');
    if (note === null) return;
    // POST /api/v1/medication-plan-changes/{change_id}/review  body: {decision:"approve|reject", note}
    try { await http.post(`/api/v1/medication-plan-changes/${id}/review`, { decision: apiDecision, note });
        await loadDoctorReview();
    } catch(e) { alert(e.message); }
}
async function doctorRequestChange() {
    // 后端 request_plan_change roles=("staff",) — 医生无权发起，只能审批
    alert('🔒 后端权限约束：变更申请只能由护工（staff）发起，医生（doctor）仅负责审批。\n\n请切换 staff 账号测试此功能。');
}

// ===================== 医生：健康复核 HITL =====================
function renderDoctorHITL() {
    const elderId = state.elderId || 'elder_demo_a';
    const pc = document.getElementById('page-content');
    pc.innerHTML = `
<div class="card">
    <div class="card-header"><div class="card-title">健康异常人工复核 HITL（真 API health-records）</div>
        <div style="color:var(--text-muted);font-size:12px;">elder_id = ${elderId}</div>
    </div>
    <table><thead><tr><th>时间</th><th>血压</th><th>睡眠</th><th>情绪</th><th>主诉</th><th>grade</th><th>review_state</th><th>操作</th></tr></thead>
    <tbody id="hitl-body">加载中...</tbody></table>
    <p style="margin-top:12px;color:var(--text-muted);font-size:12px;">⚠️ review_state=pending_staff 由护工处理，pending_doctor 由医生处理，resolved=已解决。</p>
</div>`;
    loadDoctorHITL();
}
async function loadDoctorHITL() {
    const elderId = state.elderId || 'elder_demo_a';
    let recs = [];
    try {
        const page = await http.get(`/api/v1/elders/${elderId}/health-records`);
        recs = page.items || page || [];
    } catch {}
    // 只显示 pending 状态需要人工复核的
    const pending = recs.filter(r => r.review_state && r.review_state !== 'none' && r.review_state !== 'resolved');
    const tbody = document.getElementById('hitl-body');
    if (!pending.length) { tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--text-muted);padding:40px;">当前无待人工复核的健康记录 ✅</td></tr>`; return; }
    const gradeBadge = { green:'badge-success', yellow:'badge-warning', red:'badge-danger' };
    const reviewBadge = { pending_staff:'badge-warning', pending_doctor:'badge-danger' };
    tbody.innerHTML = pending.map(r => `
        <tr>
            <td style="color:var(--text-muted);">${fmtTime(r.recorded_at)}</td>
            <td>${r.systolic??'—'}/${r.diastolic??'—'}</td>
            <td>${r.sleep_hours??'—'}h</td>
            <td>${r.mood||'—'}</td>
            <td>${r.chief_complaint||'—'}</td>
            <td><span class="badge ${gradeBadge[r.grade]||'badge-muted'}">${r.grade}</span></td>
            <td><span class="badge ${reviewBadge[r.review_state]||'badge-muted'}">${r.review_state}</span></td>
            <td>
                <button class="btn btn-sm btn-success" onclick="openHitlReview('${escapeAttr(r.thread_id||'')}')">复核处理</button>
            </td>
        </tr>`).join('');
}
// 健康复核表格里每行要有 thread_id（从 r.thread_id 取）+ record_id
// POST /api/v1/health/hitl/resume  body: {thread_id, decision:"confirm|dismiss|follow_up|escalate", note}
// ✅ 已接入：四种 decision 下拉，不再写死 confirm
function openHitlReview(threadId) {
    const box = document.getElementById('order-modal');
    if (!box) return;
    if (!threadId) { alert('该记录缺少 thread_id，无法发起复核'); return; }
    box.innerHTML = `
<div class="modal">
    <h3>健康记录人工复核</h3>
    <div class="form-group"><label class="form-label">处理决定</label>
        <select class="form-input select" id="hitl-decision">
            <option value="confirm">确认异常（confirm）</option>
            <option value="dismiss">排除误报（dismiss）</option>
            <option value="follow_up">跟进观察（follow_up）</option>
            <option value="escalate">升级上报（escalate）</option>
        </select>
    </div>
    <div class="form-group"><label class="form-label">复核备注（必填）</label><input class="form-input" id="hitl-note" placeholder="如 已电话联系长者确认"></div>
    <div class="error-msg" id="hitl-err"></div>
    <div style="margin-top:12px;text-align:right;">
        <button class="btn btn-outline btn-sm" onclick="closeOrderModal()">取消</button>
        <button class="btn btn-primary btn-sm" onclick="resolveHealthRecord('${escapeAttr(threadId)}')">提交复核</button>
    </div>
</div>`;
    box.style.display = 'flex';
}
async function resolveHealthRecord(threadId) {
    const decision = document.getElementById('hitl-decision')?.value || 'confirm';
    const note = document.getElementById('hitl-note')?.value.trim() || '';
    const err = document.getElementById('hitl-err');
    if (!note) { if (err) err.textContent = '请填写复核备注'; return; }
    if (err) err.textContent = '提交中…';
    try {
        await http.post('/api/v1/health/hitl/resume', { thread_id: threadId, decision, note });
        closeOrderModal();
        await loadDoctorHITL();
    } catch(e) {
        if (err) err.textContent = '复核失败：' + (e.message || '请稍后重试');
        else alert(e.message);
    }
}

// ===================== 医生：健康趋势 =====================
function renderDoctorHealth() {
    const elderId = state.elderId || 'elder_demo_a';
    const pc = document.getElementById('page-content');
    pc.innerHTML = `
<div class="stats-grid">
    <div class="stat-card"><div class="stat-label">今日采集完成率</div><div class="stat-value" id="h-completion">—</div></div>
    <div class="stat-card"><div class="stat-label">异常记录</div><div class="stat-value danger" id="h-abnormal">—</div></div>
    <div class="stat-card"><div class="stat-label">待复核</div><div class="stat-value warning" id="h-pending">—</div></div>
    <div class="stat-card"><div class="stat-label">覆盖长者</div><div class="stat-value" id="h-elders">1</div></div>
</div>
<div class="card">
    <div class="card-header"><div class="card-title">血压趋势（高压 / 低压）</div><div style="color:var(--text-muted);font-size:12px;">elder_id = ${elderId}</div></div>
    <svg id="bp-chart" viewBox="0 0 600 200" style="width:100%;height:220px;" preserveAspectRatio="none"></svg>
</div>
<div class="card">
    <div class="card-header"><div class="card-title">健康记录明细</div>
        <select class="form-input select" style="width:140px;" id="f-grade">
            <option value="">全部 grade</option><option value="green">green</option>
            <option value="yellow">yellow</option><option value="red">red</option>
        </select>
    </div>
    <table><thead><tr>
        <th>时间</th><th>高压</th><th>低压</th><th>睡眠(h)</th><th>情绪</th><th>主诉</th><th>grade</th><th>复核</th><th>操作</th>
    </tr></thead><tbody id="hr-body"></tbody></table>
</div>`;
    loadHealth();
    document.getElementById('f-grade').onchange = loadHealth;
}
async function loadHealth() {
    const elderId = state.elderId || 'elder_demo_a';
    let recs = [];
    try {
        const page = await http.get(`/api/v1/elders/${elderId}/health-records`);
        recs = page.items || page || [];
    } catch {}
    if (!recs.length) recs = MOCK.healthRecords;

    // === stats 真数据 ===
    const uniqueElders = [...new Set(recs.map(r => r.elder_id).filter(Boolean))];
    const today = new Date(); today.setHours(0,0,0,0);
    const todayCount = recs.filter(r => new Date(r.recorded_at) >= today).length;
    const abnormal = recs.filter(r => r.grade !== 'green' && r.grade !== null).length;
    const pending = recs.filter(r => r.review_state && r.review_state !== 'none' && r.review_state !== 'resolved').length;

    document.getElementById('h-completion').textContent = todayCount > 0 ? (Math.min(100, todayCount * 100) + '%') : (recs.length > 0 ? '100%' : '—');
    document.getElementById('h-abnormal').textContent = abnormal;
    document.getElementById('h-pending').textContent = pending;
    document.getElementById('h-elders').textContent = Math.max(1, uniqueElders.length);

    // === SVG 血压趋势图 ===
    drawBPChart(recs);

    // === 明细表格 ===
    const g = document.getElementById('f-grade')?.value || '';
    const filtered = g ? recs.filter(r => r.grade === g) : recs;
    const gradeBadge = { green:'badge-success', yellow:'badge-warning', red:'badge-danger', undetermined:'badge-muted' };
    const reviewBadge = { none:'badge-muted', pending_staff:'badge-warning', pending_doctor:'badge-danger', resolved:'badge-success' };
    const tbody = document.getElementById('hr-body');
    if (!filtered.length) { tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;color:var(--text-muted);padding:40px;">暂无记录</td></tr>`; return; }
    tbody.innerHTML = filtered.map(r => `
        <tr>
            <td style="color:var(--text-muted);">${fmtTime(r.recorded_at)}</td>
            <td>${r.systolic??'—'}</td><td>${r.diastolic??'—'}</td>
            <td>${r.sleep_hours??'—'}</td><td>${r.mood||'—'}</td>
            <td>${r.chief_complaint||'—'}</td>
            <td><span class="badge ${gradeBadge[r.grade]||'badge-muted'}">${r.grade||'—'}</span></td>
            <td><span class="badge ${reviewBadge[r.review_state]||'badge-muted'}">${r.review_state||'—'}</span></td>
            <td>${r.review_state!=='resolved' && r.review_state!=='none'?`<button class="btn btn-sm btn-outline" onclick="openHitlReview('${escapeAttr(r.thread_id||'')}')">复核</button>`:'—'}</td>
        </tr>`).join('');
}

// SVG 血压趋势折线图：x=时间, y=mmHg, 两条线 systolic(红)/diastolic(蓝)
function drawBPChart(recs) {
    const svg = document.getElementById('bp-chart');
    if (!svg) return;
    // 先按时间排序
    const sorted = [...recs].sort((a,b) => new Date(a.recorded_at) - new Date(b.recorded_at));
    if (!sorted.length) {
        svg.innerHTML = `<text x="50%" y="50%" text-anchor="middle" fill="var(--text-muted)" font-size="13">暂无血压数据</text>`;
        return;
    }
    const W = 600, H = 200, padL = 48, padR = 16, padT = 16, padB = 32;
    const chartW = W - padL - padR, chartH = H - padT - padB;

    const ys = sorted.flatMap(r => [r.systolic||0, r.diastolic||0]).filter(v => v > 0);
    const yMin = Math.max(50, Math.min(...ys) - 10);
    const yMax = Math.min(220, Math.max(...ys) + 10);
    const xMin = new Date(sorted[0].recorded_at).getTime();
    const xMax = new Date(sorted[sorted.length-1].recorded_at).getTime();
    const xSpan = Math.max(1, xMax - xMin);

    const xOf = (t) => padL + ((new Date(t).getTime() - xMin) / xSpan) * chartW;
    const yOf = (v) => padT + chartH - ((v - yMin) / (yMax - yMin)) * chartH;

    // 网格 y 轴刻度
    const yTicks = 4;
    let grid = '';
    for (let i = 0; i <= yTicks; i++) {
        const v = yMin + (yMax - yMin) * (i / yTicks);
        const y = yOf(v);
        grid += `<line x1="${padL}" y1="${y}" x2="${padL+chartW}" y2="${y}" stroke="rgba(255,255,255,0.06)" stroke-width="1"/>`;
        grid += `<text x="${padL-8}" y="${y+4}" text-anchor="end" fill="var(--text-muted)" font-size="10">${Math.round(v)}</text>`;
    }

    // x 轴刻度（最多 6 个）
    const xTicks = Math.min(sorted.length, 6);
    for (let i = 0; i < xTicks; i++) {
        const idx = Math.round(i * (sorted.length - 1) / Math.max(1, xTicks - 1));
        const r = sorted[idx];
        const x = xOf(r.recorded_at);
        grid += `<line x1="${x}" y1="${padT}" x2="${x}" y2="${padT+chartH}" stroke="rgba(255,255,255,0.04)" stroke-width="1"/>`;
        const t = new Date(r.recorded_at);
        const label = `${t.getMonth()+1}/${t.getDate()}`;
        grid += `<text x="${x}" y="${H-12}" text-anchor="middle" fill="var(--text-muted)" font-size="10">${label}</text>`;
    }

    // 告警阈值：systolic>160, diastolic>100
    const dangerS = yOf(160);
    const dangerD = yOf(100);
    grid += `<line x1="${padL}" y1="${dangerS}" x2="${padL+chartW}" y2="${dangerS}" stroke="rgba(239,68,68,0.2)" stroke-width="1" stroke-dasharray="4 4"/>`;
    grid += `<text x="${padL+chartW}" y="${dangerS-4}" text-anchor="end" fill="rgba(239,68,68,0.5)" font-size="9">高压警戒 160</text>`;

    // systolic 线
    const ptsS = sorted.filter(r => r.systolic).map(r => `${xOf(r.recorded_at)},${yOf(r.systolic)}`).join(' ');
    // diastolic 线
    const ptsD = sorted.filter(r => r.diastolic).map(r => `${xOf(r.recorded_at)},${yOf(r.diastolic)}`).join(' ');

    let dots = '';
    sorted.forEach(r => {
        if (r.systolic) dots += `<circle cx="${xOf(r.recorded_at)}" cy="${yOf(r.systolic)}" r="3.5" fill="#ef4444"/>`;
        if (r.diastolic) dots += `<circle cx="${xOf(r.recorded_at)}" cy="${yOf(r.diastolic)}" r="3.5" fill="#3b82f6"/>`;
    });

    // 图例
    const legendX = padL;
    const legendY = padT - 4;
    const legend = `
        <circle cx="${legendX}" cy="${legendY}" r="3.5" fill="#ef4444"/>
        <text x="${legendX+8}" y="${legendY+4}" fill="var(--text-muted)" font-size="11">高压 (systolic)</text>
        <circle cx="${legendX+120}" cy="${legendY}" r="3.5" fill="#3b82f6"/>
        <text x="${legendX+128}" y="${legendY+4}" fill="var(--text-muted)" font-size="11">低压 (diastolic)</text>`;

    svg.innerHTML = grid + legend +
        (ptsS ? `<polyline fill="none" stroke="#ef4444" stroke-width="2" points="${ptsS}" opacity="0.9"/>` : '') +
        (ptsD ? `<polyline fill="none" stroke="#3b82f6" stroke-width="2" points="${ptsD}" opacity="0.9"/>` : '') +
        dots;
}

// ===================== 医生：用药管理 =====================
function renderDoctorMeds() {
    const pc = document.getElementById('page-content');
    pc.innerHTML = `
<div class="card">
    <div class="card-header">
        <div class="card-title">用药计划</div>
        <button class="btn btn-success" onclick="showCreatePlan()">+ 新增用药</button>
    </div>
    <table><thead><tr><th>长者</th><th>药品</th><th>频次</th><th>起始日</th><th>状态</th><th>版本</th></tr></thead><tbody id="plans-body"></tbody></table>
</div>`;
    loadDocMeds();
}
async function loadDocMeds() {
    let plans = [];
    try {
        const page = await http.get('/api/v1/elders/elder_demo_a/medications');
        plans = page.items || page || [];
    } catch {}
    if (!plans.length) plans = MOCK.plans;
    document.getElementById('plans-body').innerHTML = plans.map(p => `
        <tr>
            <td>${p.elder_id||'elder_demo_a'}</td><td>${p.medication_label}</td>
            <td>${(p.schedule_times||[]).join('、')}</td><td>${p.starts_on}</td>
            <td><span class="badge ${p.status==='active'?'badge-success':'badge-muted'}">${p.status}</span></td>
            <td>v${p.version}</td>
        </tr>`).join('');
}
window.showCreatePlan = () => {
    const elderId = prompt('长者 ID：', 'elder_demo_a'); if (!elderId) return;
    const drug = prompt('药品名（如 阿司匹林 100mg）：'); if (!drug) return;
    const times = prompt('频次（HH:MM 逗号分隔，如 08:00,20:00）：'); if (!times) return;
    const start = prompt('起始日（YYYY-MM-DD）：', new Date().toISOString().slice(0,10)); if (!start) return;
    http.post(`/api/v1/elders/${elderId}/medications`, { medication_label:drug, schedule_times:times.split(',').map(s=>s.trim()), starts_on:start, status:'active' })
        .then(() => loadDocMeds()).catch(e => alert(e.message));
};

// ===================== 运营：长者 =====================
function renderOperatorElders() {
    opList('elders', '长者列表', [['elder_id','display_name','status','version']], MOCK.elders);
}
function renderOperatorRooms() {
    opList('rooms', '房间列表', [['room_id','room_label','building_id','bed_count','status']], [
        { room_id:'room_01', room_label:'101室', building_id:'building_a', bed_count:1, status:'active' }
    ]);
}
function renderOperatorDevices() {
    opList('devices', '设备列表', [['device_id','label','status','binding']], [
        { device_id:'pad_demo_01', label:'101室-平板', status:'online', binding:'elder_demo_a' }
    ]);
}
function renderOperatorPersonas() {
    opList('personas', '人设列表', [['persona_id','display_name','vrm_ref','voice_ref','status']], [
        { persona_id:'persona_granddaughter', display_name:'孙女', vrm_ref:'vrm/granddaughter.vrm', voice_ref:'voice/female-young.wav', status:'published' }
    ]);
}
function renderOperatorAccess() {
    const pc = document.getElementById('page-content');
    pc.innerHTML = `
<div class="card">
    <div class="card-header"><div class="card-title">权限绑定（真实 API · 共 5 条种子数据）</div>
        <button class="btn btn-success" onclick="alert('🔧开发中：scope 校验由后端强制执行（staff→building, family/doctor→elder 不能混填）')">+ 新增</button>
    </div>
    <table><thead><tr><th>绑定 ID</th><th>角色</th><th>actor_id</th><th>scope</th><th>长者绑定</th><th>状态</th></tr></thead>
    <tbody id="bind-body">加载中...</tbody></table>
    <p style="margin-top:12px;color:var(--text-muted);font-size:12px;">⚠️ 硬约束：后端按角色隔离 scope — staff 只能绑 building，family/doctor 只能绑 elder，operator 全局。</p>
</div>`;
    loadAccess();
}
async function loadAccess() {
    let items = [];
    try {
        const page = await http.get('/api/v1/access-bindings');
        items = page.items || page || [];
    } catch {}
    const tbody = document.getElementById('bind-body');
    if (!items.length) { tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--text-muted);padding:40px;">暂无绑定</td></tr>`; return; }
    tbody.innerHTML = items.map(b => `
        <tr>
            <td style="color:var(--text-muted);font-size:12px;">${b.binding_id}</td>
            <td><span class="badge badge-info">${b.role}</span></td>
            <td>${b.actor_id}</td>
            <td>${b.building_id ? `building=${b.building_id}` : '—'}</td>
            <td>${b.elder_id || '—'}</td>
            <td><span class="badge ${b.status==='active'?'badge-success':'badge-muted'}">${b.status}</span></td>
        </tr>`).join('');
}
async function renderOperatorMedia() {
    const pc = document.getElementById('page-content');
    let items = MOCK.media;
    let fromApi = false;
    try {
        // 对齐后端MediaList分页契约；失败回退离线样例
        const page = await http.get('/api/v1/media', { limit: 100 });
        if (page.items?.length) { items = page.items; fromApi = true; }
        else if (Array.isArray(page) && page.length) { items = page; fromApi = true; }
    } catch (e) {
        console.warn('[media list] API 失败，用离线样例:', e.message);
    }
    pc.innerHTML = `
<div class="card">
    <div class="card-header"><div class="card-title">媒体资源（戏曲 / 老电影）${fromApi?'':' <span style="font-size:11px;color:var(--text-muted);">(离线数据)</span>'}</div>
        <button class="btn btn-success" onclick="mediaForm('create')">+ 新增媒体</button>
    </div>
    <table><thead><tr><th>类型</th><th>标题</th><th>流派</th><th>年代</th><th>时长(s)</th><th>版权</th><th>状态</th><th>操作</th></tr></thead>
    <tbody>${items.length ? items.map(m => `
        <tr>
            <td><span class="badge ${m.media_type==='opera'?'badge-info':'badge-warning'}">${m.media_type}</span></td>
            <td>${m.title}</td><td>${m.genre||'—'}</td><td>${m.era||'—'}</td>
            <td>${m.duration_seconds}</td><td style="color:var(--text-muted);font-size:12px;">${m.license_ref}</td>
            <td><span class="badge ${m.status==='published'?'badge-success':'badge-muted'}">${m.status}</span></td>
            <td><button class="btn btn-sm btn-outline" onclick="mediaForm('edit', ${JSON.stringify(m).replace(/"/g,'&quot;')})">编辑</button></td>
        </tr>`).join('') : `<tr><td colspan="8" style="text-align:center;color:var(--text-muted);padding:40px;">暂无媒体</td></tr>`}</tbody></table>
    <p style="margin-top:16px;color:var(--text-muted);font-size:12px;">⚠️ 版权硬约束：仅 public_domain / licensed / teaching 三种值可用。不得导入版权内容。</p>
</div>`;
}

/** 媒体新增/编辑真表单：对接 POST /api/v1/media 与 PATCH /api/v1/media/{id} */
window.mediaForm = (mode, media) => {
    const edit = mode === 'edit' && media;
    const mediaId = edit ? media.media_id : null;
    const version = edit ? (media.version || 1) : 1;
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop';
    backdrop.id = 'media-modal';
    backdrop.innerHTML = `
<div class="modal">
    <h3>${edit?'编辑媒体':'新增媒体'}</h3>
    <div class="form-row">
        <div class="form-group"><label class="form-label">类型 *</label>
            <select class="form-input select" id="mf-type"><option value="opera">戏曲 opera</option><option value="movie">电影 movie</option></select></div>
        <div class="form-group"><label class="form-label">时长(秒) *</label>
            <input class="form-input" id="mf-duration" type="number" min="1" placeholder="如 280"></div>
    </div>
    <div class="form-group"><label class="form-label">标题 *</label>
        <input class="form-input" id="mf-title" placeholder="如 红楼梦·天上掉下个林妹妹"></div>
    <div class="form-row">
        <div class="form-group"><label class="form-label">流派</label>
            <input class="form-input" id="mf-genre" placeholder="如 越剧"></div>
        <div class="form-group"><label class="form-label">年代</label>
            <input class="form-input" id="mf-era" placeholder="如 1980s"></div>
    </div>
    <div class="form-group"><label class="form-label">版权标识 *（硬约束）</label>
        <select class="form-input select" id="mf-license">
            <option value="public_domain">public_domain（公有领域）</option>
            <option value="licensed">licensed（已授权）</option>
            <option value="teaching">teaching（教学模拟）</option>
        </select></div>
    <div class="form-group"><label class="form-label">素材引用 *（asset_ref）</label>
        <input class="form-input" id="mf-asset" placeholder="如 media/opera/hongloumeng"></div>
    <div class="form-group"><label class="form-label">状态</label>
        <select class="form-input select" id="mf-status">
            <option value="draft">draft（草稿）</option>
            <option value="published">published（发布）</option>
            <option value="disabled">disabled（停用）</option>
        </select></div>
    <div class="error-msg" id="mf-error"></div>
    <div class="modal-actions">
        <button class="btn btn-outline" onclick="document.getElementById('media-modal').remove()">取消</button>
        <button class="btn btn-primary" style="width:auto" id="mf-save">${edit?'保存修改':'创建'}</button>
    </div>
</div>`;
    document.body.appendChild(backdrop);
    backdrop.addEventListener('click', e => { if (e.target === backdrop) backdrop.remove(); });

    // 编辑模式：预填当前媒体值（asset_ref 不在列表契约里，留空由用户输入）
    if (edit) {
        document.getElementById('mf-type').value = media.media_type || 'opera';
        document.getElementById('mf-title').value = media.title || '';
        document.getElementById('mf-duration').value = media.duration_seconds || '';
        document.getElementById('mf-genre').value = media.genre || '';
        document.getElementById('mf-era').value = media.era || '';
        document.getElementById('mf-license').value = media.license_ref || 'public_domain';
        document.getElementById('mf-status').value = media.status || 'draft';
    }

    document.getElementById('mf-save').onclick = async () => {
        const errEl = document.getElementById('mf-error');
        errEl.textContent = '';
        const title = document.getElementById('mf-title').value.trim();
        const duration = Number(document.getElementById('mf-duration').value);
        const assetRef = document.getElementById('mf-asset').value.trim();
        const licenseRef = document.getElementById('mf-license').value;
        if (!title) { errEl.textContent = '请填写标题'; return; }
        if (!Number.isInteger(duration) || duration <= 0) { errEl.textContent = '时长须为正整数（秒）'; return; }
        if (!edit && !assetRef) { errEl.textContent = '请填写素材引用 asset_ref'; return; }
        if (!['public_domain','licensed','teaching'].includes(licenseRef)) { errEl.textContent = '版权标识不合法'; return; }
        const genre = document.getElementById('mf-genre').value.trim();
        const era = document.getElementById('mf-era').value.trim();
        try {
            if (edit) {
                // PATCH 要求 expected_version 乐观锁；只带非空变更，asset_ref 留空则不提交
                const patch = {
                    expected_version: version,
                    media_type: document.getElementById('mf-type').value,
                    title, duration_seconds: duration,
                    genre: genre || null, era: era || null,
                    license_ref: licenseRef,
                    status: document.getElementById('mf-status').value,
                };
                if (assetRef) patch.asset_ref = assetRef;
                await http.patch(`/api/v1/media/${mediaId}`, patch);
            } else {
                await http.post('/api/v1/media', {
                    media_type: document.getElementById('mf-type').value,
                    title, duration_seconds: duration,
                    genre: genre || null, era: era || null,
                    license_ref: licenseRef, asset_ref: assetRef,
                    status: document.getElementById('mf-status').value,
                });
            }
            backdrop.remove();
            renderOperatorMedia();
        } catch (e) {
            errEl.textContent = '保存失败：' + e.message;
        }
    };
};

async function opList(resKey, title, colDefs, mockData) {
    const endpoint = '/api/v1/' + resKey;
    const pc = document.getElementById('page-content');
    // 先渲染 loading
    pc.innerHTML = `
<div class="card"><div class="card-header"><div class="card-title">${title}</div>
    <button class="btn btn-success" onclick="opCreate('${resKey}')">+ 新增</button>
</div><div style="text-align:center;color:var(--text-muted);padding:40px;">加载中...</div></div>`;
    let items = mockData;
    let fromApi = false;
    try {
        const page = await http.get(endpoint);
        if (page.items?.length) { items = page.items; fromApi = true; }
        else if (Array.isArray(page) && page.length) { items = page; fromApi = true; }
    } catch (e) {
        console.warn(`[opList] ${endpoint} API 失败，用 fallback 数据:`, e.message);
    }
    const head = colDefs.flat().filter((v,i,a) => a.indexOf(v)===i);
    pc.innerHTML = `
<div class="card">
    <div class="card-header"><div class="card-title">${title}${fromApi?'':' <span style="font-size:11px;color:var(--text-muted);">(离线数据)</span>'}</div>
        <button class="btn btn-success" onclick="opCreate('${resKey}')">+ 新增</button>
    </div>
    <table><thead><tr>${head.map(c=>`<th>${c}</th>`).join('')}<th>操作</th></tr></thead>
    <tbody>${items.length ? items.map(r => `<tr>${head.map(c => `<td>${c==='status'?`<span class="badge ${r[c]==='active'?'badge-success':'badge-muted'}">${r[c]}</span>`:r[c]??'—'}</td>`).join('')}<td><button class="btn btn-sm btn-outline" onclick="opEdit('${resKey}','${r[resKey.slice(0,-1)+'_id']||r.id||''}')">编辑</button></td></tr>`).join('') : `<tr><td colspan="${head.length+1}" style="text-align:center;color:var(--text-muted);padding:40px;">暂无数据</td></tr>`}</tbody></table>
</div>`;
}
window.opEdit = (key, id) => { alert('编辑弹窗开发中，ID=' + id); };
window.opCreate = async (key) => {
    const name = prompt('名称：'); if (!name) return;
    try {
        const body = key === 'devices' ? { label: name }
                  : key === 'personas' ? { display_name: name, vrm_ref: 'vrm/demo.vrm', voice_ref: 'voice/demo.wav' }
                  : key === 'rooms' ? { room_label: name, building_id: 'building_a', bed_count: 1 }
                  : { display_name: name };
        await http.post('/api/v1/' + key, body);
        route();
    } catch (e) { alert(e.message); }
};

// ===================== 家属：日报 =====================
function renderFamilyReport() {
    const pc = document.getElementById('page-content');
    const today = new Date().toISOString().slice(0,10);
    // ★ 演示兜底标注：db 模式登录后 actor.elder_id 为 null，日报暂用 demo 绑定值，明确告知用户避免误解
    const demoNotice = state.elderId ? '' : `<div style="color:var(--warning);font-size:13px;margin-bottom:12px;">演示模式：当前账号未获取到绑定长者，日报展示的是演示长者数据。</div>`;
    pc.innerHTML = `
${demoNotice}
<div class="stats-grid">
    <div class="stat-card"><div class="stat-label">血压</div><div class="stat-value">—</div></div>
    <div class="stat-card"><div class="stat-label">睡眠(h)</div><div class="stat-value">—</div></div>
</div>
<div class="card">
    <div class="card-header"><div class="card-title">每日语音日报</div><div style="color:var(--text-muted);font-size:13px;">${today}</div></div>
    <div id="report-body">加载中...</div>
</div>`;
    loadReport(today);
}
// ✅ 已接入：GET /family/reports/daily（json）。elder_id 优先登录态，缺失时回退 demo（配演示标注）；失败不造假数据
async function loadReport(date) {
    const body = document.getElementById('report-body');
    if (!body) return;
    // ★ 兜底：真库仓储未实现 get_active_binding_for，登录态 elder_id 为 null；演示环境回退 demo 值让页面可用
    const elderId = state.elderId || 'elder_demo_a';
    let r;
    try {
        r = await http.get(`/api/v1/family/reports/daily?elder_id=${encodeURIComponent(elderId)}&business_date=${encodeURIComponent(date)}&format=json`);
    } catch (e) {
        // 不回退 mock：假健康数据展示给家属违反产品红线
        const msg = e && e.message ? e.message : '请稍后重试';
        body.innerHTML = `<div class="error-msg">日报加载失败：${escapeHtml(msg)}</div>`;
        return;
    }
    if (r && r.status === 'empty') {
        body.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:40px;">今天暂无日报～</div>`;
        return;
    }
    if (r && r.status === 'ready') {
        // audio 分支 Day05 才接（format=audio 现返回 503/404），此处只渲染文字摘要
        body.innerHTML = `
<div style="margin-bottom:16px;line-height:1.7;">${escapeHtml(r.summary || '—')}</div>
<p style="margin-top:12px;color:var(--text-muted);font-size:12px;">最后更新：${r.updated_at ? fmtTime(r.updated_at) : '—'} · report v${r.report_version ?? '—'}</p>`;
        return;
    }
    body.innerHTML = `<div class="error-msg">日报数据格式异常，请稍后重试。</div>`;
}

// ===================== 工具 =====================
// ✅ 兜底：后端字段进 innerHTML/内联 onclick 前转义，防引号截断与注入
function escapeHtml(v) {
    return String(v ?? '').replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));
}
function escapeAttr(v) { return escapeHtml(v); }
function fmtTime(v) {
    if (!v) return '—';
    const d = new Date(v);
    if (isNaN(d.getTime())) return escapeHtml(v);
    const diff = Math.floor((Date.now() - d.getTime()) / 60000);
    if (diff < 60) return diff + ' 分钟前';
    if (diff < 1440) return Math.floor(diff / 60) + ' 小时前';
    return d.toLocaleDateString();
}

// ===================== 声纹管理 =====================
// ✅ 已接入：POST /api/v1/voiceprints（roles=operator+staff）
// 🔧 录音链路：MediaRecorder 录 44.1kHz → decodeAudioData → 降采样 16kHz → Int16 PCM → base64

let _voiceprintRecorder = null;   // MediaRecorder 实例
let _voiceprintChunks = [];       // 录音片段
let _voiceprintTimer = null;      // 录音计时
let _voiceprintStartMs = 0;

/** 从 AudioBuffer 降采样到目标采样率并提取单声道 Int16 PCM */
function _audioBufferTo16kPcm(buffer, targetSampleRate = 16000) {
    if (buffer.sampleRate === targetSampleRate) {
        // 已经是目标采样率，直接取单声道
        const float = buffer.getChannelData(0);
        return _floatToInt16(float);
    }
    // OfflineAudioContext 重采样
    const ctx = new OfflineAudioContext(1, Math.ceil(buffer.length * targetSampleRate / buffer.sampleRate), targetSampleRate);
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(ctx.destination);
    src.start(0);
    const resampled = ctx.startRenderingSync ? ctx.startRenderingSync() : null;
    if (!resampled) {
        // 降级：手动线性插值
        return _resampleLinear(buffer.getChannelData(0), buffer.sampleRate, targetSampleRate);
    }
    return _floatToInt16(resampled.getChannelData(0));
}

/** 手动线性插值降采样（OfflineAudioContext.startRenderingSync 在部分浏览器不可用） */
function _resampleLinear(float32, srcRate, dstRate) {
    const ratio = srcRate / dstRate;
    const newLen = Math.floor(float32.length / ratio);
    const out = new Float32Array(newLen);
    for (let i = 0; i < newLen; i++) {
        const s = i * ratio;
        const i0 = Math.floor(s);
        const i1 = Math.min(i0 + 1, float32.length - 1);
        const t = s - i0;
        out[i] = float32[i0] * (1 - t) + float32[i1] * t;
    }
    return _floatToInt16(out);
}

/** Float32 [-1,1] → Int16 PCM */
function _floatToInt16(float32) {
    const len = float32.length;
    const pcm = new Int16Array(len);
    for (let i = 0; i < len; i++) {
        const v = Math.max(-1, Math.min(1, float32[i]));
        pcm[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
    }
    return pcm;
}

/** Int16 PCM → base64 字符串（后端要求） */
function _int16ToBase64(int16) {
    const bytes = new Uint8Array(int16.buffer);
    let binary = '';
    const chunk = 0x8000; // 32K 一次避免 call stack 爆
    for (let i = 0; i < bytes.length; i += chunk) {
        binary += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + chunk, bytes.length)));
    }
    return btoa(binary);
}

/** MediaRecorder Blob → AudioBuffer */
async function _blobToAudioBuffer(blob) {
    const arrayBuffer = await blob.arrayBuffer();
    const ctx = new AudioContext();
    const buffer = await ctx.decodeAudioData(arrayBuffer.slice(0));
    ctx.close();
    return buffer;
}

/** ★ 录音主入口：返回 { pcm_b64, sample_ms, bytes } 供 POST body */
async function record16kPcm(maxMs = 30000) {
    if (!navigator.mediaDevices?.getUserMedia) {
        throw new Error('当前浏览器不支持麦克风录音');
    }
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    try {
        const mr = new MediaRecorder(stream, { mimeType: _pickMime() });
        const chunks = [];
        mr.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
        const done = new Promise(resolve => { mr.onstop = resolve; });
        mr.start(200);
        // 自动停止超时保护
        const timer = setTimeout(() => { if (mr.state !== 'inactive') mr.stop(); }, maxMs);
        await done;
        clearTimeout(timer);
        const blob = new Blob(chunks, { type: mr.mimeType });
        const audioBuf = await _blobToAudioBuffer(blob);
        const pcm = _audioBufferTo16kPcm(audioBuf, 16000);
        const pcmB64 = _int16ToBase64(pcm);
        return { pcm_b64: pcmB64, sample_ms: Math.round(pcm.length / 16), bytes: pcm.length * 2 };
    } finally {
        stream.getTracks().forEach(t => t.stop());
    }
}

function _pickMime() {
    const list = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/wav'];
    for (const m of list) {
        if (MediaRecorder.isTypeSupported?.(m)) return m;
    }
    return '';
}

// ---- 声纹管理页面 ----

function renderOperatorVoiceprints() {
    const pc = document.getElementById('page-content');
    pc.innerHTML = `
<div class="card">
    <div class="card-header"><div class="card-title">声纹注册 / 撤销</div>
        <p style="margin-top:6px;color:var(--text-muted);font-size:12px;">
            后端契约：POST /api/v1/voiceprints（roles=operator,staff）。
            音频要求 16kHz / 16bit / mono PCM，前端自动处理采样率转换。
            同一长者重注册会自动撤销旧声纹（revoked_previous=true）。
        </p>
    </div>

    <!-- 注册表单 -->
    <div class="form-row" style="margin-bottom:16px;">
        <div class="form-group" style="flex:1;">
            <label class="form-label">长者 *</label>
            <select class="form-input select" id="vp-elder"><option value="">加载中...</option></select>
        </div>
        <div class="form-group" style="flex:1;">
            <label class="form-label">同意方式 *</label>
            <select class="form-input select" id="vp-method">
                <option value="voice">现场口头同意 (voice)</option>
                <option value="staff_token">工牌在场 (staff_token)</option>
            </select>
        </div>
    </div>
    <div class="form-group" style="margin-bottom:16px;">
        <label class="form-label">备注（工单号 / 特殊说明，可选 ≤ 200 字）</label>
        <input class="form-input" id="vp-note" placeholder="如 工单 WO-2026-1210-001">
    </div>

    <!-- 录音区 -->
    <div class="card" style="margin-bottom:16px;">
        <div class="card-header"><div class="card-title" style="font-size:14px;">🎙️ 录音（建议 3–5 秒，说"你好小伴"即可）</div></div>
        <div style="display:flex;align-items:center;gap:16px;padding:16px 0;">
            <button class="btn" id="vp-rec" style="min-width:160px;">开始录音</button>
            <div id="vp-rec-info" style="color:var(--text-muted);font-size:13px;">尚未录音</div>
        </div>
        <div id="vp-rec-err" class="error-msg" style="display:none;"></div>
    </div>

    <!-- 提交 -->
    <div style="display:flex;gap:8px;align-items:center;">
        <button class="btn btn-primary" id="vp-submit">注册声纹</button>
        <button class="btn btn-outline" id="vp-revoke">撤销该长者声纹</button>
        <span id="vp-submit-err" class="error-msg" style="flex:1;text-align:right;"></span>
    </div>

    <!-- 结果展示 -->
    <div id="vp-result" style="margin-top:16px;"></div>
</div>`;

    // 状态
    let _recorded = null;   // { pcm_b64, sample_ms, bytes }

    // 加载长者下拉
    loadEldersForVoiceprint();

    // 录音控制
    document.getElementById('vp-rec').onclick = async () => {
        const btn = document.getElementById('vp-rec');
        const info = document.getElementById('vp-rec-info');
        const errEl = document.getElementById('vp-rec-err');
        errEl.style.display = 'none';
        try {
            btn.disabled = true; btn.textContent = '正在录音（30s 超时）…';
            const startedAt = Date.now();
            _recorded = await record16kPcm(30000);
            const dur = ((Date.now() - startedAt) / 1000).toFixed(1);
            const sec = (_recorded.sample_ms / 1000).toFixed(1);
            const kb = (_recorded.bytes / 1024).toFixed(1);
            info.textContent = `✅ 录好啦 · 实际时长 ${dur}s · PCM ${sec}s @16kHz · ${kb} KB`;
            btn.textContent = '重录'; btn.disabled = false;
        } catch (e) {
            console.error('[voiceprint] 录音失败:', e);
            errEl.textContent = '录音失败：' + e.message;
            errEl.style.display = 'block';
            btn.textContent = '开始录音'; btn.disabled = false;
            _recorded = null;
        }
    };

    // 提交注册
    document.getElementById('vp-submit').onclick = async () => {
        const elderId = document.getElementById('vp-elder').value;
        const method = document.getElementById('vp-method').value;
        const note = document.getElementById('vp-note').value.trim();
        const errEl = document.getElementById('vp-submit-err');
        const resEl = document.getElementById('vp-result');
        errEl.textContent = ''; resEl.innerHTML = '';
        if (!elderId) { errEl.textContent = '请选择长者'; return; }
        if (!_recorded) { errEl.textContent = '请先录音'; return; }

        const body = {
            elder_id: elderId,
            pcm_b64: _recorded.pcm_b64,
            sample_ms: _recorded.sample_ms,
            consent: { method, note: note || null },
        };
        try {
            const out = await http.post('/api/v1/voiceprints', body);
            resEl.innerHTML = `
<div class="stat-card" style="margin-top:12px;">
    <div class="stat-label">✅ 注册成功</div>
    <div style="margin-top:8px;font-size:13px;line-height:1.8;">
        <div><strong>长者：</strong>${out.elder_id}</div>
        <div><strong>声纹伪名：</strong><code>${out.voiceprint_ref}</code></div>
        <div><strong>是否撤销旧声纹：</strong>${out.revoked_previous ? '是（旧行已 revoked_at）' : '否（首次注册）'}</div>
        <div><strong>模型版本：</strong>${out.model_version}</div>
        <div><strong>同意记录 ID：</strong><code>${out.consent_id}</code></div>
        <div><strong>创建时间：</strong>${out.created_at}</div>
    </div>
</div>`;
            _recorded = null;
            document.getElementById('vp-rec').textContent = '开始录音';
            document.getElementById('vp-rec-info').textContent = '尚未录音';
        } catch (e) {
            errEl.textContent = e.message;
        }
    };

    // 撤销
    document.getElementById('vp-revoke').onclick = async () => {
        const elderId = document.getElementById('vp-elder').value;
        const method = document.getElementById('vp-method').value;
        const note = document.getElementById('vp-note').value.trim();
        const errEl = document.getElementById('vp-submit-err');
        const resEl = document.getElementById('vp-result');
        errEl.textContent = ''; resEl.innerHTML = '';
        if (!elderId) { errEl.textContent = '请选择长者'; return; }
        const confirmTxt = confirm(`确认撤销 ${elderId} 的声纹？\n撤销后立即失效，向量异步擦除。`);
        if (!confirmTxt) return;
        try {
            const out = await http.del(`/api/v1/voiceprints/${elderId}`, { consent: { method, note: note || null } });
            resEl.innerHTML = `
<div class="stat-card" style="margin-top:12px;">
    <div class="stat-label">✅ 撤销成功</div>
    <div style="margin-top:8px;font-size:13px;line-height:1.8;">
        <div><strong>撤销时间：</strong>${out.revoked_at}</div>
        <div><strong>向量擦除：</strong>${out.vector_deleted ? '已擦除 ✅' : '待巡检补删 ⚠️'}</div>
    </div>
</div>`;
        } catch (e) {
            errEl.textContent = e.message;
        }
    };
}

async function loadEldersForVoiceprint() {
    const sel = document.getElementById('vp-elder');
    if (!sel) return;
    try {
        const page = await http.get('/api/v1/elders');
        const elders = page.items || page || MOCK.elders;
        sel.innerHTML = elders.map(e =>
            `<option value="${e.elder_id}">${e.display_name || e.elder_id} (${e.elder_id})</option>`
        ).join('');
        if (!sel.innerHTML) sel.innerHTML = '<option value="">暂无可注册长者</option>';
    } catch (e) {
        console.warn('[voiceprint] load elders failed:', e.message);
        sel.innerHTML = MOCK.elders.map(e =>
            `<option value="${e.elder_id}">${e.display_name || e.elder_id} (离线)</option>`
        ).join('');
    }
}

// ===================== 启动 =====================
route();
