/**
 * 运营后台：长者/房间/设备/人设 CRUD、设备绑定、权限绑定、教学片库、系统状态
 * 权限依据：platform 资源与 access-bindings 仅 operator；media 创建/修改仅 operator。
 * 所有 PATCH 携带 expected_version 乐观锁；409 提示刷新。
 */
import { platform, services, ops } from '../api.js';
import {
    el, card, renderTable, badge, pager, toast, notifyError,
    openModal, confirmDialog, field, input, select, formError,
    emptyState, errorState, loadingState, pendingState, fmtFull,
} from '../ui.js';
import { FEATURES, PENDING_NOTES } from '../features.js';

// ============================================================
// 通用资源管理（elders / rooms / devices / personas）
// ============================================================
const RESOURCES = {
    elders: {
        title: '长者档案', idKey: 'elder_id',
        columns: [
            { label: 'ID', key: 'elder_id', mono: true },
            { label: '姓名', key: 'display_name' },
            { label: '状态', key: 'status', badge: true },
            { label: '版本', key: 'version', ver: true },
        ],
        fields: [
            { key: 'display_name', label: '姓名', required: true, placeholder: '如 王奶奶' },
            { key: 'status', label: '状态', type: 'status' },
        ],
        list: q => platform.elders(q), create: b => platform.createElder(b), patch: (id, b) => platform.patchElder(id, b),
    },
    rooms: {
        title: '房间管理', idKey: 'room_id',
        columns: [
            { label: 'ID', key: 'room_id', mono: true },
            { label: '房间', key: 'room_label' },
            { label: '楼栋', key: 'building_id', mono: true },
            { label: '床位数', key: 'bed_count' },
            { label: '状态', key: 'status', badge: true },
            { label: '版本', key: 'version', ver: true },
        ],
        fields: [
            { key: 'room_label', label: '房间名称', required: true, placeholder: '如 1号楼101' },
            { key: 'building_id', label: '楼栋 ID', required: true, placeholder: '如 building_a' },
            { key: 'bed_count', label: '床位数', type: 'int', required: true, min: 1 },
            { key: 'status', label: '状态', type: 'status' },
        ],
        list: q => platform.rooms(q), create: b => platform.createRoom(b), patch: (id, b) => platform.patchRoom(id, b),
    },
    devices: {
        title: '设备与绑定', idKey: 'device_id',
        columns: [
            { label: 'ID', key: 'device_id', mono: true },
            { label: '名称', key: 'label' },
            { label: '状态', key: 'status', badge: true },
            { label: '当前绑定', render: d => d.binding
                ? `${d.binding.room_id} · 床${d.binding.bed_no} · ${d.binding.elder_id || '未绑长者'}（绑定v${d.binding.binding_version}）`
                : '未绑定' },
            { label: '版本', key: 'version', ver: true },
        ],
        fields: [
            { key: 'label', label: '设备名称', required: true, placeholder: '如 101室-平板' },
            { key: 'status', label: '状态', type: 'status' },
        ],
        extraAction: [
            { label: '绑定 / 换绑', run: bindFlow },
            { label: '重置凭证', run: resetCredentialFlow },
        ],
        list: q => platform.devices(q), create: b => platform.createDevice(b), patch: (id, b) => platform.patchDevice(id, b),
    },
    personas: {
        title: '人设配置', idKey: 'persona_id',
        columns: [
            { label: 'ID', key: 'persona_id', mono: true },
            { label: '称呼', key: 'display_name' },
            { label: 'VRM 模型', key: 'vrm_ref', mono: true },
            { label: '音色', key: 'voice_ref', mono: true },
            { label: '状态', key: 'status', badge: true },
            { label: '版本', key: 'version', ver: true },
        ],
        fields: [
            { key: 'display_name', label: '人设称呼', required: true, placeholder: '如 孙女' },
            { key: 'vrm_ref', label: 'VRM 引用', required: true, placeholder: '如 vrm/granddaughter.vrm' },
            { key: 'voice_ref', label: '音色引用', required: true, placeholder: '如 voice/female_young.wav' },
            { key: 'status', label: '状态', type: 'status' },
        ],
        list: q => platform.personas(q), create: b => platform.createPersona(b), patch: (id, b) => platform.patchPersona(id, b),
    },
};

export function renderOperatorResource(container, key) {
    const cfg = RESOURCES[key];
    const filters = { status: '', limit: 20, offset: 0 };
    const c = card(cfg.title);
    const statusSel = select([
        { value: '', label: '全部状态' }, { value: 'active', label: '启用' }, { value: 'inactive', label: '停用' },
    ]);
    const addBtn = el('button', { class: 'btn btn-primary btn-sm' }, '+ 新增');
    addBtn.addEventListener('click', () => formFlow(null));
    c.root.querySelector('.card-head').append(el('div', { class: 'filters' }, statusSel, addBtn));
    container.append(c.root);

    async function load() {
        c.body.innerHTML = '';
        c.body.append(loadingState());
        try {
            const page = await cfg.list(filters);
            c.body.innerHTML = '';
            renderTable(c.body, {
                columns: [
                    ...cfg.columns.map(col => ({
                        label: col.label,
                        render: row => {
                            if (col.render) return col.render(row);
                            if (col.badge) return badge(row[col.key]);
                            if (col.ver) return `v${row[col.key]}`;
                            if (col.mono) return el('span', { class: 'mono' }, row[col.key]);
                            return row[col.key];
                        },
                    })),
                    { label: '操作', render: row => {
                        const wrap = el('div', { class: 'cell-actions' },
                            el('button', { class: 'btn btn-ghost btn-sm', onclick: () => formFlow(row) }, '编辑'));
                        // extraAction 兼容单个对象与数组（设备有绑定/换绑 + 重置凭证两个动作）
                        const extras = cfg.extraAction
                            ? (Array.isArray(cfg.extraAction) ? cfg.extraAction : [cfg.extraAction])
                            : [];
                        for (const action of extras) {
                            wrap.append(el('button', { class: 'btn btn-primary btn-sm', onclick: () => action.run(row, load) }, action.label));
                        }
                        return wrap;
                    } },
                ],
                rows: page.items || [], emptyText: '暂无数据',
            });
            if ((page.total ?? 0) > filters.limit) {
                c.body.append(pager({ total: page.total, limit: filters.limit, offset: filters.offset, onChange: off => { filters.offset = off; load(); } }));
            }
        } catch (e) {
            c.body.innerHTML = '';
            c.body.append(errorState(e, load));
        }
    }

    function formFlow(row) {
        const edit = !!row;
        const inputs = {};
        const err = formError();
        const body = el('div');
        for (const f of cfg.fields) {
            let node;
            const cur = edit ? row[f.key] : undefined;
            if (f.type === 'status') {
                node = select([
                    { value: 'active', label: '启用', selected: (cur ?? 'active') === 'active' },
                    { value: 'inactive', label: '停用', selected: cur === 'inactive' },
                ]);
            } else {
                node = input({
                    type: f.type === 'int' ? 'number' : 'text',
                    value: cur ?? '', placeholder: f.placeholder || '',
                    ...(f.min !== undefined ? { min: f.min } : {}),
                });
            }
            inputs[f.key] = { node, def: f };
            body.append(field(f.label + (f.required ? '（必填）' : ''), node));
        }
        if (edit) body.append(el('div', { class: 'form-hint' }, `乐观锁版本 v${row.version}：他人已修改时保存会被拒绝（409），刷新后重试。`));
        body.append(err);
        openModal({
            title: `${edit ? '编辑' : '新增'}${cfg.title.replace(/管理|档案|配置|与绑定/g, '') || cfg.title}`,
            body,
            actions: [
                { label: '取消', kind: 'ghost' },
                { label: edit ? '保存修改' : '创建', kind: 'primary', onClick: async (close, btn) => {
                    const payload = {};
                    for (const [k, { node, def }] of Object.entries(inputs)) {
                        let v = node.value.trim ? node.value.trim() : node.value;
                        if (def.type === 'int') v = Number(v);
                        if (def.required && (v === '' || (def.type === 'int' && (!Number.isInteger(v) || v < (def.min ?? 1))))) {
                            err.textContent = `请正确填写「${def.label}」`; return;
                        }
                        payload[k] = v === '' ? null : v;
                    }
                    btn.disabled = true;
                    try {
                        if (edit) {
                            await cfg.patch(row[cfg.idKey], { expected_version: row.version, ...payload });
                        } else {
                            if (payload.status === null) payload.status = 'active';
                            await cfg.create(payload);
                        }
                        close(); toast(edit ? '已保存' : '已创建', 'success'); load();
                    } catch (e) {
                        btn.disabled = false;
                        err.textContent = e.status === 409 ? '版本冲突：数据已被他人修改，请关闭后刷新重试' : (e.message || '保存失败');
                    }
                }},
            ],
        });
    }

    statusSel.addEventListener('change', () => { filters.status = statusSel.value; filters.offset = 0; load(); });
    load();
}

// ---- 设备绑定 / 换绑 ----
async function bindFlow(device, reload) {
    const err = formError();
    const body = el('div', {}, loadingState('加载房间与长者…'));
    const close = openModal({ title: `设备绑定 · ${device.label}`, body, width: 560 });
    try {
        const [roomsPage, eldersPage] = await Promise.all([
            platform.rooms({ status: 'active', limit: 100 }),
            platform.elders({ status: 'active', limit: 100 }),
        ]);
        const rooms = roomsPage.items || [];
        const elders = eldersPage.items || [];
        const cur = device.binding;
        const roomSel = select(rooms.map(r => ({
            value: r.room_id, label: `${r.room_label}（${r.building_id} · ${r.bed_count}床）`,
            selected: cur?.room_id === r.room_id,
        })));
        const bedInp = input({ type: 'number', min: 1, value: cur?.bed_no ?? 1 });
        const elderSel = select([
            { value: '', label: '不绑定长者（通用模式）', selected: !cur?.elder_id },
            ...elders.map(e => ({ value: e.elder_id, label: `${e.display_name}（${e.elder_id}）`, selected: cur?.elder_id === e.elder_id })),
        ]);
        body.innerHTML = '';
        body.append(
            cur ? el('div', { class: 'notice' }, `换绑将使该设备的旧会话与媒体播放立即失效（绑定版本 v${cur.binding_version} → v${cur.binding_version + 1}）。`) : null,
            field('房间（必填）', roomSel),
            field('床位号（必填）', bedInp),
            field('绑定长者', elderSel),
            el('div', { class: 'form-hint' }, `设备版本 v${device.version}（乐观锁）；同床位不能被两台设备占用。`),
            err);
        const actions = el('div', { style: 'display:flex;gap:8px;justify-content:flex-end;margin-top:14px' });
        const save = el('button', { class: 'btn btn-primary' }, cur ? '确认换绑' : '确认绑定');
        save.addEventListener('click', async () => {
            const bedNo = Number(bedInp.value);
            if (!roomSel.value) { err.textContent = '请选择房间'; return; }
            if (!Number.isInteger(bedNo) || bedNo < 1) { err.textContent = '床位号须为正整数'; return; }
            save.disabled = true;
            try {
                const binding = await platform.bindDevice(device.device_id, {
                    room_id: roomSel.value, bed_no: bedNo,
                    elder_id: elderSel.value || null, expected_version: device.version,
                });
                close();
                toast(`绑定成功：${binding.room_id} 床${binding.bed_no} · ${binding.elder_id || '通用模式'}（绑定v${binding.binding_version}）`, 'success');
                reload();
            } catch (e) {
                save.disabled = false;
                err.textContent = e.status === 409 ? (e.message || '冲突：床位被占用或设备版本已变化，请刷新') : (e.message || '绑定失败');
            }
        });
        actions.append(el('button', { class: 'btn btn-ghost', onclick: close }, '取消'), save);
        body.append(actions);
    } catch (e) {
        body.innerHTML = '';
        body.append(errorState(e));
    }
}

// ---- 设备重置凭证（签发/轮换，旧凭证立即失效）----
function resetCredentialFlow(device, reload) {
    const err = formError();
    const tokenInp = input({ placeholder: '如 reg-pad-01（演示设备用固定值）' });
    const body = el('div', {},
        el('div', { class: 'notice' }, `重置后，设备 ${device.device_id} 的旧凭证立即失效，平板需用新凭证重新登录。`),
        field('新凭证（必填）', tokenInp),
        el('div', { class: 'form-hint' }, '演示设备填 seed 中的固定值；换凭证后请把新值写入平板本机的 device-cred.json。'),
        err);
    const close = openModal({ title: `重置凭证 · ${device.label}`, body, width: 520 });
    const actions = el('div', { style: 'display:flex;gap:8px;justify-content:flex-end;margin-top:14px' });
    const save = el('button', { class: 'btn btn-primary' }, '确认重置');
    save.addEventListener('click', async () => {
        const token = tokenInp.value.trim();
        if (!token) { err.textContent = '请输入新凭证'; return; }
        save.disabled = true;
        try {
            await platform.resetDeviceCredential(device.device_id, { registration_token: token });
            close();
            toast(`凭证已重置：${device.device_id}，旧凭证已失效。`, 'success');
            reload();
        } catch (e) {
            save.disabled = false;
            err.textContent = e.status === 404 ? '设备不存在，请刷新后重试' : (e.message || '重置失败');
        }
    });
    actions.append(el('button', { class: 'btn btn-ghost', onclick: close }, '取消'), save);
    body.append(actions);
}

// ============================================================
// 权限绑定（护工→楼栋；医生/家属→长者）
// ============================================================
export function renderOperatorAccess(container) {
    const filters = { role: '', status: '', limit: 50, offset: 0 };
    const c = card('账号授权关系');
    const roleSel = select([
        { value: '', label: '全部角色' }, { value: 'staff', label: '护工' },
        { value: 'doctor', label: '医生' }, { value: 'family', label: '家属' },
    ]);
    const statusSel = select([
        { value: '', label: '全部状态' }, { value: 'active', label: '生效中' }, { value: 'revoked', label: '已撤销' },
    ]);
    const addBtn = el('button', { class: 'btn btn-primary btn-sm' }, '+ 新增授权');
    addBtn.addEventListener('click', createFlow);
    c.root.querySelector('.card-head').append(el('div', { class: 'filters' }, roleSel, statusSel, addBtn));
    c.body.append(el('div', { class: 'notice notice-info' },
        '范围硬约束：护工只能绑楼栋（building），医生/家属只能绑长者（elder）。撤销即时生效，旧会话立刻失去访问权。'));
    container.append(c.root);
    const listHost = el('div');
    c.body.append(listHost);

    async function load() {
        listHost.innerHTML = '';
        listHost.append(loadingState());
        try {
            const page = await platform.accessBindings(filters);
            listHost.innerHTML = '';
            renderTable(listHost, {
                columns: [
                    { label: '绑定 ID', render: b => el('span', { class: 'mono' }, b.binding_id) },
                    { label: '账号', render: b => el('span', { class: 'mono' }, b.actor_id) },
                    { label: '角色', render: b => badge(b.role) },
                    { label: '范围', render: b => b.building_id ? `楼栋 ${b.building_id}` : `长者 ${b.elder_id}` },
                    { label: '状态', render: b => badge(b.status) },
                    { label: '版本', render: b => `v${b.version}` },
                    { label: '操作', render: b => b.status === 'active'
                        ? el('button', { class: 'btn btn-danger btn-sm', onclick: () => revokeFlow(b) }, '撤销')
                        : '—' },
                ],
                rows: page.items || [], emptyText: '暂无授权关系',
            });
        } catch (e) {
            listHost.innerHTML = '';
            listHost.append(errorState(e, load));
        }
    }

    async function revokeFlow(b) {
        if (!(await confirmDialog('撤销授权', `确认撤销 ${b.actor_id} 的授权？该账号的既有会话将立即失去对应数据的访问权。`, { okLabel: '确认撤销', danger: true }))) return;
        try { await platform.revokeAccessBinding(b.binding_id); toast('已撤销，即时生效', 'success'); load(); }
        catch (e) { notifyError(e, '撤销失败'); }
    }

    async function createFlow() {
        const err = formError();
        const body = el('div', {}, loadingState('加载长者列表…'));
        const close = openModal({ title: '新增授权', body });
        let elders = [];
        try { elders = (await platform.elders({ status: 'active', limit: 100 })).items || []; }
        catch { /* 长者列表失败不阻塞：仍可手填 ID */ }
        const actorInp = input({ placeholder: '账号 actor_id，如 doctor_demo_b' });
        const roleSel2 = select([
            { value: 'staff', label: '护工（绑楼栋）' },
            { value: 'doctor', label: '医生（绑长者）' },
            { value: 'family', label: '家属（绑长者）' },
        ]);
        const buildingInp = input({ placeholder: '楼栋 ID，如 building_a' });
        const elderField = elders.length
            ? select(elders.map(e => ({ value: e.elder_id, label: `${e.display_name}（${e.elder_id}）` })))
            : input({ placeholder: '长者 ID，如 elder_demo_a' });
        const buildingField = field('楼栋 ID（必填）', buildingInp);
        const elderFieldWrap = field('长者（必填）', elderField);
        function syncScope() {
            const isStaff = roleSel2.value === 'staff';
            buildingField.style.display = isStaff ? '' : 'none';
            elderFieldWrap.style.display = isStaff ? 'none' : '';
        }
        roleSel2.addEventListener('change', syncScope);
        body.innerHTML = '';
        body.append(field('账号（必填）', actorInp), field('角色', roleSel2), buildingField, elderFieldWrap, err);
        syncScope();
        const actions = el('div', { style: 'display:flex;gap:8px;justify-content:flex-end;margin-top:14px' });
        const save = el('button', { class: 'btn btn-primary' }, '创建授权');
        save.addEventListener('click', async () => {
            const actor = actorInp.value.trim();
            if (!actor) { err.textContent = '请填写账号'; return; }
            const role = roleSel2.value;
            const payload = { actor_id: actor, role, building_id: null, elder_id: null };
            if (role === 'staff') {
                payload.building_id = buildingInp.value.trim();
                if (!payload.building_id) { err.textContent = '护工必须绑定楼栋'; return; }
            } else {
                payload.elder_id = elderField.value.trim();
                if (!payload.elder_id) { err.textContent = '医生/家属必须绑定长者'; return; }
            }
            save.disabled = true;
            try { await platform.createAccessBinding(payload); close(); toast('授权已创建', 'success'); load(); }
            catch (e) {
                save.disabled = false;
                err.textContent = e.status === 409 ? '该账号已有相同的生效授权' : (e.message || '创建失败');
            }
        });
        actions.append(el('button', { class: 'btn btn-ghost', onclick: close }, '取消'), save);
        body.append(actions);
    }

    roleSel.addEventListener('change', () => { filters.role = roleSel.value; filters.offset = 0; load(); });
    statusSel.addEventListener('change', () => { filters.status = statusSel.value; filters.offset = 0; load(); });
    load();
}

// ============================================================
// 教学片库
// ============================================================
const LICENSES = [
    { value: 'public_domain', label: 'public_domain（公有领域）' },
    { value: 'licensed', label: 'licensed（已授权）' },
    { value: 'teaching', label: 'teaching（教学模拟）' },
];

export function renderOperatorMedia(container) {
    const filters = { media_type: '', q: '', limit: 50, offset: 0 };
    const c = card('教学片库（已发布素材对长者可见）');
    const typeSel = select([
        { value: '', label: '全部类型' }, { value: 'opera', label: '戏曲' }, { value: 'movie', label: '电影' },
    ]);
    const qInp = input({ placeholder: '搜索标题…', style: 'width:170px' });
    const addBtn = el('button', { class: 'btn btn-primary btn-sm' }, '+ 新增素材');
    addBtn.addEventListener('click', () => formFlow(null));
    c.root.querySelector('.card-head').append(el('div', { class: 'filters' }, typeSel, qInp, addBtn));
    c.body.append(el('div', { class: 'notice notice-info' },
        '版权硬约束：仅 public_domain / licensed / teaching 三类来源可登记；缺授权信息的素材不可发布。列表接口为 /media/search（契约无独立列表端点）。'));
    container.append(c.root);
    const listHost = el('div');
    c.body.append(listHost);

    async function load() {
        listHost.innerHTML = '';
        listHost.append(loadingState());
        try {
            const page = await services.searchMedia(filters);
            listHost.innerHTML = '';
            renderTable(listHost, {
                columns: [
                    { label: '类型', render: m => badge(m.media_type) },
                    { label: '标题', key: 'title' },
                    { label: '流派', render: m => m.genre || '—' },
                    { label: '年代', render: m => m.era || '—' },
                    { label: '时长', render: m => `${Math.floor(m.duration_seconds / 60)}分${m.duration_seconds % 60}秒` },
                    { label: '授权', render: m => el('span', { class: 'mono' }, m.license_ref) },
                    { label: '状态', render: m => badge(m.status) },
                    { label: '版本', render: m => `v${m.version}` },
                    { label: '操作', render: m => el('button', { class: 'btn btn-ghost btn-sm', onclick: () => formFlow(m) }, '编辑') },
                ],
                rows: page.items || [], emptyText: '没有符合条件的素材',
            });
            if ((page.total ?? 0) > filters.limit) {
                listHost.append(pager({ total: page.total, limit: filters.limit, offset: filters.offset, onChange: off => { filters.offset = off; load(); } }));
            }
        } catch (e) {
            listHost.innerHTML = '';
            listHost.append(errorState(e, load));
        }
    }

    function formFlow(m) {
        const edit = !!m;
        const typeSel2 = select([
            { value: 'opera', label: '戏曲', selected: (m?.media_type || 'opera') === 'opera' },
            { value: 'movie', label: '电影', selected: m?.media_type === 'movie' },
        ]);
        const titleInp = input({ value: m?.title || '', placeholder: '如 红楼梦·天上掉下个林妹妹' });
        const durInp = input({ type: 'number', min: 1, value: m?.duration_seconds ?? '', placeholder: '秒，如 280' });
        const genreInp = input({ value: m?.genre || '', placeholder: '如 越剧' });
        const eraInp = input({ value: m?.era || '', placeholder: '如 1980s' });
        const licSel = select(LICENSES.map(l => ({ ...l, selected: (m?.license_ref || 'teaching') === l.value })));
        const assetInp = input({ placeholder: edit ? '不改留空（列表契约不含 asset_ref）' : '必填，如 01_京剧武生亮相_16x9_10s.mp4' });
        const statusSel2 = select([
            { value: 'draft', label: '草稿', selected: (m?.status || 'draft') === 'draft' },
            { value: 'published', label: '发布', selected: m?.status === 'published' },
            { value: 'disabled', label: '停用', selected: m?.status === 'disabled' },
        ]);
        const err = formError();
        openModal({
            title: edit ? `编辑素材 · ${m.title}` : '新增素材',
            body: el('div', {},
                el('div', { class: 'form-row' }, field('类型', typeSel2), field('时长（秒，必填）', durInp)),
                field('标题（必填）', titleInp),
                el('div', { class: 'form-row' }, field('流派', genreInp), field('年代', eraInp)),
                field('授权来源（必填）', licSel),
                field('素材引用 asset_ref', assetInp),
                field('状态', statusSel2),
                edit ? el('div', { class: 'form-hint' }, `乐观锁 v${m.version}`) : null,
                err),
            actions: [
                { label: '取消', kind: 'ghost' },
                { label: edit ? '保存修改' : '创建', kind: 'primary', onClick: async (close, btn) => {
                    const title = titleInp.value.trim();
                    const dur = Number(durInp.value);
                    if (!title) { err.textContent = '请填写标题'; return; }
                    if (!Number.isInteger(dur) || dur <= 0) { err.textContent = '时长须为正整数（秒）'; return; }
                    if (!edit && !assetInp.value.trim()) { err.textContent = '请填写素材引用 asset_ref'; return; }
                    btn.disabled = true;
                    try {
                        if (edit) {
                            const patch = {
                                expected_version: m.version,
                                media_type: typeSel2.value, title, duration_seconds: dur,
                                genre: genreInp.value.trim() || null, era: eraInp.value.trim() || null,
                                license_ref: licSel.value, status: statusSel2.value,
                            };
                            if (assetInp.value.trim()) patch.asset_ref = assetInp.value.trim();
                            await services.patchMedia(m.media_id, patch);
                        } else {
                            await services.createMedia({
                                media_type: typeSel2.value, title, duration_seconds: dur,
                                genre: genreInp.value.trim() || null, era: eraInp.value.trim() || null,
                                license_ref: licSel.value, asset_ref: assetInp.value.trim(), status: statusSel2.value,
                            });
                        }
                        close(); toast(edit ? '已保存' : '已创建', 'success'); load();
                    } catch (e) {
                        btn.disabled = false;
                        err.textContent = e.status === 409 ? '版本冲突，请刷新后重试' : (e.message || '保存失败');
                    }
                }},
            ],
        });
    }

    typeSel.addEventListener('change', () => { filters.media_type = typeSel.value; filters.offset = 0; load(); });
    qInp.addEventListener('keydown', e => { if (e.key === 'Enter') { filters.q = qInp.value.trim(); filters.offset = 0; load(); } });
    load();
}

// ============================================================
// 系统状态（healthz / health/voice / metrics + 暂未实现清单）
// ============================================================
export function renderOperatorSystem(container) {
    const healthCard = card('服务健康');
    const healthBody = healthCard.body;
    const refresh = el('button', { class: 'btn btn-ghost btn-sm' }, '刷新');
    healthCard.root.querySelector('.card-head').append(refresh);
    const metricCard = card('运行指标（/metrics）');
    const pendingCard = card('暂未实现功能登记');
    container.append(healthCard.root, metricCard.root, pendingCard.root);

    for (const [key, note] of Object.entries(PENDING_NOTES)) {
        if (FEATURES[key]) continue;
        pendingCard.body.append(el('div', { style: 'margin-bottom:14px' },
            el('div', { style: 'display:flex;gap:8px;align-items:center;margin-bottom:4px' },
                el('span', { class: 'tag-pending' }, '暂未实现'), el('strong', {}, note.title)),
            el('div', { class: 'form-hint' }, note.desc)));
    }
    pendingCard.body.append(el('div', { class: 'notice notice-info' },
        '另：care（提醒/工单/健康）与 services（片库/日报）域当前由后端内存 Mock Port 提供数据，接口契约一致，重启后数据重置；接入真实存储后前端无需改动。已知接线缺口：Mock 播放令牌未签 JWT，视频流暂 401，接入真实 services 端口后点播自愈。'));

    async function loadHealth() {
        healthBody.innerHTML = '';
        healthBody.append(loadingState());
        const rows = [];
        try { const h = await ops.healthz(); rows.push(['应用 /healthz', `✅ ${h.status}`]); }
        catch (e) { rows.push(['应用 /healthz', `❌ ${e.message}`]); }
        try { const v = await ops.voiceHealth(); rows.push(['语音 /health/voice', `✅ ${JSON.stringify(v)}`]); }
        catch (e) { rows.push(['语音 /health/voice', `⚠️ ${e.status === 503 ? '语音服务未启用（503）' : e.message}`]); }
        healthBody.innerHTML = '';
        const kv = el('table', { class: 'kv-table' });
        for (const [k, v] of rows) kv.append(el('tr', {}, el('th', { style: 'width:170px' }, k), el('td', {}, v)));
        healthBody.append(kv);
    }
    async function loadMetrics() {
        metricCard.body.innerHTML = '';
        metricCard.body.append(loadingState());
        try {
            const text = await ops.metricsText();
            metricCard.body.innerHTML = '';
            metricCard.body.append(el('pre', { class: 'metric-pre' }, text));
        } catch (e) {
            metricCard.body.innerHTML = '';
            metricCard.body.append(errorState(e, loadMetrics));
        }
    }
    refresh.addEventListener('click', () => { loadHealth(); loadMetrics(); });
    loadHealth(); loadMetrics();
}