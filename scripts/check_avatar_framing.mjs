#!/usr/bin/env node
/**
 * 取景回归：驱动本机 Edge/Chrome headless 打开 /probes/avatar-framing.html，
 * 断言三模型「头骨 + 全身包围盒」都在视锥内，并存档整页截图。
 *
 * 用法（仓库根目录，preview 已在 8010 运行）：
 *   node scripts/check_avatar_framing.mjs [baseUrl] [outDir]
 * 默认 baseUrl=http://localhost:8010，outDir=docs/avatar-framing
 *
 * 零依赖：node>=22 内置 WebSocket + fetch，CDP 直连 headless 浏览器。
 * CI 无浏览器时跳过（exit 0 并提示），不阻塞流水线。
 */
import { spawn } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';

const BASE = process.argv[2] || 'http://localhost:8010';
const OUT = process.argv[3] || 'docs/avatar-framing';
const PORT = 9333;

const CANDIDATES = [
    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    '/usr/bin/microsoft-edge',
    '/usr/bin/google-chrome',
];
const exe = CANDIDATES.find((p) => existsSync(p));
if (!exe) {
    console.log('跳过：本机未找到 Edge/Chrome，取景回归仅在开发机运行。');
    process.exit(0);
}

const profile = path.join(process.env.TEMP || '/tmp', 'avatar-framing-profile-' + Date.now());
const child = spawn(exe, [
    '--headless=new', `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`,
    '--no-first-run', '--no-default-browser-check', '--disable-extensions',
    '--enable-unsafe-swiftshader', '--use-angle=swiftshader', '--window-size=1100,760',
    'about:blank',
], { stdio: 'ignore' });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function debuggerUrl() {
    for (let i = 0; i < 40; i++) {
        try {
            const r = await fetch(`http://127.0.0.1:${PORT}/json/version`);
            const j = await r.json();
            if (j.webSocketDebuggerUrl) return j.webSocketDebuggerUrl;
        } catch { /* 尚未就绪 */ }
        await sleep(500);
    }
    throw new Error('headless 浏览器 DevTools 未就绪');
}

let ws;
let nextId = 1;
const pending = new Map();
function send(method, params = {}, sessionId) {
    const id = nextId++;
    ws.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
    return new Promise((resolve, reject) => {
        pending.set(id, { resolve, reject });
        setTimeout(() => {
            if (pending.has(id)) { pending.delete(id); reject(new Error('CDP 超时: ' + method)); }
        }, 30000);
    });
}

const fail = (msg) => { console.error(msg); child.kill(); process.exit(1); };

try {
    const url = await debuggerUrl();
    ws = new WebSocket(url);
    await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
    ws.onmessage = (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.id && pending.has(msg.id)) {
            const { resolve, reject } = pending.get(msg.id);
            pending.delete(msg.id);
            msg.error ? reject(new Error(msg.error.message)) : resolve(msg.result);
        }
    };
    const { targetId } = await send('Target.createTarget', { url: `${BASE}/probes/avatar-framing.html` });
    const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });

    let result = null;
    for (let i = 0; i < 70; i++) {
        await sleep(500);
        const r = await send('Runtime.evaluate', {
            expression: 'window.__framingResult || null', returnByValue: true,
        }, sessionId);
        if (r.result?.value) { result = r.result.value; break; }
    }
    if (!result) fail('探针页 35 秒内未产出结果（preview 是否在跑？模型是否可加载？）');

    const stamp = new Date().toISOString().replace(/[:T]/g, '-').slice(0, 16);
    await mkdir(OUT, { recursive: true });
    const shot = await send('Page.captureScreenshot', { format: 'png' }, sessionId);
    const png = path.join(OUT, `framing-${stamp}.png`);
    await writeFile(png, Buffer.from(shot.data, 'base64'));
    await writeFile(path.join(OUT, `framing-${stamp}.json`), JSON.stringify(result, null, 2));

    console.log('取景回归 →', BASE);
    for (const m of result.models) {
        const box = m.box ? `${m.box.minY}~${m.box.maxY}m` : '—';
        const fr = m.loaded ? `${m.frustumBottom}~${m.frustumTop}m` : '—';
        console.log(`  ${m.pass ? '✅' : '❌'} ${m.name} 盒${box} 视锥${fr} 头骨${m.headY ?? '—'}m 缓冲${m.buffer}`);
    }
    if (result.life) {
        for (const p of result.life.per) {
            const ok = p.waveDuring && !p.waveAfter && p.yawDrag > 5 && Math.abs(p.yawBack) < 2;
            console.log(`  ${ok ? '✅' : '❌'} ${p.name} 挥手${p.waveDuring}→${p.waveAfter} 环绕${p.yawDrag}°→${p.yawBack}°`);
        }
        console.log(`  ${result.life.blinkEventsIn9s >= 1 ? '✅' : '❌'} 眨眼事件 ${result.life.blinkEventsIn9s} 次/9秒（三模型合计）`);
    }
    console.log('截图存档：' + png);
    console.log(result.pass ? '结果：全模型全身入镜 PASS' : '结果：FAIL 存在裁切');
    child.kill();
    process.exit(result.pass ? 0 : 1);
} catch (err) {
    fail('取景回归失败：' + (err?.message || err));
}