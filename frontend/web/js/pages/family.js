/**
 * 家属 H5：每日脱敏日报
 * 权限依据：GET /family/reports/daily 仅 family，且服务端校验绑定关系；
 * 绑定撤销后读取被拒。绝不展示未授权或伪造的健康数据。
 */
import { services } from '../api.js';
import {
    el, card, input, toast, emptyState, errorState, loadingState,
    pendingTag, fmtFull, todayStr, field,
} from '../ui.js';
import { state } from '../app.js';
import { FEATURES } from '../features.js';

export function renderFamilyReport(container) {
    const c = card('每日日报');
    const dateInp = input({ type: 'date', value: todayStr(), max: todayStr(), style: 'width:auto' });
    const refreshBtn = el('button', { class: 'btn btn-ghost btn-sm' }, '刷新');
    c.root.querySelector('.card-head').append(el('div', { class: 'filters' }, dateInp, refreshBtn));
    container.append(c.root);

    // 登录态没有绑定长者时（db 模式 me.elder_id 可能为空），让家属显式输入，
    // 由服务端校验绑定关系 —— 不做任何演示数据兜底。
    let elderId = state.elderId || localStorage.getItem('yx.family.elder') || '';
    const host = el('div');
    if (!elderId) {
        const inp = input({ placeholder: '已绑定的长者 ID，如 elder_demo_a' });
        const btn = el('button', { class: 'btn btn-primary btn-sm' }, '查看日报');
        const bar = el('div', { class: 'elder-bar' }, inp, btn);
        const load = () => {
            const v = inp.value.trim();
            if (!v) { toast('请输入长者 ID', 'error'); return; }
            elderId = v;
            localStorage.setItem('yx.family.elder', v);
            bar.remove();
            c.body.append(host);
            loadReport();
        };
        btn.addEventListener('click', load);
        inp.addEventListener('keydown', e => { if (e.key === 'Enter') load(); });
        c.body.append(
            el('div', { class: 'notice notice-info' }, '当前登录态未返回绑定长者，请输入社区为您绑定的长者 ID；服务端会校验绑定关系，未绑定的长者无法查看。'),
            field('长者 ID', bar));
    } else {
        c.body.append(host);
    }

    async function loadReport() {
        if (!elderId) return;
        host.innerHTML = '';
        host.append(loadingState('正在获取当日摘要…'));
        const date = dateInp.value || todayStr();
        try {
            const r = await services.dailyReport(elderId, date);
            host.innerHTML = '';
            if (r.status === 'empty') {
                host.append(emptyState('当天暂无可分享的记录', `${date} · 有采集记录后会自动生成摘要`));
                return;
            }
            if (r.status === 'ready') {
                host.append(el('div', { class: 'report-summary' }, r.summary || '—'));
                const audioRow = el('div', { style: 'margin-top:16px;display:flex;align-items:center;gap:10px' });
                if (FEATURES.reportAudio && r.audio_url) {
                    // audio_url 为直连地址（自带 token，<audio src> 不带鉴权头）；加载失败退回文字摘要
                    const audio = el('audio', { controls: '', preload: 'metadata', src: r.audio_url });
                    audio.addEventListener('error', () => {
                        audioRow.innerHTML = '';
                        audioRow.append(el('span', { class: 'form-hint' }, '语音版暂时不可用，以上为文字摘要。'));
                    });
                    audioRow.append(audio);
                } else if (FEATURES.reportAudio) {
                    // 降级态 family_report_ready：audio_url=null，无语音版是正常的，不出占位
                    audioRow.append(el('span', { class: 'form-hint' }, '今日日报暂无语音版，以上为文字摘要。'));
                } else {
                    const btn = el('button', { class: 'btn btn-ghost btn-sm', disabled: '' }, '▶ 收听语音日报');
                    audioRow.append(btn, pendingTag('reportAudio'));
                }
                host.append(audioRow);
                host.append(el('div', { class: 'report-meta' },
                    `业务日期 ${r.business_date} · 更新于 ${fmtFull(r.updated_at)} · 版本 v${r.report_version ?? '—'}`));
                host.append(el('div', { class: 'form-hint', style: 'margin-top:10px' },
                    '以上为脱敏摘要。如需了解详细情况，请联系社区工作人员；紧急事项请使用社区呼叫渠道。'));
                return;
            }
            host.append(errorState({ message: '日报数据格式异常，请稍后重试' }, loadReport));
        } catch (e) {
            host.innerHTML = '';
            if (e.status === 403) {
                host.append(emptyState('无权查看该长者的日报', '请确认账号已绑定该长者；绑定被撤销后旧链接也会失效。'));
            } else {
                host.append(errorState(e, loadReport));
            }
        }
    }

    dateInp.addEventListener('change', loadReport);
    refreshBtn.addEventListener('click', loadReport);
    if (elderId) loadReport();
}