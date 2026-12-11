/**
 * 页面共享工具：长者选择条（护工/医生无 GET /elders 列表权限，
 * 契约仅允许 GET /elders/{elder_id}，故用「输入 ID + 校验载入」而非下拉列表）
 */
import { platform } from '../api.js';
import { el, input, toast } from '../ui.js';
import { state } from '../app.js';

const RECENT_KEY = 'yx.recentElders';
/** 记住最近载入过的长者（姓名 + ID），下次输入时可直接从下拉里选，不用再背 ID */
function rememberElder(id, elder) {
    try {
        const list = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]').filter(x => x.id !== id);
        list.unshift({ id, name: elder?.display_name || '' });
        localStorage.setItem(RECENT_KEY, JSON.stringify(list.slice(0, 12)));
    } catch { /* 存储不可用时忽略 */ }
}

/**
 * elderPicker(onLoaded) → Node
 * 默认值：登录态 elder_id（医生/家属绑定）＞ 上次使用值。
 * 载入成功回调 onLoaded(elder)。
 */
export function elderPicker(onLoaded, storageKey = 'yx.elder') {
    const initial = state.elderId || localStorage.getItem(storageKey) || '';
    const inp = input({ placeholder: '长者 ID，如 elder_demo_a', value: initial, list: 'yx-recent-elders', 'aria-label': '长者 ID' });
    // 输入框的候选列表：最近载入过的长者，显示「姓名（ID）」，值仍是 ID
    const datalist = el('datalist', { id: 'yx-recent-elders' });
    let recent = [];
    try { recent = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]'); } catch { recent = []; }
    if (!recent.length && initial) recent = [{ id: initial, name: '' }];
    for (const x of recent) datalist.append(el('option', { value: x.id }, x.name ? `${x.name}（${x.id}）` : x.id));
    const nameTag = el('span', { class: 'form-hint' }, '');
    const btn = el('button', { class: 'btn btn-primary btn-sm' }, '载入');

    async function load() {
        const id = inp.value.trim();
        if (!id) { toast('请输入长者 ID', 'error'); return; }
        btn.disabled = true;
        try {
            const elder = await platform.elder(id);
            localStorage.setItem(storageKey, id);
            rememberElder(id, elder);
            nameTag.textContent = `已载入：${elder.display_name}（${elder.status === 'active' ? '在住' : '停用'}）`;
            onLoaded(elder);
        } catch (e) {
            nameTag.textContent = '';
            toast(e.status === 404 ? '长者不存在，请核对 ID' : `载入失败：${e.message}`, 'error');
        } finally { btn.disabled = false; }
    }
    btn.addEventListener('click', load);
    inp.addEventListener('keydown', e => { if (e.key === 'Enter') load(); });

    const bar = el('div', { class: 'elder-bar' }, inp, datalist, btn, nameTag);
    // 有初始值时自动载入一次
    if (initial) setTimeout(load, 0);
    return bar;
}

/** HH:MM 列表解析与校验 */
export function parseTimes(text) {
    const times = text.split(/[,，、\s]+/).map(s => s.trim()).filter(Boolean);
    if (!times.length) return { error: '请至少填写一个时间' };
    if (times.some(t => !/^([01]\d|2[0-3]):[0-5]\d$/.test(t))) return { error: '时间格式应为 HH:MM，如 08:00,20:00' };
    return { times };
}

export const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;