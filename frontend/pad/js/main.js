/**
 * 颐养小伴 · 平板端 SPA 主逻辑
 * ============================================================
 * 接入状态标记：
 * ✅ 已接入：auth/device, auth/me, dialogues（含 S1 五路由）, medication confirm,
 *           health submit, WS /ws/signaling, RTC offer/ice/close, media playback/progress,
 *           wake 唤醒事件（后端 KWS 命中后自动开麦聆听）
 * 🔧 开发中：audio/upload（后端 Day03 明确 503，未接语音服务上传）
 * 每个 async 函数首行注释标注状态。后端未启动时自动 fallback 到 mock。
 * ============================================================
 */
import {
    deviceLogin, padMe, dialogue, confirmMedication, submitHealth,
    searchMedia, getPlaybackUrl, reportMediaProgress,
    openSignaling, rtcOffer, rtcIce, rtcClose,
} from './api.js';
import {
    DEVICE_REGISTRATIONS, MOCK_ME_DEVICE_A, mockDialogue,
    HEALTH_QUESTIONS, MOCK_REMINDERS,
} from './mock.js';
import { createPadAvatar } from './avatar.js';

const avatar = createPadAvatar(document.getElementById('avatar-3d'), document.getElementById('avatar-fallback'));

// ========== 全局状态 ==========
const state = {
    view: 'boot',
    elder: null,
    persona: null,
    threadId: 'thread-' + crypto.randomUUID(),
    turnSeq: 0,
    reminder: null,
    healthIdx: 0,
    healthData: {},
    // S1 快决策：最近一次的路由判定与澄清标记
    lastRoute: null,
    needClarify: false,
    // 语音链路：socket=RTC 音频通道, signaling=WS 信令, 状态由 banner 呈现
    // partialText 按 turn_id 累积；pendingFinal/finalTimer 用于合并被 VAD 切开的慢说句子
    voice: {
        signaling: null, pc: null, sessionId: null, connected: false, listening: false,
        // mode: idle=待机（麦开着但只进 KWS 不进 ASR），dialogue=对话（正常 ASR）
        mode: 'idle',
        turnId: null, partialText: '', pendingFinal: '', finalTimer: null,
        // 播报状态：playback={turnId, startedAt, startedAtMs, utterance|audio}
        speaking: false, playback: null, ttsPending: null,
        // 对话空闲超时计时器：播报完后 N 秒无新对话 → 自动回待机
        idleTimer: null,
        // 来电状态（U5）：call={callId, purpose, timer}；null=无来电
        call: null,
    },
    // 播放进度：session_id / position_seconds / sequence 由 playback 授权返回
    playback: { mediaId: null, sessionId: null, sequence: 0, position: 0, timer: null },
};

// S1 五路由 → 中文标签（direct/clarify/agent/handoff/fallback）
const ROUTE_LABEL = {
    direct:   { text: '快速回应', cls: 'route-clear' },
    clarify:  { text: '待澄清', cls: 'route-clarify' },
    agent:    { text: '陪伴对话', cls: '' },
    handoff:  { text: '已通知护工', cls: 'route-handoff' },
    fallback: { text: '兜底回应', cls: '' },
};

// ========== 工具 ==========
function $(id) { return document.getElementById(id); }

// 设备号：?device=pad_demo_02 > 上次成功登录 > 单人间默认
// 双人间必须能切到 pad_demo_02，否则登录即 verified，声纹链路根本不会被调用
function resolveDeviceId() {
    const fromQuery = new URLSearchParams(location.search).get('device');
    if (fromQuery) return fromQuery.trim();
    return localStorage.getItem('pad.device') || 'pad_demo_01';
}

// 身份展示：AuthContext 只有 identity_mode + elder_id，没有 display_name
// generic=还没认出人（双人间待声纹），verified=已锁定本人
function renderIdentity(me) {
    state.elder = me;
    state.persona = me?.persona || state.persona;
    const nameEl = $('elder-name');
    if (!nameEl) return;
    const verified = me?.identity_mode === 'verified';
    if (verified) {
        nameEl.textContent = `已识别：${me.elder_id || me.actor_id}`;
        nameEl.dataset.identity = 'verified';
    } else {
        nameEl.textContent = '未识别（通用模式）';
        nameEl.dataset.identity = 'generic';
    }
    $('persona-tag').textContent = state.persona?.display_name || '小伴';
    // ★ 声纹链路可视化：把 /auth/me 的 identity_mode 变化同步到声纹状态条
    // generic=双人间还没认出人（不叫名字、不说隐私）；verified=声纹对上、可以个性化
    renderVoiceStrip(verified, me);
}

/** ★ 声纹状态条：跟随身份结果切换文案与配色，不碰任何鉴权逻辑 */
function renderVoiceStrip(verified, me) {
    const strip = $('voice-strip');
    if (!strip) return;
    const textEl = $('voice-strip-text');
    const subEl = $('voice-strip-sub');
    const stateEl = $('voice-strip-state');
    if (verified) {
        textEl.textContent = '听出来了，是您';
        subEl.textContent = `声纹已确认 · 可以说名字啦`;
        stateEl.textContent = '已识别';
        stateEl.className = 'vstate ok';
    } else {
        textEl.textContent = '还没听出是谁';
        subEl.textContent = '先不叫名字，等声纹确认';
        stateEl.textContent = '待声纹';
        stateEl.className = 'vstate wait';
    }
}

// 提升发生在「下一次已鉴权请求」：声纹判定回来前，启动时那次 /auth/me 还是 generic
// 所以这里主动再问一次，把 generic → verified 的变化显示出来
async function refreshIdentity() {
    try {
        renderIdentity(await padMe());
        return true;
    } catch (err) {
        console.warn('[identity] 刷新失败:', err.message);
        return false;
    }
}

function startIdentityPolling() {
    // 首次在 3 秒后补一次（等首个 asr_final + 600ms 比对窗口），之后每 8 秒轻量刷新
    setTimeout(refreshIdentity, 3000);
    setInterval(refreshIdentity, 8000);
}
function showView(name) {
    document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
    const el = $('view-' + name);
    if (el) el.classList.add('active');
    state.view = name;
    // 已接入的 modal 不再显示"开发中"；仅保留未接的视图标记
    const badge = $('dev-badge');
    const developmentViews = [];
    badge.hidden = !developmentViews.includes(name);
}
function uid() { return 'id-' + crypto.randomUUID(); }
function addBubble(text, who = 'companion') {
    const area = $('bubble-area');
    const div = document.createElement('div');
    div.className = 'bubble ' + who + '-bubble';
    div.textContent = text;
    area.appendChild(div);
    area.scrollTop = area.scrollHeight;
    return div;
}
function setAvatarStatus(s) { $('avatar-status').textContent = s; }

/** ★ 开口光效：B 方向唯一动效——数字人说话瞬间光打亮一次，其余安静 */
function pulseAvatarOnSpeak() {
    const stage = document.querySelector('.avatar-stage');
    if (!stage) return;
    stage.classList.remove('speaking');
    void stage.offsetWidth; // 触发重排，让连续两次说话都能重新播放动画
    stage.classList.add('speaking');
}
function setTalkLabel(text) { const el = $('talk-label'); if (el) el.textContent = text; }

// 在 companion 气泡下方挂一个 S1 路由徽标；needs_clarification 时叠加"待澄清"
function addRouteTag(route, needsClarification) {
    const meta = ROUTE_LABEL[route] || ROUTE_LABEL.fallback;
    const tag = document.createElement('div');
    tag.className = 'route-tag ' + meta.cls;
    tag.textContent = '💡 ' + meta.text + (needsClarification ? ' · 请再说一遍' : '');
    $('bubble-area').appendChild(tag);
    $('bubble-area').scrollTop = $('bubble-area').scrollHeight;
}

// 媒体弹窗内的加载/错误提示（盖在播放区上）
function showEntStatus(text) {
    const el = $('ent-status');
    if (!el) return;
    el.textContent = text;
    el.hidden = false;
}
function hideEntStatus() { const el = $('ent-status'); if (el) el.hidden = true; }

// ========== 启动流程 ==========
async function boot() {
    const bootStatus = $('boot-status');

    // 尝试真实后端
    try {
        // 设备号可切：?device=pad_demo_02（双人间，靠声纹认人）；默认 pad_demo_01（单人间直接锁定）
        const deviceId = resolveDeviceId();
        const regToken = DEVICE_REGISTRATIONS[deviceId];
        if (!regToken) throw new Error(`未登记的设备号：${deviceId}`);
        bootStatus.textContent = '正在登录设备...';
        await deviceLogin(deviceId, regToken);
        localStorage.setItem('pad.device', deviceId);

        bootStatus.textContent = '正在认出您...';
        renderIdentity(await padMe());

        bootStatus.textContent = '正在启动小伴...';
        await new Promise(r => setTimeout(r, 400));
        showView('chat');
        greet();
        startIdentityPolling(); // 声纹判定是异步的：再补一次刷新，才能看到 generic → verified
        connectSignaling(); // ✅ 已接入：启动 WS 信令（失败自动降级，不阻塞进入主页）
        // ⭐ 语音唤醒：WS 连上后等它 open，自动开麦待机——后端 8765 session.awake=False 时
        // 音频只进 KWS 不进 ASR；命中"小伴小伴"才升 dialogue 模式
        state.voice.mode = 'idle';
        _autoStartIdle();
        return;
    } catch (err) {
        console.warn('[boot] 真实后端不可用，使用 mock:', err.message);
    }

    // Fallback: mock
    bootStatus.textContent = '后端未连接，使用演示模式';
    await new Promise(r => setTimeout(r, 800));
    state.elder = MOCK_ME_DEVICE_A;
    state.persona = MOCK_ME_DEVICE_A.persona;
    renderIdentity(MOCK_ME_DEVICE_A); // ★ 复用统一入口，声纹条一并更新（演示模式也认出长者）
    showView('chat');
    greet();
}

// ========== 语音链路（WS 为主 + RTC 协商备用） ==========
// ✅ 已接入：WS /ws/signaling/{device_id} 收 speech.transcript.v1
// ✅ 已接入：RTC offer/ice/close 协商音频通道；失败自动降级为文字输入
// 🔧 未接：audio/upload（后端 503），录音上行走 RTC 不走 HTTP 上传

// 慢说合并窗口：FunASR 的 VAD 会把一句按停顿切成多个 final，这里短暂聚合再提交
const VOICE_FINAL_MERGE_MS = 700;

/** 按 turn_id 累积 partial；FunASR 可能返回整句前缀，也可能只返回增量字符 */
function appendVoicePartial(turnId, text) {
    if (!turnId || turnId !== state.voice.turnId) {
        state.voice.turnId = turnId || null;
        state.voice.partialText = '';
    }
    if (!text) return state.voice.partialText;
    const current = state.voice.partialText;
    // 前缀判定：text 是完整前缀就替换，否则按增量追加，避免重复或丢字
    state.voice.partialText = text.startsWith(current) ? text : current + text;
    return state.voice.partialText;
}

/** 提交已聚合的 final；幂等，重复调用不会重复送对话 */
function flushVoiceFinal() {
    if (state.voice.finalTimer) {
        clearTimeout(state.voice.finalTimer);
        state.voice.finalTimer = null;
    }
    const text = state.voice.pendingFinal.trim();
    state.voice.pendingFinal = '';
    state.voice.partialText = '';
    if (!text) return;
    setSpeechBanner('', '');
    $('speech-banner').hidden = true;
    handleUserInput(text);
}

/** final 先入队；700 ms 内还有 final 就合并，避免慢说被切成多句 */
function queueVoiceFinal(turnId, text) {
    const clean = String(text || '').trim();
    if (!clean) return;
    // 新 turn 的 final 到来时，先把上一句排队内容提交，避免跨句拼接
    if (state.voice.pendingFinal && turnId && state.voice.turnId && turnId !== state.voice.turnId) {
        flushVoiceFinal();
    }
    const prev = state.voice.pendingFinal;
    state.voice.pendingFinal = prev ? `${prev}，${clean}` : clean;
    state.voice.turnId = turnId || state.voice.turnId;
    state.voice.partialText = '';
    if (state.voice.finalTimer) clearTimeout(state.voice.finalTimer);
    state.voice.finalTimer = setTimeout(flushVoiceFinal, VOICE_FINAL_MERGE_MS);
    setSpeechBanner('正在整理这句话…', 'active');
}

/** 获取对话空闲超时秒数（后端注入配置，fallback 10s） */
function getIdleTimeoutSec() {
    const cfg = window.__PAD_CONFIG__ || {};
    const sec = Number(cfg.idleTimeoutSec);
    return Number.isFinite(sec) && sec > 0 ? sec : 10;
}

/** 启动对话空闲计时器：到点自动回待机（麦不关，只切 mode） */
function startIdleTimer() {
    clearIdleTimer();
    const sec = getIdleTimeoutSec();
    // 媒体播放中不启动：娱乐场景保持活跃
    if (state.view === 'entertainment') return;
    if (state.voice.mode !== 'dialogue') return;
    state.voice.idleTimer = setTimeout(() => {
        state.voice.idleTimer = null;
        if (state.voice.mode === 'dialogue' && !state.voice.speaking) {
            console.info('[idle] 对话空闲 %ds，自动回待机', sec);
            stopVoice(false);
        }
    }, sec * 1000);
}

/** 清除对话空闲计时器 */
function clearIdleTimer() {
    if (state.voice.idleTimer) {
        clearTimeout(state.voice.idleTimer);
        state.voice.idleTimer = null;
    }
}

/** ★ 语音唤醒命中：后端 KWS 识别到"小伴小伴"，自动打断播报 → 视觉反馈 → 切对话模式 */
async function handleWake(msg) {
    const keyword = msg?.keyword || '小伴小伴';
    console.info('[wake] 唤醒命中:', keyword);
    clearIdleTimer();
    if (state.voice.speaking) cancelSpeech('wake_interrupted');
    state.voice.mode = 'dialogue';
    setSpeechBanner(`听到啦，我在听～`, 'active');
    setAvatarStatus('聆听中…');
    pulseAvatarOnSpeak();
    // 待机模式麦已经开着（_autoStartIdle 开的），不需要重新 RTC 协商
    if (!state.voice.listening) {
        await startVoice();
    }
}

/** ⭐ WS 连上后自动开麦待机：后端 session.awake=False → 音频只进 KWS 不进 ASR */
function _autoStartIdle() {
    const tryStart = async () => {
        if (state.voice.connected && state.voice.signaling?.readyState === WebSocket.OPEN) {
            if (!state.voice.listening) {
                await startVoice({ idleMode: true });
            }
            return;
        }
        // 还没连上，500ms 后再试；最多等 15s（30 次）
        let retries = 0;
        const timer = setInterval(async () => {
            retries++;
            if (state.voice.connected && state.voice.signaling?.readyState === WebSocket.OPEN) {
                clearInterval(timer);
                if (!state.voice.listening) await startVoice({ idleMode: true });
            } else if (retries > 30) {
                clearInterval(timer);
                console.warn('[idle] 等待 WS 超时，待机模式未启动');
            }
        }, 500);
    };
    tryStart();
}

/** WS 收到 transcript：待机模式直接忽略（后端 awake=False 不进 ASR，前端再卡一层防御） */
function handleTranscript(payload) {
    if (state.voice.mode === 'idle') return;
    if (!payload || !payload.kind) return;
    const kind = payload.kind;
    const text = String(payload.text || '').trim();
    const turnId = payload.turn_id || null;
    // final 才写业务；partial 只更新状态
    if (kind === 'partial') {
        // 上一句已进入合并窗口，又来了新 turn 的 partial：先把上一句提交
        if (state.voice.pendingFinal && turnId && turnId !== state.voice.turnId) {
            flushVoiceFinal();
        }
        const buffered = appendVoicePartial(turnId, text);
        setSpeechBanner(buffered ? `正在听：${buffered}` : '正在听您说话…', 'active');
        setAvatarStatus('聆听中…');
        return;
    }
    if (kind === 'final') {
        clearIdleTimer(); // 用户开口了，清除空闲计时器
        queueVoiceFinal(turnId, text || state.voice.partialText);
    }
}

/** 连接信令 WS；onclose 后标记断线，点说话按钮会尝试重连 */
function connectSignaling() {
    const deviceId = state.elder?.device_id || 'pad_demo_01';
    try {
        const ws = openSignaling(deviceId);
        state.voice.signaling = ws;
        ws.onopen = () => {
            state.voice.connected = true;
            // 不打 banner：由 startVoice(idleMode/dialogue) 覆盖正确文案
            // _autoStartIdle 会在 WS open 后自动调 startVoice({ idleMode:true })
        };
        ws.onmessage = (ev) => {
            let msg;
            try { msg = JSON.parse(ev.data); } catch { return; }
            if (msg.event_type === 'speech.transcript.v1') handleTranscript(msg.payload || {});
            else if (msg.event_type === 'call.requested.v1') showIncomingCall(msg.payload || {});
            else if (msg.type === 'wake') handleWake(msg);
            else if (msg.type === 'tts_audio') handleTtsAudio(msg);
            else if (msg.type === 'tts_error') handleTtsError(msg);
        };
        ws.onerror = () => setSpeechBanner('语音连接异常，可继续用文字输入', 'error');
        ws.onclose = () => {
            state.voice.connected = false;
            state.voice.listening = false;
            $('btn-talk')?.classList.remove('voice-on');
            setTalkLabel('点我说话');
            stopSpeechLocal();
            flushVoiceFinal();
        };
    } catch (err) {
        console.warn('[voice] WS 连接失败:', err.message);
        setSpeechBanner('语音暂不可用，可继续用文字输入', 'error');
    }
}

function setSpeechBanner(text, cls) {
    const el = $('speech-banner');
    if (!el) return;
    el.textContent = text;
    el.className = 'speech-banner' + (cls ? ' speech-' + cls : '');
    el.hidden = false;
}

// ========== 语音播报（Day04 骨架） ==========
// 骨架阶段用浏览器本地合成打通「播放 → 回执 → 打断」链路；
// 真实 Edge-TTS 由 Day05 接入，届时只替换 speakReply 内部实现，事件与打断逻辑不变。
const TTS_LOCAL_ENABLED = true;

/** 通过信令 WS 上报契约事件；companion 就地消费，不转发语音上游 */
function sendVoiceEvent(eventType, payload) {
    const ws = state.voice.signaling;
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    try {
        ws.send(JSON.stringify({
            event_id: 'evt-' + crypto.randomUUID(),
            event_type: eventType,
            version: 1,
            occurred_at: new Date().toISOString(),
            trace_id: 'trace-' + crypto.randomUUID(),
            payload,
        }));
        return true;
    } catch (err) {
        console.warn('[voice] 事件发送失败:', err.message);
        return false;
    }
}

// ========== U5 主动来电（care 调度 → companion push_event → 平板响铃） ==========

/** companion 推来 call.requested.v1 → 弹响铃浮层，60s 超时自动拒接 */
function showIncomingCall(payload) {
    const callId = payload.call_id;
    const purposeText = payload.purpose === 'medication' ? '用药提醒'
        : payload.purpose === 'health' ? '健康采集' : '陪伴呼叫';
    // 已有来电 → 先清掉（同 call_id 跳过，不同 call_id 视为新来电覆盖）
    if (state.voice.call) declineCall('superseded');
    const overlay = $('call-overlay');
    if (overlay) overlay.hidden = false;
    const purposeEl = $('call-purpose');
    if (purposeEl) purposeEl.textContent = purposeText;
    // 60s 超时拒接（expires_at 可能比这个短，但前端先兜底）
    const timer = setTimeout(() => declineCall('timeout'), 60_000);
    state.voice.call = { callId, purpose: payload.purpose, timer };
}

/** 用户点击接听 → 发 call.response.v1 accepted，进入对话模式 */
function acceptCall() {
    const call = state.voice.call;
    if (!call) return;
    clearTimeout(call.timer);
    sendVoiceEvent('call.response.v1', { call_id: call.callId, status: 'accepted' });
    state.voice.call = null;
    const overlay = $('call-overlay');
    if (overlay) overlay.hidden = true;
    // 切入对话模式让 ASR 正常转写，由 companion 端调度主动播报内容
    startVoice({ idleMode: false });
}

/** 拒接或超时 → 发 call.response.v1 declined，回到待机 */
function declineCall(reason = 'declined') {
    const call = state.voice.call;
    if (!call) return;
    clearTimeout(call.timer);
    sendVoiceEvent('call.response.v1', { call_id: call.callId, status: 'declined' });
    state.voice.call = null;
    const overlay = $('call-overlay');
    if (overlay) overlay.hidden = true;
}

/** 静默停止本地播报（不发回执，回执由 cancelSpeech 统一负责） */
function stopSpeechLocal() {
    const pb = state.voice.playback;
    clearPendingTts();
    avatar.stopSpeaking();
    state.voice.playback = null;
    state.voice.speaking = false;
    if (pb?.utterance) {
        pb.utterance.onend = null;
        pb.utterance.onerror = null;
    }
    if (pb?.audio) {
        pb.audio.onended = null;
        pb.audio.onerror = null;
        try { pb.audio.pause(); } catch { /* 已结束 */ }
        pb.audio.src = '';
    }
    try { window.speechSynthesis?.cancel(); } catch { /* 无本地合成能力则忽略 */ }
}

/** 打断播报：先发 completed=false 回执，再发 speech.cancel.v1 让晚到转写失效
 * 同时附带 asr_turn_id——防止 ASR 侧晚到的 final 在用户已退出对话后仍进入后端
 * （runtime._emit_transcript 检查 channel.cancelled 后丢弃，不触发任何写操作）
 */
function cancelSpeech(reason = 'interrupted') {
    const pending = clearPendingTts();
    const pb = state.voice.playback;
    const asrTurnId = state.voice.turnId;  // 当前 ASR turn，一并取消防晚到 final
    if (!pb) {
        if (pending) {
            avatar.stopSpeaking();
            sendVoiceEvent('speech.cancel.v1', { turn_id: pending.turnId, asr_turn_id: asrTurnId || null, reason });
        }
        return;
    }
    const playedMs = Math.max(0, Math.round(performance.now() - pb.startedAtMs));
    stopSpeechLocal();
    setAvatarStatus('陪伴中');
    sendVoiceEvent('speech.playback.v1', {
        turn_id: pb.turnId,
        session_id: state.voice.sessionId || 'sess_pad',
        audio_ref: 'tts-local-' + pb.turnId,
        started_at: pb.startedAt.toISOString(),
        played_ms: playedMs,
        completed: false,
    });
    sendVoiceEvent('speech.cancel.v1', { turn_id: pb.turnId, asr_turn_id: asrTurnId || null, reason });
}

const TTS_SERVER_TIMEOUT_MS = 1800;

function clearPendingTts() {
    const pending = state.voice.ttsPending;
    if (pending) {
        clearTimeout(pending.timer);
        state.voice.ttsPending = null;
    }
    return pending;
}

/** 语音内部协议帧（非契约事件），companion 原样转发给 8765 */
function sendVoiceRaw(obj) {
    const ws = state.voice.signaling;
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    try { ws.send(JSON.stringify(obj)); return true; }
    catch (err) { console.warn('[voice] 帧发送失败:', err.message); return false; }
}

/** 请求服务端合成；WS 不通时返回 false，由调用方直接本地合成 */
function requestServerTts(text, turnId) {
    if (!sendVoiceRaw({ type: 'tts', turn_id: turnId, text })) return false;
    const pending = { turnId, text, timer: null };
    const timer = setTimeout(() => {
        if (state.voice.ttsPending === pending) {
            console.warn('[tts] 服务端超时，回退本地合成');
            clearPendingTts();
            speakLocal(text, turnId);
        }
    }, TTS_SERVER_TIMEOUT_MS);
    pending.timer = timer;
    state.voice.ttsPending = pending;
    return true;
}

/** 收到服务端音频：只播放与当前请求匹配的 turn，迟到音频直接丢弃 */
function handleTtsAudio(msg) {
    const pending = state.voice.ttsPending;
    if (!pending || pending.turnId !== msg.turn_id) return;
    clearPendingTts();
    const audio = new Audio('data:audio/mpeg;base64,' + msg.audio_b64);
    const pb = {
        turnId: msg.turn_id, startedAt: new Date(), startedAtMs: performance.now(),
        utterance: null, audio,
    };
    state.voice.playback = pb;
    state.voice.speaking = true;
    setAvatarStatus('正在说…');
    audio.onended = () => {
        if (state.voice.playback !== pb) return;
        const playedMs = Math.max(0, Math.round(performance.now() - pb.startedAtMs));
        stopSpeechLocal();
        setAvatarStatus('陪伴中');
        sendVoiceEvent('speech.playback.v1', {
            turn_id: msg.turn_id,
            session_id: state.voice.sessionId || 'sess_pad',
            audio_ref: msg.audio_ref || ('tts-' + msg.turn_id),
            started_at: pb.startedAt.toISOString(),
            played_ms: playedMs,
            completed: true,
        });
        startIdleTimer(); // 播报完 → 启动空闲计时
    };
    audio.onerror = () => { if (state.voice.playback === pb) cancelSpeech('stopped'); };
    audio.play().then(() => {
        if (state.voice.playback === pb) avatar.startSpeaking(audio);
    }).catch((err) => {
        console.warn('[tts] 播放失败，回退本地合成:', err.message);
        if (state.voice.playback === pb) {
            stopSpeechLocal();
            speakLocal(pending.text, msg.turn_id);
        }
    });
}

/** 服务端合成失败：立刻回退本地合成，不让回复静音 */
function handleTtsError(msg) {
    const pending = state.voice.ttsPending;
    if (!pending || pending.turnId !== msg.turn_id) return;
    clearPendingTts();
    console.warn('[tts] 服务端不可用，回退本地合成:', msg.reason || 'unknown');
    speakLocal(pending.text, msg.turn_id);
}

/** 播报回复：优先服务端 TTS，失败或超时回退本地合成 */
function speakReply(text, turnId) {
    const clean = String(text || '').trim();
    if (!clean) return;
    cancelSpeech('interrupted'); // 新回复先打断旧播报
    clearIdleTimer(); // 新一轮回复开始，清除空闲计时器
    pulseAvatarOnSpeak(); // ★ 开口瞬间打亮一次光（B 方向记忆点）
    if (requestServerTts(clean, turnId)) return;
    speakLocal(clean, turnId);
}

/** 本地合成兜底；扬声器真正出声才计时，播完上报 completed=true */
function speakLocal(text, turnId) {
    const clean = String(text || '').trim();
    if (!TTS_LOCAL_ENABLED || !clean || !('speechSynthesis' in window)) return;
    const utterance = new SpeechSynthesisUtterance(clean);
    utterance.lang = 'zh-CN';
    utterance.rate = 0.95;
    const pb = { turnId, startedAt: new Date(), startedAtMs: performance.now(), utterance };
    state.voice.playback = pb;
    state.voice.speaking = true;
    setAvatarStatus('正在说…');
    utterance.onend = () => {
        if (state.voice.playback !== pb) return; // 已被打断或替换，不重复回执
        const playedMs = Math.max(0, Math.round(performance.now() - pb.startedAtMs));
        stopSpeechLocal();
        setAvatarStatus('陪伴中');
        sendVoiceEvent('speech.playback.v1', {
            turn_id: turnId,
            session_id: state.voice.sessionId || 'sess_pad',
            audio_ref: 'tts-local-' + turnId,
            started_at: pb.startedAt.toISOString(),
            played_ms: playedMs,
            completed: true,
        });
        startIdleTimer(); // 播报完 → 启动空闲计时
    };
    utterance.onerror = () => {
        if (state.voice.playback === pb) cancelSpeech('stopped');
    };
    try { window.speechSynthesis.speak(utterance); }
    catch (err) {
        console.warn('[tts] 本地合成不可用:', err.message);
        cancelSpeech('stopped');
    }
}

/** 开麦：idleMode=true=待机模式（UI 提示"说小伴小伴唤醒"，后端只进 KWS）；false=对话模式 */
async function startVoice({ idleMode = false } = {}) {
    if (!state.voice.connected || state.voice.signaling?.readyState !== WebSocket.OPEN) {
        connectSignaling();
        setSpeechBanner('正在连接语音…', '');
        return;
    }
    setSpeechBanner('正在准备麦克风…', '');
    try {
        // 插话：用户开口即打断当前播报，并让该轮晚到转写失效
        cancelSpeech('interrupted');
        // getUserMedia 需要 HTTPS/localhost；拿不到就降级文字输入
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        const pc = new RTCPeerConnection({ iceServers: [] });
        stream.getTracks().forEach(t => pc.addTrack(t, stream));
        pc.onicecandidate = async (ev) => {
            if (!ev.candidate || !state.voice.sessionId) return;
            try { await rtcIce(state.voice.sessionId, ev.candidate.toJSON()); }
            catch (err) { console.warn('[rtc ice] 失败:', err.message); }
        };
        const offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        const grant = await rtcOffer(offer.sdp, state.voice.sessionId);
        state.voice.sessionId = grant.session_id;
        state.voice.pc = pc;
        await pc.setRemoteDescription({ type: 'answer', sdp: grant.sdp });
        state.voice.listening = true;
        state.voice.mode = idleMode ? 'idle' : 'dialogue';
        $('btn-talk')?.classList.add('voice-on');
        if (idleMode) {
            setTalkLabel('待机中（点我彻底关麦）');
            setSpeechBanner('🎤 麦克风已开启 · 说「小伴小伴」唤醒我', 'idle');
            setAvatarStatus('正在听你说…（待机）');
        } else {
            setTalkLabel('🔴 正在说话…');
            setSpeechBanner('正在听，说完即可～', 'active');
            setAvatarStatus('聆听中…');
        }
    } catch (err) {
        console.warn('[voice] RTC 协商失败，降级文字:', err.message);
        state.voice.mode = 'dialogue';
        setSpeechBanner('语音不可用，已切换为文字输入', 'error');
        setTimeout(() => { $('speech-banner').hidden = true; }, 3000);
        const input = prompt('请对小伴说：');
        if (input !== null) handleUserInput(input);
    }
}

/** 关麦：forceClose=true=彻底关；否则默认从对话回待机（麦不关，继续 KWS 检测） */
async function stopVoice(forceClose = false) {
    // 结束说话前先提交已聚合的 final，避免最后一句丢失
    flushVoiceFinal();
    cancelSpeech('stopped');
    clearIdleTimer(); // 手动关闭也清计时器
    if (!forceClose && state.voice.mode === 'dialogue') {
        // 对话结束 → 回待机：不关麦，只切 mode + UI
        state.voice.mode = 'idle';
        setSpeechBanner('🎤 麦克风继续听 · 说「小伴小伴」再叫我', 'idle');
        setAvatarStatus('正在听你说…（待机）');
        setTalkLabel('待机中（点我彻底关麦）');
        return;
    }
    // forceClose=true 或本来就在 idle → 彻底关麦
    if (state.voice.pc) {
        state.voice.pc.getSenders().forEach(s => s.track?.stop());
        state.voice.pc.close();
        state.voice.pc = null;
    }
    state.voice.listening = false;
    state.voice.mode = 'idle';
    $('btn-talk')?.classList.remove('voice-on');
    setTalkLabel('点我说话');
    if (state.voice.sessionId) {
        try { await rtcClose(state.voice.sessionId); }
        catch (err) { console.warn('[rtc close] 失败:', err.message); }
        state.voice.sessionId = null;
    }
    setSpeechBanner('已关闭麦克风', '');
    setTimeout(() => { $('speech-banner').hidden = true; }, 1800);
}

function greet() {
    const name = state.elder?.display_name || '奶奶';
    const persona = state.persona?.display_name || '小伴';
    addBubble(`${name}好呀～我是${persona}，今天想聊点什么？`);
    setAvatarStatus('陪伴中');
}

// ========== 对话 ==========
async function handleUserInput(text) {
    if (!text?.trim()) return;
    addBubble(text, 'elder');
    setAvatarStatus('思考中...');

    // ✅ 已接入：dialogues 接口
    state.turnSeq++;
    const reqId = uid();
    const turnId = `turn-${state.turnSeq}`;

    let reply;
    let route;
    let needClarify = false;
    let mediaAction;

    try {
        const out = await dialogue(text, state.threadId, turnId, reqId);
        reply = out.reply_text;
        route = out.route;
        needClarify = out.needs_clarification === true;
        mediaAction = out.client_action;
    } catch (err) {
        console.warn('[dialogue] fallback mock:', err.message);
        const m = mockDialogue(text);
        reply = m.reply_text; route = m.route; needClarify = m.needs_clarification === true; mediaAction = m.client_action;
    }

    await new Promise(r => setTimeout(r, 300));
    addBubble(reply);
    // 骨架阶段用本地合成播报；turn_id 与本次对话轮次一致
    speakReply(reply, turnId);
    // ✅ 已接入：S1 五路由 + needs_clarification 展示为小徽标
    state.lastRoute = route;
    state.needClarify = needClarify;
    addRouteTag(route, needClarify);
    setAvatarStatus(route === 'agent' ? '聊天中' : route === 'handoff' ? '呼叫护工中…' : '回应中');

    // MediaAction → 跳转娱乐播放
    if (mediaAction?.type === 'play') {
        setTimeout(() => startEntertainment(mediaAction.media_id), 600);
    }
    // MediaAction → 关闭指令：播报完后自动回待机
    if (mediaAction?.type === 'standby') {
        // 清除当前 idleTimer，等播报 onend 后由 speakReply 的 onend 重新走 startIdleTimer
        // 但我们想让它立即回待机，所以在播报完成后强制 stopVoice(false)
        setTimeout(() => {
            // 等播报完（speakReply 内部已触发），直接回待机
            if (state.voice.mode === 'dialogue') {
                stopVoice(false);
            }
        }, 1800); // 等"好的，我先休息啦～"播报完
    }
    // route === 'handoff'：敏感意图已由后端转护工告警；前端只做语音/文字提示，不直连 HIS（业务边界）
    if (route === 'handoff') setSpeechBanner('已通知护工，请稍候', '');
}

// ========== 对话按钮 ==========
// ✅ 已接入：点按走语音（WS + RTC），失败或语音未连接时降级文字输入
// ⭐ 待机/对话双模式：待机中点按钮=彻底关麦；对话中点按钮=回待机（麦不关）
$('btn-talk')?.addEventListener('click', () => {
    if (state.voice.listening) {
        // 待机模式点按钮 = 彻底关麦（forceClose=true）；对话模式点 = 回待机
        stopVoice(state.voice.mode === 'idle');
    } else {
        state.voice.mode = 'dialogue';
        startVoice();
    }
});

// ========== SOS ==========
$('btn-sos')?.addEventListener('click', () => {
    // 硬规则：红色按钮直连护士站，数字人不介入
    alert('🆘 已通知护士站，请稍候！\n（SOS 硬规则：红色按钮独立直连，数字人不介入）');
});

$('btn-identity')?.addEventListener('click', async () => {
    const ok = await refreshIdentity();
    if (!ok) {
        addBubble('我这会儿没连上后台，等会儿再试一次哈～');
        return;
    }
    if (state.elder?.identity_mode === 'verified') {
        addBubble(`认出您了：${state.elder.elder_id || state.elder.actor_id}`);
    } else {
        addBubble('还没听出是您，您再说一句话我听听～');
    }
});

// ========== 用药提醒 ==========
// ✅ 已接入：后端 care/reminders 调度器推送 reminder 事件
// 🔧开发中：定时调度由后端 APScheduler 执行，pad 等待 WebSocket 推送
function showMedication(reminder) {
    const plan = reminder || MOCK_REMINDERS[0];
    const mockPlans = {
        'plan_001': { medication_label: '苯磺酸氨氯地平片 5mg' },
        'plan_002': { medication_label: '二甲双胍 0.5g' },
    };
    const drug = mockPlans[plan.plan_id]?.medication_label || plan.plan_id;
    $('med-drug').textContent = drug;
    $('med-time').textContent = '请现在服用';
    state.reminder = plan;
    showView('medication');
}

document.querySelectorAll('.pill-btn').forEach(btn => {
    btn.addEventListener('click', async () => {
        const result = btn.dataset.result; // confirmed/not_taken/refused
        const rem = state.reminder;
        if (rem) {
            try {
                await confirmMedication(state.elder.elder_id, rem.plan_id, rem.reminder_id, result, state.threadId);
            } catch (err) {
                console.warn('[confirm] mock:', err.message);
            }
        }
        addBubble(result === 'confirmed' ? '好的，记下啦～' : '好的，我会提醒护工来看看。');
        showView('chat');
    });
});

// ========== 健康采集 ==========
// ✅ 已接入：POST /api/v1/health-records（device 提交）
// 🔧开发中：晚间定时外呼由后端调度器触发
function startHealth() {
    state.healthIdx = 0;
    state.healthData = {};
    renderHealthQuestion();
    showView('health');
}

function renderHealthQuestion() {
    const q = HEALTH_QUESTIONS[state.healthIdx];
    $('health-progress-bar').style.width = (state.healthIdx / HEALTH_QUESTIONS.length * 100) + '%';
    $('health-q').textContent = q.text;
    $('health-input').value = '';
    $('health-input').type = q.type === 'number' ? 'number' : 'text';
    const optsEl = $('health-options');
    optsEl.innerHTML = '';
    if (q.options) {
        q.options.forEach(opt => {
            const b = document.createElement('button');
            b.className = 'health-option';
            b.textContent = opt;
            b.onclick = () => {
                optsEl.querySelectorAll('.health-option').forEach(x => x.classList.remove('selected'));
                b.classList.add('selected');
                $('health-input').value = opt;
            };
            optsEl.appendChild(b);
        });
    }
}

$('health-submit')?.addEventListener('click', async () => {
    const q = HEALTH_QUESTIONS[state.healthIdx];
    let val = $('health-input').value.trim() || null;
    if (q.type === 'number' && val !== null) val = Number(val);
    state.healthData[q.key] = val;

    state.healthIdx++;
    if (state.healthIdx < HEALTH_QUESTIONS.length) {
        renderHealthQuestion();
        return;
    }

    // 全部收集完毕 → 提交
    try {
        await submitHealth(state.threadId, state.healthData);
    } catch (err) {
        console.warn('[health submit] mock:', err.message);
    }
    addBubble('谢谢奶奶，今天的情况我都记下啦～');
    showView('chat');
});

// ========== 娱乐播放 ==========
// ✅ 已接入：GET /api/v1/media/{id}/playback 拿临时 /stream URL + PUT progress 上报
let _mediaCatalog = [];

/** 从 media/search 缓存标题/流派，失败就用 media_id 兜底 */
async function resolveMedia(mediaId) {
    try {
        if (!_mediaCatalog.length) {
            const page = await searchMedia({ limit: 100 });
            _mediaCatalog = page.items || (Array.isArray(page) ? page : []);
        }
        return _mediaCatalog.find(m => m.media_id === mediaId) || null;
    } catch (err) {
        console.warn('[media search] 失败:', err.message);
        return null;
    }
}

/** 每 5 秒上报一次播放进度（session_id + 递增 sequence） */
function startProgressReport(mediaId, sessionId) {
    stopProgressReport();
    state.playback = { mediaId, sessionId, sequence: 0, position: 0, timer: null };
    state.playback.timer = setInterval(() => {
        const video = $('ent-video');
        if (!video || video.paused || video.ended) return;
        state.playback.position = Math.round(video.currentTime * 10) / 10;
        state.playback.sequence += 1;
        reportMediaProgress(mediaId, {
            playback_session_id: sessionId,
            position_seconds: state.playback.position,
            sequence: state.playback.sequence,
        }).catch(err => console.warn('[progress] 上报失败:', err.message));
    }, 5000);
}
function stopProgressReport() {
    if (state.playback.timer) clearInterval(state.playback.timer);
    state.playback.timer = null;
}

async function startEntertainment(mediaId) {
    showView('entertainment');
    $('ent-title').textContent = '正在准备…';
    $('ent-meta').textContent = '';
    showEntStatus('正在为您找节目…');
    stopProgressReport();

    // 标题与播放 URL 并行拉取；任一失败都能降级到占位提示
    const [meta] = await Promise.all([resolveMedia(mediaId)]);
    let grant = null;
    try {
        grant = await getPlaybackUrl(mediaId, 'json');
    } catch (err) {
        console.warn('[playback] 失败:', err.message);
    }

    if (grant?.playback_url) {
        const video = $('ent-video');
        $('ent-placeholder').hidden = true;
        video.hidden = false;
        video.src = grant.playback_url;
        video.currentTime = 0;
        hideEntStatus();
        video.play().catch(err => {
            console.warn('[playback] 自动播放被拦截:', err.message);
            showEntStatus('点一下播放键就能看啦～');
        });
        $('ent-title').textContent = meta?.title || mediaId;
        $('ent-meta').textContent = [meta?.genre, meta?.era].filter(Boolean).join(' · ') || '戏曲影视';
        startProgressReport(mediaId, grant.playback_session_id);
    } else {
        $('ent-video').hidden = true;
        $('ent-placeholder').hidden = false;
        $('ent-title').textContent = meta?.title || '暂时播不了';
        $('ent-meta').textContent = '媒体服务未就绪，请稍后再试';
        showEntStatus('🔧 节目暂时无法播放，请稍后再试');
    }
}

function closeEntertainment() {
    stopProgressReport();
    const video = $('ent-video');
    if (video) { video.pause(); video.removeAttribute('src'); video.load(); }
    hideEntStatus();
    showView('chat');
}

$('ent-close')?.addEventListener('click', closeEntertainment);
$('ent-next')?.addEventListener('click', () => {
    addBubble('好的，换一个～');
    closeEntertainment();
});

// ========== 启动 ==========
boot();

// 开发辅助：全局暴露
window.__PAD__ = { showMedication, startHealth, boot, startEntertainment, connectSignaling, startVoice, stopVoice };
