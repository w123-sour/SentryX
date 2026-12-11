/**
 * 长者平板端 API —— 严格对齐 contracts/openapi.json + events.json
 * 设备角色专用；失败抛 PadApiError，不做假数据兜底。
 */

const BASE = location.origin;
const TOKEN_KEY = 'yx.pad.token';

export class PadApiError extends Error {
    constructor(status, code, message) {
        super(message || `HTTP ${status}`);
        this.status = status;
        this.code = code || '';
    }
}

export function getDeviceToken() { return localStorage.getItem(TOKEN_KEY) || ''; }
export function setDeviceToken(t) { localStorage.setItem(TOKEN_KEY, t); }
export function clearDeviceToken() { localStorage.removeItem(TOKEN_KEY); }

export function newKey(prefix = 'pad') { return `${prefix}-${crypto.randomUUID()}`.slice(0, 128); }

async function api(path, options = {}) {
    const method = (options.method || 'GET').toUpperCase();
    const headers = { ...(options.headers || {}) };
    if (options.body !== undefined) headers['Content-Type'] = 'application/json';
    const token = getDeviceToken();
    if (token) headers['Authorization'] = `Bearer ${token}`;
    if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey;
    let res;
    try {
        res = await fetch(BASE + path, {
            method, headers,
            body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
        });
    } catch {
        throw new PadApiError(0, 'NETWORK', '连接不上服务器');
    }
    const json = await res.json().catch(() => ({}));
    if (!res.ok) {
        throw new PadApiError(res.status, json.error?.code, json.error?.message || json.detail);
    }
    return json.data !== undefined ? json.data : json;
}

// ---- 认证 ----
/** DeviceLoginIn {device_id, registration_token} → LoginOut；同时种下 /ws 的 device_session cookie */
export function deviceLogin(deviceId, registrationToken) {
    return api('/api/v1/auth/device', { method: 'POST', body: { device_id: deviceId, registration_token: registrationToken } });
}
/** → AuthContext（identity_mode: verified|generic, elder_id, persona 由后端附带） */
export function padMe() { return api('/api/v1/auth/me'); }
/** → Elder（device 可读绑定长者档案，用于显示姓名） */
export function getElder(elderId) { return api(`/api/v1/elders/${encodeURIComponent(elderId)}`); }

// ---- 对话 ----
/** DialogueIn {request_id, thread_id, turn_id, text, locale} → DialogueOut {reply_text, route, needs_clarification, client_action} */
export function dialogue(text, threadId, turnId, requestId) {
    return api('/api/v1/dialogues', {
        method: 'POST',
        body: { request_id: requestId, thread_id: threadId, turn_id: turnId, text, locale: 'zh-CN' },
    });
}

// ---- 用药确认（device）----
/** ConfirmIn {reminder_id, result: confirmed|not_taken|refused|unclear, thread_id} → Reminder */
export function confirmMedication(elderId, planId, reminderId, result, threadId, key) {
    return api(`/api/v1/elders/${elderId}/medications/${planId}/confirm`, {
        method: 'POST',
        body: { reminder_id: reminderId, result, thread_id: threadId },
        idempotencyKey: key || newKey('confirm'),
    });
}
/** Page[Plan]（device 可读本人计划） */
export function listPlans(elderId) { return api(`/api/v1/elders/${elderId}/medications?limit=100`); }

// ---- 健康自报（device）----
/** HealthIn {thread_id, systolic?, diastolic?, sleep_hours?, mood?, chief_complaint?} → HealthRecord */
export function submitHealth(threadId, data) {
    return api('/api/v1/health-records', { method: 'POST', body: { thread_id: threadId, ...data } });
}

// ---- 工单（device 可创建求助）----
/** OrderIn {kind, detail, source_event_id}；幂等键保证同一事件只建一单 */
export function createHelpOrder(detail, sourceEventId, key) {
    return api('/api/v1/work-orders', {
        method: 'POST',
        body: { kind: 'help_request', detail, source_event_id: sourceEventId },
        idempotencyKey: key || newKey('sos'),
    });
}

// ---- 媒体（device）----
export function searchMedia(params = {}) {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')).toString();
    return api('/api/v1/media/search' + (qs ? '?' + qs : ''));
}
/** → PlaybackGrant {playback_url, playback_session_id, content_type, expires_at} */
export function getPlayback(mediaId) { return api(`/api/v1/media/${mediaId}/playback?format=json`); }
/** MediaProgress {playback_session_id, position_seconds, sequence} */
export function reportProgress(mediaId, payload) {
    return api(`/api/v1/media/${mediaId}/progress`, { method: 'PUT', body: payload });
}

// ---- 偏好（device，只读展示；写入由对话链路完成）----
export function getPreferences(elderId) { return api(`/api/v1/elders/${elderId}/preferences?limit=50`); }

// ---- 语音链路 ----
/** WS 鉴权走 device 登录种下的 device_session cookie（path=/ws），不由 JS 传 token */
export function openSignaling(deviceId) {
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
    return new WebSocket(`${scheme}//${location.host}/ws/signaling/${encodeURIComponent(deviceId)}`);
}
/** OfferIn {sdp, type:'offer', session_id?} → OfferOut {session_id, sdp, type:'answer'} */
export function rtcOffer(sdp, sessionId = null) {
    const body = { sdp, type: 'offer' };
    if (sessionId) body.session_id = sessionId;
    return api('/rtc/offer', { method: 'POST', body });
}
/** IceIn {session_id, candidate: RTCIceCandidate.toJSON()} */
export function rtcIce(sessionId, candidate) {
    return api('/rtc/ice', { method: 'POST', body: { session_id: sessionId, candidate } });
}
export function rtcClose(sessionId) {
    return api(`/rtc/session/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });
}