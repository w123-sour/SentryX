/**
 * 来电 call_id 幂等台账（Day06 G2/G4，手册 §7.4-3/5）：
 * - 终态（accepted/declined/expired）复用不重响；
 * - 响铃中重放：同一 call 正在响铃则忽略；刷新/重连后浮层丢失则重新响铃；
 * - sessionStorage 持久化，页面刷新不丢终态（存储不可用时退化为内存台账）。
 *
 * 决策逻辑是纯函数 decideCall，便于 Node 单测；main.js 只负责执行决策。
 */

const KEY = 'sentryx.callLog.v1';
const MAX_ENTRIES = 50;
const TERMINAL = new Set(['accepted', 'declined', 'expired']);

export function createCallLog(storage) {
    const store = storage ?? (typeof sessionStorage !== 'undefined' ? sessionStorage : null);
    let entries = {};
    try {
        const parsed = JSON.parse(store?.getItem(KEY) || '{}');
        if (parsed && typeof parsed === 'object') entries = parsed;
    } catch { entries = {}; }

    function persist() {
        try {
            const keys = Object.keys(entries);
            if (keys.length > MAX_ENTRIES) {
                for (const k of keys.slice(0, keys.length - MAX_ENTRIES)) delete entries[k];
            }
            store?.setItem(KEY, JSON.stringify(entries));
        } catch { /* 隐私模式等存储不可用：退化为内存台账，不影响本次会话幂等 */ }
    }

    return {
        state: (callId) => entries[callId] || null,
        isTerminal: (callId) => TERMINAL.has(entries[callId]),
        mark(callId, state) {
            if (!callId) return;
            entries[callId] = state;
            persist();
        },
    };
}

/**
 * 来电处置决策：'ring' 响铃 / 'ignore' 忽略重放 / 'expired' 过期丢弃。
 * 过期不回 declined（契约里 declined 是长者拒接，过期是没送达，语义不同）。
 */
export function decideCall(payload, { now = Date.now(), log = null, activeCallId = null } = {}) {
    const callId = payload?.call_id;
    if (!callId) return 'ignore';
    if (log?.isTerminal(callId)) return 'ignore';
    if (payload.expires_at && new Date(payload.expires_at).getTime() < now) return 'expired';
    if (log?.state(callId) === 'ringing' && activeCallId === callId) return 'ignore';
    return 'ring';
}