/**
 * 护工工作台：工单看板 / 用药计划（变更申请）/ 声纹管理 / 我的
 * 权限依据：work-orders 列表 staff+doctor；claim/close 仅 staff；
 * plan-changes 创建仅 staff；voiceprints 注册/撤销 device+staff。
 */
import { care, platform, formSubmissionKey } from '../api.js';
import {
    el, esc, card, statCard, renderTable, badge, pager, toast, notifyError,
    openModal, confirmDialog, field, input, select, textarea, formError,
    emptyState, errorState, loadingState, pendingState, fmtTime, fmtFull, todayStr,
} from '../ui.js';
import { state, roleLabel } from '../app.js';
import { elderPicker, parseTimes, DATE_RE } from './common.js';
import { FEATURES } from '../features.js';

// ============================================================
// 工单看板
// ============================================================
/** 各类工单的处置时限（分钟）。超过后仍未关闭，在看板里标红并排到最前 */
const ORDER_SLA_MIN = {
    missed_dose: 15, help_request: 10, sensitive_event: 10, health_alert: 30, identity_verify: 60,
};
/** 常用处理结论：点一下填入，少打字 */
const QUICK_RESOLUTIONS = {
    missed_dose: ['已到房间，看着长者把药吃了', '已到房间，长者说还没吃，已提醒', '已联系家属，由家属跟进'],
    help_request: ['已到房间，长者表示没事了', '已到房间，帮长者解决了问题'],
    sensitive_event: ['已到房间安抚，长者情绪平稳', '已电话联系家属说明情况'],
    health_alert: ['已到房间，陪长者重新量了一次', '已联系医生，按医生意见处理'],
    identity_verify: ['已到房间核对身份，已确认'],
};

/** 距离时限还有多久（分钟，负数表示已超时）。已关闭的工单返回 null */
function slaLeft(o) {
    if (o.status === 'closed') return null;
    const created = new Date(o.created_at).getTime();
    if (isNaN(created)) return null;
    const limit = ORDER_SLA_MIN[o.kind] ?? 30;
    return limit - (Date.now() - created) / 60_000;
}
function timerInfo(o) {
    const left = slaLeft(o);
    if (left === null) return { cls: 'is-ok', text: '—' };
    if (left <= 0) return { cls: 'is-overdue', text: `已超时 ${Math.ceil(-left)} 分钟` };
    if (left <= 5) return { cls: 'is-soon', text: `剩 ${Math.ceil(left)} 分钟` };
    return { cls: 'is-ok', text: `已过 ${Math.max(0, Math.round((ORDER_SLA_MIN[o.kind] ?? 30) - left))} 分钟` };
}
/** 当前页内的排序：已超时 → 我处理中 → 其它未关闭（按创建时间从早到晚）→ 已关闭 */
function sortOrders(items, me) {
    const rank = o => {
        const left = slaLeft(o);
        if (left !== null && left <= 0) return 0;
        if (o.status === 'in_progress' && o.assignee_id === me) return 1;
        if (o.status !== 'closed') return 2;
        return 3;
    };
    return [...items].sort((a, b) => rank(a) - rank(b) || new Date(a.created_at) - new Date(b.created_at));
}

export function renderStaffOrders(container) {
    const filters = { status: '', kind: '', date_from: '', date_to: '', limit: 20, offset: 0 };

    const statsRow = el('div', { class: 'stats-grid' });
    const listCard = card('工单列表');
    const statusSel = select([
        { value: '', label: '全部状态' }, { value: 'open', label: '待处理' },
        { value: 'in_progress', label: '处理中' }, { value: 'closed', label: '已关闭' },
    ]);
    const kindSel = select([
        { value: '', label: '全部类型' }, { value: 'missed_dose', label: '漏服提醒' },
        { value: 'health_alert', label: '健康告警' }, { value: 'sensitive_event', label: '敏感事件' },
        { value: 'help_request', label: '求助' }, { value: 'identity_verify', label: '身份核验' },
    ]);
    const fromInp = input({ type: 'date', title: '起始日期', 'aria-label': '起始日期' });
    const toInp = input({ type: 'date', title: '结束日期', 'aria-label': '结束日期' });
    const refreshBtn = el('button', { class: 'btn btn-ghost btn-sm' }, '刷新');
    const refreshedAt = el('span', { class: 'refresh-bar', 'aria-live': 'off' }, '尚未刷新');
    listCard.root.querySelector('.card-head').append(
        el('div', { class: 'filters' }, statusSel, kindSel, fromInp, toInp, refreshBtn, refreshedAt));

    if (!FEATURES.reminderCallPush) {
        container.append(el('div', { class: 'notice' },
            'ℹ️ 用药提醒的到点推送与超时转单链路（调度器 → 平板 → 工单）后端尚未接通，标记为「暂未实现」；当前列表展示后端已生成的工单。'));
    }
    const reviews = card('健康复核待办');
    container.append(statsRow, listCard.root, reviews.root);
    let offset = 0, generation = 0;
    async function loadReviews() {
        const current = ++generation;
        try {
            const page = await care.pendingReviews({ limit: 10, offset });
            if (current !== generation) return;
            if (!page.items.length && offset) { offset = 0; return loadReviews(); }
            reviews.body.replaceChildren();
            renderTable(reviews.body, {
                columns: [
                    { label: '时间', render: r => fmtTime(r.recorded_at) },
                    { label: '长者', key: 'elder_id' },
                    { label: '关联工单', render: r => r.order_id || '—' },
                    { label: '分级', render: r => badge(r.grade) },
                    { label: '处理', render: r => {
                        if (r.review_state === 'pending_doctor') return '待医生复核';
                        if (!r.thread_id || r.grade !== 'yellow') return '请人工核对';
                        return el('button', { class: 'btn btn-primary btn-sm', onclick: () => reviewYellow(r) }, '复核黄色事项');
                    } },
                ],
                rows: page.items, emptyText: '暂无待复核事项',
            });
            if (page.total > 10) reviews.body.append(pager({
                total: page.total, offset, limit: 10, onChange: off => { offset = off; loadReviews(); },
            }));
        } catch (e) {
            if (current === generation) reviews.body.replaceChildren(errorState(e, loadReviews));
        }
    }

    function reviewYellow(record) {
        const note = textarea({ placeholder: '必填：现场核对结果或转交原因' });
        const err = formError();
        const keyFor = formSubmissionKey();
        const decision = select([{value: 'confirm', label: '确认归档'}, {value: 'escalate', label: '转交医生'}]);
        openModal({
            title: '黄色事项复核',
            body: el('div', {}, el('p', {}, '长者 ' + record.elder_id + ' · ' + fmtFull(record.recorded_at)),
                field('处理方式', decision), field('复核备注', note), err),
            actions: [{label: '取消', kind: 'ghost'}, {label: '提交复核', kind: 'primary', onClick: async (close, btn) => {
                const body = {thread_id: record.thread_id, decision: decision.value, note: note.value.trim()};
                if (!body.note) { err.textContent = '请填写复核备注'; return; }
                btn.disabled = true;
                try {
                    await care.reviewHealth(body, keyFor(body));
                    close();
                    toast(body.decision === 'confirm' ? '事项已归档' : '已转交医生', 'success');
                    loadReviews();
                } catch (e) {
                    btn.disabled = false;
                    err.textContent = e.message || '复核失败';
                    if (e.status === 409 || e.status === 403) loadReviews();
                }
            }}],
        });
    }

    // 页面停在后台时每 30 秒静默刷新一次，倒计时和「已超时」才不会停在旧数字上
    // 监听器具名并在容器卸载时摘掉：避免每次进看板都累积一个 visibilitychange 监听
    const onVisible = () => {
        if (document.visibilityState === 'visible' && document.contains(container)) load({ silent: true });
    };
    document.addEventListener('visibilitychange', onVisible);
    const timer = setInterval(() => {
        if (!document.contains(container)) {
            clearInterval(timer);
            document.removeEventListener('visibilitychange', onVisible);
            return;
        }
        if (document.visibilityState === 'visible') load({ silent: true });
    }, 30_000);

    async function load(opts = {}) {
        loadReviews();
        const silent = !!opts.silent;
        if (!silent) {
            listCard.body.innerHTML = '';
            listCard.body.append(loadingState());
        }
        try {
            const page = await care.orders(filters);
            const items = sortOrders(page.items || [], state.actorId);
            const open = items.filter(o => o.status !== 'closed');
            statsRow.innerHTML = '';
            statsRow.append(
                statCard('已超时未处理（本页）', open.filter(o => (slaLeft(o) ?? 1) <= 0).length, 'red'),
                statCard('我处理中（本页）', items.filter(o => o.status === 'in_progress' && o.assignee_id === state.actorId).length, 'amber'),
                statCard('待认领（本页）', items.filter(o => o.status === 'open').length, ''),
                statCard('敏感/求助未关闭（本页）', open.filter(o => ['sensitive_event', 'help_request'].includes(o.kind)).length, 'red'));
            listCard.body.innerHTML = '';
            if (!items.length) {
                listCard.body.append(emptyState(
                    hasFilter() ? '当前筛选条件下没有工单' : '暂无待办工单',
                    hasFilter() ? '可调整筛选条件后重试' : '所有事项都已处理完毕'));
            } else {
                // 宽屏显示表格，窄屏（手机）显示卡片；两者同时渲染，由样式决定显示哪个
                const tableView = el('div', { class: 'order-table' });
                renderTable(tableView, {
                    columns: [
                        { label: '类型', render: o => badge(o.kind) },
                        { label: '长者', render: o => el('span', { class: 'mono' }, o.elder_id || ('待确认 · 房间 ' + (o.room_id || '未知'))) },
                        { label: '楼栋', render: o => o.building_id },
                        { label: '详情', render: o => el('span', { class: 'cell-ellipsis', title: o.detail }, o.detail) },
                        { label: '状态', render: o => badge(o.status) },
                        { label: '负责人', render: o => ownerText(o) },
                        { label: '创建时间', render: o => fmtTime(o.created_at) },
                        { label: '参考时限', render: o => timerCell(o) },
                        { label: '操作', render: o => rowActions(o) },
                    ],
                    rows: items, emptyText: '暂无待办工单',
                });
                listCard.body.append(tableView, cardsView(items));
            }
            if ((page.total ?? items.length) > filters.limit) {
                listCard.body.append(pager({
                    total: page.total, limit: filters.limit, offset: filters.offset,
                    onChange: off => { filters.offset = off; load(); },
                }));
            }
            refreshedAt.textContent = `更新于 ${new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })} · 每 30 秒自动刷新`;
        } catch (e) {
            if (silent) { refreshedAt.textContent = '自动刷新失败，稍后重试'; return; }
            listCard.body.innerHTML = '';
            listCard.body.append(errorState(e, () => load())); // 保留筛选条件
        }
    }
    function hasFilter() { return filters.status || filters.kind || filters.date_from || filters.date_to; }
    function ownerText(o) {
        if (!o.assignee_id) return '未认领';
        return o.assignee_id === state.actorId ? '我' : o.assignee_id;
    }
    function timerCell(o) {
        const t = timerInfo(o);
        // Order 契约没有 deadline 字段：这是前端按创建时间估的参考时限，不是后端承诺
        return el('span', { class: `order-timer ${t.cls}`, title: '参考时限：按创建时间与处置惯例估算，非后端下发' }, t.text);
    }

    /** 窄屏卡片：一张卡片一件事，底部一个大按钮 */
    function cardsView(items) {
        const wrap = el('div', { class: 'order-cards' });
        for (const o of items) {
            const t = timerInfo(o);
            const head = el('div', { class: 'order-card-head' }, badge(o.kind), timerCell(o));
            const actions = el('div', { class: 'order-card-actions' });
            const main = mainAction(o);
            if (main) actions.append(main);
            actions.append(el('button', { class: 'btn btn-ghost', onclick: () => showDetail(o.order_id) }, '详情'));
            wrap.append(el('div', { class: `order-card ${t.cls === 'is-overdue' ? 'is-overdue' : t.cls === 'is-soon' ? 'is-soon' : ''}` },
                head,
                el('div', { class: 'order-card-title' }, o.detail),
                el('div', { class: 'order-card-meta' },
                    `${o.elder_id || ('待确认 · 房间 ' + (o.room_id || '未知'))} · ${o.building_id || ''} · ${ownerText(o)} · ${fmtTime(o.created_at)}创建`,
                    el('br'), badge(o.status)),
                actions));
        }
        return wrap;
    }

    /** 每个工单只有一个主按钮：待处理→认领，我处理中→完成 */
    function mainAction(o) {
        if (o.status === 'open') return el('button', { class: 'btn btn-primary', onclick: () => claim(o) }, '认领');
        if (o.status === 'in_progress' && o.assignee_id === state.actorId) {
            return el('button', { class: 'btn btn-success', onclick: () => closeFlow(o) }, '完成并填写结果');
        }
        return null;
    }
    function rowActions(o) {
        const wrap = el('div', { class: 'cell-actions' });
        const main = mainAction(o);
        if (main) {
            main.classList.add('btn-sm');
            wrap.append(main);
        } else if (o.status === 'in_progress') {
            wrap.append(el('span', { class: 'form-hint' }, `由 ${ownerText(o)} 处理中`));
        }
        wrap.append(el('button', { class: 'btn btn-ghost btn-sm', onclick: () => showDetail(o.order_id) }, '详情'));
        return wrap;
    }

    async function claim(o) {
        try {
            await care.claim(o.order_id, o.version);
            toast('认领成功，到房间处理完后点「完成并填写结果」', 'success');
            load({ silent: true });
        } catch (e) {
            if (e.status === 409) { toast('该工单已被其他护工认领或状态已变化，已刷新', 'error'); load({ silent: true }); }
            else notifyError(e, '认领失败');
        }
    }

    function closeFlow(o) {
        const note = textarea({ placeholder: '必填：处理结果，如「已到房间核对，长者已服药」', 'aria-label': '处理结果' });
        const err = formError();
        const quick = el('div', { class: 'quick-resolutions', role: 'group', 'aria-label': '常用处理结果' });
        for (const text of (QUICK_RESOLUTIONS[o.kind] || ['已到房间，已处理完毕'])) {
            quick.append(el('button', { type: 'button', onclick: () => { note.value = text; note.focus(); } }, text));
        }
        openModal({
            title: `完成工单 · ${o.order_id}`,
            body: el('div', {},
                el('p', { class: 'confirm-text', style: 'margin-bottom:12px' }, o.detail),
                o.kind === 'health_alert'
                    ? el('div', { class: 'notice' }, '关闭工单只记录现场处理结果，不会改变健康事项的复核状态；复核结论请在健康复核入口提交。')
                    : null,
                el('div', { class: 'form-hint', style: 'margin-bottom:6px' }, '点一句话直接填入：'),
                quick,
                field('处理结果（必填）', note), err),
            actions: [
                { label: '取消', kind: 'ghost' },
                { label: '确认完成', kind: 'primary', onClick: async (close, btn) => {
                    const resolution = note.value.trim();
                    if (!resolution) { err.textContent = '请填写处理结果'; return; }
                    btn.disabled = true;
                    try {
                        await care.close(o.order_id, o.version, resolution);
                        close(); toast('工单已完成', 'success'); load({ silent: true });
                    } catch (e) {
                        btn.disabled = false;
                        if (e.status === 409) { err.textContent = '工单状态已变化，请关闭后刷新重试'; load({ silent: true }); }
                        else err.textContent = e.message || '操作失败';
                    }
                }},
            ],
        });
    }

    async function showDetail(orderId) {
        const body = el('div', {}, loadingState());
        const close = openModal({ title: '工单详情', body, width: 560 });
        try {
            const o = await care.order(orderId);
            body.innerHTML = '';
            const kv = el('table', { class: 'kv-table' });
            const rows = [
                ['工单 ID', o.order_id], ['类型', badge(o.kind)], ['长者', o.elder_id || ('待确认 · 房间 ' + (o.room_id || '未知'))],
                ['楼栋', o.building_id], ['状态', badge(o.status)], ['负责人', o.assignee_id || '未认领'],
                ['详情', o.detail], ['来源事件', o.source_event_id],
                ['创建时间', fmtFull(o.created_at)], ['关闭时间', fmtFull(o.closed_at)],
                ['处理结果', o.resolution || '—'], ['版本', `v${o.version}`],
            ];
            for (const [k, v] of rows) {
                const tr = el('tr', {}, el('th', {}, k));
                const td = el('td');
                if (v?.nodeType) td.append(v); else td.textContent = String(v ?? '—');
                tr.append(td); kv.append(tr);
            }
            body.append(kv);
            const actions = el('div', { style: 'display:flex;gap:8px;justify-content:flex-end;margin-top:16px' });
            if (o.status === 'open') actions.append(el('button', { class: 'btn btn-primary btn-sm', onclick: () => { close(); claim(o); } }, '认领'));
            if (o.status === 'in_progress' && o.assignee_id === state.actorId) {
                actions.append(el('button', { class: 'btn btn-success btn-sm', onclick: () => { close(); closeFlow(o); } }, '完成并填写结果'));
            }
            body.append(actions);
        } catch (e) {
            body.innerHTML = '';
            body.append(errorState(e));
        }
    }

    statusSel.addEventListener('change', () => { filters.status = statusSel.value; filters.offset = 0; load(); });
    kindSel.addEventListener('change', () => { filters.kind = kindSel.value; filters.offset = 0; load(); });
    fromInp.addEventListener('change', () => { filters.date_from = fromInp.value; filters.offset = 0; load(); });
    toInp.addEventListener('change', () => { filters.date_to = toInp.value; filters.offset = 0; load(); });
    refreshBtn.addEventListener('click', load);
    load();
}

// ============================================================
// 用药计划（护工只能申请变更，医生审批后生效）
// ============================================================
export function renderStaffMeds(container) {
    const pickCard = card('选择长者');
    pickCard.body.append(elderPicker(elder => loadPlans(elder.elder_id)));
    const planCard = card('用药计划（本楼栋负责范围）');
    const changeCard = card('变更申请记录');
    planCard.body.append(emptyState('请先载入长者', '输入长者 ID 后查看其用药计划'));
    changeCard.body.append(emptyState('请先载入长者'));
    container.append(pickCard.root, planCard.root, changeCard.root);

    async function loadPlans(elderId) {
        planCard.body.innerHTML = '';
        planCard.body.append(loadingState());
        try {
            const page = await care.plans(elderId, { limit: 100 });
            const plans = page.items || [];
            planCard.body.innerHTML = '';
            renderTable(planCard.body, {
                columns: [
                    { label: '药品', key: 'medication_label' },
                    { label: '服用时间', render: p => (p.schedule_times || []).join('、') },
                    { label: '起始日', key: 'starts_on' },
                    { label: '结束日', render: p => p.ends_on || '—' },
                    { label: '状态', render: p => badge(p.status) },
                    { label: '版本', render: p => `v${p.version}` },
                    { label: '操作', render: p => el('button', { class: 'btn btn-ghost btn-sm', onclick: () => changeFlow(elderId, p) }, '申请变更') },
                ],
                rows: plans, emptyText: '该长者暂无用药计划',
            });
            planCard.body.append(el('div', { class: 'form-hint', style: 'margin-top:10px' },
                '护工不能直接修改计划；提交申请后由负责该长者的医生审批，批准前原计划保持不变。'));
        } catch (e) {
            planCard.body.innerHTML = '';
            planCard.body.append(errorState(e, () => loadPlans(elderId)));
        }
        loadChanges(elderId);
    }

    async function loadChanges(elderId) {
        changeCard.body.innerHTML = '';
        changeCard.body.append(loadingState());
        try {
            const page = await care.changes({ elder_id: elderId, limit: 100 });
            changeCard.body.innerHTML = '';
            renderTable(changeCard.body, {
                columns: [
                    { label: '计划', render: c => el('span', { class: 'mono' }, c.plan_id) },
                    { label: '拟变更', render: c => el('span', { class: 'cell-ellipsis', title: JSON.stringify(c.changes) }, formatChanges(c.changes)) },
                    { label: '原因', render: c => el('span', { class: 'cell-ellipsis', title: c.reason }, c.reason) },
                    { label: '申请人', key: 'requested_by' },
                    { label: '状态', render: c => badge(c.status) },
                    { label: '申请时间', render: c => fmtTime(c.requested_at) },
                    { label: '审批备注', render: c => c.review_note || '—' },
                ],
                rows: page.items || [], emptyText: '暂无变更申请',
            });
        } catch (e) {
            changeCard.body.innerHTML = '';
            changeCard.body.append(errorState(e, () => loadChanges(elderId)));
        }
    }

    function changeFlow(elderId, plan) {
        const keyFor = formSubmissionKey();
        const labelInp = input({ placeholder: `当前：${plan.medication_label}（不改留空）` });
        const timesInp = input({ placeholder: `当前：${(plan.schedule_times || []).join(',')}（不改留空）` });
        const startInp = input({ type: 'date' });
        const endInp = input({ type: 'date' });
        const statusSel = select([
            { value: '', label: '保持不变' }, { value: 'active', label: '启用' }, { value: 'inactive', label: '停用' },
        ]);
        const reasonInp = textarea({ placeholder: '必填：变更原因，如「医生建议调整剂量」' });
        const err = formError();
        openModal({
            title: `申请变更 · ${plan.medication_label}（v${plan.version}）`,
            body: el('div', {},
                field('药品名称', labelInp),
                field('服用时间（HH:MM，逗号分隔）', timesInp),
                el('div', { class: 'form-row' }, field('起始日', startInp), field('结束日', endInp)),
                field('状态', statusSel),
                field('变更原因（必填）', reasonInp), err),
            actions: [
                { label: '取消', kind: 'ghost' },
                { label: '提交申请', kind: 'primary', onClick: async (close, btn) => {
                    const reason = reasonInp.value.trim();
                    if (!reason) { err.textContent = '请填写变更原因'; return; }
                    const changes = {};
                    if (labelInp.value.trim()) changes.medication_label = labelInp.value.trim();
                    if (timesInp.value.trim()) {
                        const r = parseTimes(timesInp.value.trim());
                        if (r.error) { err.textContent = r.error; return; }
                        changes.schedule_times = r.times;
                    }
                    if (startInp.value) changes.starts_on = startInp.value;
                    if (endInp.value) changes.ends_on = endInp.value;
                    if (statusSel.value) changes.status = statusSel.value;
                    if (!Object.keys(changes).length) { err.textContent = '至少填写一项变更内容'; return; }
                    btn.disabled = true;
                    try {
                        const body = {
                            elder_id: elderId, plan_id: plan.plan_id,
                            base_plan_version: plan.version, changes, reason,
                        };
                        await care.requestChange(body, keyFor(body));
                        close();
                        toast('已提交变更申请，等待医生审批（批准前原计划不变）', 'success');
                        loadPlans(elderId);
                    } catch (e) {
                        btn.disabled = false;
                        err.textContent = e.status === 409 ? '计划版本已变化，请关闭弹窗刷新后重新提交' : (e.message || '提交失败');
                    }
                }},
            ],
        });
    }
}

function formatChanges(c) {
    if (!c) return '—';
    const NAME = { medication_label: '药品', schedule_times: '时间', starts_on: '起始', ends_on: '结束', status: '状态' };
    return Object.entries(c).map(([k, v]) => `${NAME[k] || k}→${Array.isArray(v) ? v.join(',') : v}`).join('；');
}

// ============================================================
// 声纹管理（注册 / 撤销）
// ============================================================
export function renderStaffVoiceprints(container) {
    const c = card('声纹注册 / 撤销');
    c.body.append(el('div', { class: 'notice notice-info' },
        '双人间靠声纹认人。注册建议 15 秒以上、安静环境朗读一段话；同一长者重复注册会自动撤销旧声纹。音频在前端转为 16kHz 单声道 PCM 后提交，服务端向量 72 小时自动过期。'));

    const elderInp = input({ placeholder: '长者 ID，如 elder_demo_b' });
    const elderName = el('span', { class: 'form-hint' }, '');
    const verifyBtn = el('button', { class: 'btn btn-ghost btn-sm' }, '核对姓名');
    verifyBtn.addEventListener('click', async () => {
        const id = elderInp.value.trim();
        if (!id) return;
        try {
            const e = await platform.elder(id);
            elderName.textContent = `✓ ${e.display_name}（${e.status === 'active' ? '在住' : '停用'}）`;
        } catch (err) {
            elderName.textContent = '';
            toast(err.status === 404 ? '长者不存在' : err.message, 'error');
        }
    });
    const methodSel = select([
        { value: 'voice', label: '现场口头同意（voice）' },
        { value: 'staff_token', label: '工牌在场核验（staff_token）' },
    ]);
    const noteInp = input({ placeholder: '可选：工单号 / 备注（≤200 字）', maxlength: 200 });

    const recBtn = el('button', { class: 'btn btn-primary' }, '🎙️ 开始录音');
    const recInfo = el('span', { class: 'form-hint' }, '尚未录音（建议 15–20 秒）');
    const recErr = formError();
    let recorded = null;
    let recorder = null;

    recBtn.addEventListener('click', async () => {
        if (recorder) { recorder.stop(); return; }
        recErr.textContent = '';
        try {
            recBtn.textContent = '⏹ 停止录音';
            recorder = await startRecording(sec => { recInfo.textContent = `录音中… ${sec}s（建议 ≥15s）`; });
            const result = await recorder.done;
            recorder = null;
            recorded = result;
            recBtn.textContent = '🎙️ 重新录音';
            recInfo.textContent = `✅ 已录 ${(result.sample_ms / 1000).toFixed(1)}s · 16kHz PCM · ${(result.bytes / 1024).toFixed(0)} KB`;
        } catch (e) {
            recorder = null;
            recBtn.textContent = '🎙️ 开始录音';
            recErr.textContent = `录音失败：${e.message}`;
        }
    });

    // 上传音频文件：与现场录音共用同一条 16k PCM 管线（blobTo16kPcm），效果等同
    const fileInp = input({ type: 'file', accept: 'audio/*', style: 'flex:1;min-width:220px' });
    const fileInfo = el('span', { class: 'form-hint' }, '支持 wav / mp3 / m4a 等，与现场录音等效');
    fileInp.addEventListener('change', async () => {
        const file = fileInp.files?.[0];
        recErr.textContent = '';
        if (!file) return;
        fileInfo.textContent = '正在解析音频…';
        try {
            const pcm = await blobTo16kPcm(file);
            if (pcm.length < 24000) throw new Error('音频太短（需 ≥ 1.5 秒）');
            // 后端 sample_ms ≤ 30s：超长截取前 30 秒（与录音 30s 上限对齐）
            const trimmed = pcm.length > 480000 ? pcm.subarray(0, 480000) : pcm;
            recorded = {
                pcm_b64: int16ToB64(trimmed),
                sample_ms: Math.round(trimmed.length / 16),
                bytes: trimmed.length * 2,
            };
            fileInfo.textContent = `✅ 已载入「${file.name}」· ${(recorded.sample_ms / 1000).toFixed(1)}s · 16kHz PCM · ${(recorded.bytes / 1024).toFixed(0)} KB${pcm.length > 480000 ? '（超 30s 已截取）' : ''}`;
            recInfo.textContent = '尚未录音（建议 15–20 秒）';
        } catch (e) {
            recErr.textContent = `文件解析失败：${e.message}`;
            fileInfo.textContent = '支持 wav / mp3 / m4a 等，与现场录音等效';
            recorded = null;
        }
    });

    const submitErr = formError();
    const resultBox = el('div');
    const enrollBtn = el('button', { class: 'btn btn-success' }, '注册声纹');
    const revokeBtn = el('button', { class: 'btn btn-danger' }, '撤销该长者声纹');

    enrollBtn.addEventListener('click', async () => {
        const elderId = elderInp.value.trim();
        submitErr.textContent = ''; resultBox.innerHTML = '';
        if (!elderId) { submitErr.textContent = '请填写长者 ID'; return; }
        if (!recorded) { submitErr.textContent = '请先录音或上传音频文件'; return; }
        if (recorded.sample_ms < 1000) { submitErr.textContent = '录音太短（至少 1 秒）'; return; }
        enrollBtn.disabled = true;
        try {
            const out = await platform.enrollVoiceprint({
                elder_id: elderId,
                pcm_b64: recorded.pcm_b64,
                sample_ms: Math.min(30000, recorded.sample_ms),
                consent: { method: methodSel.value, note: noteInp.value.trim() || null },
            });
            resultBox.append(el('div', { class: 'result-card' },
                el('strong', {}, '✅ 注册成功'), el('br'),
                `长者：${out.elder_id}`, el('br'),
                `声纹伪名：${out.voiceprint_ref}`, el('br'),
                `旧声纹：${out.revoked_previous ? '已自动撤销' : '无（首次注册）'}`, el('br'),
                `模型版本：${out.model_version} · 同意记录：${out.consent_id}`, el('br'),
                `创建时间：${fmtFull(out.created_at)}`));
            recorded = null;
            recInfo.textContent = '尚未录音（建议 15–20 秒）';
        } catch (e) {
            submitErr.textContent = e.status === 503 ? '声纹服务未启用（8766 未配置），请联系运营' : (e.message || '注册失败');
        } finally { enrollBtn.disabled = false; }
    });

    revokeBtn.addEventListener('click', async () => {
        const elderId = elderInp.value.trim();
        submitErr.textContent = ''; resultBox.innerHTML = '';
        if (!elderId) { submitErr.textContent = '请填写长者 ID'; return; }
        if (!(await confirmDialog('撤销声纹', `确认撤销 ${elderId} 的声纹？撤销后立即失效，向量将被擦除。`, { okLabel: '确认撤销', danger: true }))) return;
        try {
            const out = await platform.revokeVoiceprint(elderId, { method: methodSel.value, note: noteInp.value.trim() || null });
            resultBox.append(el('div', { class: 'result-card' },
                el('strong', {}, '✅ 撤销成功'), el('br'),
                `撤销时间：${fmtFull(out.revoked_at)}`, el('br'),
                `向量擦除：${out.vector_deleted ? '已擦除' : '待巡检补删'}`));
        } catch (e) {
            submitErr.textContent = e.message || '撤销失败';
        }
    });

    c.body.append(
        el('div', { class: 'form-row' },
            field('长者 ID（必填）', el('div', { class: 'elder-bar' }, elderInp, verifyBtn), elderName),
            field('同意方式（必填）', methodSel)),
        field('备注', noteInp),
        el('div', { style: 'display:flex;align-items:center;gap:14px;margin:14px 0' }, recBtn, recInfo),
        el('div', { style: 'display:flex;align-items:center;gap:14px;margin:0 0 14px' }, fileInp, fileInfo),
        recErr,
        el('div', { style: 'display:flex;gap:10px;margin-top:8px' }, enrollBtn, revokeBtn),
        submitErr, resultBox);
    container.append(c.root);
}

// ---- 录音管线：MediaRecorder → 16kHz 单声道 Int16 PCM → base64 ----
async function startRecording(onTick) {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('当前浏览器不支持麦克风（需 HTTPS 或 localhost）');
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    const mime = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/wav']
        .find(m => window.MediaRecorder?.isTypeSupported?.(m)) || '';
    const mr = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    const chunks = [];
    mr.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
    const startedAt = Date.now();
    const ticker = setInterval(() => onTick?.(Math.floor((Date.now() - startedAt) / 1000)), 500);
    const done = new Promise((resolve, reject) => {
        mr.onstop = async () => {
            clearInterval(ticker);
            stream.getTracks().forEach(t => t.stop());
            try {
                const blob = new Blob(chunks, { type: mr.mimeType });
                const pcm = await blobTo16kPcm(blob);
                resolve({ pcm_b64: int16ToB64(pcm), sample_ms: Math.round(pcm.length / 16), bytes: pcm.length * 2 });
            } catch (e) { reject(e); }
        };
        mr.onerror = () => { clearInterval(ticker); stream.getTracks().forEach(t => t.stop()); reject(new Error('录音器出错')); };
    });
    mr.start(250);
    const autoStop = setTimeout(() => { if (mr.state !== 'inactive') mr.stop(); }, 30000);
    done.finally(() => clearTimeout(autoStop));
    return { stop: () => { if (mr.state !== 'inactive') mr.stop(); }, done };
}

async function blobTo16kPcm(blob) {
    const ctx = new AudioContext();
    try {
        const buf = await ctx.decodeAudioData(await blob.arrayBuffer());
        let float;
        if (buf.sampleRate === 16000) {
            float = buf.getChannelData(0);
        } else {
            const off = new OfflineAudioContext(1, Math.ceil(buf.length * 16000 / buf.sampleRate), 16000);
            const src = off.createBufferSource();
            src.buffer = buf; src.connect(off.destination); src.start(0);
            float = (await off.startRendering()).getChannelData(0);
        }
        const pcm = new Int16Array(float.length);
        for (let i = 0; i < float.length; i++) {
            const v = Math.max(-1, Math.min(1, float[i]));
            pcm[i] = v < 0 ? v * 0x8000 : v * 0x7FFF;
        }
        return pcm;
    } finally { ctx.close(); }
}

function int16ToB64(int16) {
    // 用 byteOffset/byteLength：subarray 截断后 buffer 仍是整块，直接 .buffer 会带出多余字节
    const bytes = new Uint8Array(int16.buffer, int16.byteOffset, int16.byteLength);
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x800) {
        bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x800));
    }
    return btoa(bin);
}

// ============================================================
// 我的
// ============================================================
export function renderStaffMe(container) {
    const c = card('工牌信息');
    const kv = el('table', { class: 'kv-table' });
    for (const [k, v] of [
        ['账号', state.displayName], ['Actor ID', state.actorId],
        ['角色', roleLabel(state.role)], ['身份状态', state.identityMode],
    ]) {
        kv.append(el('tr', {}, el('th', {}, k), el('td', {}, String(v ?? '—'))));
    }
    c.body.append(kv,
        el('div', { class: 'form-hint', style: 'margin-top:12px' },
            '数据范围由服务端按楼栋授权强制执行：只能查看和处置负责楼栋的工单与长者，跨楼栋请求会被拒绝（403）。'));
    container.append(c.root);
}
