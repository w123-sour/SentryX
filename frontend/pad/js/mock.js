/**
 * 长者平板端 Mock —— 后端未启动时的兜底。
 * 全部对齐 platform/seed.py 的固定 ID。
 */

// ✅ 已接入 —— 种子数据硬编码（来自 seed.py REGISTRATIONS）
export const DEVICE_REGISTRATIONS = {
    'pad_demo_01': 'reg-pad-01',
    'pad_demo_02': 'reg-pad-02',
    'pad_demo_03': 'reg-pad-03',
};

// ✅ 已接入 —— PlatformStore 返回示例
export const MOCK_ME_DEVICE_A = {
    actor_id: 'pad_demo_01', role: 'device',
    device_id: 'pad_demo_01',
    elder_id: 'elder_demo_a',
    identity_mode: 'verified', // ★ 演示模式按单人间已锁定处理，让声纹条展示"已识别"
    display_name: '王奶奶',
    room_id: 'room_a', bed_no: 1,
    persona: { persona_id: 'persona_demo_01', display_name: '孙女', vrm_ref: 'vrm/granddaughter.vrm', voice_ref: 'voice/female_young.wav' },
};

// 🔧 开发中 —— dialogue Mock（后端 System One 是 Mock 实现）
export function mockDialogue(text) {
    const lower = text.toLowerCase();
    let reply = '奶奶，我在呢～';
    let route = 'agent';
    let mediaAction = null;

    if (lower.includes('越剧') || lower.includes('红楼梦')) {
        reply = '好的，这就为您播放越剧《红楼梦》选段';
        route = 'direct';
        mediaAction = { type: 'play', media_id: 'media_opera_01', volume: null };
    } else if (lower.includes('地道战') || lower.includes('电影')) {
        reply = '为您播放老电影《地道战》';
        route = 'direct';
        mediaAction = { type: 'play', media_id: 'media_movie_01', volume: null };
    } else if (lower.includes('天气')) {
        reply = '今天北京晴天，22度，适合出门晒晒太阳～';
        route = 'direct';
    } else if (lower.includes('头晕') || lower.includes('难受')) {
        reply = '奶奶您先坐好，我马上通知护工过来看看！';
        route = 'handoff';
    } else if (lower.includes('什么') && lower.length < 6) {
        // S1 低置信 / 澄清：话太短没听清
        reply = '奶奶，您刚才说的我没太听清，能再说一遍吗？';
        route = 'clarify';
    } else if (lower.includes('不知道') || lower.includes('随便')) {
        reply = '没关系，那咱们就随便聊聊～';
        route = 'fallback';
    } else {
        reply = '嗯嗯，奶奶说的我都听着呢。您今天心情怎么样呀？';
        route = 'agent';
    }

    const needsClarification = route === 'clarify';
    return {
        reply_text: reply, route,
        needs_clarification: needsClarification,
        client_action: mediaAction,
    };
}

// 🔧 开发中 —— 健康采集问题模板
export const HEALTH_QUESTIONS = [
    { key: 'systolic', text: '奶奶，您今天早上的血压高压是多少呀？不知道也没关系哦，说不知道就行。', type: 'number' },
    { key: 'diastolic', text: '那低压呢？', type: 'number' },
    { key: 'sleep_hours', text: '昨晚睡了几个小时呀？', type: 'number' },
    { key: 'mood', text: '今天心情好不好呀？好、一般还是不好？', type: 'label', options: ['好', '一般', '不好'] },
    { key: 'chief_complaint', text: '今天身体有没有什么不舒服的地方呀？没有就说没有。', type: 'text' },
];

// ✅ 已接入 —— 用药提醒示例（后端 care/reminders 调度器推送）
export const MOCK_REMINDERS = [
    { reminder_id: 'rem_001', plan_id: 'plan_001', elder_id: 'elder_demo_a', scheduled_at: null, plan_version: 2, state: 'waiting', last_outcome: null, updated_at: null },
];
