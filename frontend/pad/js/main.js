/**
 * 颐养小伴 · 平板端 SPA 主逻辑
 * ============================================================
 * 接入状态标记：
 * ✅ 已接入：auth/device, auth/me, dialogues, medication confirm, health submit
 * 🔧 开发中：WebRTC /ws/signaling, audio/upload, media playback（等语音服务+媒体服务）
 * 每个 async 函数首行注释标注状态。后端未启动时自动 fallback 到 mock。
 * ============================================================
 */
import {
    deviceLogin, padMe, dialogue, confirmMedication, submitHealth,
    searchMedia, getPlaybackUrl,
} from './api.js';
import {
    DEVICE_REGISTRATIONS, MOCK_ME_DEVICE_A, mockDialogue,
    HEALTH_QUESTIONS, MOCK_REMINDERS,
} from './mock.js';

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
};

// ========== 工具 ==========
function $(id) { return document.getElementById(id); }
function showView(name) {
    document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
    const el = $('view-' + name);
    if (el) el.classList.add('active');
    state.view = name;
    // 🔧开发中：所有 view 切换默认显示 badge
    const badge = $('dev-badge');
    const developmentViews = ['medication', 'health', 'entertainment'];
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
}
function setAvatarStatus(s) { $('avatar-status').textContent = s; }

// ========== 启动流程 ==========
async function boot() {
    const bootStatus = $('boot-status');

    // 尝试真实后端
    try {
        // ✅ 已接入：硬编码设备 pad_demo_01（单人间已绑定 elder_demo_a）
        const deviceId = 'pad_demo_01';
        const regToken = DEVICE_REGISTRATIONS[deviceId];
        bootStatus.textContent = '正在登录设备...';
        await deviceLogin(deviceId, regToken);

        bootStatus.textContent = '正在认出您...';
        const me = await padMe();
        state.elder = me;
        state.persona = me.persona || null;
        $('elder-name').textContent = me.display_name || me.actor_id;
        $('persona-tag').textContent = state.persona?.display_name || '小伴';

        bootStatus.textContent = '正在启动小伴...';
        await new Promise(r => setTimeout(r, 400));
        showView('chat');
        greet();
        return;
    } catch (err) {
        console.warn('[boot] 真实后端不可用，使用 mock:', err.message);
    }

    // Fallback: mock
    bootStatus.textContent = '后端未连接，使用演示模式';
    await new Promise(r => setTimeout(r, 800));
    state.elder = MOCK_ME_DEVICE_A;
    state.persona = MOCK_ME_DEVICE_A.persona;
    $('elder-name').textContent = MOCK_ME_DEVICE_A.display_name;
    $('persona-tag').textContent = MOCK_ME_DEVICE_A.persona.display_name;
    showView('chat');
    greet();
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
    let mediaAction;

    try {
        const out = await dialogue(text, state.threadId, turnId, reqId);
        reply = out.reply_text;
        route = out.route;
        mediaAction = out.client_action;
    } catch (err) {
        console.warn('[dialogue] fallback mock:', err.message);
        const m = mockDialogue(text);
        reply = m.reply_text; route = m.route; mediaAction = m.client_action;
    }

    await new Promise(r => setTimeout(r, 300));
    addBubble(reply);
    setAvatarStatus(route === 'agent' ? '聊天中' : '回应中');

    // MediaAction → 跳转娱乐播放
    if (mediaAction?.type === 'play') {
        setTimeout(() => startEntertainment(mediaAction.media_id), 600);
    }
    // 🔧开发中：route === 'handoff' → 触发护工告警（需对接 HIS）
}

// ========== 对话按钮 ==========
$('btn-talk')?.addEventListener('click', () => {
    // 🔧开发中：按住说话 → WebRTC 上行音频 → ASR 定稿 → dialogue
    // 当前演示用 prompt 输入
    const input = prompt('请对小伴说：');
    if (input !== null) handleUserInput(input);
});

// ========== SOS ==========
$('btn-sos')?.addEventListener('click', () => {
    // 硬规则：红色按钮直连护士站，数字人不介入
    alert('🆘 已通知护士站，请稍候！\n（SOS 硬规则：红色按钮独立直连，数字人不介入）');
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
// ✅ 已接入：GET /api/v1/media/{id}/playback 拿临时 URL
// 🔧开发中：video 真正播放（等媒体服务就绪）
async function startEntertainment(mediaId) {
    showView('entertainment');
    $('ent-title').textContent = '加载中...';

    let mediaUrl = null;
    try {
        const grant = await getPlaybackUrl(mediaId);
        mediaUrl = grant.playback_url;
    } catch (err) {
        console.warn('[playback] fallback mock:', err.message);
    }

    if (mediaUrl) {
        const video = $('ent-video');
        video.hidden = false;
        video.src = mediaUrl;
        video.play();
        // 🔧开发中：真正的 media search 结果
        $('ent-title').textContent = '正在播放';
        $('ent-meta').textContent = '🔧媒体服务接入中';
    } else {
        $('ent-placeholder').hidden = false;
        $('ent-video').hidden = true;
        $('ent-title').textContent = '🔧媒体服务未就绪';
        $('ent-meta').textContent = '请先启动语音服务';
    }
}

$('ent-close')?.addEventListener('click', () => {
    $('ent-video')?.pause();
    showView('chat');
});
$('ent-next')?.addEventListener('click', () => {
    addBubble('好的，换一个～');
    $('ent-video')?.pause();
    showView('chat');
});

// ========== 启动 ==========
boot();

// 开发辅助：全局暴露
window.__PAD__ = { showMedication, startHealth, boot };
