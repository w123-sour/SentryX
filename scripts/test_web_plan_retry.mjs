import assert from 'node:assert/strict';
import test from 'node:test';

globalThis.location = { origin: 'https://test.invalid' };
globalThis.localStorage = { getItem: () => null };
const { care, formSubmissionKey } = await import('../frontend/web/js/api.js');

for (const action of ['apply', 'review']) {
    test(`${action}: lost response reuses the key only for the same form and content`, async t => {
        const keys = [];
        t.mock.method(globalThis, 'fetch', async (_, options) => {
            keys.push(options.headers['Idempotency-Key']);
            if (keys.length === 1) throw new TypeError('connection reset');
            return Response.json({ data: { change_id: 'change-1' } });
        });
        const keyFor = formSubmissionKey();
        const send = (text, key = keyFor) => {
            if (action === 'apply') {
                const body = { plan_id: 'plan-1', changes: { medication_label: 'B' }, reason: text };
                return care.requestChange(body, key(body));
            }
            return care.reviewChange('change-1', 'approve', text, key({ decision: 'approve', note: text }));
        };
        await assert.rejects(send('original'), { code: 'NETWORK' });
        await send('original');
        await send('edited');
        await send('original');
        await send('original', formSubmissionKey());
        assert.ok(keys[0]);
        assert.equal(keys[0], keys[1]);
        assert.notEqual(keys[0], keys[2]);
        assert.equal(keys[0], keys[3]);
        assert.notEqual(keys[0], keys[4]);
    });
}
