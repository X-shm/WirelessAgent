// Run from the repo root with playwright-core installed and CHROME_PATH set.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

async function scenario(browser, failure) {
  const page = await browser.newPage();
  page.setDefaultTimeout(4500);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const calls = [];
  let expired = failure === 'expired';
  let missing = failure === 'missing';
  let interrupt = failure === 'mid-send';
  let auth = 'user';
  const original = randomUUID();
  const userId = randomUUID();
  const token = 'test.' + Buffer.from(JSON.stringify({sub:userId,email:'a@example.org'})).toString('base64') + '.test';
  await page.addInitScript(t => localStorage.setItem('token', t), token);
  await page.route('**/*', async route => {
    const req = route.request();
    const url = new URL(req.url());
    const p = url.pathname;
    if (!p.startsWith('/api/')) {
      if (p === '/' || p.startsWith('/assets/')) return route.fulfill({path:path.resolve('apps/web' + (p === '/' ? '/index.html' : p))});
      return route.abort();
    }
    calls.push([p,req.method(),req.postData()]);
    const reply = (json,status=200) => route.fulfill({json,status});
    if (p === '/api/analytics/visit') return reply({});
    if (p === '/api/auth/guest') { auth = 'guest'; expired = false; return reply({access_token:'guest'}); }
    if (p === '/api/auth/login') { expired = false; return reply({access_token:token,user_id:userId,display_name:'User'}); }
    if (expired) return reply({},401);
    if (p === '/api/auth/me') return reply({is_guest:failure === 'guest',user_id:userId,email:'a@example.org',display_name:'User'});
    if (p === '/api/projects/') return reply([]);
    if (p === '/api/sessions/' && req.method() === 'GET') return reply(auth === 'guest' ? [] : [{id:original,title:'旧会话',message_count:1}]);
    if (p === '/api/sessions/') return reply({id:randomUUID()});
    if (p.endsWith('/messages')) return reply([{role:'assistant',content:'已有回复'}]);
    if (p === '/api/chat/stream') {
      if (interrupt) { interrupt = false; expired = true; return reply({},401); }
      if (missing) { missing = false; return reply({},404); }
      return route.fulfill({contentType:'text/event-stream',body:'data: {"token":"接着聊"}\n\ndata: [DONE]\n\n'});
    }
    return reply({});
  });
  await page.goto('http://localhost/',{waitUntil:'networkidle'});
  if (expired || auth === 'guest') {
    assert.equal(auth,'user','expired login silently became a guest');
    await page.locator('#loginEmail').fill('a@example.org');
    await page.locator('#loginPassword').fill('Testpass1');
    await page.locator('#loginSubmit').click();
  }
  await page.locator('.history-entry').first().click();
  await page.locator('#chatMessages').getByText('已有回复').waitFor();
  const input = page.locator('#view-chat textarea');
  if (failure === 'guest') {
    for (let i = 1; i <= 11; i++) {
      await input.fill('消息 ' + i);
      await page.locator('#view-chat .send').click();
      await page.locator('#chatMessages').getByText('接着聊').nth(i - 1).waitFor();
      assert.equal(await page.getByText('继续游客模式').count(), 0);
    }
    const sent = calls.filter(([p]) => p === '/api/chat/stream');
    assert.equal(sent.length, 11);
    assert.ok(sent.every(([, ,body]) => JSON.parse(body).session_id === original));
    assert.deepEqual(errors, []);
    await page.close();
    return;
  }
  await input.fill('继续之前的讨论');
  await page.locator('#view-chat .send').click();
  await page.waitForLoadState('networkidle');
  await page.waitForFunction(() => !document.querySelector('#view-chat .send').disabled);
  assert.equal(calls.filter(([p,m]) => p === '/api/sessions/' && m === 'POST').length,0,'created a replacement session');
  if (failure === 'mid-send') {
    await page.locator('#loginEmail').fill('a@example.org');
    await page.locator('#loginPassword').fill('Testpass1');
    await page.locator('#loginSubmit').click();
    await page.locator('#chatMessages').getByText('已有回复').waitFor();
  }
  if (failure !== 'expired') {
    assert.equal(await input.inputValue(),'继续之前的讨论');
    await page.locator('#view-chat .send').click();
    await page.waitForFunction(() => !document.querySelector('#view-chat .send').disabled);
  }
  const sent = calls.filter(([p]) => p === '/api/chat/stream');
  assert.equal(sent.length,failure === 'expired' ? 1 : 2);
  assert.ok(sent.every(([, ,body]) => JSON.parse(body).session_id === original));
  assert.equal(calls.filter(([p])=>p==='/api/auth/guest').length,0);
  assert.equal(calls.filter(([p])=>p==='/api/analytics/visit').length,1);
  await page.locator('#chatMessages').getByText('接着聊').waitFor();
  assert.deepEqual(errors,[]);
  await page.close();
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH});
  try {
    for (const kind of ['expired','missing','mid-send','guest']) {
      try { await scenario(browser,kind); console.log(kind,'PASS'); }
      catch (error) { console.error(kind,error.message); process.exitCode=1; }
    }
  } finally { await browser.close(); }
})();
