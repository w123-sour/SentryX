/**
 * 平板语音引擎 —— WS 信令 + WebRTC 上行 + 服务端 TTS（本地合成兜底）
 *
 * 契约对齐（contracts/events.json）：
 * - 收：speech.transcript.v1 {turn_id, kind: partial|final, text}
 *       call.requested.v1 {call_id, device_id, purpose, reference_id, expires_at}
 *       call.delivery.v1（记录用）
 * - 发：speech.playback.v1 {turn_id, session_id, audio_ref, started_at, played_ms, completed}
 *       speech.cancel.v1 {turn_id, reason: interrupted|stopped|timeout}
 *       call.response.v1 {call_id, status: accepted|declined}
 * - 内部帧（非契约，companion 透传 8765）：{type:'tts'} 请求合成；
 *   收 {type:'tts_audio'|'tts_error'|'wake'}。
 *
 * 业务只消费 final 转写；partial 仅用于字幕反馈。
 */
import { openSignaling, rtcOffer, rtcIce, rtcClose } from './api.js';

const FINAL_MERGE_MS = 700;      // 慢说被 VAD 切开时的合并窗口
// 云端 TTS（edge-tts）整段合成实测约 2.5s+，1.8s 会永远超时回退本地合成（本地无口型）
const TTS_SERVER_TIMEOUT_MS = 7000;
// 播放期间只认唤醒词打断（2026-12-15 裁决）：新回复排队等播完，上限 3 条丢最旧
const REPLY_QUEUE_MAX = 3;
// 半双工静默期（2026-12-15 二次裁决）：回复期间除唤醒词/转待机词外，
// 其余声音不转写、不上屏、不送后端、不排队。词表与 dialogue/rules.py STANDBY_KEYWORDS 同步。
const STANDBY_WORDS = ['关闭', '退出', '别说话', '别说了', '休息吧', '回去', '安静点', '停止', '等一下', '先不说', '待会再说'];
const RECONNECT_MAX_MS = 300000; // 重连间隔上限：5 分钟一次，一直重试，不放弃
const RECONNECT_NOTICE_AFTER = 4; // 连续失败这么多次后改用「后台重试中」的提示

export function createVoice({ avatar, callbacks, idleTimeoutSec = 10 }) {
    const cb = callbacks;
    const st = {
        ws: null, pc: null, sessionId: null,
        connected: false, listening: false, mode: 'idle',
        turnId: null, partialText: '', pendingFinal: '', finalTimer: null,
        speaking: false, playback: null, ttsPending: null, idleTimer: null,
        replyQueue: [], playbackPriority: null, gateTurns: new Set(),
        reconnectAttempts: 0, closedByUser: false, reconnectTimer: null,
    };

    /** 本地释放麦克风与音频连接（不等待服务端），重连或断线时调用，避免麦克风一直占着 */
    function releaseRtc() {
        if (st.pc) {
            try {
                st.pc.getSenders().forEach(s => s.track?.stop());
                st.pc.close();
            } catch { /* 已关闭 */ }
            st.pc = null;
        }
        st.listening = false;
        st.sessionId = null;
    }

    // ---------- 事件信封 ----------
    function sendEvent(eventType, payload, traceId) {
        if (st.ws?.readyState !== WebSocket.OPEN) return false;
        try {
            const tid = traceId || ('trace-' + crypto.randomUUID().replace(/-/g, '').slice(0, 32));
            st.ws.send(JSON.stringify({
                event_id: 'evt-' + crypto.randomUUID().replace(/-/g, '').slice(0, 32),
                event_type: eventType, version: 1,
                occurred_at: new Date().toISOString(),
                trace_id: tid,
                payload,
            }));
            return true;
        } catch { return false; }
    }
    function sendRaw(obj) {
        if (st.ws?.readyState !== WebSocket.OPEN) return false;
        try { st.ws.send(JSON.stringify(obj)); return true; } catch { return false; }
    }

    // ---------- WS ----------
    function connect(deviceId) {
        st.closedByUser = false;
        if (st.reconnectTimer) { clearTimeout(st.reconnectTimer); st.reconnectTimer = null; }
        if (st.ws && (st.ws.readyState === WebSocket.OPEN || st.ws.readyState === WebSocket.CONNECTING)) {
            return; // 已经连着或正在连，不重复开
        }
        try {
            const ws = openSignaling(deviceId);
            st.ws = ws;
            ws.onopen = () => {
                if (st.ws !== ws) return; // 已被更新的连接取代
                st.connected = true;
                st.reconnectAttempts = 0;
                cb.onStatus('语音已连接 · 说「小伴小伴」叫我', 'idle');
                // 连上后自动开麦待机（后端 awake=False 时音频只进唤醒检测）
                if (!st.listening) startVoice({ idleMode: true });
            };
            ws.onmessage = ev => {
                let msg;
                try { msg = JSON.parse(ev.data); } catch { return; }
                if (msg.event_type === 'speech.transcript.v1') handleTranscript(msg.payload || {});
                else if (msg.event_type === 'call.requested.v1') cb.onCall?.({ ...(msg.payload || {}), __traceId: msg.trace_id });
                else if (msg.event_type === 'call.delivery.v1') { /* 投递回执：调度侧消费 */ }
                else if (msg.type === 'wake') { if (msg.standby) handleStandbyVoice(); else handleWake(msg); }
                else if (msg.type === 'tts_audio') handleTtsAudio(msg);
                else if (msg.type === 'tts_error') handleTtsError(msg);
                cb.onRawMessage?.(msg);
            };
            // UX-07（PRD §UX）：ASR/TTS 不可用统一文案，文字入口始终保留
            ws.onerror = () => { if (st.ws === ws) cb.onStatus('语音暂时不可用，请看屏幕上的文字。', 'error'); };
            ws.onclose = (ev) => {
                if (st.ws !== ws) return;
                st.connected = false;
                cb.onListeningChange(false, st.mode);
                stopSpeechLocal();
                flushFinal();
                // 先把旧麦克风彻底放开，重连成功后再重新开麦
                releaseRtc();
                clearIdleTimer();
                if (st.closedByUser) return;
                // 4001 = 被同设备新连接顶替（服务端专用码）：自动重连会把对方顶掉、
                // 形成互顶乒乓，这里停止自动重连，等长者手动点「说话」再连
                if (ev.code === 4001) {
                    st.closedByUser = true;
                    cb.onStatus('这台平板的语音已在别处连接，小伴先停在这里；需要时点「说话」重新连接', 'error');
                    return;
                }
                // 一直自动重连：间隔 2 秒、4 秒、8 秒……最长 5 分钟一次。长者不必自己点「说话」
                const delay = Math.min(RECONNECT_MAX_MS, 2000 * 2 ** st.reconnectAttempts);
                st.reconnectAttempts += 1;
                if (st.reconnectAttempts > RECONNECT_NOTICE_AFTER) {
                    cb.onStatus('语音还没连上，小伴在后台一直试着，您也可以点下面的字打字告诉我', 'error');
                } else {
                    cb.onStatus(`语音断开了，${Math.max(1, Math.round(delay / 1000))} 秒后自动重连…`, 'error');
                }
                if (st.reconnectTimer) clearTimeout(st.reconnectTimer);
                st.reconnectTimer = setTimeout(() => {
                    st.reconnectTimer = null;
                    if (!st.connected && !st.closedByUser) connect(deviceId);
                }, delay);
            };
        } catch {
            cb.onStatus('语音暂时不可用，请看屏幕上的文字。', 'error');
        }
    }

    // ---------- 转写 ----------
    /** 回复进行中（含等合成音频）＝半双工静默期 */
    function replyActive() { return !!(st.playback || st.ttsPending); }

    function handleTranscript(p) {
        const kind = p.kind;
        const text = String(p.text || '').trim();
        if (st.mode === 'idle') {
            // 待机时后端只应发 wake 帧；防御一层：final 里出现唤醒词也当唤醒，
            // 避免后端 awake 状态漂移时「小伴小伴」被当普通发言丢掉
            if (kind === 'final' && text.includes('小伴小伴')) handleWake({ keyword: '小伴小伴' });
            return;
        }
        const turnId = p.turn_id || null;
        if (replyActive()) {
            // 静默期：只认唤醒词与转待机词；其余 partial/final 一律丢弃，
            // 不上屏、不送后端、不排队（服务端同期也闸掉，这里是双保险）
            if (kind === 'final' && text) {
                if (text.includes('小伴小伴')) { handleWake({ keyword: '小伴小伴' }); return; }
                const standby = STANDBY_WORDS.find(w => text.includes(w));
                if (standby) { handleStandbyVoice(); return; }
                if (turnId) st.gateTurns.add(turnId);
            }
            return;
        }
        if (st.gateTurns.size) {
            // 静默期残留尾巴（晚到 final/partial）作废；见到新 turn 才恢复普通收音
            if (turnId && st.gateTurns.has(turnId)) return;
            st.gateTurns.clear();
        }
        if (turnId !== st.turnId) {
            if (st.pendingFinal) flushFinal();
            st.turnId = turnId;
            st.partialText = '';
            st.inputContext = cb.inputContext?.();
        }
        if (kind === 'partial') {
            if (text) st.partialText = text.startsWith(st.partialText) ? text : st.partialText + text;
            cb.onPartial?.(st.partialText);
            return;
        }
        if (kind === 'final' && turnId && text) {
            clearIdleTimer();
            queueFinal(turnId, text);
        }
    }
    function queueFinal(turnId, text) {
        const clean = String(text || '').trim();
        if (!clean) return;
        st.pendingFinal = st.pendingFinal ? `${st.pendingFinal}，${clean}` : clean;
        st.turnId = turnId || st.turnId;
        st.partialText = '';
        if (st.finalTimer) clearTimeout(st.finalTimer);
        st.finalTimer = setTimeout(flushFinal, FINAL_MERGE_MS);
        cb.onStatus('正在整理这句话…', 'active');
    }
    function flushFinal() {
        if (st.finalTimer) { clearTimeout(st.finalTimer); st.finalTimer = null; }
        const text = st.pendingFinal.trim();
        const turnId = st.turnId;
        st.pendingFinal = '';
        st.partialText = '';
        if (text) cb.onUserText(text, turnId, st.inputContext);
    }

    // ---------- 唤醒 ----------
    function handleWake(msg) {
        clearIdleTimer();
        avatar?.unlock?.(); // 纯语音交互没有指针手势，唤醒时争取解锁口型音频上下文
        cancelSpeech('interrupted'); // 唤醒是唯一允许播放期间打断的语音入口（含等音频中）
        st.gateTurns.clear();
        sendRaw({ type: 'reply_gate', on: false, resume: true }); // 服务端静默期解除（KWS 命中时已解除，这里幂等兜底）
        st.mode = 'dialogue';
        cb.onWake?.(msg?.keyword || '小伴小伴');
        cb.onStatus('我在听，您请说', 'active');
        cb.onListeningChange(st.listening, st.mode);
        if (!st.listening) startVoice();
    }

    /** 静默期听到转待机词：停播报、回待机（只等唤醒词） */
    function handleStandbyVoice() {
        st.gateTurns.clear();
        cancelSpeech('stopped');
        void stopVoice(false);
        cb.onStatus('好的，小伴先安静下来 · 说「小伴小伴」再叫我', 'idle');
    }

    // ---------- RTC 上行 ----------
    async function startVoice({ idleMode = false } = {}) {
        if (!st.connected || st.ws?.readyState !== WebSocket.OPEN) {
            cb.onStatus('正在连接语音…', '');
            return false;
        }
        cb.onStatus('正在准备麦克风…', '');
        try {
            cancelSpeech('interrupted');
            sendRaw({ type: 'reply_gate', on: false, resume: !idleMode });
            releaseRtc(); // 之前若有残留的麦克风连接，先放开
            const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            const pc = new RTCPeerConnection({ iceServers: [] });
            stream.getTracks().forEach(t => pc.addTrack(t, stream));
            pc.onicecandidate = async ev => {
                if (!ev.candidate || !st.sessionId) return;
                try { await rtcIce(st.sessionId, ev.candidate.toJSON()); } catch { /* 单候选失败不致命 */ }
            };
            const offer = await pc.createOffer();
            await pc.setLocalDescription(offer);
            const grant = await rtcOffer(offer.sdp, st.sessionId);
            st.sessionId = grant.session_id;
            st.pc = pc;
            await pc.setRemoteDescription({ type: 'answer', sdp: grant.sdp });
            st.listening = true;
            st.mode = idleMode ? 'idle' : 'dialogue';
            cb.onListeningChange(true, st.mode);
            cb.onStatus(idleMode ? '🎤 我在旁边听着 · 说「小伴小伴」叫我' : '正在听，说完就好～', idleMode ? 'idle' : 'active');
            return true;
        } catch (err) {
            st.mode = 'dialogue';
            cb.onListeningChange(false, st.mode);
            cb.onMicError?.(err);
            return false;
        }
    }

    async function stopVoice(forceClose = false) {
        flushFinal();
        cancelSpeech('stopped');
        clearIdleTimer();
        if (!forceClose && st.mode === 'dialogue') {
            st.mode = 'idle';
            sendRaw({ type: 'reply_gate', on: false, resume: false });
            cb.onListeningChange(st.listening, st.mode);
            cb.onStatus('🎤 我继续听着 · 说「小伴小伴」再叫我', 'idle');
            return;
        }
        if (st.pc) {
            st.pc.getSenders().forEach(s => s.track?.stop());
            st.pc.close();
            st.pc = null;
        }
        st.listening = false;
        st.mode = 'idle';
        sendRaw({ type: 'reply_gate', on: false, resume: false });
        cb.onListeningChange(false, st.mode);
        if (st.sessionId) {
            try { await rtcClose(st.sessionId); } catch { /* 服务端可能已关闭 */ }
            st.sessionId = null;
        }
        cb.onStatus('麦克风已关闭', '');
    }

    // ---------- 播报 ----------
    function stopSpeechLocal() {
        const pb = st.playback;
        clearPendingTts();
        avatar?.stopSpeaking();
        st.playback = null;
        st.speaking = false;
        st.playbackPriority = null;
        cb.onSpeakState?.(false);
        if (pb?.utterance) { pb.utterance.onend = null; pb.utterance.onerror = null; }
        if (pb?.audio) {
            pb.audio.onended = null; pb.audio.onerror = null;
            try { pb.audio.pause(); } catch { /* 已结束 */ }
            pb.audio.src = '';
        }
        try { window.speechSynthesis?.cancel(); } catch { /* 无本地合成 */ }
    }

    function cancelSpeech(reason = 'interrupted') {
        st.replyQueue.length = 0; // 打断即作废排队回复，避免播陈旧答案
        const pending = clearPendingTts();
        const pb = st.playback;
        // 当前 ASR turn 一并取消：防止用户已退出对话后，晚到的 final 仍进后端触发写操作
        const asrTurnId = st.turnId;
        if (!pb) {
            if (pending) {
                avatar?.stopSpeaking();
                sendEvent('speech.cancel.v1', { turn_id: pending.turnId, asr_turn_id: asrTurnId || null, reason });
            }
            return;
        }
        const playedMs = Math.max(0, Math.round(performance.now() - pb.startedAtMs));
        stopSpeechLocal();
        sendEvent('speech.playback.v1', {
            turn_id: pb.turnId,
            session_id: st.sessionId || 'sess_pad',
            audio_ref: pb.audioRef,
            started_at: pb.startedAt.toISOString(),
            played_ms: playedMs, completed: false,
        });
        sendEvent('speech.cancel.v1', { turn_id: pb.turnId, asr_turn_id: asrTurnId || null, reason });
    }

    function clearPendingTts() {
        const p = st.ttsPending;
        if (p) { clearTimeout(p.timer); st.ttsPending = null; }
        return p;
    }

    function speakReply(text, turnId, opts = {}) {
        const clean = String(text || '').trim();
        if (!clean) return;
        const priority = opts.priority === 'proactive' ? 'proactive' : 'normal';
        // 播放中或等音频中：普通回复排队等播完；系统主动播报（用药/来电）抢占插队
        if (replyActive()) {
            if (priority === 'proactive' && st.playbackPriority !== 'proactive') {
                cancelSpeech('interrupted'); // 打断当前普通回复，未播部分由后端按回执截断记忆
                startReply(clean, turnId, priority);
                return;
            }
            if (priority === 'proactive') {
                st.replyQueue.unshift({ text: clean, turnId, priority }); // 主动播报排最前
                return;
            }
            if (st.replyQueue.length >= REPLY_QUEUE_MAX) st.replyQueue.shift();
            st.replyQueue.push({ text: clean, turnId, priority });
            return;
        }
        startReply(clean, turnId, priority);
    }

    function startReply(clean, turnId, priority = 'normal') {
        clearIdleTimer();
        st.playbackPriority = priority;
        sendRaw({ type: 'reply_gate', on: true, turn_id: turnId }); // 静默期开始（含等音频阶段）
        cb.onSpeakState?.(true);
        if (sendRaw({ type: 'tts', turn_id: turnId, text: clean })) {
            const pending = { turnId, text: clean, timer: null };
            pending.timer = setTimeout(() => {
                if (st.ttsPending === pending) {
                    clearPendingTts();
                    speakLocal(clean, turnId);
                }
            }, TTS_SERVER_TIMEOUT_MS);
            st.ttsPending = pending;
        } else {
            speakLocal(clean, turnId);
        }
    }

    function handleTtsAudio(msg) {
        const pending = st.ttsPending;
        if (!pending || pending.turnId !== msg.turn_id) return; // 迟到音频丢弃
        clearPendingTts();
        const audio = new Audio('data:audio/mpeg;base64,' + msg.audio_b64);
        const pb = {
            turnId: msg.turn_id, startedAt: new Date(), startedAtMs: performance.now(),
            audio, audioRef: msg.audio_ref || ('tts-' + msg.turn_id),
        };
        st.playback = pb;
        st.speaking = true;
        audio.onended = () => {
            if (st.playback !== pb) return;
            finishPlayback(pb, true);
        };
        audio.onerror = () => { if (st.playback === pb) cancelSpeech('stopped'); };
        audio.play().then(() => {
            if (st.playback === pb) avatar?.startSpeaking(audio);
        }).catch(() => {
            if (st.playback === pb) {
                stopSpeechLocal();
                speakLocal(pending.text, msg.turn_id);
            }
        });
    }

    function handleTtsError(msg) {
        const pending = st.ttsPending;
        if (!pending || pending.turnId !== msg.turn_id) return;
        clearPendingTts();
        speakLocal(pending.text, msg.turn_id);
    }

    function speakLocal(text, turnId) {
        if (!('speechSynthesis' in window)) { cb.onSpeakState?.(false); return; }
        const utterance = new SpeechSynthesisUtterance(text);
        utterance.lang = 'zh-CN';
        utterance.rate = 0.95;
        const pb = {
            turnId, startedAt: new Date(), startedAtMs: performance.now(),
            utterance, audioRef: 'tts-local-' + turnId,
        };
        st.playback = pb;
        st.speaking = true;
        utterance.onend = () => { if (st.playback === pb) finishPlayback(pb, true); };
        utterance.onerror = () => { if (st.playback === pb) cancelSpeech('stopped'); };
        try {
            window.speechSynthesis.speak(utterance);
            avatar?.startPseudo?.(); // 本地合成进不了分析器，用节奏口型兜底
        } catch { cancelSpeech('stopped'); }
    }

    function finishPlayback(pb, completed) {
        const playedMs = Math.max(0, Math.round(performance.now() - pb.startedAtMs));
        stopSpeechLocal();
        sendEvent('speech.playback.v1', {
            turn_id: pb.turnId,
            session_id: st.sessionId || 'sess_pad',
            audio_ref: pb.audioRef,
            started_at: pb.startedAt.toISOString(),
            played_ms: playedMs, completed,
        });
        // 播完再答排队期间的新话语，保证每句回复完整播完
        sendRaw({ type: 'reply_gate', on: false, resume: st.mode === 'dialogue' });
        const next = st.replyQueue.shift();
        if (next) {
            startReply(next.text, next.turnId, next.priority || 'normal');
            return;
        }
        startIdleTimer();
    }

    // ---------- 空闲回待机 ----------
    function startIdleTimer() {
        clearIdleTimer();
        if (st.mode !== 'dialogue' || idleTimeoutSec <= 0) return;
        st.idleTimer = setTimeout(() => {
            st.idleTimer = null;
            if (st.mode === 'dialogue' && !st.speaking) stopVoice(false);
        }, idleTimeoutSec * 1000);
    }
    function clearIdleTimer() {
        if (st.idleTimer) { clearTimeout(st.idleTimer); st.idleTimer = null; }
    }

    return {
        connect,
        startVoice,
        stopVoice,
        speakReply,
        cancelSpeech,
        sendEvent,
        clearIdleTimer,
        startIdleTimer,
        get state() { return st; },
        get connected() { return st.connected; },
        get listening() { return st.listening; },
        get mode() { return st.mode; },
        set mode(v) { st.mode = v; },
    };
}
