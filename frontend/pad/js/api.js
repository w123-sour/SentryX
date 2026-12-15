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
export function recoveryStatus(turnId) {
    return api('/api/v1/work-order-recoveries/' + encodeURIComponent(turnId));
}
/** → ClaimOptions {items:[{elder_id, display_name}]}：手动认领候选（本房间在住长者） */
export function claimOptions() { return api('/api/v1/auth/claim-options'); }
/** ClaimIn {elder_id} → AuthContext（verified + persona，形状同 /auth/me） */
export function claimIdentity(elderId) {
    return api('/api/v1/auth/claim', { method: 'POST', body: { elder_id: elderId } });
}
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

/**
 * 流式对话（SSE）—— POST /api/v1/dialogues/stream
 * onDelta 收到一段增量文本；resolve 为 done 事件（与 dialogue() 同结构）。
 * 旧后端没有该端点时抛 PadApiError(404)，由调用方回退 dialogue() 整段接口。
 */
export async function dialogueStream(text, threadId, turnId, requestId, { onDelta, signal } = {}) {
    const headers = { 'Content-Type': 'application/json' };
    const token = getDeviceToken();
    if (token) headers['Authorization'] = `Bearer ${token}`;
    let res;
    try {
        res = await fetch(BASE + '/api/v1/dialogues/stream', {
            method: 'POST',
            headers,
            signal,
            body: JSON.stringify({ request_id: requestId, thread_id: threadId, turn_id: turnId, text, locale: 'zh-CN' }),
        });
    } catch (err) {
        if (err?.name === 'AbortError') throw err;
        throw new PadApiError(0, 'NETWORK', '连接不上服务器');
    }
    if (!res.ok) {
        const json = await res.json().catch(() => ({}));
        throw new PadApiError(res.status, json.error?.code, json.error?.message || json.detail);
    }
    if (!res.body) throw new PadApiError(0, 'STREAM_UNSUPPORTED', '当前浏览器不支持流式读取');

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let done = null;
    try {
        for (;;) {
            const { value, done: eof } = await reader.read();
            if (eof) break;
            buffer += decoder.decode(value, { stream: true });
            // SSE 帧以空行分隔
            let idx;
            while ((idx = buffer.indexOf('\n\n')) >= 0) {
                const frame = buffer.slice(0, idx);
                buffer = buffer.slice(idx + 2);
                const evt = parseSseFrame(frame);
                if (!evt) continue;
                if (evt.event === 'delta') {
                    if (evt.data.text) onDelta?.(evt.data.text);
                } else if (evt.event === 'done') {
                    done = evt.data;
                } else if (evt.event === 'error') {
                    throw new PadApiError(
                        evt.data.status || 502,
                        evt.data.code || 'STREAM_ERROR',
                        evt.data.message || '流式对话失败',
                    );
                }
            }
        }
    } catch (err) {
        try { await reader.cancel(); } catch { /* 连接已关闭 */ }
        throw err;
    } finally {
        try { reader.releaseLock(); } catch { /* 已释放 */ }
    }
    if (!done) throw new PadApiError(502, 'STREAM_INCOMPLETE', '流式回复未完整返回');
    return done;
}

function parseSseFrame(frame) {
    let event = 'message';
    const dataLines = [];
    for (const rawLine of frame.split('\n')) {
        const line = rawLine.replace(/\r$/, '');
        if (line.startsWith('event:')) event = line.slice(6).trim();
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
    }
    if (!dataLines.length) return null;
    try {
        return { event, data: JSON.parse(dataLines.join('\n')) };
    } catch {
        return null;
    }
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
export function listPlans(elderId, offset = 0) {
    return api(`/api/v1/elders/${elderId}/medications?limit=100&offset=${offset}`);
}

// ---- 健康自报（device）----
export function startHealthSession() {
    return api('/api/v1/health-sessions', { method: 'POST' });
}

/** HealthIn {thread_id, systolic?, diastolic?, sleep_hours?, mood?, chief_complaint?} → HealthRecord */
export function submitHealth(threadId, data) {
    return api('/api/v1/health-records', { method: 'POST', body: { ...data, thread_id: threadId } });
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

// ---- 真人通话（紧急帮助：长者 ↔ 护工）----
/** 发起通话：返回 {call_id, room_id, status:'ringing'} */
export function startHumanCall(elderId, staffId, key) {
    return api('/api/v1/calls', {
        method: 'POST',
        body: { elder_id: elderId, staff_id: staffId },
        idempotencyKey: key || newKey('call'),
    });
}
/** 真人通话的 SDP 协商：BridgeOfferIn {sdp, room_id, type} */
export function bridgeOffer(sdp, roomId) {
    return api('/rtc/bridge/offer', { method: 'POST', body: { sdp, room_id: roomId, type: 'offer' } });
}
export function bridgeIce(roomId, candidate) {
    // 浏览器 toJSON() 会带 usernameFragment，契约 Candidate 是 extra=forbid，必须剔掉
    const { usernameFragment, ...clean } = candidate || {};
    return api('/rtc/bridge/ice', { method: 'POST', body: { room_id: roomId, candidate: clean } });
}
export function bridgeClose(roomId) {
    return api(`/rtc/bridge/${encodeURIComponent(roomId)}`, { method: 'DELETE' });
}
/** 通话事件通道：护工接听/拒接/挂断时服务端推 call.response.v1 / call.ended.v1。
 *  鉴权同 openSignaling（device_session cookie），只收事件。 */
export function openCallEvents(elderId) {
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
    return new WebSocket(`${scheme}//${location.host}/ws/device-calls/${encodeURIComponent(elderId)}`);
}
/** 结束/回执：CallFinishIn {call_id, status, end_reason?} */
export function finishHumanCall(callId, status, key, extra = {}) {
    return api(`/api/v1/calls/${encodeURIComponent(callId)}/finish`, {
        method: 'POST',
        body: { call_id: callId, status, ...extra },
        idempotencyKey: key || newKey('call-finish'),
    });
}
