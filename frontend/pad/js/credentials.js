/**
 * 设备凭证 provider（设计方案 §5.2）
 * ============================================================
 * 来源优先级：
 *   1. ?device=xxx —— 仅演示/开发构建生效（依赖 demo-devices.js；生产构建已剔除该文件，自动失效）
 *   2. 本机凭证（二选一，先到先得）：
 *      a) window.__DEVICE_CRED__ = {device_id, registration_token}
 *         —— kiosk 启动脚本/本地静态服务在页面启动时注入
 *      b) GET device-cred.json（与页面同源的设备本地配置，由部署脚本生成，不进仓库）
 *   3. 都取不到 → 返回 null，由 boot 停在维护页（不进对话，§4.1）
 * 上层登录逻辑不变：只拿 {device_id, registration_token} 去 POST /auth/device，
 * 长者身份一律服务端从绑定推导，前端不传 elder_id。
 * ============================================================
 */

function normalize(raw, source) {
    if (raw && typeof raw.device_id === 'string' && typeof raw.registration_token === 'string'
        && raw.device_id && raw.registration_token) {
        return { device_id: raw.device_id, registration_token: raw.registration_token, source };
    }
    return null;
}

/** 演示/开发构建：?device= 选演示设备；生产构建没有 demo-devices.js，import 失败即忽略 */
async function resolveDemoQuery() {
    const deviceId = new URLSearchParams(location.search).get('device');
    if (!deviceId) return null;
    try {
        const demo = await import('./demo-devices.js');
        const token = demo.DEMO_DEVICE_REGISTRATIONS[deviceId.trim()];
        return token ? { device_id: deviceId.trim(), registration_token: token, source: 'demo-url' } : null;
    } catch {
        // 生产构建：?device= 不生效（§9 验收 5）
        return null;
    }
}

/** 本机凭证：启动脚本注入的 window.__DEVICE_CRED__ 优先，其次同源 device-cred.json */
async function resolveLocalCredential() {
    const injected = normalize(window.__DEVICE_CRED__, 'injected');
    if (injected) return injected;
    try {
        const res = await fetch('device-cred.json', { cache: 'no-store' });
        if (res.ok) return normalize(await res.json(), 'local-file');
    } catch { /* 无本机凭证文件 */ }
    return null;
}

/** 统一接口：getDeviceCredential() → {device_id, registration_token, source} | null */
export async function getDeviceCredential() {
    return (await resolveDemoQuery()) || (await resolveLocalCredential());
}
