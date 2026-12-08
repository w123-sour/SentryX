/**
 * 长者平板端 API —— 设备角色专用
 * ✅ 已接入：auth/device 登录、auth/me 身份、dialogues 对话
 * 🔧 开发中：WebRTC /ws/signaling、media playback（需语音服务启动）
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

/** 获取临时播放 URL */
export async function getPlaybackUrl(mediaId) {
    return padHttp.get(`/api/v1/media/${mediaId}/playback`);
}
