// node --test scripts/test_pad_medication.mjs
import assert from 'node:assert/strict';
import test from 'node:test';
import { medicationAnswer, ownsMedication, submitMedication } from '../frontend/pad/js/medication.js';

const payload = { device_id: 'pad', call_id: 'a', reference_id: 'reminder' };
const plan = { plan_id: 'plan', medication_label: '教学用药 A', schedule_times: ['08:00'] };
const me = { device_id: 'pad', identity_mode: 'verified', elder_id: 'owner' };
const context = () => ({ payload, plan, elderId: me.elder_id, ready: true });
const saved = { reminder_id: 'reminder', plan_id: 'plan', elder_id: 'owner', last_outcome: 'confirmed' };

test('only explicit current-dose statements match', () => {
    for (const text of ['我已经吃了。', '刚才吃过了', '我刚刚吃完了', '我已经服用了']) {
        assert.equal(medicationAnswer(text), 'confirmed');
    }
    for (const text of ['我还没有吃', '还没吃', '待会儿再吃']) {
        assert.equal(medicationAnswer(text), 'not_taken');
    }
    assert.equal(medicationAnswer('我就是不吃这个药了'), 'refused');
    for (const text of ['好的', '我昨天吃过了', '我记不清吃没吃', '我没说我吃了',
        '我吃了？', '他已经吃了', '吃了，不对，还没吃', '我已经吃了，快叫人来']) {
        assert.equal(medicationAnswer(text), null);
    }
});

test('spoken alternatives require a complete answer, not an embedded phrase', () => {
    for (const text of ['我吃啦', '服过了']) assert.equal(medicationAnswer(text), 'confirmed');
    for (const text of ['等会儿吃', '我过会儿再吃药']) assert.equal(medicationAnswer(text), 'not_taken');
    for (const text of ['不吃', '我不想吃药', '别再让我吃']) assert.equal(medicationAnswer(text), 'refused');
    for (const text of ['吃没吃', '我不是说不吃', '他还没吃', '没吃吗', '我不想吃饭']) {
        assert.equal(medicationAnswer(text), null);
    }
});

test('display requires exact ownership even for the same device or drug name', async () => {
    const lookup = async (_, offset) => ({
        items: [{ ...plan, elder_id: 'owner', plan_id: offset ? 'plan' : 'other' }], total: 2,
    });
    assert.equal(await ownsMedication(payload, plan, 'owner', me, lookup), true);
    for (const change of [{ identity_mode: 'generic' }, { device_id: 'other' }, { elder_id: 'roommate' }]) {
        assert.equal(await ownsMedication(payload, plan, 'owner', { ...me, ...change }, lookup), false);
    }
    assert.equal(await ownsMedication(payload, plan, 'owner', me, async () => ({
        items: [{ ...plan, elder_id: 'roommate' }], total: 1,
    })), false);
});

test('voice and button race sends one request, lost acknowledgement uses same key', async () => {
    const ctx = context();
    const requests = [];
    const send = async (...args) => {
        requests.push(args);
        if (requests.length === 1) throw new Error('network');
        return saved;
    };
    const submit = source => submitMedication(ctx, 'confirmed', source, send, key => key);
    await assert.rejects(submit('voice'), /network/);
    const results = await Promise.all([submit('button'), submit('voice')]);
    assert.deepEqual(results, [saved, null]);
    assert.equal(await submit('button'), null);
    assert.equal(requests.length, 2);
    assert.deepEqual(requests[0], ['owner', 'plan', 'reminder', 'confirmed', 'med-a', 'med-voice']);
    assert.deepEqual(requests[1], requests[0]);
    await assert.rejects(submitMedication(context(), 'refused', 'button', async () => saved, () => 'k'));
});

test('partial and empty final never commit, valid final retains its original context', async () => {
    globalThis.location = new URL('https://localhost/');
    globalThis.WebSocket = class { static OPEN = 1; };
    const { createVoice } = await import('../frontend/pad/js/voice.js');
    const received = [];
    let current = 'first';
    const voice = createVoice({ callbacks: {
        inputContext: () => current,
        onUserText: (...args) => received.push(args),
        onPartial() {}, onStatus() {},
    } });
    voice.connect('pad');
    voice.mode = 'dialogue';
    const frame = (turn_id, kind, text) => voice.state.ws.onmessage({
        data: JSON.stringify({ event_type: 'speech.transcript.v1', payload: { turn_id, kind, text } }),
    });
    frame('one', 'partial', '已经吃了');
    frame('one', 'final', '');
    frame('two', 'partial', '还没');
    current = 'second';
    frame('two', 'final', '还没吃');
    await new Promise(resolve => setTimeout(resolve, 850));
    assert.deepEqual(received, [['还没吃', 'two', 'first']]);
});
