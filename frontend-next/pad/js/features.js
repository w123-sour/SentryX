/**
 * 平板端功能开关 —— 「暂未实现」的唯一事实源。
 * 后端能力接通后把开关改为 true 即可开放，无需改业务代码。
 */
export const FEATURES = {
    /** U5：到点提醒 call.requested.v1 WS 推送。后端调度器→投递未接运行时。
     *  监听与响铃 UI 已按契约实现，开关打开即生效。 */
    reminderCallPush: false,

    /** 健康采集定时外呼（purpose=health 的 call.requested.v1）。同上。 */
    healthScheduledCall: false,
};

export const PENDING_NOTES = [
    { key: 'reminderCallPush', title: '用药提醒自动响铃', desc: '到点提醒由社区系统自动呼叫平板。提醒推送链路还在建设中，接通后这里会自动开放；当前用药请按护工安排。' },
    { key: 'healthScheduledCall', title: '定时健康问候', desc: '定时自动询问身体状况的功能还在建设中。现在可以随时点「聊聊今天」告诉我。' },
];