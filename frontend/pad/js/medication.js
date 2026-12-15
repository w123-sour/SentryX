// Only a complete, unambiguous answer to the active reminder can write a result.
export function medicationAnswer(text) {
    const answer = text.trim().replace(/[。！!，,\s]+$/u, '').replace(/\s/g, '');
    if (/^我?(?:已经|刚刚|刚才|刚)?(?:吃(?:过|完)?|服(?:用)?(?:过)?)(?:药)?[了啦]$/u.test(answer)) return 'confirmed';
    if (/^我?(?:(?:还)?没(?:有)?吃药?|(?:等一|一|等|待|过)会儿再?吃药?)$/u.test(answer)) return 'not_taken';
    if (/^(?:我?(?:就是|明确|决定)?不想?吃|别再?让我吃)(?:这个药|这次的药|药)?了?$/u.test(answer)) return 'refused';
    return null;
}

// Verify ownership by exact plan ID, never by time or label. Display the frozen
// call snapshot even if the doctor has since edited the plan.
export async function ownsMedication(payload, plan, elderId, me, listPlans) {
    if (!elderId || me.identity_mode !== 'verified' || me.elder_id !== elderId ||
        me.device_id !== payload.device_id || !plan?.plan_id || !plan.medication_label ||
        !Array.isArray(plan.schedule_times) || !plan.schedule_times.length) return false;
    let offset = 0;
    while (true) {
        const page = await listPlans(elderId, offset);
        if (page.items.some(p => p.elder_id === elderId && p.plan_id === plan.plan_id)) return true;
        offset += page.items.length;
        if (!page.items.length || !Number.isInteger(page.total) || offset >= page.total) return false;
    }
}

export async function submitMedication(ctx, result, source, confirm, newKey) {
    if (!ctx.ready || ctx.busy || ctx.done) return null;
    ctx.busy = true;
    ctx.key ??= newKey('med-' + source);
    try {
        const row = await confirm(ctx.elderId, ctx.plan.plan_id, ctx.payload.reference_id,
            result, 'med-' + ctx.payload.call_id, ctx.key);
        if (row?.reminder_id !== ctx.payload.reference_id || row.plan_id !== ctx.plan.plan_id ||
            row.elder_id !== ctx.elderId || row.last_outcome !== result) {
            throw new Error('提醒状态已变化，请联系护工核对。');
        }
        ctx.done = true;
        return row;
    } finally {
        ctx.busy = false;
    }
}
