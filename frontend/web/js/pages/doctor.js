/**
 * 医生工作台：健康趋势与复核 / 用药管理 / 变更审批
 * 权限依据：health-records 列表仅 doctor；hitl/resume staff+doctor；
 * 计划创建/修改仅 doctor；plan-changes 审批仅 doctor。
 */
import { care, formSubmissionKey } from '../api.js';
import {
    el, card, statCard, renderTable, badge, toast, notifyError,
    openModal, field, input, select, textarea, formError,
    emptyState, errorState, loadingState, fmtTime, fmtFull,
} from '../ui.js';
import { elderPicker, parseTimes } from './common.js';
import { confirmDialog } from '../ui.js';

const GRADE_LABEL = { green: '正常', yellow: '黄色（需留意）', red: '红色（异常）', undetermined: '未判定' };

// ============================================================
// 健康趋势与复核
// ============================================================
export function renderDoctorHealth(container) {
    const filters = { date_from: '', date_to: '', grade: '', limit: 100, offset: 0 };
    let elderId = null;
    let allRecs = []; // 当前筛选范围内的全部记录，供复核弹窗画近期趋势

    const pickCard = card('选择长者');
    pickCard.body.append(elderPicker(e => { elderId = e.elder_id; load(); }));
    const statsRow = el('div', { class: 'stats-grid' });
    const chartCard = card('自报血压趋势');
    const listCard = card('健康记录明细');
    const gradeSel = select([
        { value: '', label: '全部分级' }, { value: 'green', label: '正常' },
        { value: 'yellow', label: '黄色' }, { value: 'red', label: '红色' },
        { value: 'undetermined', label: '未判定' },
    ]);
    const fromInp = input({ type: 'date' });
    const toInp = input({ type: 'date' });
    listCard.root.querySelector('.card-head').append(el('div', { class: 'filters' }, gradeSel, fromInp, toInp));
    chartCard.body.append(emptyState('请先载入长者', '数据均为长者自报，缺项保留断点，不代表设备测量'));
    listCard.body.append(emptyState('请先载入长者'));
    container.append(pickCard.root, statsRow, chartCard.root, listCard.root);

    async function load() {
        if (!elderId) return;
        listCard.body.innerHTML = '';
        listCard.body.append(loadingState());
        try {
            const page = await care.healthRecords(elderId, filters);
            const recs = page.items || [];
            allRecs = recs;
            statsRow.innerHTML = '';
            statsRow.append(
                statCard('记录数（当前范围）', recs.length),
                statCard('黄/红异常', recs.filter(r => r.grade === 'yellow' || r.grade === 'red').length, 'amber'),
                statCard('待医生复核', recs.filter(r => r.review_state === 'pending_doctor').length, 'red'),
                statCard('含缺项记录', recs.filter(r => (r.missing_fields || []).length > 0).length));
            drawChart(chartCard.body, recs);
            listCard.body.innerHTML = '';
            renderTable(listCard.body, {
                columns: [
                    { label: '采集时间', render: r => fmtFull(r.recorded_at) },
                    { label: '血压(自报)', render: r => `${r.systolic ?? '未采集'} / ${r.diastolic ?? '未采集'}` },
                    { label: '睡眠(h)', render: r => r.sleep_hours ?? '未采集' },
                    { label: '情绪', render: r => r.mood || '未采集' },
                    { label: '主诉', render: r => el('span', { class: 'cell-ellipsis', title: r.chief_complaint || '' }, r.chief_complaint || '—') },
                    { label: '分级', render: r => badge(r.grade) },
                    { label: '复核状态', render: r => badge(r.review_state) },
                    { label: '关联工单', render: r => r.order_id ? el('span', { class: 'mono' }, r.order_id) : '—' },
                    { label: '模拟医院回执', render: r => r.hospital_receipt ? el('span', { class: 'mono' }, r.hospital_receipt) : '—' },
                    { label: '缺项', render: r => (r.missing_fields || []).length ? el('span', { class: 'badge badge-gray' }, `${r.missing_fields.length} 项`) : '—' },
                    { label: '操作', render: r => reviewAction(r) },
                ],
                rows: recs, emptyText: '该时间范围内暂无健康记录',
            });
        } catch (e) {
            listCard.body.innerHTML = '';
            listCard.body.append(errorState(e, load));
        }
    }

    function reviewAction(r) {
        if (!r.thread_id && r.review_state.startsWith('pending_')) {
            return el('span', { class: 'form-hint' }, '缺少会话信息，请人工核对');
        }
        if (r.review_state === 'pending_doctor') {
            return el('button', { class: 'btn btn-primary btn-sm', onclick: () => reviewFlow(r) }, '复核处理');
        }
        if (r.review_state === 'pending_staff') {
            return el('span', { class: 'form-hint' }, '待护工先复核');
        }
        return '—';
    }

    function reviewFlow(r) {
        const decisionSel = select([
            { value: 'confirm', label: '确认异常 —— 数值属实，按异常处理' },
            { value: 'dismiss', label: '排除误报 —— 长者报错了，不用处理' },
            { value: 'follow_up', label: '跟进观察 —— 暂不处理，过几天再看' },
            { value: 'escalate', label: '升级上报 —— 转给上级或医院跟进' },
        ]);
        const noteInp = textarea({ placeholder: '必填：复核结论，如「已电话核实，建议门诊随访」' });
        const err = formError();
        // 弹窗里附上近期趋势，方便对照「这次异常」和「平时水平」
        const trendBox = el('div', { style: 'margin:4px 0 12px' });
        const recent = allRecs.filter(x => new Date(x.recorded_at) <= new Date(r.recorded_at)).slice(-14);
        if (recent.length >= 2) drawChart(trendBox, recent, { table: false });
        openModal({
            title: `健康复核 · ${fmtFull(r.recorded_at)}`,
            width: 680,
            body: el('div', {},
                el('p', { class: 'confirm-text', style: 'margin-bottom:12px' },
                    `自报血压 ${r.systolic ?? '—'}/${r.diastolic ?? '—'} mmHg · 主诉：${r.chief_complaint || '无'} · 分级：${GRADE_LABEL[r.grade] || r.grade}`),
                trendBox,
                r.grade === 'red' ? el('div', { class: 'notice' }, '红色事项：确认异常后由后端按流程发起模拟医院请求（教学演示），确认前不会发起。') : null,
                field('处理决定', decisionSel),
                field('复核备注（必填）', noteInp), err),
            actions: [
                { label: '取消', kind: 'ghost' },
                { label: '提交复核', kind: 'primary', onClick: async (close, btn) => {
                    const note = noteInp.value.trim();
                    if (!note) { err.textContent = '请填写复核备注'; return; }
                    btn.disabled = true;
                    try {
                        const res = await care.reviewHealth({ thread_id: r.thread_id, decision: decisionSel.value, note });
                        close();
                        // 回执只来自后端实际返回；没有回执时不得声称已发起模拟医院请求。
                        if (res && res.hospital_receipt) {
                            toast(`复核已记录，模拟医院回执 ${res.hospital_receipt}`, 'success');
                        } else {
                            toast('复核结论已记录', 'success');
                        }
                        load();
                    } catch (e) {
                        btn.disabled = false;
                        err.textContent = e.message || '复核失败';
                        if (e.status === 409) load();
                    }
                }},
            ],
        });
    }

    gradeSel.addEventListener('change', () => { filters.grade = gradeSel.value; load(); });
    fromInp.addEventListener('change', () => { filters.date_from = fromInp.value; load(); });
    toInp.addEventListener('change', () => { filters.date_to = toInp.value; load(); });
}

const SVG_NS = 'http://www.w3.org/2000/svg';
function svgEl(tag, attrs = {}, text) {
    const n = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) n.setAttribute(k, v);
    if (text !== undefined) n.textContent = text;
    return n;
}
const fmtDay = v => { const d = new Date(v); return isNaN(d.getTime()) ? String(v) : d.toLocaleString('zh-CN'); };

/**
 * SVG 血压趋势：缺项断点不连线；160/180 阈值参考线。
 * - 画布宽度跟随容器，文字与圆点不会被拉伸
 * - 每个数据点有放大的透明命中区，鼠标悬停或手指点按都会显示数值
 * - 高压与低压之间填充浅色带（脉压带），方便看出两者差距
 * options.table  是否附「查看数据表」切换（给读屏软件和看不清图的人用）
 */
function drawChart(body, recs, options = {}) {
    body.innerHTML = '';
    const sorted = [...recs].sort((a, b) => new Date(a.recorded_at) - new Date(b.recorded_at));
    if (!sorted.length) { body.append(emptyState('暂无血压数据')); return; }
    if (!sorted.some(r => (r.systolic ?? 0) > 0 || (r.diastolic ?? 0) > 0)) {
        body.append(emptyState('这些记录都没有采集血压', '可提醒长者在健康采集时补量一次')); return;
    }

    const box = el('div', { class: 'chart-box' });
    const tip = el('div', { class: 'chart-tip', role: 'status', hidden: '' });
    const C = { sys: '#B23A2E', dia: '#34628F', axis: '#756657', grid: '#EFE6D7', missing: '#B5A58A' };
    const H = 260, L = 46, R = 16, T = 18, B = 34;
    let width = 0;

    function render() {
        const w = Math.max(320, Math.round(box.parentElement?.clientWidth || box.clientWidth || 720) - 2);
        if (Math.abs(w - width) < 24) return; // 宽度变化很小不重画
        width = w;
        box.querySelectorAll('svg').forEach(n => n.remove());
        const W = width, cw = W - L - R, ch = H - T - B;
        const vals = sorted.flatMap(r => [r.systolic, r.diastolic]).filter(v => typeof v === 'number' && v > 0);
        const yMin = Math.max(40, Math.min(120, ...vals) - 12);
        const yMax = Math.min(230, Math.max(190, ...vals) + 12);
        const n = sorted.length;
        const xOf = i => L + (n === 1 ? cw / 2 : (i / (n - 1)) * cw);
        const yOf = v => T + ch - ((v - yMin) / (yMax - yMin)) * ch;
        const ok = v => typeof v === 'number' && v > 0;

        const svg = svgEl('svg', {
            viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'xMidYMid meet',
            role: 'img', 'aria-label': `自报血压趋势图，共 ${n} 条记录`,
        });
        // 网格与 y 轴
        for (let i = 0; i <= 4; i++) {
            const v = yMin + (yMax - yMin) * i / 4, y = yOf(v);
            svg.append(svgEl('line', { x1: L, y1: y, x2: L + cw, y2: y, stroke: C.grid }));
            svg.append(svgEl('text', { x: L - 8, y: y + 4, 'text-anchor': 'end', fill: C.axis, 'font-size': 12 }, String(Math.round(v))));
        }
        // 阈值线
        for (const [v, color, label] of [[160, C.sys, '黄色阈值 160'], [180, C.sys, '红色阈值 180']]) {
            if (v > yMin && v < yMax) {
                const y = yOf(v);
                svg.append(svgEl('line', { x1: L, y1: y, x2: L + cw, y2: y, stroke: color, 'stroke-dasharray': '5 4', opacity: '.4' }));
                svg.append(svgEl('text', { x: L + cw, y: y - 4, 'text-anchor': 'end', fill: color, 'font-size': 12, opacity: '.85' }, label));
            }
        }
        // x 轴标签（最多 8 个，首尾都有）
        const step = Math.max(1, Math.ceil((n - 1) / 7));
        const labelled = new Set([0, n - 1]);
        for (let i = 0; i < n; i += step) labelled.add(i);
        sorted.forEach((r, i) => {
            if (!labelled.has(i)) return;
            const d = new Date(r.recorded_at);
            svg.append(svgEl('text', { x: xOf(i), y: H - 12, 'text-anchor': 'middle', fill: C.axis, 'font-size': 12 },
                isNaN(d.getTime()) ? '—' : `${d.getMonth() + 1}/${d.getDate()}`));
        });

        // 脉压带：同一条记录里高压和低压都有时，连成一条浅色竖带
        const bandPts = [];
        const lo = [], hi = [];
        sorted.forEach((r, i) => {
            if (ok(r.systolic) && ok(r.diastolic)) {
                lo.push(`${xOf(i)},${yOf(r.diastolic)}`);
                hi.unshift(`${xOf(i)},${yOf(r.systolic)}`);
            } else if (lo.length) { bandPts.push([...lo, ...hi]); lo.length = 0; hi.length = 0; }
        });
        if (lo.length) bandPts.push([...lo, ...hi]);
        for (const pts of bandPts) svg.append(svgEl('polygon', { points: pts.join(' '), fill: C.sys, opacity: '.07' }));

        // 折线（缺项断开）与数据点
        for (const [key, color, name] of [['systolic', C.sys, '高压'], ['diastolic', C.dia, '低压']]) {
            let seg = [];
            const flush = () => {
                if (seg.length > 1) svg.append(svgEl('polyline', { fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linejoin': 'round', points: seg.join(' ') }));
                seg = [];
            };
            sorted.forEach((r, i) => {
                const v = r[key];
                if (ok(v)) {
                    seg.push(`${xOf(i)},${yOf(v)}`);
                    svg.append(svgEl('circle', { cx: xOf(i), cy: yOf(v), r: 3.6, fill: color, stroke: '#fff', 'stroke-width': 1.2 }));
                } else {
                    flush();
                    if (!ok(r.systolic) && !ok(r.diastolic)) {
                        svg.append(svgEl('text', { x: xOf(i), y: T + ch - 6, 'text-anchor': 'middle', fill: C.missing, 'font-size': 14 }, '×'));
                    }
                }
            });
            flush();
        }
        // 命中区：比可见圆点大得多，手指也能点中
        sorted.forEach((r, i) => {
            if (!ok(r.systolic) && !ok(r.diastolic)) return;
            const hit = svgEl('circle', {
                cx: xOf(i), cy: yOf(ok(r.systolic) ? r.systolic : r.diastolic), r: 14,
                fill: 'transparent', class: 'chart-dot', tabindex: '0',
                role: 'button',
                'aria-label': `${fmtDay(r.recorded_at)}，高压 ${r.systolic ?? '未采集'}，低压 ${r.diastolic ?? '未采集'}`,
            });
            const show = () => {
                tip.innerHTML = '';
                tip.append(el('div', {}, fmtDay(r.recorded_at)), el('div', {},
                    el('b', { style: `color:${C.sys}` }, `高压 ${r.systolic ?? '—'}`), ' / ',
                    el('b', { style: `color:${C.dia}` }, `低压 ${r.diastolic ?? '—'}`)));
                tip.hidden = false;
                const y = ok(r.systolic) ? yOf(r.systolic) : yOf(r.diastolic);
                const half = tip.offsetWidth / 2 || 70;
                tip.style.left = `${Math.min(Math.max(xOf(i), half + 4), W - half - 4)}px`;
                // 提示框画在点的上方；点太靠上时下移，避免被卡片顶部裁掉
                tip.style.top = `${Math.max(y, 84)}px`;
            };
            const hide = () => { tip.hidden = true; };
            hit.addEventListener('pointerenter', show);
            hit.addEventListener('pointerleave', hide);
            hit.addEventListener('focus', show);
            hit.addEventListener('blur', hide);
            svg.append(hit);
        });
        box.prepend(svg);
    }

    box.append(tip);
    body.append(box, el('div', { class: 'chart-legend' },
        el('span', {}, el('i', { style: `background:${C.sys}` }), '高压（自报）'),
        el('span', {}, el('i', { style: `background:${C.dia}` }), '低压（自报）'),
        el('span', {}, el('i', { style: `background:${C.missing}` }), '× 未采集（断点）')));
    render();
    // 容器变宽变窄（转屏、拖窗口）时按新宽度重画；切到别的页面后停止监听
    if (window.ResizeObserver) {
        const ro = new ResizeObserver(render);
        ro.observe(box);
        const mo = new MutationObserver(() => {
            if (!document.contains(box)) { ro.disconnect(); mo.disconnect(); }
        });
        mo.observe(document.body, { childList: true, subtree: true });
    }
    if (options.table !== false) {
        const tableBox = el('div', { class: 'chart-table', hidden: '' });
        renderTable(tableBox, {
            columns: [
                { label: '时间', render: r => fmtFull(r.recorded_at) },
                { label: '高压', render: r => r.systolic ?? '未采集' },
                { label: '低压', render: r => r.diastolic ?? '未采集' },
            ],
            rows: sorted.slice().reverse(),
            emptyText: '暂无数据',
        });
        const toggle = el('button', { class: 'btn btn-ghost btn-sm', 'aria-expanded': 'false' }, '查看数据表');
        toggle.addEventListener('click', () => {
            tableBox.hidden = !tableBox.hidden;
            toggle.textContent = tableBox.hidden ? '查看数据表' : '收起数据表';
            toggle.setAttribute('aria-expanded', String(!tableBox.hidden));
        });
        body.append(toggle, tableBox);
    }
}

// ============================================================
// 用药管理（医生直接维护绑定长者的计划）
// ============================================================
export function renderDoctorMeds(container) {
    let elderId = null;
    const pickCard = card('选择长者');
    pickCard.body.append(elderPicker(e => { elderId = e.elder_id; load(); }));
    const planCard = card('用药计划');
    const addBtn = el('button', { class: 'btn btn-primary btn-sm' }, '+ 新增计划');
    addBtn.addEventListener('click', () => { if (elderId) createFlow(); else toast('请先载入长者', 'error'); });
    planCard.root.querySelector('.card-head').append(addBtn);
    planCard.body.append(emptyState('请先载入长者'));
    container.append(pickCard.root, planCard.root);

    async function load() {
        planCard.body.innerHTML = '';
        planCard.body.append(loadingState());
        try {
            const page = await care.plans(elderId, { limit: 100 });
            planCard.body.innerHTML = '';
            renderTable(planCard.body, {
                columns: [
                    { label: '药品', key: 'medication_label' },
                    { label: '服用时间', render: p => (p.schedule_times || []).join('、') },
                    { label: '起始日', key: 'starts_on' },
                    { label: '结束日', render: p => p.ends_on || '—' },
                    { label: '状态', render: p => badge(p.status) },
                    { label: '版本', render: p => `v${p.version}` },
                    { label: '操作', render: p => el('div', { class: 'cell-actions' },
                        el('button', { class: 'btn btn-ghost btn-sm', onclick: () => editFlow(p) }, '编辑'),
                        el('button', { class: 'btn btn-ghost btn-sm', onclick: () => toggleStatus(p) }, p.status === 'active' ? '停用' : '启用')) },
                ],
                rows: page.items || [], emptyText: '该长者暂无用药计划',
            });
        } catch (e) {
            planCard.body.innerHTML = '';
            planCard.body.append(errorState(e, load));
        }
    }

    function planForm(plan) {
        const labelInp = input({ value: plan?.medication_label || '', placeholder: '如 苯磺酸氨氯地平片 5mg' });
        const timesInp = input({ value: (plan?.schedule_times || []).join(','), placeholder: '08:00,20:00' });
        const startInp = input({ type: 'date', value: plan?.starts_on || '' });
        const endInp = input({ type: 'date', value: plan?.ends_on || '' });
        const statusSel = select([
            { value: 'active', label: '启用', selected: (plan?.status || 'active') === 'active' },
            { value: 'inactive', label: '停用', selected: plan?.status === 'inactive' },
        ]);
        const err = formError();
        const body = el('div', {},
            field('药品名称（必填）', labelInp),
            field('服用时间（必填，HH:MM 逗号分隔）', timesInp),
            el('div', { class: 'form-row' }, field('起始日（必填）', startInp), field('结束日', endInp)),
            field('状态', statusSel), err);
        return { body, err, collect() {
            const label = labelInp.value.trim();
            if (!label) return { error: '请填写药品名称' };
            const t = parseTimes(timesInp.value.trim() || '');
            if (t.error) return { error: t.error };
            if (!startInp.value) return { error: '请选择起始日' };
            return { value: {
                medication_label: label, schedule_times: t.times,
                starts_on: startInp.value, ends_on: endInp.value || null, status: statusSel.value,
            } };
        } };
    }

    function createFlow() {
        const f = planForm(null);
        openModal({
            title: `新增用药计划 · ${elderId}`,
            body: f.body,
            actions: [
                { label: '取消', kind: 'ghost' },
                { label: '创建', kind: 'primary', onClick: async (close, btn) => {
                    const r = f.collect();
                    if (r.error) { f.err.textContent = r.error; return; }
                    btn.disabled = true;
                    try { await care.createPlan(elderId, r.value); close(); toast('计划已创建', 'success'); load(); }
                    catch (e) { btn.disabled = false; f.err.textContent = e.message || '创建失败'; }
                }},
            ],
        });
    }

    function editFlow(plan) {
        const f = planForm(plan);
        openModal({
            title: `编辑计划 · ${plan.medication_label}（v${plan.version}）`,
            body: f.body,
            actions: [
                { label: '取消', kind: 'ghost' },
                { label: '保存修改', kind: 'primary', onClick: async (close, btn) => {
                    const r = f.collect();
                    if (r.error) { f.err.textContent = r.error; return; }
                    btn.disabled = true;
                    try {
                        await care.patchPlan(elderId, plan.plan_id, { expected_version: plan.version, ...r.value });
                        close(); toast('计划已更新（历史快照保留）', 'success'); load();
                    } catch (e) {
                        btn.disabled = false;
                        f.err.textContent = e.status === 409 ? '计划版本已变化，请关闭后刷新重试' : (e.message || '保存失败');
                    }
                }},
            ],
        });
    }

    async function toggleStatus(plan) {
        const deactivating = plan.status === 'active';
        if (deactivating) {
            const ok = await confirmDialog('停用用药计划',
                `停用「${plan.medication_label}」后，小伴不会再提醒长者服用，漏服也不再产生工单。确定停用吗？`,
                { okLabel: '确认停用', danger: true });
            if (!ok) return;
        }
        try {
            await care.patchPlan(elderId, plan.plan_id, {
                expected_version: plan.version,
                status: plan.status === 'active' ? 'inactive' : 'active',
            });
            toast(plan.status === 'active' ? '计划已停用，不再产生新提醒' : '计划已启用', 'success');
            load();
        } catch (e) {
            if (e.status === 409) { toast('版本冲突，已刷新', 'error'); load(); }
            else notifyError(e, '操作失败');
        }
    }
}

// ============================================================
// 变更审批（护工申请 → 医生批准/驳回）
// ============================================================
export function renderDoctorChanges(container) {
    const filters = { status: '', limit: 50, offset: 0 };
    const c = card('护工变更申请');
    const statusSel = select([
        { value: '', label: '全部状态' }, { value: 'pending', label: '待审批' },
        { value: 'approved', label: '已批准' }, { value: 'rejected', label: '已驳回' },
    ]);
    c.root.querySelector('.card-head').append(el('div', { class: 'filters' }, statusSel));
    container.append(c.root);

    async function load() {
        c.body.innerHTML = '';
        c.body.append(loadingState());
        try {
            const page = await care.changes(filters);
            c.body.innerHTML = '';
            renderTable(c.body, {
                columns: [
                    { label: '长者', render: x => el('span', { class: 'mono' }, x.elder_id) },
                    { label: '计划', render: x => el('span', { class: 'mono' }, `${x.plan_id} (基线v${x.base_plan_version})`) },
                    { label: '拟变更', render: x => el('span', { class: 'cell-ellipsis', title: JSON.stringify(x.changes) }, fmtChanges(x.changes)) },
                    { label: '原因', render: x => el('span', { class: 'cell-ellipsis', title: x.reason }, x.reason) },
                    { label: '申请人', key: 'requested_by' },
                    { label: '申请时间', render: x => fmtTime(x.requested_at) },
                    { label: '状态', render: x => badge(x.status) },
                    { label: '审批', render: x => x.status === 'pending'
                        ? el('div', { class: 'cell-actions' },
                            el('button', { class: 'btn btn-success btn-sm', onclick: () => reviewFlow(x, 'approve') }, '批准'),
                            el('button', { class: 'btn btn-ghost btn-sm', onclick: () => reviewFlow(x, 'reject') }, '驳回'))
                        : (x.review_note || '—') },
                ],
                rows: page.items || [], emptyText: filters.status ? '该状态下暂无申请' : '暂无变更申请',
            });
        } catch (e) {
            c.body.innerHTML = '';
            c.body.append(errorState(e, load));
        }
    }

    function reviewFlow(x, decision) {
        const keyFor = formSubmissionKey();
        const noteInp = textarea({ placeholder: decision === 'approve' ? '必填：审批备注，如「同意调整」' : '必填：驳回理由' });
        const err = formError();
        openModal({
            title: `${decision === 'approve' ? '批准' : '驳回'}变更申请`,
            body: el('div', {},
                el('p', { class: 'confirm-text', style: 'margin-bottom:12px' },
                    `${x.elder_id} · ${x.plan_id} · ${fmtChanges(x.changes)} · 原因：${x.reason}`),
                decision === 'approve'
                    ? el('div', { class: 'notice notice-info' }, '批准时服务端校验基线版本：若计划已被他人修改（409），需让护工基于新版本重新提交。')
                    : null,
                field('审批备注（必填）', noteInp), err),
            actions: [
                { label: '取消', kind: 'ghost' },
                { label: decision === 'approve' ? '确认批准' : '确认驳回', kind: decision === 'approve' ? 'success' : 'danger',
                  onClick: async (close, btn) => {
                    const note = noteInp.value.trim();
                    if (!note) { err.textContent = '请填写审批备注'; return; }
                    btn.disabled = true;
                    try {
                        await care.reviewChange(x.change_id, decision, note, keyFor({ decision, note }));
                        close(); toast(decision === 'approve' ? '已批准，计划已生效' : '已驳回，原计划保持不变', 'success'); load();
                    } catch (e) {
                        btn.disabled = false;
                        // 409 有两种：基线版本过期、申请已被处理。以后端提示为准，避免把已处理误报成版本冲突。
                        err.textContent = e.status === 409 ? `无法审批：${e.message}` : (e.message || '审批失败');
                        if (e.status === 409) load();
                    }
                }},
            ],
        });
    }

    statusSel.addEventListener('change', () => { filters.status = statusSel.value; filters.offset = 0; load(); });
    load();
}

function fmtChanges(c) {
    if (!c) return '—';
    const NAME = { medication_label: '药品', schedule_times: '时间', starts_on: '起始', ends_on: '结束', status: '状态' };
    return Object.entries(c).map(([k, v]) => `${NAME[k] || k}→${Array.isArray(v) ? v.join(',') : v}`).join('；');
}
