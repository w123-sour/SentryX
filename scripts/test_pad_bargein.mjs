// node --test scripts/test_pad_bargein.mjs
// 2026-12-15 裁决回归：播放期间只认唤醒词打断；新回复排队等播完（上限 3 丢最旧）。
import assert from 'node:assert/strict';
import test from 'node:test';

globalThis.location = new URL('https://localhost/');
const sent = [];
globalThis.WebSocket = class {
    static OPEN = 1;
    constructor() { this.readyState = 1; }
    send(data) { sent.push(JSON.parse(data)); }
    close() {}
};
class FakeAudio {
    constructor(src) { this.src = src; this.onended = null; this.onerror = null; }
    play() { return Promise.resolve(); }
    pause() {}
}
globalThis.Audio = FakeAudio;
globalThis.window = {}; // 无 speechSynthesis：本地合成路径不参与本回归

const { createVoice } = await import('../frontend/pad/js/voice.js');

function boot() {
    sent.length = 0;
    const voice = createVoice({
        idleTimeoutSec: 0,
        callbacks: {
            onStatus() {}, onSpeakState() {}, onPartial() {}, onUserText() {},
            onListeningChange() {}, onWake() {},
            inputContext: () => null,
        },
    });
    voice.connect('pad');
    return voice;
}
const feed = (voice, obj) => voice.state.ws.onmessage({ data: JSON.stringify(obj) });
const audioFrame = turn => ({ type: 'tts_audio', turn_id: turn, audio_b64: 'AA==', audio_ref: 'tts-' + turn });
const cancels = () => sent.filter(m => m.event_type === 'speech.cancel.v1');
const ttsReqs = () => sent.filter(m => m.type === 'tts');

test('new reply during playback queues instead of interrupting', async () => {
    const voice = boot();
    voice.speakReply('第一句回复', 'r1');
    feed(voice, audioFrame('r1'));
    await Promise.resolve();
    assert.equal(voice.state.playback?.turnId, 'r1');
    const before = sent.length;
    voice.speakReply('第二句回复', 'r2');
    assert.equal(sent.length, before); // 不发 tts、不发 cancel：不打断
    assert.equal(voice.state.replyQueue.length, 1);
    // 播完后排队回复接续播报
    voice.state.playback.audio.onended();
    assert.equal(ttsReqs().at(-1).turn_id, 'r2');
    assert.equal(voice.state.replyQueue.length, 0);
    const receipt = sent.find(m => m.event_type === 'speech.playback.v1' && m.payload.turn_id === 'r1');
    assert.equal(receipt.payload.completed, true); // 第一句完整播完
    voice.cancelSpeech('stopped');
});

test('wake word is the only voice barge-in during playback and clears queue', async () => {
    const voice = boot();
    voice.speakReply('第一句回复', 'r1');
    feed(voice, audioFrame('r1'));
    await Promise.resolve();
    voice.speakReply('排队回复', 'r2');
    feed(voice, { type: 'wake', keyword: '小伴小伴' });
    assert.equal(cancels().length, 1);
    assert.equal(cancels()[0].payload.reason, 'interrupted');
    assert.equal(voice.state.replyQueue.length, 0); // 打断作废排队
    assert.equal(voice.state.playback, null);
});

test('wake during pending audio cancels the pending turn', () => {
    const voice = boot();
    voice.speakReply('等音频中', 'r1');
    assert.equal(voice.state.ttsPending?.turnId, 'r1');
    feed(voice, { type: 'wake', keyword: '小伴小伴' });
    assert.equal(cancels().length, 1);
    assert.equal(cancels()[0].payload.turn_id, 'r1');
    assert.equal(voice.state.ttsPending, null);
});

test('queue caps at three and drops the oldest', async () => {
    const voice = boot();
    voice.speakReply('第一句回复', 'r1');
    feed(voice, audioFrame('r1'));
    await Promise.resolve();
    for (const [text, turn] of [['二', 'r2'], ['三', 'r3'], ['四', 'r4'], ['五', 'r5']]) {
        voice.speakReply(text, turn);
    }
    assert.equal(voice.state.replyQueue.length, 3);
    assert.deepEqual(voice.state.replyQueue.map(q => q.turnId), ['r3', 'r4', 'r5']);
    voice.cancelSpeech('stopped');
});