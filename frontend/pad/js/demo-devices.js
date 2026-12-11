/**
 * 仅演示/开发构建 —— 演示设备注册凭证表（自 mock.js 迁出，§7.1-3）
 * ============================================================
 * 值来自 platform/seed.py 的教学种子数据，只服务于「?device= 演示开关」。
 * 生产构建（build_pad.py --production）不打包本文件；正式凭证一律走
 * 本机凭证注入（window.__DEVICE_CRED__ / device-cred.json），前端不带明文。
 * ============================================================
 */
export const DEMO_DEVICE_REGISTRATIONS = {
    'pad_demo_01': 'reg-pad-01',
    'pad_demo_02': 'reg-pad-02',
    'pad_demo_03': 'reg-pad-03',
};
