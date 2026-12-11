/**
 * 功能开关登记 —— 「暂未实现」的唯一事实源
 *
 * 后端能力到位后，把对应开关改为 true 即可开放入口，无需改页面代码。
 * 状态依据（2026-12-11 核对 dev 分支源码）：
 * - platform / dialogue：真实实现（PLATFORM_STORE=db, DIALOGUE_PORT=real）
 * - care / services：HTTP 契约可用，但后端当前挂内存 Mock Port（数据重启即失）
 * - 语音链路（WS/RTC/ASR/TTS/唤醒/声纹）：已实测打通
 */

export const FEATURES = {
    /** U5：用药提醒调度 → call.requested.v1 WS 推送 → 平板响铃。
     *  后端 care/call_dispatch.py 只有事件构造，调度器与投递未接运行时。 */
    reminderCallPush: false,

    /** 健康采集定时外呼（call.requested.v1 purpose=health）。同上未接。 */
    healthScheduledCall: false,

    /** 家属日报语音（GET /family/reports/daily?format=audio）。
     *  services Mock 无音频缓存，恒 404 AUDIO_NOT_FOUND。 */
    reportAudio: false,

    /** POST /api/v1/audio/upload：后端明确保持 503（语音上行只走 WebRTC）。 */
    audioUpload: false,

    /** 真实微信推送 / 真实护士站 / 真实 HIS：本期均为模拟接口，不做入口。 */
    realExternalPush: false,
};

/** 「暂未实现」说明文案（占位组件与设置抽屉共用） */
export const PENDING_NOTES = {
    reminderCallPush: {
        title: '用药提醒推送',
        desc: '到点提醒由后端调度器通过 WS 推送 call.requested.v1。事件契约已冻结，调度与投递链路（U5）尚未接入运行时；接通后本入口自动开放。',
    },
    healthScheduledCall: {
        title: '定时健康采集',
        desc: '采集时间到点的外呼事件尚未接入调度。当前可通过「聊聊今天」手动完成自报采集。',
    },
    reportAudio: {
        title: '语音日报',
        desc: '日报音频生成尚未接入，文字摘要不受影响。',
    },
    audioUpload: {
        title: '音频 HTTP 上传',
        desc: '语音上行仅走 WebRTC，此接口按设计保持不可用。',
    },
    realExternalPush: {
        title: '真实外部推送',
        desc: '微信 / 护士站 / 医院系统本期使用模拟接口与内部工单演示。',
    },
};