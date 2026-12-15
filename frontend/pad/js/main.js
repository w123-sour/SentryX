/**
 * 颐养小伴 · 长者平板端主逻辑
 *
 * 数据纪律：所有业务数据来自真实接口；失败给友好提示，不编造数据。
 * 「暂未实现」功能（提醒推送等）由 features.js 开关控制，接通后自动开放。
 */
import {
    deviceLogin, padMe, getElder, dialogue, dialogueStream, PadApiError, recoveryStatus,
    confirmMedication, listPlans, startHealthSession, submitHealth,
    createHelpOrder, getPreferences, setDeviceToken, getDeviceToken, clearDeviceToken,
    newKey, rtcClose, claimOptions, claimIdentity,
    startHumanCall, bridgeOffer, bridgeIce, bridgeClose, finishHumanCall, openCallEvents,
} from './api.js';
import { createVoice } from './voice.js';
import { createPlayer } from './player.js';
import { createPadAvatar } from './avatar.js';
import { FEATURES, PENDING_NOTES } from './features.js';
import { getDeviceCredential } from './credentials.js';
import { createCallLog, decideCall, planFromCall } from './call-log.js';
import { medicationAnswer, ownsMedication, submitMedication } from './medication.js';

const $ = id => document.getElementById(id);
const DEBUG = new URLSearchParams(location.search).get('debug') === '1';

const state = {
    deviceId: null,
    elderId: null,
    elderName: null,
    identityMode: 'generic',
    persona: { display_name: '小伴', vrm_ref: null },
    claimOptions: [], // 本房间在住长者（手动认领候选）；声纹不可用时的兜底认人路径
    threadId: null, // 启动时按「当前长者」从本机取回，刷新页面后对话能接上
    booting: false,
};

// ---------- 对话上下文（thread_id）----------
// 每位长者一份，保存在平板本机：刷新页面、断网重连后，小伴仍记得刚才聊到哪。
// 还没认出长者时用「通用」这一份；认出后换到长者自己的那一份，两边不串。
const THREAD_PREFIX = 'yx.pad.thread.';
function threadStorageKey() { return THREAD_PREFIX + (state.elderId ? 'elder:' + state.elderId : 'generic'); }
function loadThreadId() {
    const key = threadStorageKey();
    let id = null;
    try { id = localStorage.getItem(key); } catch { /* 本机存储不可用 */ }
    if (!id || !/^thread-[\w-]{6,}$/.test(id)) {
        id = 'thread-' + crypto.randomUUID();
        try { localStorage.setItem(key, id); } catch { /* 本机存储不可用 */ }
    }
    return id;
}
function resetThreadId() {
    try { localStorage.removeItem(threadStorageKey()); } catch { /* 忽略 */ }
    state.threadId = loadThreadId();
}

// ---------- 基础 UI ----------
function showView(id) {
    document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
    $(id).classList.add('active');
}
function banner(text, kind = '') {
    const b = $('voice-banner');
    b.textContent = text;
    b.dataset.kind = kind;
    b.hidden = !text;
}
function avatarStatus(text) { $('avatar-status').textContent = text; }

function addBubble(text, who, routeLabel) {
    const area = $('bubble-area');
    const b = document.createElement('div');
    b.className = `bubble ${who}`;
    b.textContent = text;
    if (routeLabel) {
        const tag = document.createElement('span');
        tag.className = 'route-tag';
        tag.textContent = routeLabel;
        b.append(document.createElement('br'), tag);
    }
    area.append(b);
    area.scrollTop = area.scrollHeight;
    while (area.children.length > 60) area.firstChild.remove();
    return b;
}

const ROUTE_LABEL = {
    safety_red: '安全关怀', safety_soft: '情绪陪伴', sensitive: '已通知工作人员',
    entertainment: '娱乐点播', medication: '用药提醒', health: '健康采集',
    identity: '身份确认', preference: '偏好记忆', companion: '日常陪伴', handoff: '人工服务',
};

// ---------- 回复流式上屏（SSE 增量）----------
/** 回复占位气泡：首帧 delta 到达前显示呼吸态，避免界面像卡住 */
function addReplyBubble() {
    const area = $('bubble-area');
    const b = document.createElement('div');
    b.className = 'bubble avatar thinking';
    b.textContent = '……';
    area.append(b);
    area.scrollTop = area.scrollHeight;
    while (area.children.length > 60) area.firstChild.remove();
    return b;
}

/** 追加一段增量文本：首帧时清空占位并切到打字光标态 */
function appendReplyDelta(bubble, piece) {
    if (!bubble || !piece) return;
    if (bubble.classList.contains('thinking')) {
        bubble.classList.remove('thinking');
        bubble.classList.add('streaming');
        bubble.textContent = '';
    }
    bubble.textContent += piece;
    const area = $('bubble-area');
    area.scrollTop = area.scrollHeight;
}

/** 收尾：落定全文、去掉光标，并按原有样式挂路由徽标 */
function finishReplyBubble(bubble, reply, routeLabel) {
    bubble.classList.remove('thinking', 'streaming');
    bubble.textContent = reply;
    if (routeLabel) {
        const tag = document.createElement('span');
        tag.className = 'route-tag';
        tag.textContent = routeLabel;
        bubble.append(document.createElement('br'), tag);
    }
    const area = $('bubble-area');
    area.scrollTop = area.scrollHeight;
}

// ---------- 数字人 ----------
const avatar = createPadAvatar($('avatar-3d'), $('avatar-fallback'));

// ---------- 播放器 ----------
const player = createPlayer({ onBubble: text => addBubble(text, 'avatar') });

// ---------- 语音引擎 ----------
const idleTimeoutSec = Number(window.__PAD_CONFIG__?.idleTimeoutSec ?? 10);
const voice = createVoice({
    avatar,
    idleTimeoutSec,
    callbacks: {
        onStatus: (text, kind) => banner(text, kind),
        onListeningChange: (listening, mode) => {
            const btn = $('btn-talk');
            const active = listening && mode === 'dialogue';
            btn.classList.toggle('listening', active);
            $('talk-label').textContent = active ? '正在听… 点我结束' : '点我说话';
            $('conn-dot').className = 'conn-dot' + (voice.connected ? ' on' : ' err');
            updateSettingsConn();
        },
        onPartial: text => { avatarStatus(`🎤 ${text}`); },
        onUserText: (text, turnId) => { handleUserInput(text, turnId); },
        onWake: () => { leaveIdle(); avatarStatus('哎，我来啦～'); },
        onSpeakState: speaking => {
            $('avatar-stage').classList.toggle('speaking', speaking);
            avatarStatus(speaking ? '正在说话…' : (voice.mode === 'dialogue' ? '正在听您说' : '静静陪伴中'));
        },
        onMicError: err => {
            const name = err?.name || '';
            const hint = name === 'NotAllowedError' ? '麦克风权限被拒绝了，请在浏览器设置里允许，或先用打字'
                : name === 'NotFoundError' ? '没有找到麦克风，可以先用打字'
                : '麦克风暂时用不了，可以先用打字';
            banner(hint, 'error');
            avatarStatus('可以先打字和我聊');
        },
        onCall: payload => handleIncomingCall(payload, null),
        onRawMessage: msg => debugLog(JSON.stringify(msg).slice(0, 200)),
    },
});

// ---------- 启动 ----------
// 设备凭证由 credentials.js 提供：本机注入（window.__DEVICE_CRED__ / device-cred.json），
// 演示构建可用 ?device= 选演示设备（生产构建已剔除 demo-devices.js，该参数自动失效）。
// 前端不再带任何注册口令，长者身份一律由服务端从绑定推导。
async function boot() {
    if (state.booting) return;
    state.booting = true;
    $('boot-error').hidden = true;
    $('boot-ring').hidden = false;
    $('boot-status').textContent = '正在连接社区服务…';
    try {
        const cred = await getDeviceCredential();
        if (!cred) {
            // 设计方案 §4.1：无凭证停在维护页，不进对话
            throw Object.assign(new Error('本机未配置设备凭证'), { noCredential: true });
        }
        state.deviceId = cred.device_id;
        state.threadId = loadThreadId();
        const login = await deviceLogin(cred.device_id, cred.registration_token);
        setDeviceToken(login.access_token);
        const me = await padMe();
        applyIdentity(me);
        await refreshClaimOptions();
        await restoreClaim();
        $('boot-status').textContent = '小伴准备好啦～';
        showView('view-main');
        addBubble(`您好呀，我是${state.persona.display_name}。想聊天就点下面的大按钮，或者直接说「小伴小伴」叫我。想听戏看剧、说说身体情况，都可以找我～`, 'avatar');
        voice.connect(cred.device_id);
        startIdentityPolling();
        requestWakeLock();
        if (DEBUG) initDebug();
    } catch (err) {
        $('boot-ring').hidden = true;
        $('boot-error').hidden = false;
        if (err.noCredential) {
            $('boot-error-text').textContent = '本机未配置设备凭证，请联系运营在后台登记设备并下发 device-cred.json。';
            document.querySelector('.boot-device-row').hidden = true;
            $('boot-retry').textContent = '重新检测';
        } else {
            $('boot-error-text').textContent = err.status === 401 || err.status === 404
                ? `设备「${state.deviceId || ''}」登录失败：${err.message}。请确认后端已启动、设备已在运营后台登记。`
                : `连接不上社区服务（${err.message}）。请确认后端已启动后重试。`;
        }
    } finally {
        state.booting = false;
    }
}

$('boot-retry').addEventListener('click', () => {
    clearDeviceToken();
    boot();
});

function applyIdentity(me) {
    state.identityMode = me.identity_mode || 'generic';
    // 认出的长者变了（或刚认出来）：换到这位长者自己的对话上下文
    const nextElderId = me.elder_id || null;
    if (healthActive && (nextElderId !== state.elderId || state.identityMode !== 'verified')) {
        closeHealth();
    }
    if (nextElderId !== state.elderId) {
        state.elderId = nextElderId;
        state.elderName = null;
        state.threadId = loadThreadId();
    }
    if (me.persona) state.persona = me.persona;
    renderIdentityChip();
    $('persona-tag').textContent = state.persona.display_name || '小伴';
    avatar.setModel(state.persona.vrm_ref);
    updateSettingsIdentity();
    // AuthContext 不含姓名：device 有权读绑定长者档案，补显示名
    if (state.elderId && !state.elderName) {
        getElder(state.elderId).then(e => {
            state.elderName = e.display_name || null;
            renderIdentityChip();
            updateSettingsIdentity();
        }).catch(() => { /* 显示 ID 兜底 */ });
    }
    if (!state.elderId) state.elderName = null;
}
function renderIdentityChip() {
    const chip = $('identity-chip');
    chip.dataset.mode = state.identityMode;
    chip.textContent = state.identityMode === 'verified'
        ? `已确认 · ${state.elderName || state.elderId || ''}`
        : (state.claimOptions.length
            ? '还没认出您 · 说「我是××」或到设置里点一下'
            : '通用模式 · 本设备未绑定房间');
}

// ---------- 手动认领（声纹兜底：双人间/声纹未启用时明确告诉小伴「我是谁」）----------
const baseName = n => String(n || '').replace(/（[^）]*）|\([^)]*\)/g, '').trim();
async function refreshClaimOptions() {
    try {
        const page = await claimOptions();
        state.claimOptions = page.items || [];
    } catch {
        state.claimOptions = [];
    }
    renderClaim();
    renderIdentityChip();
}
function renderClaim() {
    const section = $('claim-section');
    const host = $('claim-list');
    section.hidden = !state.claimOptions.length;
    host.innerHTML = '';
    for (const opt of state.claimOptions) {
        const btn = document.createElement('button');
        btn.className = 'big-btn' + (state.elderId === opt.elder_id ? ' listening' : '');
        btn.textContent = (state.elderId === opt.elder_id ? '✅ ' : '') + baseName(opt.display_name);
        btn.addEventListener('click', () => doClaim(opt.elder_id));
        host.append(btn);
    }
}
async function doClaim(elderId, { quiet = false } = {}) {
    try {
        const me = await claimIdentity(elderId);
        localStorage.setItem(claimKey(), elderId);
        applyIdentity(me);
        renderClaim();
        if (quiet) return;
        const opt = state.claimOptions.find(o => o.elder_id === elderId);
        const name = baseName(opt?.display_name || state.elderName) || '您';
        addBubble(`好嘞，记住您是${name}啦～以后我会按您的喜好来陪您。`, 'avatar');
        voice.speakReply(`好嘞，记住您是${name}啦。`, 'turn-claim-' + Date.now());
    } catch (err) {
        if (quiet) { localStorage.removeItem(claimKey()); return; }
        banner(`认领没成功（${err.message}），稍后再试或找护工帮忙。`, 'error');
    }
}
// 认领锁的是会话：重启后是新会话，用本机记忆按设备静默恢复（「重新认人」会清掉记忆）
const claimKey = () => 'yx.pad.claim.' + state.deviceId;
async function restoreClaim() {
    if (state.identityMode === 'verified') return;
    const saved = localStorage.getItem(claimKey());
    if (!saved) return;
    if (!state.claimOptions.some(o => o.elder_id === saved)) {
        localStorage.removeItem(claimKey());
        return;
    }
    await doClaim(saved, { quiet: true });
}
// 「我是李爷爷」这类句子直接走认领，不进日常对话
function matchClaim(text) {
    const m = text.match(/我是\s*([^\s，。!,！?？～~]{1,10})/);
    if (!m) return null;
    const said = m[1];
    return state.claimOptions.find(o => {
        const name = baseName(o.display_name);
        return name && (said.startsWith(name) || name.startsWith(said));
    }) || null;
}

let identityTimer = null;
function startIdentityPolling() {
    if (identityTimer) clearInterval(identityTimer);
    identityTimer = setInterval(refreshIdentity, 8000);
}
let identityRequest = 0;       // 发出了几次身份查询
let identityApplied = 0;       // 已经采用了第几次的结果
async function refreshIdentity() {
    if (!getDeviceToken()) return;
    const request = ++identityRequest;
    try {
        const me = await padMe();
        // 网络慢时先发的请求可能后到：只采用最新一次的结果，避免身份显示倒退
        if (request <= identityApplied) return;
        identityApplied = request;
        const changed = me.identity_mode !== state.identityMode || me.elder_id !== state.elderId
            || me.persona?.persona_id !== state.persona?.persona_id;
        applyIdentity(me);
        if (changed && me.identity_mode === 'verified') {
            addBubble(`认出来啦，${state.elderName || ''}！以后我会记得您的喜好～`, 'avatar');
        }
    } catch { /* 网络波动不打扰 */ }
}

// ---------- 对话 ----------
// 同一时刻只处理一句话：小伴还在回答时长者又说了别的，先排队，答完再依次处理，
// 避免两段回答交叉着念出来。最多排 3 句，再多的话提示稍等。
let dialogueBusy = false;
const dialogueQueue = [];

async function handleUserInput(text, turnId = null) {
    const clean = String(text || '').trim();
    if (!clean) return;
    lastActiveAt = Date.now();
    // 问卷不能吞掉明确求助。先走对话安全路由，保留原话的来源供确认。
    if (healthActive && !$('health-modal').hidden) {
        if (turnId?.startsWith('sess_') && /快来帮我|救命|叫护工|帮帮我/.test(clean)) {
            if (!healthSubmitting && /胸痛|胸口疼|呼吸困难|喘不上气/.test(clean)) {
                healthSession.callId = null;
                healthSession.turnId = turnId;
                healthSession.complaint = healthData.chief_complaint = clean;
                renderReview();
            }
            await processInput(clean, turnId);
        } else applySpokenAnswer(clean, turnId);
        return;
    }
    // 「我是××」：手动认领，认完形象/偏好立刻跟着换
    const claimHit = matchClaim(clean);
    if (claimHit) { await doClaim(claimHit.elder_id); return; }
    // 用药弹窗开着时，长者说的话是对当前提醒的三态作答（FR-03），不走日常对话；
    // 含糊作答只澄清、绝不自动确认
    if (medContext && !$('med-modal').hidden) { await handleMedSpoken(clean); return; }
    if (dialogueBusy) {
        if (dialogueQueue.length < 3) dialogueQueue.push([clean, turnId]);
        else avatarStatus('我在一句一句听，稍等一下哈');
        return;
    }
    dialogueBusy = true;
    try {
        await processInput(clean, turnId);
    } finally {
        dialogueBusy = false;
        if (dialogueQueue.length) {
            const [next, id] = dialogueQueue.shift();
            handleUserInput(next, id);
        }
    }
}

// 仅查询恢复回执，不重发原话。换人、解绑或没有可信恢复记录时退出。
const recoveryWatchers = new Set();
async function watchRecovery(tid, token, elder) {
    if (!token || !elder || recoveryWatchers.has(tid)) return;
    const current = () => token === getDeviceToken() && elder === state.elderId
        && state.identityMode === 'verified';
    recoveryWatchers.add(tid);
    try {
        for (const delay of [1500, 2500, 4000, 6000, 8000, 12000, 15000, 20000, 30000]) {
            await new Promise(resolve => setTimeout(resolve, delay));
            if (!current()) return;
            let result;
            try {
                result = await recoveryStatus(tid);
            } catch (err) {
                if (err.status >= 400 && err.status < 500) return;
                continue;
            }
            if (!current() || result.state === 'stopped') return;
            if (result.state === 'done') {
                const message = '已提交给工作人员跟进。';
                addBubble(message, 'avatar');
                if (!medContext && !healthActive && !voice.state.speaking) {
                    voice.speakReply(message, 'recovery-' + crypto.randomUUID());
                }
                return;
            }
        }
    } finally {
        recoveryWatchers.delete(tid);
    }
}

async function processInput(clean, turnId) {
    const inputToken = getDeviceToken(), inputElder = state.elderId;
    voice.clearIdleTimer();
    voice.mode = 'dialogue';
    const tid = turnId || ('turn-' + crypto.randomUUID());
    const reqId = 'req-' + crypto.randomUUID();
    addBubble(clean, 'user');
    avatarStatus('小伴正在想…');
    const replyBubble = addReplyBubble();
    try {
        let r;
        try {
            r = await dialogueStream(clean, state.threadId, tid, reqId, {
                onDelta: piece => appendReplyDelta(replyBubble, piece),
            });
        } catch (err) {
            // 旧后端没有 SSE 端点：回退整段接口，整段作为一次增量上屏
            if (!(err instanceof PadApiError) || ![404, 405, 501].includes(err.status)) throw err;
            replyBubble.classList.remove('thinking');
            replyBubble.textContent = '';
            r = await dialogue(clean, state.threadId, tid, reqId);
            appendReplyDelta(replyBubble, r.reply_text || '我在呢，您再说一遍好吗？');
        }
        const reply = r.reply_text || '我在呢，您再说一遍好吗？';
        finishReplyBubble(replyBubble, reply, ROUTE_LABEL[r.route] || r.route);
        voice.speakReply(reply, tid);
        if (tid.startsWith('sess_') && reply === '暂时没能提交，请使用社区呼叫渠道。') {
            void watchRecovery(tid, inputToken, inputElder);
        }
        // 复合话语保留原定稿来源，复述后由本人确认。确认用的下一句不能覆盖来源。
        if (inputToken === getDeviceToken() && inputElder === state.elderId
            && r.route === 'handoff' && tid.startsWith('sess_') && /胸痛|胸口疼|呼吸困难|喘不上气/.test(clean)
            && !healthActive && !healthSubmitting && state.identityMode === 'verified' && state.elderId) {
            openHealth();
            healthSession.turnId = tid;
            healthSession.complaint = healthData.chief_complaint = clean;
            renderReview();
        }
        if (r.client_action) {
            player.handleAction(r.client_action);
            if (r.client_action.type === 'standby') voice.stopVoice(false);
        }
        if (r.needs_clarification) avatarStatus('想再确认一下您的意思');
        setTimeout(refreshIdentity, 1200); // 声纹晋升在下一次鉴权请求生效
    } catch (err) {
        replyBubble.remove(); // 失败时撤掉未完成的流式气泡
        if (err.status === 401) {
            addBubble('我需要重新连接一下社区服务，请稍等再叫我～', 'avatar');
            boot();
            return;
        }
        if (err.status === 404) {
            // 服务端已不记得这段对话（过期或被清理）：换一段新的，请长者再说一遍
            resetThreadId();
            addBubble('刚才聊的内容我一时想不起来了，咱们重新聊，您刚才想说什么呀？', 'avatar');
            avatarStatus('请再说一遍');
            return;
        }
        addBubble('我这会儿有点没听清，您稍后再叫我，或者用打字告诉我。', 'avatar');
        avatarStatus('稍后再试试');
    }
}

// ---------- 来电（提醒推送；链路未接通时仅联调可触发） ----------
let activeCall = null;
// call_id 幂等台账：终态复用不重响、刷新不丢（G2）；过期不再冒充 declined（G4）
const callLog = createCallLog();
function handleIncomingCall(payload, debugExtras) {
    const featureKey = payload.purpose === 'medication' ? 'reminderCallPush' : 'healthScheduledCall';
    if (!FEATURES[featureKey] && !debugExtras) {
        debugLog(`收到 ${payload.purpose} 来电，但功能开关未开放，忽略`);
        return;
    }
    const traceId = payload.__traceId;  // voice.js 88 行透传过来的信封 trace_id
    const decision = decideCall(payload, { log: callLog, activeCallId: activeCall?.payload.call_id ?? null });
    if (decision === 'ignore') {
        debugLog(`来电 ${payload.call_id} 已处理或正在响铃，忽略重放`);
        return;
    }
    if (decision === 'expired') {
        // 过期 ≠ 拒接：不回 declined（那会把"没送达"记成"长者拒接"），静默丢弃
        callLog.mark(payload.call_id, 'expired');
        debugLog(`来电 ${payload.call_id} 已过期，丢弃`);
        return;
    }
    const previous = activeCall?.payload || medContext?.payload;
    const buttonsOnly = payload.purpose === 'medication' && previous?.purpose === 'medication'
        && (previous.reference_id !== payload.reference_id || activeCall?.buttonsOnly || medContext?.buttonsOnly);
    if (medContext) closeMedication();
    callLog.mark(payload.call_id, 'ringing');
    lastActiveAt = Date.now();
    leaveIdle(); // 待机时钟页上有来电：回到主界面响铃
    activeCall = { payload, extras: debugExtras, traceId, buttonsOnly };
    $('call-purpose').textContent = payload.purpose === 'medication' ? '该吃药啦，小伴提醒您～' : '聊聊今天的身体情况吧';
    $('call-ref').textContent = debugExtras ? '（联调模拟来电）' : '来自社区照护系统';
    $('call-overlay').hidden = false;
    voice.speakReply(payload.purpose === 'medication' ? '到吃药时间啦，接一下好吗？' : '想跟您聊聊今天的身体情况，方便吗？', 'turn-call-' + payload.call_id, { priority: 'proactive' });
}

$('btn-call-accept').addEventListener('click', () => {
    if (!activeCall) return;
    callLog.mark(activeCall.payload.call_id, 'accepted');
    voice.sendEvent('call.response.v1', { call_id: activeCall.payload.call_id, status: 'accepted' }, activeCall.traceId);
    $('call-overlay').hidden = true;
    const { payload, extras, buttonsOnly } = activeCall;
    activeCall = null;
    if (payload.purpose === 'medication') openMedication(payload, extras, buttonsOnly);
    else if (payload.purpose === 'health') openHealth(extras ? null : payload.call_id);
});
$('btn-call-decline').addEventListener('click', () => {
    if (!activeCall) return;
    callLog.mark(activeCall.payload.call_id, 'declined');
    voice.sendEvent('call.response.v1', { call_id: activeCall.payload.call_id, status: 'declined' }, activeCall.traceId);
    $('call-overlay').hidden = true;
    activeCall = null;
});

// ---------- 用药确认 ----------
let medContext = null;
let medSnoozeTimer = null; // 「等一会儿再吃」后，平板自己 10 分钟后再提醒一次
const medPills = document.querySelectorAll('#med-modal [data-result]');
function cancelMedSnooze() {
    if (medSnoozeTimer) { clearTimeout(medSnoozeTimer); medSnoozeTimer = null; }
}
function closeMedication() {
    medContext = null;
    $('med-modal').hidden = true;
    $('med-drug').textContent = '';
    $('med-time').textContent = '';
}
async function openMedication(payload, extras, buttonsOnly) {
    cancelMedSnooze();
    voice.cancelSpeech();
    // G1：优先用契约附带的计划快照（care 填字段后自动生效），其次联调 extras，都没有降级提示
    const ctx = {
        payload, elderId: state.elderId, plan: planFromCall(payload, extras),
        ready: false, buttonsOnly,
    };
    medContext = ctx;
    $('med-modal').hidden = false;
    $('med-drug').textContent = '用药提醒';
    $('med-time').textContent = '';
    $('med-identify').hidden = !!ctx.elderId;
    medPills.forEach(b => { b.disabled = true; });
    if (!ctx.elderId || state.identityMode !== 'verified') {
        $('med-note').textContent = '我还不确定您是哪位。跟我说几句话，认出您之后才能帮您记录用药哦。';
        return;
    }
    if (!ctx.plan) {
        // 契约缺口：call.requested.v1 只有 reference_id（提醒ID），无计划详情反查接口。
        // 接通时需后端在推送中附带 plan_id/药品信息，或提供提醒查询端点。
        $('med-note').textContent = '提醒详情接口还在建设中（暂未实现）：请按护工安排用药，接通后这里会显示药品和确认按钮。';
        return;
    }
    // 药名只在归属核对通过后显示：同一设备、同一种药都不算证据，必须精确到 plan_id
    $('med-note').textContent = '正在核对这次提醒…';
    try {
        const allowed = await ownsMedication(payload, ctx.plan, ctx.elderId, await padMe(), listPlans);
        if (ctx !== medContext) return;
        if (!allowed || extras?.local) {
            $('med-note').textContent = '无法核对这次提醒，请联系护工。';
            return;
        }
        $('med-drug').textContent = ctx.plan.medication_label;
        $('med-time').textContent = '服用时间：' + ctx.plan.schedule_times.join('、');
        $('med-note').textContent = ctx.buttonsOnly
            ? '有多条用药提醒，请看清本次药名，点选下方回答。'
            : '吃了的话告诉我一声，我帮您记下来。还没吃也没关系，照实说就好。';
        ctx.ready = true;
        medPills.forEach(b => { b.disabled = false; });
    } catch {
        if (ctx === medContext) $('med-note').textContent = '核对失败，请联系护工。';
    }
}
// 还没认出长者时：关掉用药弹窗，直接开始听长者说话（说几句就能认出来）
$('med-identify').addEventListener('click', () => {
    closeMedication();
    leaveIdle();
    if (!voice.connected) voice.connect(state.deviceId);
    voice.startVoice();
    banner('请随便说几句话，我来认一认您', 'active');
});

// 按钮与口语三态共用的提交入口：返回是否记上；失败写 med-note，由调用方决定恢复按钮或播报
async function submitMedResult(result, source) {
    const ctx = medContext; // 快照：期间若有新来电换上下文，本次提交与延时提醒仍用旧药
    if (!ctx?.ready || ctx.busy || activeCall ||
        ctx.elderId !== state.elderId || state.identityMode !== 'verified') return false;
    try {
        // 身份由 ctx 强制注入，幂等键跨重试复用；返回行必须与本次提醒、计划、长者、结论一致
        const saved = await submitMedication(ctx, result, source, confirmMedication, newKey);
        if (!saved || ctx !== medContext) return false;
        closeMedication();
        const drug = ctx.plan.medication_label;
        const msg = {
            confirmed: `好嘞，已经帮您记下「${drug}」吃过了～`,
            not_taken: `好的，先记着「${drug}」还没吃。过一会儿我再提醒您，别忘了哦。`,
            refused: '好的，我已经告诉工作人员，请他们来帮您。您先坐下歇会儿，别着急。',
        }[result] || '已经记下啦。';
        addBubble(msg, 'avatar');
        voice.speakReply(msg, 'turn-med-' + Date.now(), { priority: 'proactive' });
        if (result === 'not_taken') {
            // 平板自己 10 分钟后再提醒一次（本机计时，不依赖后端推送）
            cancelMedSnooze();
            const snoozePayload = ctx.payload, snoozePlan = ctx.plan, snoozeButtons = ctx.buttonsOnly;
            medSnoozeTimer = setTimeout(() => {
                medSnoozeTimer = null;
                if (state.elderId) openMedication(snoozePayload, { plan: snoozePlan }, snoozeButtons);
            }, 10 * 60_000);
        } else {
            cancelMedSnooze();
        }
        return true;
    } catch (err) {
        if (ctx !== medContext) return false;
        if (err.status === 403) {
            closeMedication();
            banner('身份或会话未通过核验，请联系护工。', 'error');
            return false;
        }
        $('med-note').textContent = err.status === 409
            ? '这条提醒已经记录过了，不用重复确认～'
            : `没能记上（${err.message}），稍后再试试，或告诉护工。`;
        return false;
    }
}

async function handleMedSpoken(clean) {
    if (!medContext?.ready) {
        const tip = '我还不确定您是哪位、或提醒详情还没接通，先按屏幕上的提示来，认出您之后才能帮您记录用药哦。';
        addBubble(tip, 'avatar');
        voice.speakReply(tip, 'turn-med-tip-' + Date.now(), { priority: 'proactive' });
        return;
    }
    if (medContext.buttonsOnly) {
        // 连着两条提醒时语音分不清说的是哪一次，只认点选
        $('med-note').textContent = '有多条用药提醒，请看清本次药名，点选下方回答。';
        return;
    }
    const hit = medicationAnswer(clean);
    if (hit) {
        const ok = await submitMedResult(hit, 'voice');
        if (!ok && !$('med-modal').hidden) {
            voice.speakReply($('med-note').textContent, 'turn-med-err-' + Date.now(), { priority: 'proactive' });
        }
        return;
    }
    const clarify = '吃没吃呀？照实告诉我就行：「吃了」「还没吃」或「不想吃」，我按您说的记。';
    addBubble(clarify, 'avatar');
    voice.speakReply(clarify, 'turn-med-clarify-' + Date.now(), { priority: 'proactive' });
}

medPills.forEach(btn => {
    btn.addEventListener('click', async () => {
        if (!medContext?.ready) return;
        btn.disabled = true;
        const ok = await submitMedResult(btn.dataset.result, 'button');
        if (!ok && !$('med-modal').hidden) btn.disabled = false;
    });
});
// 关掉弹窗：已认出长者且核对通过时，本机 10 分钟后再弹一次（不依赖后端推送）
$('med-cancel').addEventListener('click', () => {
    const ctx = medContext;
    closeMedication();
    if (!ctx?.ready) return;
    cancelMedSnooze();
    medSnoozeTimer = setTimeout(() => {
        medSnoozeTimer = null;
        if (state.elderId) openMedication(ctx.payload, { plan: ctx.plan }, ctx.buttonsOnly);
    }, 10 * 60_000);
});

// ---------- 健康采集 ----------
// 弹窗开着时小伴自动开始听：长者直接用嘴回答，「一百四」这类说法会被换算成数字；
// 每一项都能回到上一项改；全部答完先回看一遍再提交。re 是「说这句话就算选了这一项」。
const HEALTH_STEPS = [
    { key: 'bp_gate', q: '今天量过血压了吗？', type: 'chips', gate: true, options: [
        { label: '量过了', re: /量过|量了|测过|测了/ },
        { label: '今天没量', re: /没量|没测|不记得|不知道|没量过/ },
    ] },
    { key: 'systolic', label: '高压', q: '高压（大的那个数）是多少？', type: 'number', min: 60, max: 260, unit: 'mmHg' },
    { key: 'diastolic', label: '低压', q: '低压（小的那个数）是多少？', type: 'number', min: 30, max: 180, unit: 'mmHg' },
    { key: 'sleep_hours', label: '睡眠', q: '昨晚睡了几个小时呀？', type: 'number', min: 0, max: 24, unit: '小时' },
    { key: 'mood', label: '心情', q: '今天心情怎么样？', type: 'chips', options: [
        { label: '不太好', re: /不太好|不好|难受|烦|闷|伤心|着急/ },
        { label: '一般', re: /一般|还行|还好|还可以|凑合|马马虎虎|老样子/ },
        { label: '挺好', re: /挺好|很好|不错|开心|高兴|好/ },
    ] },
    { key: 'chief_complaint', label: '不舒服', q: '身体有没有哪里不舒服？没有就说「没有」。', type: 'text' },
];
const NO_COMPLAINT_RE = /^(没有|没事|没什么|没有不舒服|都挺好|挺好|还好|很好|无)[。！!～~\s]*$/;
let healthStep = 0;
let healthData = {};
let healthActive = false;
let healthReviewing = false;
let healthSubmitting = false;
let healthSession = null;
let healthMicStarting = false;

// 弹窗开着时保持收听。换题很快时可能连续触发，用标志保证同一时刻只开一路麦克风。
async function ensureHealthListening() {
    if (!healthActive || healthMicStarting || !voice.connected || voice.mode === 'dialogue') return;
    healthMicStarting = true;
    try { await voice.startVoice(); } finally { healthMicStarting = false; }
}

function openHealth(callId = null) {
    if (healthSubmitting) return;
    if (state.identityMode !== 'verified' || !state.elderId) {
        banner('请先确认您是谁，再开始健康采集。');
        return;
    }
    healthSession = { callId, token: getDeviceToken(), elderId: state.elderId, threadId: null };
    healthStep = 0;
    healthData = {};
    healthReviewing = false;
    healthActive = true;
    $('health-submit').disabled = false;
    $('health-modal').hidden = false;
    leaveIdle();
    renderHealthStep(); // 里面会自动开始听
}
function closeHealth() {
    healthSession = null;
    $('health-modal').hidden = true;
    if (!healthActive) return;
    healthActive = false;
    if (voice.mode === 'dialogue') voice.stopVoice(false); // 回到待机（仍听着唤醒词）
}
// 从一句话里找落在 [min, max] 的数：按出现顺序同时认阿拉伯数字和中文数字
const CN_DIGIT = { 零: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 };
const CN_UNIT = { 十: 10, 百: 100, 千: 1000 };
function cnToInt(s) {
    // 口语「七个半」「半」：半 = 0.5，先摘掉再按整数部分算
    const half = s.endsWith('半');
    if (half) s = s.slice(0, -1);
    let section = 0, num = 0, lastUnit = 0, zeroAfterUnit = false;
    for (const ch of s) {
        if (ch in CN_DIGIT) { num = CN_DIGIT[ch]; if (lastUnit) zeroAfterUnit = zeroAfterUnit || num === 0; }
        else {
            const u = CN_UNIT[ch];
            if (u === 10 && !num) num = 1;            // 「十五」= 15
            section += num * u;
            num = 0; lastUnit = u; zeroAfterUnit = false;
        }
    }
    // 口语省略：「一百四」= 一百四十 = 140（「一百零五」有「零」，不适用）
    if (num && lastUnit >= 100 && !zeroAfterUnit) num *= 10;
    return section + num + (half ? 0.5 : 0);
}
function extractNumbers(text) {
    const out = [];
    for (const m of text.matchAll(/\d+(?:\.\d+)?|[零一二两三四五六七八九十百千]+半?/g)) {
        out.push(/\d/.test(m[0]) ? Number(m[0]) : cnToInt(m[0]));
    }
    return out;
}
function extractNumber(text, min, max) {
    return extractNumbers(text).find(v => v >= min && v <= max) ?? NaN;
}
function applySpokenAnswer(text, turnId) {
    const t = text.trim();
    if (healthReviewing) {
        if (/不对|改|重新|再说|不是/.test(t)) restartHealth();
        else if (/对|好|没错|可以|记/.test(t)) finishHealth();
        return;
    }
    const step = HEALTH_STEPS[healthStep];
    if (step.type === 'chips') {
        const hit = step.options.find(o => o.re.test(t));
        if (!hit) { $('health-q').textContent = `我没听清，请再说一遍，或者直接点下面的选项。${step.q}`; return; }
        healthData[step.key] = hit.label;
        nextHealthStep();
    } else if (step.type === 'number') {
        const v = extractNumber(t, step.min, step.max);
        if (!Number.isFinite(v)) {
            $('health-q').textContent = `这个数我没听明白。${step.q}（${step.min}–${step.max}），或者按下面的加减按钮`;
            return;
        }
        healthData[step.key] = v;
        // 一口气说了「高压一百三，低压八十」：顺手把低压也记上
        if (step.key === 'systolic' && healthData.diastolic == null) {
            const nums = extractNumbers(t);
            const d = nums.slice(nums.indexOf(v) + 1).find(x => x >= 30 && x <= Math.min(180, v - 1));
            if (Number.isFinite(d)) healthData.diastolic = d;
        }
        nextHealthStep();
    } else {
        healthData[step.key] = NO_COMPLAINT_RE.test(t) ? null : t;
        healthSession.complaint = t;
        healthSession.turnId = turnId;
        nextHealthStep();
    }
}
function restartHealth() {
    healthReviewing = false;
    healthStep = 0;
    renderHealthStep();
}
function renderHealthStep() {
    const step = HEALTH_STEPS[healthStep];
    healthReviewing = false;
    $('health-bar').style.width = `${(healthStep / HEALTH_STEPS.length) * 100}%`;
    const q = $('health-q');
    q.classList.remove('review');
    q.textContent = step.q;
    const inp = $('health-input');
    const opts = $('health-options');
    opts.innerHTML = '';
    $('health-stepper').hidden = true;
    if (step.type === 'chips') {
        inp.hidden = true;
        for (const o of step.options) {
            const chip = document.createElement('button');
            chip.className = 'chip' + (healthData[step.key] === o.label ? ' active' : '');
            chip.textContent = o.label;
            chip.addEventListener('click', () => {
                healthData[step.key] = o.label;
                nextHealthStep();
            });
            opts.append(chip);
        }
    } else {
        inp.hidden = false;
        inp.type = step.type === 'number' ? 'number' : 'text';
        inp.value = healthData[step.key] ?? '';
        inp.placeholder = step.type === 'number' ? `直接说，或输入数字（${step.unit}）` : '直接说，或打字告诉我';
        $('health-stepper').hidden = step.type !== 'number';
    }
    $('health-prev').disabled = healthStep === 0;
    $('health-skip').hidden = false;
    $('health-submit').textContent = healthStep === HEALTH_STEPS.length - 1 ? '都说完了' : '下一项';
    // 每换一题续上收听：空闲超时回到待机后，下一题自动重新开始听
    if (healthActive) {
        voice.clearIdleTimer();
        ensureHealthListening();
    }
}
// 把当前输入框里的内容记进 healthData；数字不合法时给出提示并返回 false
function commitStep() {
    const step = HEALTH_STEPS[healthStep];
    if (step.type === 'chips') return true;
    const raw = $('health-input').value.trim();
    if (!raw) return true;
    if (step.type === 'number') {
        const v = extractNumber(raw, step.min, step.max);
        if (!Number.isFinite(v)) {
            $('health-q').textContent = `这个数不太对哦。${step.q}（${step.min}–${step.max} 之间）`;
            return false;
        }
        healthData[step.key] = v;
    } else {
        healthData[step.key] = NO_COMPLAINT_RE.test(raw) ? null : raw;
    }
    return true;
}
function nextHealthStep() {
    const cur = HEALTH_STEPS[healthStep];
    healthStep += 1;
    if (cur.gate && healthData.bp_gate === '今天没量') healthStep += 2; // 没量血压：跳过高压、低压
    if (healthStep >= HEALTH_STEPS.length) { renderReview(); return; }
    renderHealthStep();
}
function prevHealthStep() {
    if (healthReviewing) { healthStep = HEALTH_STEPS.length - 1; renderHealthStep(); return; }
    if (healthStep === 0) return;
    healthStep -= 1;
    // 之前选了「今天没量」：往回退时直接回到「量过血压了吗」
    if (HEALTH_STEPS[healthStep].key === 'diastolic' && healthData.bp_gate === '今天没量') healthStep = 0;
    renderHealthStep();
}
function renderReview() {
    healthReviewing = true;
    $('health-bar').style.width = '100%';
    const d = healthData;
    const lines = [];
    if (d.bp_gate === '今天没量') lines.push('血压：今天没量');
    else if (d.systolic != null || d.diastolic != null) lines.push(`血压：${d.systolic ?? '—'} / ${d.diastolic ?? '—'}`);
    if (d.sleep_hours != null) lines.push(`睡眠：${d.sleep_hours} 小时`);
    if (d.mood) lines.push(`心情：${d.mood}`);
    lines.push(`不舒服：${d.chief_complaint === null ? '没有' : (d.chief_complaint ?? '没说')}`);
    const q = $('health-q');
    q.classList.add('review');
    q.textContent = `都记下了，您看对不对？\n${lines.join('\n')}`;
    $('health-input').hidden = true;
    $('health-stepper').hidden = true;
    const opts = $('health-options');
    opts.innerHTML = '';
    for (const [label, fn] of [['对的，帮我记下来', finishHealth], ['有不对，改一改', restartHealth]]) {
        const chip = document.createElement('button');
        chip.className = 'chip';
        chip.textContent = label;
        chip.addEventListener('click', fn);
        opts.append(chip);
    }
    $('health-prev').disabled = false;
    $('health-skip').hidden = true;
    $('health-submit').textContent = '没问题，记下来';
    voice.clearIdleTimer();
    ensureHealthListening(); // 回看时可以直接说「对」或「改一改」
}
$('health-submit').addEventListener('click', () => {
    if (healthReviewing) { finishHealth(); return; }
    if (commitStep()) nextHealthStep();
});
$('health-skip').addEventListener('click', () => nextHealthStep());
$('health-prev').addEventListener('click', () => prevHealthStep());
$('health-input').addEventListener('keydown', e => { if (e.key === 'Enter') $('health-submit').click(); });
$('health-close').addEventListener('click', closeHealth);
document.querySelectorAll('#health-stepper .step-btn').forEach(btn => {
    btn.addEventListener('click', () => {
        const step = HEALTH_STEPS[healthStep];
        if (step?.type !== 'number' || healthReviewing) return;
        const inp = $('health-input');
        const cur = Number(inp.value);
        const next = (Number.isFinite(cur) ? cur : 0) + Number(btn.dataset.step);
        inp.value = String(Math.min(step.max, Math.max(step.min, next)));
    });
});

async function finishHealth() {
    const session = healthSession;
    if (healthSubmitting || !session || !healthReviewing) return;
    healthSubmitting = true;
    $('health-q').classList.remove('review');
    $('health-q').textContent = '正在帮您记下来…';
    $('health-submit').disabled = true;
    try {
        const { bp_gate, ...record } = healthData;
        if (session.callId) record.source_event_id = session.callId;
        else if (session.turnId?.startsWith('sess_') && record.chief_complaint === session.complaint) {
            record.source_event_id = session.turnId;
        } // 「量过没有」只用于引导，不提交
        // 手动与来电共用此流程。确认后才登记，失败重试沿用本次采集的线程。
        if (session.token !== getDeviceToken()) throw new PadApiError(403, 'SESSION_CHANGED');
        if (!session.threadId) {
            const issued = await startHealthSession();
            if (issued.elder_id !== session.elderId || !issued.thread_id) {
                throw new PadApiError(403, 'SESSION_CHANGED');
            }
            session.threadId = issued.thread_id;
        }
        if (session !== healthSession) return;
        if (session.token !== getDeviceToken()) throw new PadApiError(403, 'SESSION_CHANGED');
        const res = await submitHealth(session.threadId, record);
        if (session !== healthSession || session.token !== getDeviceToken()) return;
        closeHealth();
        const missing = (res.missing_fields || []).length;
        let msg;
        if (res.grade === 'red') {
            msg = '都记下啦。您说的情况我会请工作人员优先跟进；如果现在很难受，请马上按社区呼叫按钮。';
        } else if (res.grade === 'yellow') {
            msg = '都记下啦，我会请护工抽空来看看您，别担心。';
        } else if (res.grade === 'undetermined' || missing) {
            msg = `记下啦～有 ${missing} 项没说也没关系，我标了待补录，想起来随时告诉我。`;
        } else {
            msg = '都记下啦，听起来今天状态不错，继续保持哦～';
        }
        addBubble(msg + '（以上内容为您自报，供社区参考）', 'avatar');
        voice.speakReply(msg, 'turn-health-' + Date.now(), { priority: 'proactive' });
    } catch (err) {
        if (session !== healthSession) return;
        $('health-q').textContent = err.status === 403 || err.status === 401
            ? '还没认出您，暂时不能记录健康信息。先跟我聊几句吧～'
            : `没能记上（${err.message}），稍后再试试。`;
        $('health-q').classList.toggle('review', healthReviewing);
        $('health-submit').disabled = false;
    } finally {
        healthSubmitting = false;
    }
}

// ---------- 呼叫帮助（真人通话：长者 ↔ 值班护工） ----------
let sosKey = null;
let sosDone = false;
let humanCall = null; // { pc, callId, roomId, stream, startedAt }

function closeHumanCall(reason = 'hangup_elder') {
    if (!humanCall) return;
    const call = humanCall;
    humanCall = null;
    try {
        call.stream?.getTracks().forEach(t => t.stop());
        call.pc?.getSenders().forEach(s => s.track?.stop());
        call.pc?.close();
        // 远端音轨的 <audio> 也要停，否则挂断后还在外放
        const audio = document.getElementById('human-call-audio');
        if (audio) { audio.pause(); audio.srcObject = null; audio.remove(); }
    } catch { /* 已关闭 */ }
    bridgeClose(call.roomId).catch(() => {});
    finishHumanCall(call.callId, 'ended', newKey('call-end'), { end_reason: reason }).catch(() => {});
    addBubble('已经挂断啦。', 'avatar');
}

// ---------- 通话事件（服务端主动推：护工接听 / 拒接 / 挂断） ----------
// 没有这条通道时，长者端只能等 WebRTC 连接状态慢慢超时才知道对端挂了，
// 表现为"护工已挂断但平板还停在正在接通"。
let callEvents = null;

function ensureCallEvents() {
    if (!state.elderId) return;
    if (callEvents && callEvents.readyState <= WebSocket.OPEN) return;
    try {
        callEvents = openCallEvents(state.elderId);
    } catch { callEvents = null; return; }
    callEvents.onmessage = ev => {
        let msg;
        try { msg = JSON.parse(ev.data); } catch { return; }
        onCallEvent(msg);
    };
    callEvents.onclose = () => {
        callEvents = null;
        setTimeout(ensureCallEvents, 3000);
    };
}

function onCallEvent(msg) {
    const p = msg?.payload || {};
    if (!humanCall || p.call_id !== humanCall.callId) return;
    if (msg.event_type === 'call.response.v1') {
        if (p.status === 'accepted') {
            const st = $('sos-status');
            if (st) st.textContent = '护工已接听，请直接说话…（说完点「挂断」）';
            return;
        }
        // declined / busy / no_answer：护工接不了，不能让长者一直停在"正在接通"
        endHumanCallByPeer('护工暂时无法接听，已经帮您通知工作人员。');
        return;
    }
    if (msg.event_type === 'call.ended.v1') {
        endHumanCallByPeer('护工已挂断通话。');
    }
}

// 对端收尾：只拆本地资源 + 提示，不再补发 finish（服务端已把记录与房间收口）。
function endHumanCallByPeer(message) {
    const call = humanCall;
    humanCall = null;
    if (call) {
        try {
            call.stream?.getTracks().forEach(t => t.stop());
            call.pc?.close();
            const audio = document.getElementById('human-call-audio');
            if (audio) { audio.pause(); audio.srcObject = null; audio.remove(); }
        } catch { /* 已关闭 */ }
    }
    $('sos-modal').hidden = true;
    const btn = $('sos-confirm');
    if (btn) { btn.textContent = '是的，请人过来'; btn.disabled = false; }
    const status = $('sos-status');
    if (status) status.hidden = true;
    sosDone = false;
    addBubble(message, 'avatar');
}

async function startHumanCallFlow(status) {
    if (!state.elderId || state.identityMode !== 'verified') {
        status.textContent = '正在提交房间求助。如需立即帮助，请按床头呼叫按钮。';
        const order = await createHelpOrder('设备按键求助，身份待确认', sosKey, sosKey);
        if (!order?.order_id) throw new Error('未取得工单回执');
        status.className = 'sos-status ok';
        status.textContent = '已提交房间求助。如需立即帮助，请按床头呼叫按钮。';
        sosDone = true;
        return false;
    }
    status.textContent = '正在呼叫值班护工…';
    // 先把事件通道建好：护工秒拒/秒挂时事件可能比通话建立还早到
    ensureCallEvents();
    const started = await startHumanCall(state.elderId, null, sosKey);
    // api() 已解包 envelope：started 就是 {call_id, room_id, status}，不要再取 .data
    const { call_id: callId, room_id: roomId, status: callStatus } = started;

    // 无护工在线 / 来电推送失败 -> work_order；护工正忙 -> busy。
    // 两者都改建求助工单兜底，不再建 WebRTC（否则又是一条假"接通"）。
    // 复用 sosKey 保证同一次求助幂等。
    if (callStatus === 'work_order' || callStatus === 'busy') {
        await createHelpOrder(
            callStatus === 'busy'
                ? `长者请求紧急通话，值班护工正在通话中，已自动留言${state.elderName ? `（${state.elderName}）` : ''}`
                : `长者请求紧急通话，当前无护工在线，已自动留言${state.elderName ? `（${state.elderName}）` : ''}`,
            'sos-' + callId,
            sosKey,
        );
        status.className = 'sos-status ok';
        status.textContent = callStatus === 'busy'
            ? '值班护工暂时无法接听，已经帮您留言，他们会尽快过来。着急的话请同时按床头呼叫按钮。'
            : '✅ 已给工作人员留言，他们会尽快过来。着急的话请同时按床头呼叫按钮。';
        sosDone = true;
        addBubble('已经帮您留言给工作人员了，他们会尽快过来。', 'avatar');
        return false; // 未进入实时通话：调用方按钮文案不切成"挂断通话"
    }

    const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });
    const pc = new RTCPeerConnection({ iceServers: [] });
    stream.getTracks().forEach(t => pc.addTrack(t, stream));
    // 候选排队后再发：offer 在途时 companion 还没建好 8765 通道，提前发的会被丢弃。
    // 另外浏览器 toJSON() 带 usernameFragment，后端 Candidate 是 extra="forbid"，必须剔掉。
    const queuedIce = [];
    let iceReady = false;
    const sendIce = candidate => bridgeIce(roomId, candidate).catch(() => {});
    pc.onicecandidate = ev => {
        if (!ev.candidate) return;
        const { usernameFragment, ...clean } = ev.candidate.toJSON();
        if (iceReady) sendIce(clean); else queuedIce.push(clean);
    };
    // 接对端（护工）音轨并外放：streams[0] 可能为空，用 ev.track 兜底组流。
    pc.ontrack = ev => {
        const remote = ev.streams?.[0] || new MediaStream([ev.track]);
        let audio = document.getElementById('human-call-audio');
        if (!audio) {
            audio = document.createElement('audio');
            audio.id = 'human-call-audio';
            audio.autoplay = true;
            document.body.appendChild(audio);
        }
        audio.srcObject = remote;
        audio.play().catch(() => {});
    };
    humanCall = { pc, callId, roomId, stream, startedAt: Date.now() };
    // 护工挂断 → 8765 房间销毁 → 本地 pc 断开，自动收尾提示（否则一直停在"接通中"）
    pc.onconnectionstatechange = () => {
        if ((pc.connectionState === 'disconnected' || pc.connectionState === 'failed')
            && humanCall && humanCall.pc === pc) {
            closeHumanCall('hangup_staff');
            // 对端挂断时模态框可能还开着，一并收掉并复原按钮，避免卡在"正在接通"
            $('sos-confirm').textContent = '是的，请人过来';
            $('sos-modal').hidden = true;
            addBubble('护工已挂断通话。', 'avatar');
        }
    };

    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    const answer = await bridgeOffer(pc.localDescription.sdp, roomId);
    // 通道已建好：把排队期间攒下的候选按序补发
    iceReady = true;
    queuedIce.splice(0).forEach(sendIce);
    // 同上：answer 已解包，就是 {sdp, room_id, type}，不要 .data
    await pc.setRemoteDescription({ type: 'answer', sdp: answer.sdp });

    // 接听回执由护工端提交；这里只等待通话建立，超时视为无人接听。
    status.className = 'sos-status ok';
    status.textContent = '正在接通，请对着平板说话…（说完点「挂断」）';
    sosDone = true;
    addBubble('正在为您接通护工，请稍等。', 'avatar');
    return true; // 已进入实时通话
}

$('btn-sos').addEventListener('click', () => {
    sosKey = newKey('sos');
    sosDone = false;
    ensureCallEvents();
    $('sos-status').hidden = true;
    $('sos-confirm').disabled = false;
    $('sos-confirm').textContent = humanCall ? '挂断通话' : '是的，请人过来';
    $('sos-modal').hidden = false;
});
$('sos-cancel').addEventListener('click', () => {
    if (humanCall) closeHumanCall();
    $('sos-modal').hidden = true;
});
$('sos-confirm').addEventListener('click', async () => {
    const btn = $('sos-confirm');
    const status = $('sos-status');
    if (humanCall) {
        closeHumanCall();
        btn.textContent = '是的，请人过来';
        $('sos-modal').hidden = true;
        return;
    }
    if (sosDone) { $('sos-modal').hidden = true; return; }
    btn.disabled = true;
    status.hidden = false;
    status.className = 'sos-status';
    try {
        const inCall = await startHumanCallFlow(status);
        btn.textContent = inCall ? '挂断通话' : '好的';
        btn.disabled = false;
    } catch (err) {
        status.className = 'sos-status fail';
        status.textContent = '⚠️ 暂时没能接通，请使用社区床头呼叫按钮，或直接喊工作人员。';
        btn.disabled = false;
        btn.textContent = '再试一次';
        if (humanCall) { closeHumanCall('transport_error'); }
    }
});

// ---------- 底栏 ----------
$('btn-talk').addEventListener('click', async () => {
    if (!voice.connected) { voice.connect(state.deviceId); return; }
    if (voice.listening && voice.mode === 'dialogue') {
        voice.stopVoice(false); // 回待机，保持唤醒词监听
    } else {
        voice.startVoice();
    }
});
$('btn-keyboard').addEventListener('click', () => {
    const row = $('text-row');
    row.hidden = !row.hidden;
    if (!row.hidden) $('text-input').focus();
});
function sendText() {
    const inp = $('text-input');
    const text = inp.value.trim();
    if (!text) return;
    inp.value = '';
    handleUserInput(text, 'turn-text-' + crypto.randomUUID());
}
$('text-send').addEventListener('click', sendText);
$('text-input').addEventListener('keydown', e => { if (e.key === 'Enter') sendText(); });
$('btn-health').addEventListener('click', () => openHealth());
$('btn-media').addEventListener('click', () => player.openBrowser());

// ---------- 设置 ----------
$('btn-settings').addEventListener('click', () => {
    updateSettingsIdentity();
    updateSettingsConn();
    renderClaim();
    renderPrefs();
    renderPending();
    $('device-switch').value = ['pad_demo_01', 'pad_demo_02', 'pad_demo_03'].includes(state.deviceId) ? state.deviceId : 'pad_demo_01';
    $('settings-drawer').hidden = false;
});
$('settings-close').addEventListener('click', () => { $('settings-drawer').hidden = true; });
function updateSettingsIdentity() {
    $('set-device').textContent = state.deviceId || '—';
    $('set-identity').textContent = state.identityMode === 'verified'
        ? `已确认 · ${state.elderName || state.elderId}` : '通用模式';
}
function updateSettingsConn() {
    $('set-conn').textContent = voice.connected ? '已连接' : '未连接';
}
$('btn-refresh-identity').addEventListener('click', async () => {
    localStorage.removeItem(claimKey());
    await refreshIdentity();
    voice.startVoice();
    banner('请正常说几句话，我来认一认您', 'active');
    $('settings-drawer').hidden = true;
});
$('btn-font').addEventListener('click', toggleFont);
$('btn-font-top').addEventListener('click', toggleFont);
function toggleFont() {
    const large = document.documentElement.classList.toggle('font-large');
    localStorage.setItem('yx.pad.font', large ? 'large' : 'normal');
    $('btn-font').textContent = large ? '🔠 恢复标准字' : '🔠 切换更大字';
}
if (localStorage.getItem('yx.pad.font') === 'large') {
    document.documentElement.classList.add('font-large');
    $('btn-font').textContent = '🔠 恢复标准字';
}
async function renderPrefs() {
    const host = $('prefs-list');
    if (!state.elderId) {
        host.innerHTML = '<p class="set-muted">确认身份后显示您的偏好</p>';
        return;
    }
    host.innerHTML = '<p class="set-muted">读取中…</p>';
    try {
        const page = await getPreferences(state.elderId);
        const items = page.items || [];
        if (!items.length) {
            host.innerHTML = '<p class="set-muted">还没有记录偏好，跟我说说您喜欢什么吧</p>';
            return;
        }
        host.innerHTML = '';
        const KEY_NAME = { entertainment: '娱乐偏好', diet: '饮食', routine: '作息', other: '其他' };
        for (const p of items) {
            const div = document.createElement('div');
            div.className = 'pref-item';
            div.textContent = `${KEY_NAME[p.category] || p.category}：${typeof p.value === 'object' ? JSON.stringify(p.value) : p.value}`;
            host.append(div);
        }
    } catch {
        host.innerHTML = '<p class="set-muted">偏好暂时读不到，稍后再看</p>';
    }
}
function renderPending() {
    const host = $('pending-list');
    host.innerHTML = '';
    for (const note of PENDING_NOTES) {
        if (FEATURES[note.key]) continue;
        const div = document.createElement('div');
        div.className = 'pending-item';
        const tag = document.createElement('span');
        tag.className = 'pending-tag';
        tag.textContent = '暂未实现';
        const strong = document.createElement('strong');
        strong.textContent = note.title;
        const p = document.createElement('p');
        p.textContent = note.desc;
        div.append(tag, strong, p);
        host.append(div);
    }
    if (!host.children.length) host.innerHTML = '<p class="set-muted">全部功能已开放 🎉</p>';
}
$('btn-switch-device').addEventListener('click', () => {
    const id = $('device-switch').value;
    clearDeviceToken();
    location.href = location.pathname + '?device=' + encodeURIComponent(id) + (DEBUG ? '&debug=1' : '');
});

// ---------- 联调面板 ----------
function debugLog(text) {
    if (!DEBUG) return;
    const log = $('debug-log');
    if (!log) return;
    log.textContent = `[${new Date().toLocaleTimeString()}] ${text}\n` + log.textContent;
    if (log.textContent.length > 4000) log.textContent = log.textContent.slice(0, 4000);
}
function initDebug() {
    $('debug-panel').hidden = false;
    $('debug-toggle').addEventListener('click', () => {
        const body = $('debug-body');
        body.hidden = !body.hidden;
        $('debug-toggle').textContent = body.hidden ? '＋' : '—';
    });
    $('dbg-call-med').addEventListener('click', async () => {
        let plan = null;
        if (state.elderId) {
            try { plan = (await listPlans(state.elderId)).items?.find(p => p.status === 'active') || null; }
            catch { /* 无计划也可演示响铃 */ }
        }
        handleIncomingCall({
            call_id: 'call-dbg-' + crypto.randomUUID().slice(0, 8),
            device_id: state.deviceId,
            purpose: 'medication',
            reference_id: 'rem-dbg-' + Date.now(),
            expires_at: new Date(Date.now() + 5 * 60000).toISOString(),
        }, { plan, local: true });
    });
    $('dbg-call-health').addEventListener('click', () => {
        handleIncomingCall({
            call_id: 'call-dbg-' + crypto.randomUUID().slice(0, 8),
            device_id: state.deviceId,
            purpose: 'health',
            reference_id: 'health-dbg-' + Date.now(),
            expires_at: new Date(Date.now() + 5 * 60000).toISOString(),
        }, { local: true });
    });
    $('dbg-transcript').addEventListener('click', () => {
        const text = window.prompt('模拟长者说的话（走真实对话接口）：', '我想听越剧');
        if (text) handleUserInput(text, 'turn-dbg-' + crypto.randomUUID().slice(0, 8));
    });
}

// ---------- 夜间配色 / 待机时钟 / 屏幕常亮 ----------
// 夜里（20:00–06:30）自动换成深色低亮度配色，设置里可以固定为日间或夜间。
// 连续 3 分钟没人理、也没在说话听话、没开着弹窗时，进入待机时钟页；点一下屏幕就回来。
const IDLE_AFTER_MS = 3 * 60_000;
const THEME_KEY = 'yx.pad.theme';
let lastActiveAt = Date.now();
let wakeLock = null;

function isNightNow() {
    const d = new Date();
    const m = d.getHours() * 60 + d.getMinutes();
    return m >= 20 * 60 || m < 6 * 60 + 30;
}
function applyTheme() {
    const mode = localStorage.getItem(THEME_KEY) || 'auto';
    document.documentElement.dataset.theme = (mode === 'night' || (mode === 'auto' && isNightNow())) ? 'night' : 'day';
}
function applyThemeMode(mode) {
    localStorage.setItem(THEME_KEY, mode);
    applyTheme();
}
$('theme-mode').addEventListener('change', e => applyThemeMode(e.target.value));
$('theme-mode').value = ['auto', 'day', 'night'].includes(localStorage.getItem(THEME_KEY)) ? localStorage.getItem(THEME_KEY) : 'auto';
applyTheme();
setInterval(applyTheme, 60_000);

function anyOverlayOpen() {
    return [...document.querySelectorAll('.overlay')].some(o => !o.hidden);
}
function renderIdleClock() {
    const d = new Date();
    const pad = n => String(n).padStart(2, '0');
    $('idle-clock').textContent = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    $('idle-date').textContent = `${d.getMonth() + 1} 月 ${d.getDate()} 日 · 星期${'日一二三四五六'[d.getDay()]}`;
}
function enterIdle() {
    // 正在说话时不进入；听写中的麦克风回到待机（仍听唤醒词）
    if (voice.state.speaking) return;
    if (voice.mode === 'dialogue') voice.stopVoice(false);
    renderIdleClock();
    avatar.setPaused(true); // 待机页不渲染数字人
    showView('view-idle');
}
function leaveIdle() {
    if (!$('view-idle').classList.contains('active')) return;
    avatar.setPaused(false);
    showView('view-main');
}
function idleTick() {
    if ($('view-idle').classList.contains('active')) { renderIdleClock(); return; }
    const busy = voice.state.speaking || (voice.state.listening && voice.state.mode === 'dialogue')
        || anyOverlayOpen() || !$('view-main').classList.contains('active');
    if (!busy && Date.now() - lastActiveAt >= IDLE_AFTER_MS) enterIdle();
}
setInterval(idleTick, 10_000);
for (const ev of ['pointerdown', 'keydown']) {
    document.addEventListener(ev, () => { lastActiveAt = Date.now(); }, { capture: true, passive: true });
}
$('view-idle').addEventListener('pointerdown', () => leaveIdle());
$('idle-sos').addEventListener('click', () => { leaveIdle(); $('btn-sos').click(); });

// 屏幕常亮（浏览器支持时）；切到后台会自动释放，回到前台再申请
async function requestWakeLock() {
    try {
        wakeLock = await navigator.wakeLock?.request?.('screen');
        wakeLock?.addEventListener('release', () => { wakeLock = null; });
    } catch { wakeLock = null; }
}
document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') {
        lastActiveAt = Date.now();
        leaveIdle();
        avatar.setPaused($('view-idle').classList.contains('active'));
        requestWakeLock();
    } else {
        // 切到后台（合上保护盖、切应用）：数字人停渲染，省电也避免挂机发热
        avatar.setPaused(true);
        if (wakeLock) {
            wakeLock.release().catch(() => {});
            wakeLock = null;
        }
    }
});

// ---------- 收尾 ----------
window.addEventListener('beforeunload', () => {
    if (voice.state.sessionId) rtcClose(voice.state.sessionId).catch(() => {});
});

boot();
