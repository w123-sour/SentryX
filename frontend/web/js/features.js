/**
 * 功能开关登记 —— 「暂未实现」的唯一事实源
 *
 * 后端能力到位后，把对应开关改为 true 即可开放入口，无需改页面代码。
 * 状态依据（2026-12-11 合并 dev 后核对源码）：
 * - platform / dialogue：真实实现（PLATFORM_STORE=db, DIALOGUE_PORT=real）
 * - services：生产 ServicesPort 装配（dev #105）；care 工单读取有 PostgreSQL 生产路径（dev #109）
 * - 语音链路（WS/RTC/ASR/TTS/唤醒/声纹）：已实测打通；U5 来电投递闭环已接（dev #110）
 */

export const FEATURES = {
    /** U5：用药提醒调度 → call.requested.v1 WS 推送 → 平板响铃 → call.response 回执。
     *  投递链路已接通（dev #110）；契约载荷仍只有 reference_id，药品详情待后端附带。 */
    reminderCallPush: true,

    /** 健康采集定时外呼（call.requested.v1 purpose=health）。调度尚未实现，保持关闭。 */
    healthScheduledCall: false,

    /** 家属日报语音（audio_url 直连 /report-audio/{elder_id}?...&token=...，<audio src> 免鉴权头）。
     *  契约 family_report_ready_with_audio 已就绪（http.examples.json 五类样例齐）；
     *  audio_url=null 是降级态 family_report_ready，页面不出播放器只留文字摘要。 */
    reportAudio: true,

    /** POST /api/v1/audio/upload：后端明确保持 503（语音上行只走 WebRTC）。 */
    audioUpload: false,

    /** 真实微信推送 / 真实护士站 / 真实 HIS：本期均为模拟接口，不做入口。 */
    realExternalPush: false,
};

/** 「暂未实现」说明文案（占位组件与设置抽屉共用） */
export const PENDING_NOTES = {
    reminderCallPush: {
        title: '用药提醒推送',
        desc: '到点提醒经 WS 推送 call.requested.v1，平板响铃并回执（dev #110 已接通）。药品详情待后端在推送载荷中附带计划信息，届时平板用药弹窗自动展示。',
    },
    healthScheduledCall: {
        title: '定时健康采集',
        desc: '采集时间到点的外呼事件尚未接入调度。当前可通过「聊聊今天」手动完成自报采集。',
    },
    reportAudio: {
        title: '语音日报',
        desc: 'audio_url 直连播放已开放（免鉴权头）。audio_url 为 null 的日报没有语音版，只显示文字摘要。',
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