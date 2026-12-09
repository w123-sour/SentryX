/**
 * 长者平板端 API —— 设备角色专用
 * ✅ 已接入：auth/device 登录、auth/me 身份、dialogues 对话、
 *           WebRTC /rtc/offer|ice|session、WS /ws/signaling、media playback / progress
 * 🔧 开发中：audio/upload（后端 Day03 明确 503，未接语音服务上传）
 */
const API_BASE = window.location.origin;

let deviceToken = '';

export function setDeviceToken(t) {
    deviceToken = t;
    localStorage.setItem('device_token', t);
}
export function getDeviceToken() {
    return deviceToken || localStorage.getItem('device_token') || '';
}

async function padApi(path, options = {}) {
    const headers = {
        'Content-Type': 'application/json',
        ...(getDeviceToken() ? { Authorization: `Bearer ${getDeviceToken()}` } : {}),
        ...(options.headers || {}),
    };
    const res = await fetch(API_BASE + path, { ...options, headers });
    if (res.status === 401) throw new Error('设备未授权');
    const json = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(json.detail || `HTTP ${res.status}`);
    return json.data ?? json;
}

export const padHttp = {
    post: (p, body) => padApi(p, { method: 'POST', body: JSON.stringify(body) }),
    put:  (p, body) => padApi(p, { method: 'PUT', body: JSON.stringify(body) }),
    del:  (p) => padApi(p, { method: 'DELETE' }),
    get:  (p) => padApi(p),
};

/** 设备登录 —— 用平台注册 token 换 access_token */
export async function deviceLogin(deviceId, registrationToken) {
    const data = await padHttp.post('/api/v1/auth/device', {
        device_id: deviceId,
        registration_token: registrationToken,
    });
    setDeviceToken(data.access_token);
    return data;
}

/** 获取当前身份（elder_id / device_id / persona 等运行时上下文） */
export async function padMe() {
    return padHttp.get('/api/v1/auth/me');
}

/** 对话接口 —— 传已定稿 ASR 文本，返回回复、路由决策、MediaAction */
export async function dialogue(text, threadId, turnId, requestId) {
    return padHttp.post('/api/v1/dialogues', {
        text, thread_id: threadId, turn_id: turnId, request_id: requestId, locale: 'zh-CN',
    });
}

/** 用药确认 */
export async function confirmMedication(elderId, planId, reminderId, result, threadId) {
    return padHttp.post(
        `/api/v1/elders/${elderId}/medications/${planId}/confirm`,
        { reminder_id: reminderId, result, thread_id: threadId }
    );
}

/** 健康记录提交 */
export async function submitHealth(threadId, healthData) {
    return padHttp.post('/api/v1/health-records', { thread_id: threadId, ...healthData });
}

/** 媒体搜索 */
export async function searchMedia(params = {}) {
    const qs = new URLSearchParams(params).toString();
    return padHttp.get('/api/v1/media/search' + (qs ? '?' + qs : ''));
}

/** 获取临时播放 URL（返回 /stream/{id}?token=... 的短期授权地址） */
export async function getPlaybackUrl(mediaId, format = 'json') {
    return padHttp.get(`/api/v1/media/${mediaId}/playback?format=${format}`);
}

/** 上报播放进度（session_id / position_seconds / sequence 由调用方维护） */
export async function reportMediaProgress(mediaId, payload) {
    return padHttp.put(`/api/v1/media/${mediaId}/progress`, payload);
}

// ========== 语音链路（WS 为主 + RTC 协商备用） ==========

/** WebSocket 信令地址：鉴权走 device 登录写入的 device_session cookie（path=/ws），不由 JS 传 token */
export function signalingUrl(deviceId) {
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${scheme}//${location.host}/ws/signaling/${encodeURIComponent(deviceId)}`;
}

/** 建立语音信令连接；返回原生 WebSocket，事件由调用方绑定 */
export function openSignaling(deviceId) {
    return new WebSocket(signalingUrl(deviceId));
}

/** RTC offer 协商：body 需带 type='offer'，sdp 与可选 session_id */
export async function rtcOffer(sdp, sessionId = null) {
    const body = { sdp, type: 'offer' };
    if (sessionId) body.session_id = sessionId;
    return padHttp.post('/rtc/offer', body);
}

/** 追加 ICE 候选：candidate 为 RTCIceCandidate.toJSON() 的原样结构 */
export async function rtcIce(sessionId, candidate) {
    return padHttp.post('/rtc/ice', { session_id: sessionId, candidate });
}

/** 关闭 RTC 会话 */
export async function rtcClose(sessionId) {
    return padHttp.del(`/rtc/session/${encodeURIComponent(sessionId)}`);
}
