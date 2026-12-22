const {chromium}=require('playwright-core'),assert=require('node:assert/strict'),crypto=require('node:crypto');
assert.match(process.env.TEST_PORT||'',/^\d{1,5}$/);
const base='http://127.0.0.1:'+process.env.TEST_PORT,url=base+'/assets/admin.html',password=crypto.randomUUID();
(async()=>{
const browser=await chromium.launch({executablePath:process.env.CHROME_PATH});
try{
const errors=[];
async function login(name){
 const page=await browser.newPage({viewport:{width:1380,height:900}});
 page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(13500);
 page.on('dialog',e=>e.accept());
 await page.goto(url);
 await page.fill('#auth [name=email]',name);await page.fill('#auth [name=password]',name);
 await page.click('#auth .primary');await page.locator('#activation').waitFor();
 assert.equal(await page.evaluate(()=>sessionStorage.getItem('wa_admin_token')),null);
 await page.fill('#auth [name=new_password]',password);
 await page.fill('#auth [name=confirm]',password);
 await page.click('#auth .primary');
 await page.getByText('实时推送',{exact:true}).waitFor();
 return page;
}
const manager=await login(process.env.TEST_ID);
await manager.click('#manageViewers');
async function issue(){
 const old=await manager.locator('#viewerRows .row').count();
 await manager.click('#issue');
 await manager.waitForFunction(count=>document.querySelectorAll('#viewerRows .row').length>count,old);
 return manager.locator('#viewerRows strong').first().textContent();
}
const first=await issue(),second=await issue();assert.notEqual(first,second);
console.log('manager and two accounts created');
const member=await login(first);
assert.ok(await member.locator('#manageViewers').isHidden());
const other=await login(second);
await member.click('nav [data-page=models]');
await member.waitForSelector('.modelRoute');
assert.ok(await member.locator('.modelReadings').isVisible());
assert.ok(!(await member.locator('#content').textContent()).includes('blocked'));
await member.click('nav [data-page=home]');
console.log('member model view with runtime response window OK');
const visit=await fetch(base+'/api/analytics/visit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({visitor_id:crypto.randomUUID()})});
assert.equal(visit.status,204);
const profile={email:crypto.randomUUID()+'@example.org',password,display_name:'fixture'};
for(const op of ['register','login']){
 const res=await fetch(base+'/api/auth/'+op,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(profile)});
 assert.ok(res.ok);
 if(op==='login'){
   const data=await res.json();
   const beat=await fetch(base+'/api/analytics/heartbeat',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+data.access_token},body:JSON.stringify({visitor_id:crypto.randomUUID()})});
   assert.equal(beat.status,204);
 }
}
for(const page of [member,other,manager])await page.waitForFunction(()=>[...document.querySelectorAll('article .number')].slice(0,3).map(x=>x.innerText).join()==='1,1,1');
console.log('three simultaneous sessions saw real events through SSE');
if(process.env.MONITOR_TEST_SCREENSHOT){
 await member.evaluate(()=>{
  document.querySelector('#name').textContent='只读成员';
  document.querySelector('#avatar').textContent='W';
  document.querySelector('#footnote').textContent='临时测试库 · 仅用于本地验收';
  const badge=document.querySelector('#previewLabel');
  badge.hidden=false;badge.textContent='本机验收 · 非官网流量';
 });
 await member.screenshot({path:process.env.MONITOR_TEST_SCREENSHOT,fullPage:true});
}
await member.click('nav [data-page=history]');await member.waitForSelector('.origin');assert.equal(await member.locator('[data-do=download]').count(),0);
await member.click('nav [data-page=home]');await member.getByText('实时推送',{exact:true}).waitFor();
const row=manager.locator('#viewerRows .row').filter({hasText:first});
await row.getByText('停用',{exact:true}).click();await member.waitForSelector('#login');
assert.ok(await other.locator('#login').isHidden());console.log('revocation before next push OK');
await other.route('**/api/analytics/monitor/live*',route=>route.abort());
await other.click('#reload');await other.getByText('轮询中',{exact:true}).waitFor();
console.log('poll fallback OK');
await other.unroute('**/api/analytics/monitor/live*');
await other.getByText('实时推送',{exact:true}).waitFor({timeout:42000});
console.log('automatic reconnection OK');
assert.deepEqual(errors,[]);
}finally{await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1});
