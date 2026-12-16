// Started by care_phase4_browser.py. Test-only credentials are read from stdin.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const { url, tokens, elder, events, cred, call } = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));

async function pageFor(browser, role, route) {
    const page = await browser.newPage();
    page.setDefaultTimeout(8000);
    await page.addInitScript(token => localStorage.setItem('yx.token', token), tokens[role]);
    await page.goto(url + '/#/' + route);
    return page;
}

async function checkHealth(browser) {
    const api = await browser.newContext();
    const post = (path, data, role = 'device') => api.request.post(url + '/api/v1/' + path, {
        headers: { Authorization: 'Bearer ' + tokens[role], 'Idempotency-Key': crypto.randomUUID() },
        data,
    });
    let thread;
    for (const [fields, grade] of [
        [{systolic:159}, 'green'], [{systolic:160}, 'yellow'], [{systolic:179}, 'yellow'],
        [{systolic:180}, 'red'], [{mood:'平稳'}, 'undetermined'], [{chief_complaint:'胸痛'}, 'red'],
    ]) {
        const session = await post('health-sessions');
        assert.equal(session.status(), 200);
        const {thread_id} = (await session.json()).data;
        const result = await post('health-records', {thread_id, ...fields});
        assert.equal(result.status(), 200);
        const row = (await result.json()).data;
        assert.equal(row.grade, grade);
        assert.ok(!row.hospital_receipt);
        if (fields.systolic === 180) thread = thread_id;
    }
    const denied = await post('health/hitl/resume',
        {thread_id:thread, decision:'confirm', note:'权限验证'}, 'outside');
    assert.equal(denied.status(), 403);
    const doctor = await pageFor(browser, 'doctor', 'doctor/health');
    await doctor.locator('.elder-bar input').fill(elder);
    await doctor.getByRole('button', {name:'载入', exact:true}).first().click();
    const rows = doctor.locator('tbody tr');
    await rows.filter({hasText:'180 /'}).first().waitFor();
    for (const [label, count] of [['正常',1],['黄色·护工复核',2],['红色·医生复核',2],['未判定',1]]) {
        assert.equal(await rows.filter({hasText:label}).count(), count);
    }
    console.log('PASS E15 six grades, E11 unauthorized review denied');
    await rows.filter({hasText:'180 /'}).getByRole('button',{name:'复核处理'}).click();
    await doctor.locator('textarea:visible').fill('教学复核');
    const reviewed = doctor.waitForResponse(r => r.url().endsWith('/health/hitl/resume'));
    await doctor.getByRole('button',{name:'提交复核'}).click();
    const result = await reviewed;
    assert.equal(result.status(), 200);
    const receipt = (await result.json()).data.hospital_receipt;
    assert.ok(receipt);
    await rows.filter({hasText:receipt}).first().waitFor();
    const request = result.request();
    const key = await request.headerValue('idempotency-key');
    assert.ok(key);
    const replay = await api.request.post(request.url(), {
        headers: {Authorization: 'Bearer ' + tokens.doctor, 'Idempotency-Key': key},
        data: request.postDataJSON(),
    });
    assert.equal(replay.status(), 200);
    assert.equal((await replay.json()).data.hospital_receipt, receipt);
    const digest = require('node:crypto').createHash('sha256').update(receipt).digest('hex');
    console.log('PASS E11 doctor confirmation and replay, simulated receipt SHA256', digest);
    const staff = await pageFor(browser, 'staff', 'staff/orders');
    await staff.getByRole('button', {name:'复核黄色事项'}).first().click();
    await staff.locator('select:visible').filter({has:staff.locator('option[value=escalate]')}).selectOption('escalate');
    await staff.locator('textarea:visible').fill('教学转交');
    const escalation = staff.waitForResponse(r => r.url().endsWith('/health/hitl/resume'));
    await staff.getByRole('button', {name:'提交复核'}).click();
    const yellow = (await (await escalation).json()).data;
    assert.equal(yellow.review_state, 'pending_doctor');
    assert.equal(yellow.grade, 'yellow');
    assert.ok(!yellow.hospital_receipt);
    console.log('PASS E15 yellow referral retains grade, no hospital receipt');
    await staff.close();
    await api.close();
    await doctor.close();
}

async function checkOrders(browser) {
    const page = await browser.newPage();
    page.setDefaultTimeout(10000);
    let socket;
    let recoverySpeech = 0;
    // Simulated signaling has no TTS server. Finish the local fallback and
    // let the production half-duplex gate reopen before sending another turn.
    await page.addInitScript(() => {
        speechSynthesis.speak = utterance => setTimeout(() => utterance.onend?.(), 60);
    });
    await page.routeWebSocket('**/ws/signaling/**', s => {
        socket = s;
        s.onMessage(raw => {
            const msg = JSON.parse(raw);
            if (msg.type === 'tts' && msg.turn_id.startsWith('recovery-')) recoverySpeech++;
            if (msg.type === 'tts') s.send(JSON.stringify({type:'tts_error', turn_id:msg.turn_id}));
        });
    });
    const waitListening = () => page.locator('#avatar-stage:not(.speaking)').waitFor({state:'attached'});
    await page.addInitScript(c => {window.__DEVICE_CRED__ = c;}, cred);
    await page.goto(url + '/pad/');
    for (let i=0; !socket && i<100; i++) await page.waitForTimeout(100);
    assert.ok(socket);
    socket.send(JSON.stringify({event_type:'speech.transcript.v1',payload:{kind:'final',text:'小伴小伴'}}));
    // Send each turn once. Only the server-side worker may recover it.
    for (const i of [1, 2, 0]) {
        await waitListening();
        const isFailure = i !== 0;
        const successes = await page.getByText('已提交给工作人员跟进').count();
        const expected = isFailure ? '暂时没能提交' : '已提交给工作人员跟进';
        const count = await page.getByText(expected).count();
        const reply = page.waitForResponse(r => r.url().endsWith('/dialogues/stream'));
        socket.send(JSON.stringify(events[i]));
        const response = await reply;
        assert.equal(response.status(),200);
        await page.getByText(expected).nth(count).waitFor({state:'attached'});
        if (isFailure) {
            assert.equal(await page.getByText('已提交给工作人员跟进').count(), successes);
            await page.getByText('已提交给工作人员跟进').nth(successes).waitFor({state:'attached'});
        }
        console.log('PASS pad', isFailure ? 'UX-08' : 'UX-09');
    }
    const statusUrl = url + '/api/v1/work-order-recoveries/' + encodeURIComponent(events[1].payload.turn_id);
    for (const [role, expected] of [['staff', 403], ['device', 404]]) {
        const result = await page.request.get(statusUrl, {
            headers: {Authorization: 'Bearer ' + tokens[role]},
        });
        assert.equal(result.status(), expected);
    }
    console.log('PASS recovery status restricted to original device session');
    const staff = await pageFor(browser, 'staff', 'staff/orders');
    const summaries = staff.locator('.order-table').getByText('语音求助：长者请求护工到房间协助',{exact:true});
    await summaries.first().waitFor();
    assert.equal(await summaries.count(),3);
    assert.ok(!(await staff.locator('body').innerText()).includes('测试乙'));
    console.log('PASS board: three turns, three summaries');
    const claim = staff.waitForResponse(r => r.url().endsWith('/claim'));
    await staff.locator('.order-table').getByRole('button',{name:'认领',exact:true}).first().click();
    const claimed = (await (await claim).json()).data;
    assert.equal(claimed.status, 'in_progress');
    await staff.locator('.order-table').getByRole('button',{name:'完成并填写结果'}).first().click();
    await staff.getByLabel('处理结果',{exact:true}).fill('教学处置完成');
    const close = staff.waitForResponse(r => r.url().endsWith('/close'));
    await staff.getByRole('button',{name:'确认完成'}).click();
    const closed = (await (await close).json()).data;
    assert.equal(closed.order_id, claimed.order_id);
    assert.equal(closed.status, 'closed');
    assert.equal(closed.version, claimed.version + 1);
    console.log('PASS staff claim and close one order');
    await staff.close();
    let posts = 0;
    page.on('request', r => {if (r.url().endsWith('/confirm')) posts++;});
    call.payload.expires_at = new Date(Date.now()+300000).toISOString();
    socket.send(JSON.stringify(call));
    await page.click('#btn-call-accept');
    await page.locator('#med-modal [data-result=confirmed]:enabled').waitFor();
    await waitListening();
    const send = (kind, text) => socket.send(JSON.stringify({
        event_type:'speech.transcript.v1', payload:{turn_id:crypto.randomUUID(), kind, text},
    }));
    send('partial', '已经吃了');
    send('final', '我记不清吃没吃');
    await page.getByText('吃没吃呀？照实告诉我就行', {exact:false}).first().waitFor({state:'attached'});
    assert.equal(posts, 0);
    await waitListening();
    const confirmed = page.waitForResponse(r=>r.url().endsWith('/confirm'));
    send('final', '我已经吃了。');
    assert.equal((await (await confirmed).json()).data.state, 'confirmed');
    await page.locator('#med-modal').waitFor({state:'hidden'});
    assert.equal(posts, 1);
    console.log('PASS E06 ambiguous answer ignored, explicit answer confirmed once');
    // Drop the local session after the server has completed, before the page
    // receives the successful response. The old result must stay private.
    await waitListening();
    const successCount = await page.getByText('已提交给工作人员跟进').count();
    const speechCount = recoverySpeech;
    const target = '/work-order-recoveries/' + events[3].payload.turn_id;
    await page.route('**' + target, async route => {
        const response = await route.fetch();
        if ((await response.json()).data?.state === 'done') {
            await page.evaluate(() => localStorage.removeItem('yx.pad.token'));
        }
        await route.fulfill({response});
    });
    const delivered = page.waitForResponse(async r =>
        r.url().endsWith(target) && (await r.json()).data?.state === 'done');
    socket.send(JSON.stringify(events[3]));
    await (await delivered).finished();
    await page.waitForFunction(() => !localStorage.getItem('yx.pad.token'));
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await page.getByText('已提交给工作人员跟进').count(), successCount);
    assert.equal(recoverySpeech, speechCount);
    console.log('PASS late success after local session removal: no bubble or TTS');
    await page.close();
}

(async () => {
    const browser = await chromium.launch({channel:'msedge',headless:true});
    try {
        await checkOrders(browser);
        await checkHealth(browser);
    } finally {
        await browser.close();
    }
})().catch(error => {console.error(error.stack); process.exitCode = 1;});
