/**
 * 共享 UI 组件：toast / modal / 表格 / 空态 / 错误态 / 暂未实现占位 / 分页
 * 全部 DOM API 构建，不使用内联 onclick；后端字段一律转义。
 */
import { FEATURES, PENDING_NOTES } from './features.js';

export function esc(v) {
    return String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

export function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
        if (k === 'class') node.className = v;
        else if (k === 'dataset') Object.assign(node.dataset, v);
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else if (v !== undefined && v !== null) node.setAttribute(k, v);
    }
    for (const child of children.flat()) {
        if (child === null || child === undefined) continue;
        node.append(child.nodeType ? child : document.createTextNode(String(child)));
    }
    return node;
}

// ---------- 时间 ----------
export function fmtTime(v) {
    if (!v) return '—';
    const d = new Date(v);
    if (isNaN(d.getTime())) return String(v);
    const diff = Date.now() - d.getTime();
    if (diff >= 0 && diff < 60_000) return '刚刚';
    if (diff >= 0 && diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
    if (diff >= 0 && diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`;
    return d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}
export function fmtFull(v) {
    if (!v) return '—';
    const d = new Date(v);
    return isNaN(d.getTime()) ? String(v) : d.toLocaleString('zh-CN');
}
export function todayStr() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

// ---------- Toast ----------
const toastHosts = {};
function hostFor(kind) {
    // 普通提示礼貌播报；错误用 alert 立即播报
    const key = kind === 'error' ? 'alert' : 'status';
    if (!toastHosts[key]) {
        toastHosts[key] = el('div', {
            class: 'toast-host',
            role: key === 'alert' ? 'alert' : 'status',
            'aria-live': key === 'alert' ? 'assertive' : 'polite',
        });
        document.body.append(toastHosts[key]);
    }
    return toastHosts[key];
}
export function toast(message, kind = 'info', ms = 3200) {
    const toastHost = hostFor(kind);
    const t = el('div', { class: `toast toast-${kind}` }, message);
    toastHost.append(t);
    requestAnimationFrame(() => t.classList.add('show'));
    setTimeout(() => { t.classList.remove('show'); setTimeout(() => t.remove(), 250); }, ms);
}

// ---------- Modal ----------
let modalHost = null;
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
let lastFocused = null;
let modalClose = null;
/**
 * openModal({title, body(Node), actions:[{label, kind, onClick(close)}], width})
 * 返回 close 函数。onClick 收到 close，可自行决定何时关闭（提交失败保留表单）。
 * 弹窗打开期间键盘焦点被困在弹窗内；关闭后焦点回到打开前的位置。
 */
export function openModal({ title, body, actions = [], width = 520 }) {
    closeModal();
    lastFocused = document.activeElement;
    const backdrop = el('div', { class: 'modal-backdrop' });
    const headingId = 'modal-title';
    const dialog = el('div', {
        class: 'modal', role: 'dialog', 'aria-modal': 'true',
        'aria-labelledby': headingId, style: `max-width:${width}px`,
    });
    const close = () => {
        if (!modalClose) return; // 已关闭，忽略重复调用
        modalClose = null;
        backdrop.remove();
        document.removeEventListener('keydown', onKey);
        if (lastFocused && document.contains(lastFocused)) lastFocused.focus();
        lastFocused = null;
    };
    const onKey = (e) => {
        if (e.key === 'Escape') { close(); return; }
        if (e.key !== 'Tab') return;
        // 焦点陷阱：Tab / Shift+Tab 只在弹窗内的可聚焦元素之间循环
        const items = [...dialog.querySelectorAll(FOCUSABLE)].filter(n => n.offsetParent !== null);
        if (!items.length) { e.preventDefault(); dialog.focus(); return; }
        const first = items[0], last = items[items.length - 1];
        if (e.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) {
            e.preventDefault(); last.focus();
        } else if (!e.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) {
            e.preventDefault(); first.focus();
        }
    };
    dialog.append(el('div', { class: 'modal-head' },
        el('h3', { id: headingId }, title),
        el('button', { class: 'modal-x', 'aria-label': '关闭', onclick: close }, '✕')));
    dialog.append(el('div', { class: 'modal-body' }, body));
    if (actions.length) {
        const bar = el('div', { class: 'modal-actions' });
        for (const a of actions) {
            const btn = el('button', { class: `btn ${a.kind ? 'btn-' + a.kind : 'btn-ghost'}` }, a.label);
            btn.addEventListener('click', () => a.onClick ? a.onClick(close, btn) : close());
            bar.append(btn);
        }
        dialog.append(bar);
    }
    backdrop.append(dialog);
    backdrop.addEventListener('click', e => { if (e.target === backdrop) close(); });
    document.addEventListener('keydown', onKey);
    document.body.append(backdrop);
    modalHost = backdrop;
    modalClose = close;
    // 先把焦点移进弹窗（避免焦点残留在背景），再优先落到第一个输入框
    dialog.setAttribute('tabindex', '-1');
    dialog.focus();
    const first = dialog.querySelector('input:not([type=hidden]), select, textarea') || dialog.querySelector('button.btn');
    if (first) setTimeout(() => { if (modalHost === backdrop) first.focus(); }, 30);
    return close;
}
export function closeModal() { if (modalClose) modalClose(); }

export function confirmDialog(title, message, { okLabel = '确认', danger = false } = {}) {
    return new Promise(resolve => {
        openModal({
            title,
            body: el('p', { class: 'confirm-text' }, message),
            actions: [
                { label: '取消', kind: 'ghost', onClick: close => { close(); resolve(false); } },
                { label: okLabel, kind: danger ? 'danger' : 'primary', onClick: close => { close(); resolve(true); } },
            ],
        });
    });
}

// ---------- 表单 ----------
export function field(labelText, inputNode, hint) {
    return el('div', { class: 'form-field' },
        el('label', { class: 'form-label' }, labelText),
        inputNode,
        hint ? el('div', { class: 'form-hint' }, hint) : null);
}
export function input(attrs = {}) { return el('input', { class: 'form-input', ...attrs }); }
export function select(options, attrs = {}) {
    const s = el('select', { class: 'form-input form-select', ...attrs });
    for (const o of options) {
        const opt = el('option', { value: o.value }, o.label);
        if (o.selected) opt.selected = true;
        s.append(opt);
    }
    return s;
}
export function textarea(attrs = {}) { return el('textarea', { class: 'form-input form-textarea', rows: 3, ...attrs }); }
export function formError() { return el('div', { class: 'form-error', role: 'alert' }); }

// ---------- 状态组件 ----------
export function emptyState(text, sub) {
    return el('div', { class: 'state-block' },
        el('div', { class: 'state-icon' }, '🍃'),
        el('div', { class: 'state-title' }, text),
        sub ? el('div', { class: 'state-sub' }, sub) : null);
}
export function errorState(err, retry) {
    const box = el('div', { class: 'state-block state-error' },
        el('div', { class: 'state-icon' }, '⚠️'),
        el('div', { class: 'state-title' }, '加载失败'),
        el('div', { class: 'state-sub' }, err?.message || '请稍后重试'),
        err?.traceId ? el('div', { class: 'state-trace' }, `trace: ${err.traceId}`) : null);
    if (retry) box.append(el('button', { class: 'btn btn-ghost', onclick: retry }, '重试'));
    return box;
}
export function loadingState(text = '加载中…') {
    return el('div', { class: 'state-block' }, el('div', { class: 'spinner' }), el('div', { class: 'state-sub' }, text));
}
/** 「暂未实现」占位：featureKey 对应 features.js 登记 */
export function pendingState(featureKey, extra) {
    const note = PENDING_NOTES[featureKey] || { title: featureKey, desc: '' };
    return el('div', { class: 'state-block state-pending' },
        el('div', { class: 'pending-badge' }, '暂未实现'),
        el('div', { class: 'state-title' }, note.title),
        el('div', { class: 'state-sub' }, note.desc),
        extra ? el('div', { class: 'state-sub' }, extra) : null);
}
/** 行内小标记（按钮旁 / 卡片角标） */
export function pendingTag(featureKey) {
    const note = PENDING_NOTES[featureKey];
    const tag = el('span', { class: 'tag-pending', title: note?.desc || '' }, '暂未实现');
    return tag;
}
export function isPending(featureKey) { return !FEATURES[featureKey]; }

// ---------- 徽标 ----------
const BADGE_MAP = {
    // 工单类型
    missed_dose: ['漏服提醒', 'amber'], sensitive_event: ['敏感事件', 'red'],
    health_alert: ['健康告警', 'amber'], help_request: ['求助', 'red'], identity_verify: ['身份核验', 'blue'],
    // 工单状态
    open: ['待处理', 'red'], in_progress: ['处理中', 'amber'], closed: ['已关闭', 'green'],
    // 健康分级
    green: ['正常', 'green'], yellow: ['黄色·护工复核', 'amber'], red: ['红色·医生复核', 'red'], undetermined: ['未判定', 'gray'],
    // 复核状态
    none: ['无需复核', 'gray'], pending_staff: ['待护工复核', 'amber'], pending_doctor: ['待医生复核', 'red'], resolved: ['已复核', 'green'],
    // 通用状态
    active: ['启用', 'green'], inactive: ['停用', 'gray'], published: ['已发布', 'green'], draft: ['草稿', 'gray'], disabled: ['停用', 'gray'],
    pending: ['待审批', 'amber'], approved: ['已批准', 'green'], rejected: ['已驳回', 'red'], revoked: ['已撤销', 'gray'],
    // 角色
    staff: ['护工', 'blue'], doctor: ['医生', 'blue'], operator: ['运营', 'blue'], family: ['家属', 'blue'], device: ['设备', 'gray'],
    // 媒体
    opera: ['戏曲', 'blue'], movie: ['电影', 'amber'],
    // 变更申请结果
    confirmed: ['自述已服', 'green'], not_taken: ['未服', 'amber'], refused: ['明确拒绝', 'red'], unclear: ['含糊', 'gray'],
};
export function badge(value, labelOverride) {
    const [label, kind] = BADGE_MAP[value] || [String(value ?? '—'), 'gray'];
    return el('span', { class: `badge badge-${kind}` }, labelOverride || label);
}

// ---------- 表格 ----------
/**
 * renderTable(container, {columns:[{key,label,render?(row)}], rows, empty, onRow?})
 */
export function renderTable(container, { columns, rows, emptyText = '暂无数据', emptySub }) {
    container.innerHTML = '';
    if (!rows.length) { container.append(emptyState(emptyText, emptySub)); return; }
    const table = el('table', { class: 'data-table' });
    const thead = el('thead');
    const hr = el('tr');
    for (const c of columns) hr.append(el('th', {}, c.label));
    thead.append(hr);
    const tbody = el('tbody');
    for (const row of rows) {
        const tr = el('tr');
        for (const c of columns) {
            const td = el('td');
            const v = c.render ? c.render(row) : row[c.key];
            if (v === null || v === undefined) td.textContent = '—';
            else if (v?.nodeType) td.append(v);
            else td.textContent = String(v);
            tr.append(td);
        }
        tbody.append(tr);
    }
    table.append(thead, tbody);
    container.append(el('div', { class: 'table-wrap' }, table));
}

// ---------- 分页 ----------
export function pager({ total, limit, offset, onChange }) {
    const page = Math.floor(offset / limit) + 1;
    const pages = Math.max(1, Math.ceil(total / limit));
    const wrap = el('div', { class: 'pager' },
        el('span', { class: 'pager-info' }, `共 ${total} 条 · 第 ${page}/${pages} 页`));
    const prev = el('button', { class: 'btn btn-ghost btn-sm' }, '上一页');
    const next = el('button', { class: 'btn btn-ghost btn-sm' }, '下一页');
    prev.disabled = offset <= 0;
    next.disabled = offset + limit >= total;
    prev.addEventListener('click', () => onChange(Math.max(0, offset - limit)));
    next.addEventListener('click', () => onChange(offset + limit));
    wrap.append(prev, next);
    return wrap;
}

// ---------- 卡片 ----------
export function card(title, ...content) {
    const c = el('section', { class: 'card' });
    if (title) c.append(el('div', { class: 'card-head' }, el('h2', { class: 'card-title' }, title)));
    const body = el('div', { class: 'card-body' }, ...content);
    c.append(body);
    return { root: c, body };
}
export function statCard(label, value, kind = '') {
    return el('div', { class: 'stat-card' },
        el('div', { class: 'stat-label' }, label),
        el('div', { class: `stat-value ${kind ? 'stat-' + kind : ''}` }, String(value)));
}

// ---------- 错误统一提示 ----------
export function notifyError(err, prefix = '操作失败') {
    if (err?.status === 401) return; // 登录过期：api.js 已统一清会话并跳登录页，这里不再提示
    if (err?.status === 403) toast('当前角色无权执行此操作', 'error');
    else if (err?.status === 409) toast(err.message || '状态冲突，请刷新后重试', 'error');
    else if (err?.status === 503) toast('该服务尚未接入（503）', 'error');
    else toast(`${prefix}：${err?.message || '请稍后重试'}`, 'error');
}