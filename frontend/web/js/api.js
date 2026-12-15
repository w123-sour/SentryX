/**
 * 后台 API 层 —— 严格对齐 contracts/openapi.json（53 个 HTTP 操作）
 *
 * 约定：
 * - 业务 JSON 统一 {data, error, trace_id}；错误码 401/403/404/409/422/503
 * - 幂等端点（confirm / claim / close / plan-changes / review / hitl / work-orders 创建 /
 *   voiceprints 注册）必须携带 Idempotency-Key 头（1–128 字符）
 * - 失败绝不回退假数据：抛出 ApiError，由页面渲染错误态 / 空态
 */

const BASE = location.origin;

export class ApiError extends Error {
    constructor(status, code, message, traceId) {
        super(message || `HTTP ${status}`);
        this.status = status;
        this.code = code || '';
        this.traceId = traceId || '';
    }
}

// ---------- 会话 ----------
const TOKEN_KEY = 'yx.token';
export function getToken() { return localStorage.getItem(TOKEN_KEY) || ''; }
export function setToken(t) { localStorage.setItem(TOKEN_KEY, t); }
export function clearSession() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem('yx.role');
    localStorage.removeItem('yx.name');
}

// ---------- 登录过期 ----------
/** 会话失效时派发的事件名；app.js 监听它来收起弹窗并提示 */
export const SESSION_EXPIRED_EVENT = 'yx-session-expired';
const RETURN_KEY = 'yx.returnTo';
const EXPIRED_KEY = 'yx.expired';

/**
 * 任一接口返回 401 时的统一处理（登录接口自身除外，那里 401 表示密码错误）：
 * 清会话 → 记住当前页面 → 跳登录页。重新登录后回到原页面。
 */
function handleSessionExpired(hadToken) {
    if (!hadToken) return; // 本来就没登录：交给路由守卫处理
    if (getToken()) {
        clearSession();
        if (!location.hash.startsWith('#/login')) sessionStorage.setItem(RETURN_KEY, location.hash);
        sessionStorage.setItem(EXPIRED_KEY, '1');
        window.dispatchEvent(new CustomEvent(SESSION_EXPIRED_EVENT));
        location.hash = '#/login';
    }
}
/** 登录成功后取回过期前的页面（仅接受站内 hash） */
export function takeReturnTo(fallback) {
    const back = sessionStorage.getItem(RETURN_KEY);
    sessionStorage.removeItem(RETURN_KEY);
    return back && back.startsWith('#/') && !back.startsWith('#/login') ? back : fallback;
}
/** 登录页用：是否因为会话过期被送回来的（读后清除） */
export function takeExpiredFlag() {
    const v = sessionStorage.getItem(EXPIRED_KEY);
    sessionStorage.removeItem(EXPIRED_KEY);
    return v === '1';
}

/** 生成幂等键：同一次逻辑提交重试时复用同一 key，避免重复副作用 */
export function newIdempotencyKey(prefix = 'web') {
    return `${prefix}-${crypto.randomUUID()}`.slice(0, 128);
}

// 每个弹窗独立持有。响应丢失后重试原内容时沿用原键，编辑后按新请求处理。
export function formSubmissionKey() {
    const keys = new Map();
    return body => {
        const payload = JSON.stringify(body);
        if (!keys.has(payload)) keys.set(payload, newIdempotencyKey());
        return keys.get(payload);
    };
}

// 需要 Idempotency-Key 的端点（与后端 expose(idempotent=True) 一一对应）
const IDEMPOTENT = [
    /^\/api\/v1\/elders\/[^/]+\/medications\/[^/]+\/confirm$/,
    /^\/api\/v1\/medication-plan-changes$/,
    /^\/api\/v1\/medication-plan-changes\/[^/]+\/review$/,
    /^\/api\/v1\/health\/hitl\/resume$/,
    /^\/api\/v1\/work-orders$/,
    /^\/api\/v1\/work-orders\/[^/]+\/claim$/,
    /^\/api\/v1\/work-orders\/[^/]+\/close$/,
    /^\/api\/v1\/voiceprints$/,
    /^\/api\/v1\/calls\/[^/]+\/finish$/,
];

function needsIdempotency(method, path) {
    if (method === 'GET' || method === 'DELETE') return false;
    return IDEMPOTENT.some(re => re.test(path.split('?')[0]));
}

/**
 * 底层请求。options.idempotencyKey 可显式传入（重试复用）；
 * 未传且端点要求时自动生成。
 */
export async function request(path, options = {}) {
    const method = (options.method || 'GET').toUpperCase();
    const headers = { ...(options.headers || {}) };
    if (options.body !== undefined) headers['Content-Type'] = 'application/json';
    const token = getToken();
    if (token) headers['Authorization'] = `Bearer ${token}`;
    // 显式传了 key 就一定带上：不能只靠 IDEMPOTENT 白名单——白名单与后端
    // expose(idempotent=True) 是两份要人工同步的清单，漏一条就会 422「请求字段无效。」
    if (options.idempotencyKey || needsIdempotency(method, path)) {
        headers['Idempotency-Key'] = options.idempotencyKey || newIdempotencyKey();
    }
    let res;
    try {
        res = await fetch(BASE + path, {
            method,
            headers,
            body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
        });
    } catch {
        throw new ApiError(0, 'NETWORK', '无法连接服务器，请确认后端已启动。');
    }
    const traceId = res.headers.get('X-Trace-Id') || '';
    // 二进制端点（format=audio）
    if (options.raw) {
        if (!res.ok) {
            const j = await res.json().catch(() => ({}));
            if (res.status === 401) handleSessionExpired(!!token);
            throw new ApiError(res.status, j.error?.code, j.error?.message || j.detail, traceId);
        }
        return res;
    }
    const json = await res.json().catch(() => ({}));
    if (!res.ok) {
        const err = json.error || {};
        if (res.status === 401) handleSessionExpired(!!token);
        throw new ApiError(res.status, err.code, err.message || json.detail, json.trace_id || traceId);
    }
    return json.data !== undefined ? json.data : json;
}

export const http = {
    get: (path, query) => {
        const qs = query ? '?' + new URLSearchParams(
            Object.entries(query).filter(([, v]) => v !== undefined && v !== null && v !== '')
        ).toString() : '';
        return request(path + qs);
    },
    post: (path, body, opts) => request(path, { method: 'POST', body, ...opts }),
    patch: (path, body, opts) => request(path, { method: 'PATCH', body, ...opts }),
    put: (path, body, opts) => request(path, { method: 'PUT', body, ...opts }),
    del: (path, body, opts) => request(path, { method: 'DELETE', body, ...opts }),
};

// ============================================================
// 契约端点封装（字段与 contracts/openapi.json 完全一致）
// ============================================================

// ---- 认证（platform）----
export const auth = {
    /** LoginIn {username, password} → LoginOut {access_token, expires_at, token_type} */
    login: (username, password) => http.post('/api/v1/auth/login', { username, password }),
    /** → AuthContext {actor_id, role, identity_mode, elder_id?, device_id?, room_id?, binding_version?} */
    me: () => http.get('/api/v1/auth/me'),
};

// ---- 平台资源（operator）----
export const platform = {
    elders: (q) => http.get('/api/v1/elders', q),                    // Page[Elder]
    elder: (id) => http.get(`/api/v1/elders/${encodeURIComponent(id)}`),
    createElder: (b) => http.post('/api/v1/elders', b),              // ElderCreate
    patchElder: (id, b) => http.patch(`/api/v1/elders/${id}`, b),    // ElderPatch{expected_version}
    rooms: (q) => http.get('/api/v1/rooms', q),
    createRoom: (b) => http.post('/api/v1/rooms', b),
    patchRoom: (id, b) => http.patch(`/api/v1/rooms/${id}`, b),
    devices: (q) => http.get('/api/v1/devices', q),
    createDevice: (b) => http.post('/api/v1/devices', b),
    patchDevice: (id, b) => http.patch(`/api/v1/devices/${id}`, b),
    /** BindingIn {room_id, bed_no, elder_id|null, expected_version=device.version} → Binding */
    bindDevice: (id, b) => http.put(`/api/v1/devices/${id}/binding`, b),
    /** CredentialIn {registration_token} → CredentialOut；轮换后旧凭证立即失效 */
    resetDeviceCredential: (id, b) => http.post(`/api/v1/devices/${id}/credential`, b),
    personas: (q) => http.get('/api/v1/personas', q),
    createPersona: (b) => http.post('/api/v1/personas', b),
    patchPersona: (id, b) => http.patch(`/api/v1/personas/${id}`, b),
    accessBindings: (q) => http.get('/api/v1/access-bindings', q),
    /** AccessBindingCreate：staff→building_id；doctor/family→elder_id，不能混填 */
    createAccessBinding: (b) => http.post('/api/v1/access-bindings', b),
    revokeAccessBinding: (id) => http.del(`/api/v1/access-bindings/${id}`),
    /** VoiceprintEnrollIn {elder_id?, pcm_b64, sample_ms(1000–30000), consent{method, note?}} */
    enrollVoiceprint: (b, key) => http.post('/api/v1/voiceprints', b, { idempotencyKey: key }),
    revokeVoiceprint: (elderId, consent) => http.del(`/api/v1/voiceprints/${elderId}`, { consent }),
};

// ---- 照护（care）----
export const care = {
    /** Page[Order]，服务端过滤 status/kind/date_from/date_to + limit/offset */
    orders: (q) => http.get('/api/v1/work-orders', q),
    order: (id) => http.get(`/api/v1/work-orders/${id}`),
    /** OrderIn {kind, detail, source_event_id} */
    createOrder: (b, key) => http.post('/api/v1/work-orders', b, { idempotencyKey: key }),
    claim: (id, expectedVersion, key) => http.post(`/api/v1/work-orders/${id}/claim`, { expected_version: expectedVersion }, { idempotencyKey: key }),
    close: (id, expectedVersion, resolution, key) => http.post(`/api/v1/work-orders/${id}/close`, { expected_version: expectedVersion, resolution }, { idempotencyKey: key }),

    plans: (elderId, q) => http.get(`/api/v1/elders/${elderId}/medications`, q),   // Page[Plan]
    /** PlanIn {medication_label, schedule_times[], starts_on, ends_on?, status} */
    createPlan: (elderId, b) => http.post(`/api/v1/elders/${elderId}/medications`, b),
    /** PlanPatch {expected_version, ...变更字段} */
    patchPlan: (elderId, planId, b) => http.patch(`/api/v1/elders/${elderId}/medications/${planId}`, b),

    /** ChangeIn {elder_id, plan_id, base_plan_version, changes:PlanChanges, reason} */
    requestChange: (b, key) => http.post('/api/v1/medication-plan-changes', b, { idempotencyKey: key }),
    changes: (q) => http.get('/api/v1/medication-plan-changes', q),
    /** ChangeReview {decision: approve|reject, note} */
    reviewChange: (id, decision, note, key) => http.post(`/api/v1/medication-plan-changes/${id}/review`, { decision, note }, { idempotencyKey: key }),

    /** Page[HealthRecord]，仅 doctor；date_from/date_to/grade 服务端过滤 */
    pendingReviews: q => http.get('/api/v1/health-records/pending-review', q),
    healthRecords: (elderId, q) => http.get(`/api/v1/elders/${elderId}/health-records`, q),
    /** HealthReview {thread_id, decision: confirm|dismiss|follow_up|escalate, note} */
    reviewHealth: (b, key) => http.post('/api/v1/health/hitl/resume', b, { idempotencyKey: key }),
};

// ---- 服务（services）----
export const services = {
    /** Page[Media]：media_type/genre/era/q + limit/offset；仅返回已发布授权素材（device/staff/operator） */
    searchMedia: (q) => http.get('/api/v1/media/search', q),
    /** PlaybackGrant {playback_url, playback_session_id, content_type, expires_at} */
    playback: (mediaId) => http.get(`/api/v1/media/${mediaId}/playback`, { format: 'json' }),
    /** MediaCreate（operator） */
    createMedia: (b) => http.post('/api/v1/media', b),
    /** MediaPatch {expected_version, ...}（operator） */
    patchMedia: (id, b) => http.patch(`/api/v1/media/${id}`, b),
    /** DailyReport {status: ready|empty, summary?, updated_at?, report_version?, audio_url?}；仅 family */
    dailyReport: (elderId, businessDate) => http.get('/api/v1/family/reports/daily', {
        elder_id: elderId, business_date: businessDate, format: 'json',
    }),
};

// ---- 运维 ----
export const ops = {
    healthz: () => request('/healthz'),
    voiceHealth: () => request('/health/voice'),
    metricsText: async () => {
        const res = await fetch(BASE + '/metrics', { headers: { Authorization: `Bearer ${getToken()}` } });
        if (res.status === 401) handleSessionExpired(true);
        if (!res.ok) throw new ApiError(res.status, '', `指标接口 HTTP ${res.status}`);
        return res.text();
    },
};
