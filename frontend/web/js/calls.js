/**
 * 护工真人通话：来电 WS 监听 + 响铃 + 接听（WebRTC）/ 拒接 / 挂断。
 *
 * 与长者端对称：SDP 走 /rtc/bridge/*，音频走 WebRTC 直连同套 8765 桥接房间。
 * 接听/拒接回执走 POST /api/v1/calls/{call_id}/finish（staff 角色）。
 * 本模块只处理 staff 角色；登录态由 app.js 的 state 提供。
 */
import { getToken, newIdempotencyKey } from './api.js';
import { el } from './ui.js';

let ws = null;
let active = null; // { callId, roomId, elderId, pc, stream }
let pending = null; // 响铃中的 { callId, roomId }：拒接时还没 active，用它收尾
let onRing = null;

function closeBridge(roomId) {
    if (!roomId) return;
    import('./api.js').then(({ request }) => {
        request(`/rtc/bridge/${encodeURIComponent(roomId)}`, { method: 'DELETE' }).catch(() => {});
    });
}

// 统一收尾：status/reason 落档 + 关 8765 房间 + 停音轨 + 移除 UI。
// call 可来自 active（通话中挂断）或 pending（响铃阶段拒接），两者都不为 null 才做事。
function closeActive(status, reason) {
    const call = active || pending;
    active = null;
    pending = null;
    if (!call) return;
    try {
        call.stream?.getTracks().forEach(t => t.stop());
        call.pc?.getSenders().forEach(s => s.track?.stop());
        call.pc?.close();
        // 远端音轨的 <audio> 也要停，否则挂断后还在外放
        const audio = document.getElementById('call-remote-audio');
        if (audio) { audio.pause(); audio.srcObject = null; audio.remove(); }
    } catch { /* 已关闭 */ }
    // 关键：通知 8765 销毁桥接房间，释放本身份占用，否则第二通会被"同一身份在两房间"拒绝
    closeBridge(call.roomId);
    const body = { call_id: call.callId, status, end_reason: reason };
    // request 会按端点自动带幂等键；这里显式给一个，保证重试不重复落档
    import('./api.js').then(({ request }) => {
        request(`/api/v1/calls/${encodeURIComponent(call.callId)}/finish`, {
            method: 'POST',
            body,
            idempotencyKey: newIdempotencyKey('call-finish'),
        }).catch(() => {});
    });
    removeRing();
}

// 对端（长者）挂断：8765 房间销毁会断本地 pc，这里收到后自动收尾并给出提示。
function onPeerHangup() {
    if (!active) return; // 本端已主动挂断，忽略
    closeActive('ended', 'hangup_elder');
    showPeerEnded('长者已挂断通话');
}

// 服务端主动推 call.ended.v1（长者挂断 / 取消呼叫时 care 域统一推两端）。
// 比等浏览器 pc 状态变化可靠得多：实测对端断开要十几秒才感知，期间护工端
// 一直停在"通话中"，看起来就是"长者挂了但没人告诉我"。
function onServerCallEnded(payload) {
    const call = active || pending;
    if (!call || call.callId !== payload?.call_id) return;
    const wasActive = !!active;
    const reason = payload?.end_reason === 'hangup_staff' ? 'hangup_staff' : 'hangup_elder';
    closeActive('ended', reason);
    showPeerEnded(wasActive ? '长者已挂断通话' : '长者已取消呼叫');
}

function showPeerEnded(message) {
    removeRing();
    const box = el('div', { id: 'incoming-call', class: 'incoming-call' },
        el('div', { class: 'incoming-call-card' },
            el('div', { class: 'incoming-call-title' }, '通话已结束'),
            el('div', { class: 'incoming-call-sub' }, message),
        ),
    );
    document.body.append(box);
    setTimeout(removeRing, 5000);
}

function removeRing() {
    document.getElementById('incoming-call')?.remove();
}

function renderRing(payload) {
    removeRing();
    const box = el('div', { id: 'incoming-call', class: 'incoming-call' },
        el('div', { class: 'incoming-call-card' },
            el('div', { class: 'incoming-call-title' }, '紧急通话'),
            el('div', { class: 'incoming-call-sub' },
                '长者请求通话',
                payload.caller_id ? ` · ${payload.caller_id}` : '',
            ),
            el('div', { class: 'incoming-call-actions' },
                el('button', { class: 'btn btn-primary', id: 'call-answer' }, '接听'),
                el('button', { class: 'btn', id: 'call-decline' }, '拒接'),
            ),
        ),
    );
    document.body.append(box);
    // 响铃时还没有 active（pc 未建），先把 callId/roomId 记到 pending，
    // 拒接才能走 closeActive 提交 declined 回执并关房间——否则点了没反应。
    pending = { callId: payload.call_id, roomId: payload.room_id };
    box.querySelector('#call-decline').onclick = () => {
        closeActive('declined', 'user_declined');
    };
    box.querySelector('#call-answer').onclick = () => answer(payload);
    onRing?.();
}

async function answer(payload) {
    const callId = payload.call_id;
    const roomId = payload.room_id;
    try {
        const stream = await navigator.mediaDevices.getUserMedia({
            audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
        });
        const pc = new RTCPeerConnection({ iceServers: [] });
        stream.getTracks().forEach(t => pc.addTrack(t, stream));
        const { request } = await import('./api.js');
        // 候选排队后再发：offer 在途时 companion 还没建好 8765 通道，提前发的会被 404 丢弃
        // （首批候选丢了 ICE 就永远配不上对端，表现为"接通了但没声音"）。
        const queuedIce = [];
        let iceReady = false;
        const sendIce = candidate => request('/rtc/bridge/ice', {
            method: 'POST',
            body: { room_id: roomId, candidate },
        }).catch(() => {});
        pc.onicecandidate = ev => {
            if (!ev.candidate) return;
            // 浏览器 toJSON() 带 usernameFragment，后端 Candidate extra=forbid，先剔掉
            const { usernameFragment, ...clean } = ev.candidate.toJSON();
            if (iceReady) sendIce(clean); else queuedIce.push(clean);
        };
        // 接对端（长者）音轨并外放：streams[0] 可能为空，用 ev.track 兜底组流。
        pc.ontrack = ev => {
            const remote = ev.streams?.[0] || new MediaStream([ev.track]);
            let audio = document.getElementById('call-remote-audio');
            if (!audio) {
                audio = document.createElement('audio');
                audio.id = 'call-remote-audio';
                audio.autoplay = true;
                document.body.appendChild(audio);
            }
            audio.srcObject = remote;
            audio.play().catch(() => {});
        };
        active = { callId, roomId, elderId: payload.caller_id, pc, stream };
        pending = null; // 已接听：pending 的职责转给 active
        // 对端挂断 / 房间被销毁 → 连接断开，自动收尾提示（否则 UI 永远停在"通话中"）
        pc.onconnectionstatechange = () => {
            if (pc.connectionState === 'disconnected' || pc.connectionState === 'failed') {
                onPeerHangup();
            }
        };
        const offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        const ans = await request('/rtc/bridge/offer', {
            method: 'POST',
            body: { sdp: pc.localDescription.sdp, room_id: roomId, type: 'offer' },
        });
        // 通道已建好：把排队期间攒下的候选按序补发
        iceReady = true;
        queuedIce.splice(0).forEach(sendIce);
        await pc.setRemoteDescription({ type: 'answer', sdp: ans.sdp });
        // 回执只负责落档：失败不该拆掉已经连通的通话（通话可用优先于记录完整）。
        await request(`/api/v1/calls/${encodeURIComponent(callId)}/finish`, {
            method: 'POST',
            body: { call_id: callId, status: 'accepted' },
            idempotencyKey: newIdempotencyKey('call-answer'),
        }).catch(err => console.warn('[call] 接听回执提交失败（通话继续）', err));
        removeRing();
        showTalking(callId);
    } catch (err) {
        // 失败必须看得见：静默 catch 会让「点接听没反应」无从排查
        console.error('[call] 接听失败', err);
        closeActive('busy', 'transport_error');
        showCallError(err);
    }
}

function showCallError(err) {
    removeRing();
    const box = el('div', { id: 'incoming-call', class: 'incoming-call' },
        el('div', { class: 'incoming-call-card' },
            el('div', { class: 'incoming-call-title' }, '接听失败'),
            el('div', { class: 'incoming-call-sub' }, err?.message || String(err)),
        ),
    );
    document.body.append(box);
    setTimeout(removeRing, 8000);
}

function showTalking(callId) {
    removeRing();
    const box = el('div', { id: 'incoming-call', class: 'incoming-call' },
        el('div', { class: 'incoming-call-card' },
            el('div', { class: 'incoming-call-title' }, '通话中'),
            el('div', { class: 'incoming-call-sub' }, callId),
            el('div', { class: 'incoming-call-actions' },
                el('button', { class: 'btn', id: 'call-hangup' }, '挂断'),
            ),
        ),
    );
    document.body.append(box);
    box.querySelector('#call-hangup').onclick = () => closeActive('ended', 'hangup_staff');
}

export function startCallListener({ actorId, onRing: ringCb }) {
    if (!actorId) return;
    onRing = ringCb || null;
    if (ws && ws.readyState <= WebSocket.OPEN) return;
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const token = encodeURIComponent(getToken());
    ws = new WebSocket(`${scheme}//${location.host}/ws/calls/${encodeURIComponent(actorId)}?token=${token}`);
    ws.onmessage = ev => {
        let msg;
        try { msg = JSON.parse(ev.data); } catch { return; }
        if (msg.event_type === 'call.requested.v1' && msg.payload?.purpose === 'human_staff') {
            renderRing(msg.payload);
            return;
        }
        if (msg.event_type === 'call.ended.v1') {
            onServerCallEnded(msg.payload);
        }
    };
    ws.onclose = () => {
        ws = null;
        // 断线重连：只在仍以 staff 身份登录时重试
        if (getToken()) setTimeout(() => startCallListener({ actorId, onRing: ringCb }), 3000);
    };
}
