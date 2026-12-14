/**
 * 颐养小伴 · 管理后台 SPA —— Hash 路由 + 角色守卫
 * 登录 → 按角色进入工作台；所有数据来自真实接口，失败渲染错误态，绝不回退假数据。
 */
import { auth, setToken, clearSession, getToken, SESSION_EXPIRED_EVENT, takeReturnTo, takeExpiredFlag } from './api.js';
import { el, esc, toast, badge, closeModal } from './ui.js';
import { renderStaffOrders, renderStaffMeds, renderStaffVoiceprints, renderStaffMe } from './pages/staff.js';
import { renderDoctorHealth, renderDoctorMeds, renderDoctorChanges } from './pages/doctor.js';
import { renderOperatorResource, renderOperatorAccess, renderOperatorMedia, renderOperatorSystem } from './pages/operator.js';
import { renderFamilyReport } from './pages/family.js';
import { startCallListener } from './calls.js';

export const state = { role: '', actorId: '', displayName: '', elderId: null, identityMode: '' };

const ROLE_LABEL = { staff: '护工', doctor: '医生', operator: '运营', family: '家属' };
export function roleLabel(r) { return ROLE_LABEL[r] || r; }

// ---------- 路由表 ----------
const ROUTES = {
    'staff/orders':      { roles: ['staff'],    title: '工单看板',   render: renderStaffOrders },
    'staff/meds':        { roles: ['staff'],    title: '用药计划',   render: renderStaffMeds },
    'staff/voiceprints': { roles: ['staff'],    title: '声纹管理',   render: renderStaffVoiceprints },
    // 方案 B：运营与护工都可管理声纹；护工按楼栋隔离（服务端资源级判定），运营全局
    'operator/voiceprints': { roles: ['operator'], title: '声纹管理', render: renderStaffVoiceprints },
    'staff/me':          { roles: ['staff'],    title: '我的',       render: renderStaffMe },
    'doctor/health':     { roles: ['doctor'],   title: '健康趋势与复核', render: renderDoctorHealth },
    'doctor/meds':       { roles: ['doctor'],   title: '用药管理',   render: renderDoctorMeds },
    'doctor/changes':    { roles: ['doctor'],   title: '变更审批',   render: renderDoctorChanges },
    'operator/elders':   { roles: ['operator'], title: '长者档案',   render: c => renderOperatorResource(c, 'elders') },
    'operator/rooms':    { roles: ['operator'], title: '房间管理',   render: c => renderOperatorResource(c, 'rooms') },
    'operator/devices':  { roles: ['operator'], title: '设备与绑定', render: c => renderOperatorResource(c, 'devices') },
    'operator/personas': { roles: ['operator'], title: '人设配置',   render: c => renderOperatorResource(c, 'personas') },
    'operator/access':   { roles: ['operator'], title: '权限绑定',   render: renderOperatorAccess },
    'operator/media':    { roles: ['operator'], title: '教学片库',   render: renderOperatorMedia },
    'operator/system':   { roles: ['operator'], title: '系统状态',   render: renderOperatorSystem },
    'family/report':     { roles: ['family'],   title: '每日日报',   render: renderFamilyReport },
};

const NAV = {
    staff: [
        { g: '照护工作', items: [
            { h: 'staff/orders', t: '工单看板', i: '📋' },
            { h: 'staff/meds', t: '用药计划', i: '💊' },
        ]},
        { g: '身份与配置', items: [
            { h: 'staff/voiceprints', t: '声纹管理', i: '🎙️' },
            { h: 'staff/me', t: '我的', i: '👤' },
        ]},
    ],
    doctor: [
        { g: '临床工作', items: [
            { h: 'doctor/health', t: '健康趋势与复核', i: '📈' },
            { h: 'doctor/meds', t: '用药管理', i: '💊' },
            { h: 'doctor/changes', t: '变更审批', i: '📝' },
        ]},
    ],
    operator: [
        { g: '资源管理', items: [
            { h: 'operator/elders', t: '长者档案', i: '🧓' },
            { h: 'operator/rooms', t: '房间管理', i: '🏠' },
            { h: 'operator/devices', t: '设备与绑定', i: '📱' },
            { h: 'operator/personas', t: '人设配置', i: '🎭' },
        ]},
        { g: '授权与内容', items: [
            { h: 'operator/access', t: '权限绑定', i: '🔐' },
            { h: 'operator/media', t: '教学片库', i: '🎬' },
            { h: 'operator/voiceprints', t: '声纹管理', i: '🎙️' },
        ]},
        { g: '运维', items: [
            { h: 'operator/system', t: '系统状态', i: '🩺' },
        ]},
    ],
    family: [
        { g: '家庭', items: [
            { h: 'family/report', t: '每日日报', i: '📮' },
        ]},
    ],
};

function roleHome(role) {
    return { staff: '#/staff/orders', doctor: '#/doctor/health', operator: '#/operator/elders', family: '#/family/report' }[role] || '#/login';
}
function logout() { clearSession(); location.hash = '#/login'; }

// ---------- 守卫 ----------
async function ensureAuth() {
    if (!getToken()) return false;
    try {
        const me = await auth.me();
        state.role = me.role;
        state.actorId = me.actor_id;
        state.elderId = me.elder_id || null;
        state.identityMode = me.identity_mode;
        state.displayName = localStorage.getItem('yx.name') || me.actor_id;
        // 护工身份：启动真人来电监听（紧急帮助通话），断线自动重连
        if (state.role === 'staff') {
            startCallListener({ actorId: state.actorId });
        }
        return true;
    } catch (err) {
        // 网络失败（status 0）不是凭证过期：保留会话，提示可重试，别把长者/护工踢去登录页
        if (err?.status === 0) {
            toast('连接不上服务器，请确认后端已启动后重试', 'error');
            return false;
        }
        // 校验失败说明凭证已失效：记住想去的页面，登录后回来
        if (location.hash && !location.hash.startsWith('#/login')) {
            sessionStorage.setItem('yx.returnTo', location.hash);
            sessionStorage.setItem('yx.expired', '1');
        }
        clearSession();
        return false;
    }
}

// ---------- 路由 ----------
async function route() {
    const hash = location.hash.replace(/^#\//, '').replace(/\/$/, '') || 'login';
    if (hash === 'login') { renderLogin(); return; }
    if (!(await ensureAuth())) { location.hash = '#/login'; return; }
    const entry = ROUTES[hash];
    if (!entry || !entry.roles.includes(state.role)) { location.hash = roleHome(state.role); return; }
    document.title = `颐养小伴 · ${entry.title}`;
    renderShell(entry, hash);
}
window.addEventListener('hashchange', route);
// 任一接口返回 401：收起残留弹窗并提示（会话清理与跳转在 api.js 完成）
window.addEventListener(SESSION_EXPIRED_EVENT, () => {
    closeModal();
    toast('登录已过期，请重新登录', 'error');
});

// ---------- Shell ----------
function renderShell(entry, currentHash) {
    const app = document.getElementById('app');
    app.innerHTML = '';
    const sidebar = el('aside', { class: 'sidebar' },
        el('div', { class: 'sidebar-logo' }, el('div', { class: 'logo-mark' }, '🌿'), el('span', {}, '颐养小伴')));
    for (const g of NAV[state.role] || []) {
        const group = el('div', { class: 'nav-group' }, el('div', { class: 'nav-group-title' }, g.g));
        for (const item of g.items) {
            const active = currentHash === item.h;
            // 用链接而非按钮：读屏软件能识别这是导航，回车可跳转，可另开新窗口
            const btn = el('a', {
                class: `nav-item ${active ? 'active' : ''}`,
                href: '#/' + item.h,
                title: item.t,
                'aria-current': active ? 'page' : undefined,
            }, el('span', { class: 'nav-ico', 'aria-hidden': 'true' }, item.i), el('span', { class: 'nav-text' }, item.t));
            group.append(btn);
        }
        sidebar.append(group);
    }
    const content = el('div', { id: 'page-content' });
    const main = el('main', { class: 'main' },
        el('div', { class: 'topbar' },
            el('div', {},
                el('div', { class: 'page-title' }, entry.title),
                el('div', { class: 'page-sub' }, `${roleLabel(state.role)} · ${state.displayName}`)),
            el('div', { class: 'user-badge' },
                badge(state.role),
                el('span', {}, state.displayName),
                el('button', { class: 'btn btn-ghost btn-sm', onclick: logout }, '退出'))),
        content);
    app.append(el('div', { class: 'app' }, sidebar, main));
    entry.render(content);
}

// ---------- 登录 ----------
function renderLogin() {
    document.title = '颐养小伴 · 登录';
    const app = document.getElementById('app');
    app.innerHTML = '';
    const user = el('input', { class: 'form-input', id: 'login-user', placeholder: '如 staff_demo_a', autocomplete: 'username' });
    const pass = el('input', { class: 'form-input', id: 'login-pass', type: 'password', placeholder: '密码', autocomplete: 'current-password' });
    const err = el('div', { class: 'form-error', role: 'alert' });
    const btn = el('button', { class: 'btn btn-primary btn-block' }, '登 录');
    const expired = takeExpiredFlag();

    async function submit() {
        const u = user.value.trim(), p = pass.value.trim();
        if (!u || !p) { err.textContent = '请输入账号和密码'; return; }
        btn.disabled = true; err.textContent = '';
        try {
            const out = await auth.login(u, p);
            setToken(out.access_token);
            localStorage.setItem('yx.name', u);
            const me = await auth.me();
            localStorage.setItem('yx.role', me.role);
            location.hash = takeReturnTo(roleHome(me.role));
        } catch (e) {
            err.textContent = e.status === 401 ? '账号或密码不正确' : (e.message || '登录失败，请稍后重试');
        } finally { btn.disabled = false; }
    }
    btn.addEventListener('click', submit);
    pass.addEventListener('keydown', e => { if (e.key === 'Enter') submit(); });
    user.addEventListener('keydown', e => { if (e.key === 'Enter') pass.focus(); });

    app.append(el('div', { class: 'login-wrap' },
        el('div', { class: 'login-card' },
            el('div', { class: 'login-logo' }, el('div', { class: 'logo-mark' }, '🌿'), el('div', { class: 'login-title' }, '颐养小伴')),
            el('div', { class: 'login-sub' }, '3D 数字人陪伴 · 社区照护工作台'),
            expired ? el('div', { class: 'notice notice-info', role: 'status' }, '登录已过期，请重新登录。登录后会回到刚才的页面。') : null,
            el('div', { class: 'form-field' }, el('label', { class: 'form-label', for: 'login-user' }, '账号'), user),
            el('div', { class: 'form-field' }, el('label', { class: 'form-label', for: 'login-pass' }, '密码'), pass),
            err, btn,
            el('div', { class: 'login-hint' },
                el('strong', {}, '教学演示账号'), el('br'),
                '护工 staff_demo_a / teach-staff-a（1号楼）', el('br'),
                '医生 doctor_demo_a / teach-doctor', el('br'),
                '家属 family_demo_a / teach-family', el('br'),
                '运营 operator_demo_a / teach-operator', el('br'),
                '长者平板独立入口：', el('a', { href: '/pad/', target: '_blank' }, '/pad/')))));
    user.focus();
}

route();