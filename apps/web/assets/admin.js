(() => {
'use strict';
const $ = s => document.querySelector(s);
const demo = window.waDemo;
const paths = {
  home:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  visits:'M3 3v18h18M7 15l4-4 3 2 6-7M15 6h5v5',
  usage:'M4 20V10h4v10zM10 20V4h4v16zM16 20v-7h4v7z',
  system:'M2 12h5l3-8 4 16 3-8h5',
  alerts:'M5 10a7 7 0 0 1 14 0v4l2 4H3l2-4zM10 21h4',
  exit:'M10 4H4v16h6M9 12h12m-5-5 5 5-5 5',
  help:'M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0M9 9a3 3 0 1 1 5 2c-2 1-2 2-2 3m0 3h.01',
  reload:'M20 10a8 8 0 0 0-14-4L3 9m0-6v6h6m-5 5a8 8 0 0 0 14 4l3-3m0 6v-6h-6',
  pause:'M8 5v14m8-14v14',play:'M7 4v16l13-8z',
  users:'M14 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M3 20v-2a5 5 0 0 1 5-4h4a5 5 0 0 1 5 4v2M17 4a4 4 0 0 1 0 8m1 2a5 5 0 0 1 3 4v2',
  person:'M15 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M3 20a7 7 0 0 1 7-6h2m2 4 2 2 5-6',
  view:'M2 12Q12-4 22 12 12 28 2 12M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  chat:'M4 4h16v13H9l-5 4zM8 9h8m-8 4h5',
  file:'M6 3h8l5 5v13H6zM14 3v5h5M12 18v-7m-3 3 3-3 3 3',
  arrow:'M8 5l7 7-7 7',ok:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M7 12l3 3 7-7',
  warn:'M12 3 2 21h20zM12 9v5m0 3h.01',down:'M4 17v4h16v-4m-8 0V3m-5 9 5 5 5-5',
  db:'M4 6c0-5 16-5 16 0s-16 5-16 0v12c0 5 16 5 16 0V6M4 12c0 5 16 5 16 0'
};
const icon = key => `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[key]}"/></svg>`;
const esc = x => String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num = x => x==null?'—':Number(x).toLocaleString('zh-CN',{maximumFractionDigits:2});
const unit = (x,u) => x==null?'—':num(x)+u;
const clock = (time,full=false) => new Date(time).toLocaleString('zh-CN',{
  timeZone:'Asia/Shanghai',hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit',
  ...(full?{month:'2-digit',day:'2-digit'}:{})
});
const pages = {home:'实时概览',visits:'访问分析',usage:'功能使用',system:'系统监控',alerts:'告警中心'};
const labels = {visitors:'独立访客',accounts:'登录账号',views:'访问次数',logins:'登录次数',registrations:'新增注册',
  chat:'对话消息',work:'工作请求',uploads:'文件上传',cpu:'CPU',memory:'内存',disk:'磁盘',latency_ms:'接口响应',db_ms:'数据库查询'};
const blue='#325fe9',teal='#0aab90',purple='#805be0',amber='#e99630';
const colors = {visitors:blue,accounts:teal,views:blue,logins:purple,registrations:amber,chat:blue,work:purple,uploads:teal,
  cpu:blue,memory:purple,disk:teal,latency_ms:blue,db_ms:teal};
const groups = {visits:['visitors','accounts','views','logins','registrations'],usage:['chat','work','uploads']};
let page='home',days=7,filter='all',auto=true,token='',data=null,source='admin',audio=null;
let timer,request,seq=0,lastActive=new Set(),offline=false;
const onlineHistory=[];
const tabKey='wa_admin_token';
const navButton = (key,text) => `<button class="flat" data-page="${key}">${text}${icon('arrow')}</button>`;
function tabs(options,selected,key){
  return '<div class="tabs">'+Object.entries(options).map(([value,name])=>
    `<button data-${key}="${value}" class="${String(selected)===value?'active':''}" aria-pressed="${String(selected)===value}">${name}</button>`).join('')+'</div>';
}
function card(title,value,desc,key,color,values=[]){
  const valid=values.filter(Number.isFinite);
  let spark='';
  if(valid.length>1){
    const min=Math.min(...valid),max=Math.max(...valid);
    const id='spark-'+key;
    const d=valid.map((v,i)=>(i?'L':'M')+(2+i*96/(valid.length-1))+','+(max===min?25:34-28*(v-min)/(max-min))).join(' ');
    spark=`<svg class="spark" viewBox="0 0 100 44" aria-hidden="true">
      <defs><linearGradient id="${id}" x2="0" y2="1"><stop stop-color="${color}" stop-opacity=".2"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
      <path d="${d} L98 44 H2 Z" fill="url(#${id})"/><path d="${d}" fill="none" stroke="${color}" stroke-linecap="round" stroke-linejoin="round" stroke-width="2"/></svg>`;
  }
  return `<article style="--hue:${color}"><div class="kpi-label"><span>${icon(key)}</span>${title}</div><b class="number">${value}</b>${spark}<p>${desc}</p></article>`;
}
const keyLabel = key => `<span class="key" style="--hue:${colors[key]}">${labels[key]}</span>`;
function chart(title,keys,mode='daily',options=''){
  return `<section><div class="row"><h2>${title}</h2>${options}</div><div class="legend">${keys.map(keyLabel).join('')}</div>
    <div class="chart" data-set="${mode}" data-fields="${keys.join(',')}"><svg role="img" aria-label="${title}"></svg><div class="tip" hidden></div></div></section>`;
}
function draw(el){
  const svg=el.querySelector('svg'),tip=el.querySelector('.tip');
  const daily=el.dataset.set==='daily',keys=el.dataset.fields.split(',');
  const points=daily?data.usage.daily:data.system.samples;
  const w=svg.clientWidth,h=svg.clientHeight;
  if(!w||!h) return;
  const top=13,bottom=h-28,left=w<380?37:46,right=w-20;
  const at=(d,k)=>daily&&(!data.usage.first_record||d.day<data.usage.first_record)?null:d[k];
  const values=points.flatMap(d=>keys.map(k=>at(d,k))).filter(Number.isFinite);
  const suffix=daily?'':keys.includes('cpu')?'%':' ms';
  const max=Math.max(1,...values);
  const roundTo=10**Math.floor(Math.log10(Math.max(1,max/4)));
  const step=suffix==='%'?25:roundTo*Math.ceil(max/4/roundTo);
  const x=i=>points.length<=1?(left+right)/2:left+i*(right-left)/(points.length-1);
  const y=v=>bottom-(bottom-top)*v/(step*4);
  const tick=d=>daily?d.day.slice(5).replace('-','/'):clock(d.time).slice(0,points.length<=6?8:5);
  const text=(a,b,anchor,v)=>`<text x="${a}" y="${b}" fill="#798aa2" font-size="11" text-anchor="${anchor}">${esc(v)}</text>`;
  let html='';
  for(let i=0;i<=4;i++){
    const v=i*step;
    html+=`<path d="M${left} ${y(v)}H${right}" stroke="#e4ebf4" stroke-dasharray="${i?'4 4':'0'}"/>`+text(left-9,y(v)+4,'end',(v>=10000?v/1000+'k':v)+(suffix==='%'?'%':''));
  }
  const n=Math.min(points.length,Math.max(2,Math.floor(w/70)));
  let prev='';
  for(let i=0;i<n;i++){
    const idx=Math.round(i*(points.length-1)/Math.max(1,n-1)),label=tick(points[idx]);
    if(prev!==label) html+=text(x(idx),h-5,'middle',label);
    prev=label;
  }
  keys.forEach((key,index)=>{
    const color=colors[key],id='fill-'+key;
    let segment=[];
    function flush(){
      if(!segment.length) return;
      const line=segment.map(([a,b])=>a+','+b).join(' ');
      if(!index) html+=`<polygon points="${segment[0][0]},${bottom} ${line} ${segment.at(-1)[0]},${bottom}" fill="url(#${id})"/>`;
      html+=`<polyline points="${line}" stroke="${color}" stroke-width="2.4" fill="none" stroke-linejoin="round" stroke-linecap="round"/>`;
      if(segment.length<=12) html+=segment.map(([a,b])=>`<circle cx="${a}" cy="${b}" r="3.4" fill="white" stroke="${color}" stroke-width="2"/>`).join('');
      segment=[];
    }
    html+=`<defs><linearGradient id="${id}" x2="0" y2="1"><stop stop-color="${color}" stop-opacity=".15"/><stop offset="1" stop-color="${color}" stop-opacity=".01"/></linearGradient></defs>`;
    points.forEach((d,i)=>{const v=at(d,key); if(Number.isFinite(v))segment.push([x(i),y(v)]);else flush();});
    flush();
  });
  if(!values.length) html+=text(w/2,h/2,'middle','等待采样');
  svg.innerHTML=html+`<path class="guide" d="M0 ${top}V${bottom}" stroke="#8394ac" stroke-dasharray="3 3" visibility="hidden"/>`;
  const guide=svg.querySelector('.guide');
  tip.hidden=true;
  svg.onpointermove=e=>{
    if(!points.length)return;
    const i=Math.max(0, Math.min(points.length-1,Math.round((e.clientX-svg.getBoundingClientRect().left-left)/(right-left)*(points.length-1))));
    const d=points[i];
    guide.setAttribute('transform','translate('+x(i)+')');
    guide.setAttribute('visibility','visible');
    tip.textContent=[daily?d.day:clock(d.time),...keys.map(k=>labels[k]+'   '+unit(at(d,k),suffix))].join('\n');
    tip.hidden=false;
    tip.style.left=Math.min(w-tip.offsetWidth,Math.max(0,x(i)+(x(i)>w/2?-tip.offsetWidth-9:9)))+'px';
  };
  svg.onpointerleave=()=>{tip.hidden=true;guide.setAttribute('visibility','hidden');};
}
function resources(){
  const last=data.system.samples.at(-1)||{};
  const db=last.db_ms!=null;
  return `<section><div class="row"><h2>系统状态</h2>${navButton('system','详情')}</div>
    ${['cpu','memory','disk'].map(key=>`<div class="gauge"><div class="row"><span>${labels[key]}使用率</span><b>${unit(last[key],'%')}</b></div>
    <div class="track"><i style="width:${last[key]||0}%;--hue:${last[key]>=90?'var(--red)':colors[key]}"></i></div></div>`).join('')}
    <div class="checks"><div><p>数据库</p><b class="${db?'good':'bad'}">${last.time?db?'正常':'异常':'采样中'}</b></div>
    <div><p>接口响应</p><b>${unit(last.latency_ms,' ms')}</b></div>
    <div><p>错误率</p><b>${unit(last.error_pct,'%')}</b></div></div>
    <p class="note">接口数据统计最近 5 分钟，共 ${num(last.requests)} 次请求</p></section>`;
}
function breakdown(row, title){
  const total=row.chat+row.work+row.uploads;
  const pct=k=>total?row[k]/total*100:0;
  return `<section><div class="row"><h2>${title}</h2>${navButton('usage','使用明细')}</div>
    <div class="stack">${groups.usage.filter(k=>row[k]).map(k=>`<i style="width:${pct(k)}%;--hue:${colors[k]}"></i>`).join('')}</div>
    ${groups.usage.map(k=>`<div class="use">${keyLabel(k)}<b>${num(row[k])}</b><span>${pct(k).toFixed(1)}%</span></div>`).join('')}</section>`;
}
function eventRow(e){
  const done=!!e.end,bad=e.level==='critical';
  return `<div class="event"><span class="signal" style="--hue:var(--${done?'green':bad?'red':'amber'})">${icon(done?'ok':'warn')}</span>
    <div><b>${esc(e.title)}</b><p>${clock(e.start,true)}${done?' → '+clock(e.end,true):' · '+esc(e.reason)}</p></div>
    <span class="tag ${done?'':bad?'bad':'off'}">${done?'已恢复':bad?'严重':'警告'}</span></div>`;
}
const empty = `<div class="empty">${icon('ok')}暂无告警记录</div>`;
function overview(){
  const {usage:u,system:s,presence:p}=data;
  const t=u.daily.at(-1),sum=d=>d.chat+d.work+d.uploads;
  return `<div class="stats">
   ${card('当前在线',num(p.total),'登录 '+num(p.accounts)+'　游客 '+num(p.guests),'system',teal,onlineHistory)}
   ${card('今日独立访客',num(t.visitors),'访问 '+num(t.views)+' 次','users',blue,u.daily.map(d=>d.visitors))}
   ${card('今日登录账号',num(t.accounts),'新增注册 '+num(t.registrations)+' 个','person',purple,u.daily.map(d=>d.accounts))}
   ${card('今日功能使用',num(sum(t)),'对话与工作 '+num(t.chat+t.work)+' 次','chat',amber,u.daily.map(sum))}
  </div>
  <div class="grid">${chart('访问与登录趋势',['visitors','accounts'],'daily',tabs({7:'近 7 天',30:'近 30 天'},days,'days'))}${resources()}</div>
  <div class="equal">${breakdown(t,'今日功能分布')}
    <section><div class="row"><h2>最近告警</h2>${navButton('alerts','全部告警')}</div>
    ${s.incidents.slice(0,3).map(eventRow).join('')||empty}</section>
  </div>`;
}
function tableRows(){
  return data.usage.daily.slice().reverse().map(d=>[d.day,...groups[page].map(k=>
    !data.usage.first_record||d.day<data.usage.first_record?'—':d[k])]);
}
function analysis(){
  const u=data.usage,t=u.totals,visits=page==='visits',keys=groups[page];
  const cards=visits?
    card('独立访客',num(t.visitors),'累计 '+num(u.lifetime.visitors),'users',blue)+
    card('登录账号',num(t.accounts),'累计 '+num(u.lifetime.accounts),'person',purple)+
    card('访问次数',num(t.views),'登录 '+num(t.logins)+' 次','view',teal)+
    card('新增注册',num(t.registrations),'正式账号共 '+num(u.registered)+' 个','usage',amber):
    card('功能使用总数',num(t.chat+t.work+t.uploads),'按已存储的操作计次','usage',teal)+
    keys.map((k,i)=>card(labels[k],num(t[k]),'累计 '+num(u.lifetime[k]),['chat','system','file'][i],colors[k])).join('');
  return `<div class="tableHead"><span class="dim">${u.start} 至 ${u.end}</span>
    ${tabs({1:'今日',7:'近 7 天',30:'近 30 天',90:'近 90 天'},days,'days')}</div>
    <div class="stats">${cards}</div>
    ${chart(visits?'每日访客与登录账号':'每日功能使用次数',visits?keys.slice(0,2):keys)}
    <section><div class="tableHead"><h2>每日明细</h2><button data-do="download">${icon('down')}导出 CSV</button></div>
    <div class="scroll"><table><thead><tr><th>日期</th>${keys.map(k=>'<th>'+labels[k]+'</th>').join('')}</tr></thead>
    <tbody>${tableRows().map(row=>'<tr>'+row.map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')}</tbody></table></div>
    <p class="note">${visits?'周期人数按整个时间段去重。独立访客按浏览器识别，登录账号按正式账号识别。':'对话和工作在消息提交成功时计次，文件在上传成功时计次。'}
    ${u.first_record?'最早记录于 '+u.first_record+'。':'暂无统计记录。'}</p></section>`;
}
function systemPage(){
  const s=data.system,p=s.samples.at(-1)||{};
  return `<div class="stats">
   ${card('数据库查询',unit(p.db_ms,' ms'),p.time?(p.db_ms==null?'连接失败':'最近一次连接探测'):'等待采样','db',teal)}
   ${card('平均响应',unit(p.latency_ms,' ms'),'最近 5 分钟 · 响应头','system',blue)}
   ${card('接口请求',num(p.requests),'最近 5 分钟','usage',purple)}
   ${card('接口错误率',unit(p.error_pct,'%'),'HTTP 5xx 共 '+num(p.errors)+' 次','warn',amber)}
   </div>
   ${chart('服务器资源使用率',['cpu','memory','disk'],'system','<small>最近 60 个采样点</small>')}
   ${chart('响应时间',['latency_ms','db_ms'],'system','<small>单位为毫秒</small>')}
   <p>当前 API 进程已运行 ${Math.floor(s.uptime/3600)} 小时 ${Math.floor(s.uptime/60)%60} 分钟。每 10 秒采样一次，进程重启会清空系统曲线。</p>`;
}
function alerts(){
  const s=data.system;
  const events=s.incidents.filter(e=>filter==='all'||(filter==='active'?!e.end:!!e.end));
  return `<section><div class="tableHead"><h2>告警记录</h2>${tabs({all:'全部',active:'未恢复',closed:'已恢复'},filter,'filter')}
    <button data-do="sound">${icon('alerts')}提示音${audio?'已开启':'已关闭'}</button></div>
    ${events.map(eventRow).join('')||empty}
    <p class="note">保留当前进程的活动告警和最近 100 条已恢复记录。开启提示音后，页面会在发现新告警时响铃。</p></section>
    <section><h2>告警规则</h2><div class="scroll"><table><thead><tr><th>监控项</th><th>触发条件</th><th>级别</th></tr></thead>
    <tbody>${s.rules.map(r=>`<tr><td>${esc(r.title)}</td><td>${esc(r.reason)}</td><td>${r.level==='critical'?'严重':'警告'}</td></tr>`).join('')}</tbody></table></div></section>`;
}

function sound(){
  if(!audio)return;
  const tone=audio.createOscillator(),gain=audio.createGain();
  tone.frequency.value=660;gain.gain.value=.055;
  tone.connect(gain).connect(audio.destination);
  gain.gain.exponentialRampToValueAtTime(.001,audio.currentTime+.45);
  tone.start();tone.stop(audio.currentTime+.5);
}
function render(){
  if(!data)return;
  const active=data.system.incidents.filter(e=>!e.end);
  $('#heading').textContent=pages[page];
  $('#name').textContent=data.admin;
  $('#avatar').textContent=data.admin?.slice(0,1)||'A';
  $('#nav').innerHTML=Object.entries(pages).map(([k,title])=>
    `<button data-page="${k}" class="${k===page?'active':''}" ${k===page?'aria-current="page"':''}>${icon(k)}${title}${k==='alerts'&&active.length?'<i>'+active.length+'</i>':''}</button>`).join('');
  $('#bell').classList.toggle('has',!!active.length);
  $('#stamp').textContent='最后更新 '+clock(data.system.now,true);
  $('#footnote').textContent=page==='home'?'在线人数按最近 90 秒估算 · 北京时间':'北京时间 · 每 10 秒刷新';
  if(!offline){
    const urgent=active.filter(e=>e.level==='critical');
    $('#bar').hidden=!urgent.length||page==='alerts';
    $('#bar').innerHTML=urgent.length?esc(urgent.map(e=>e.title).join('、'))+navButton('alerts','查看告警'):'';
  }
  const scroll=$('.scroll')?.scrollTop||0;
  const left=$('.scroll')?.scrollLeft||0;
  $('#content').innerHTML=({home:overview,visits:analysis,usage:analysis,system:systemPage,alerts})[page]();
  if($('.scroll'))$('.scroll').scrollTo(left,scroll);
  document.querySelectorAll('.chart').forEach(draw);
}
function controls(){
  $('#live').className=offline?'bad':auto?'':'off';
  $('#live').textContent=offline?'连接中断':!auto?'已暂停':demo?'演示中':'监控中';
  $('#auto').innerHTML=icon(auto?'pause':'play')+(auto?'10 秒刷新':'继续刷新');
  $('#auto').setAttribute('aria-pressed',String(auto));
}
function loginScreen(message=''){
  clearTimeout(timer);
  seq++;
  request?.abort();
  data=null;token='';source='admin';
  sessionStorage.removeItem(tabKey);
  onlineHistory.length=0;
  lastActive.clear();
  $('#shell').hidden=true;
  $('#content').replaceChildren();
  $('#name').textContent='';
  $('#nav').replaceChildren();
  $('#stamp').textContent='';
  $('#bar').replaceChildren();
  $('#bar').hidden=true;
  $('#login').hidden=false;
  $('#message').textContent=message;
  $('#workspace').hidden=!localStorage.getItem('token');
  $('#auth').reset();
}
function start(key,mode){
  token=key;source=mode;
  $('#login').hidden=true;
  $('#shell').hidden=false;
  $('#heading').textContent='正在加载…';
  page='home';days=7;auto=true;offline=false;
  controls();refresh();
}
async function refresh(){
  clearTimeout(timer);
  request?.abort();
  const current=++seq;
  request=new AbortController();
  const controller=request;
  const timeout=setTimeout(()=>controller.abort(),8000);
  $('#reload').disabled=true;
  try{
    let snapshot;
    if(demo){
      snapshot=demo.snapshot(days);
    }else{
      const res=await fetch('/api/analytics/monitor?days='+days,{
        headers:{Authorization:'Bearer '+token},signal:request.signal,cache:'no-store'
      });
      if(current!==seq)return;
      if(res.status===401||res.status===403){
        loginScreen(res.status===403?'当前账号没有监控权限。':'登录已过期，请重新登录。');
        return;
      }
      if(!res.ok)throw new Error('monitor');
      snapshot=await res.json();
    }
    if(current!==seq)return;
    const active=new Set(snapshot.system.incidents.filter(e=>!e.end).map(e=>e.code+e.start));
    if([...active].some(key=>!lastActive.has(key)))sound();
    lastActive=active;
    data=snapshot;offline=false;
    onlineHistory.push(data.presence.total);
    if(onlineHistory.length>30)onlineHistory.shift();
    render();
  }catch(error){
    if(current!==seq)return;
    if(!offline)sound();
    offline=true;
    $('#bar').hidden=false;
    $('#bar').textContent='监控数据获取失败。'+(data?'页面保留上次结果，当前数值可能已过时。':'请检查网络和服务。');
    if(!data)$('#heading').textContent='连接失败';
    if(!demo){
      try{
        const health=await fetch('/api/health/ready',{signal:AbortSignal.timeout(3500),cache:'no-store'});
        if(current===seq&&health.status===503)$('#bar').textContent+=' 数据库就绪检查失败。';
      }catch{if(current===seq)$('#bar').textContent+=' 无法连接网站。';}
    }
  }finally{
    clearTimeout(timeout);
    if(current===seq){
      $('#reload').disabled=false;
      controls();
      if(auto)timer=setTimeout(refresh,10000);
    }
  }
}
function navigate(next){
  if(!data||!pages[next])return;
  page=next;
  if(next==='home'&&![7,30].includes(days)){days=7;refresh();}
  render();
  window.scrollTo(0,0);
}
function download(){
  const lines=[['日期',...groups[page].map(k=>labels[k])],...tableRows()];
  const csv='\uFEFF'+lines.map(row=>row.join(',')).join('\r\n');
  const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
  const a=document.createElement('a');
  a.href=url;a.download='WirelessAgent-'+(demo?'模拟数据-':'')+pages[page]+'-'+data.usage.start+'-'+data.usage.end+'.csv';
  a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);
}
document.addEventListener('click',async event=>{
  const btn=event.target.closest('button');
  if(!btn)return;
  const d=btn.dataset;
  if(d.page)navigate(d.page);
  if(d.days){days=Number(d.days);refresh();}
  if(d.filter){filter=d.filter;render();}
  if(d.do==='help')$('#guide').showModal();
  if(d.do==='close')$('#guide').close();
  if(d.do==='download')download();
  if(d.do==='sound'){
    if(audio){await audio.close();audio=null;}
    else{
      try{audio=new AudioContext();await audio.resume();sound();}
      catch{audio=null;alert('此浏览器无法启用声音。');}
    }
    render();
  }
});
$('#auth').onsubmit=async e=>{
  e.preventDefault();
  const form=e.currentTarget,button=form.querySelector('.primary');
  const body=Object.fromEntries(new FormData(form));
  button.disabled=true;
  $('#message').textContent='';
  try{
    const r=await fetch('/api/analytics/login',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body),signal:AbortSignal.timeout(10000),cache:'no-store'});
    if(!r.ok){
      $('#message').textContent=r.status===429?'尝试次数过多，请稍后再试。':r.status===403?'账号、密码或管理员权限不正确。':'登录失败，请稍后再试。';
      return;
    }
    const key=(await r.json()).access_token;
    sessionStorage.setItem(tabKey,key);start(key,'admin');
  } catch{$('#message').textContent='无法连接服务，请检查网络。';}
  finally{form.elements.password.value='';button.disabled=false;}
};
$('#auto').onclick=()=>{auto=!auto;clearTimeout(timer);controls();if(auto)refresh();};
$('#reload').innerHTML=icon('reload');$('#reload').onclick=refresh;
$('#help').innerHTML=icon('help')+'统计口径';
$('#bell').innerHTML=icon('alerts');$('#bell').onclick=()=>navigate('alerts');
$('#exit').innerHTML=icon('exit');$('#exit').onclick=()=>loginScreen('已退出监控后台。');
$('#workspace').onclick=()=>start(localStorage.getItem('token'),'workspace');
window.addEventListener('resize',()=>{if(data)document.querySelectorAll('.chart').forEach(draw);});
window.addEventListener('storage',e=>{if(source==='workspace'&&(e.key==='token'||!e.key))loginScreen('工作台登录状态已变化。');});
window.addEventListener('pageshow',e=>{if(e.persisted&&!demo)location.reload();});
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&auto&&data)refresh();});
if(demo){
  $('#demo').hidden=false;$('#previewLabel').hidden=false;$('#exit').hidden=true;
  $('#simulate').onclick=()=>{
    $('#simulate').textContent=demo.toggle()?'恢复接口':'模拟接口异常';refresh();
  };
  start('','preview');
}else if(location.hash==='#workspace'&&localStorage.getItem('token')){
  history.replaceState(null,'',location.pathname);
  start(localStorage.getItem('token'),'workspace');
}else if(sessionStorage.getItem(tabKey)){
  start(sessionStorage.getItem(tabKey),'admin');
}else loginScreen();
})();
