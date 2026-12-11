/**
 * 平板端功能开关 —— 「暂未实现」的唯一事实源。
 * 后端能力接通后把开关改为 true 即可开放，无需改业务代码。
 */
export const FEATURES = {
    /** U5：到点提醒 call.requested.v1 WS 推送。投递链路已接通（dev #110：push_event + 回执）。
     *  契约载荷仍只有 reference_id，药品详情待后端附带；弹窗对此有诚实降级（禁用确认）。 */
    reminderCallPush: true,

    /** 健康采集定时外呼（purpose=health 的 call.requested.v1）。调度尚未实现，保持关闭。 */
    healthScheduledCall: false,
};

export const PENDING_NOTES = [
    { key: 'reminderCallPush', title: '用药提醒自动响铃', desc: '到点提醒由社区系统自动呼叫平板。响铃与接听已接通；药品详情展示待后端在推送中附带计划信息。' },
    { key: 'healthScheduledCall', title: '定时健康问候', desc: '定时自动询问身体状况的功能还在建设中。现在可以随时点「聊聊今天」告诉我。' },
];