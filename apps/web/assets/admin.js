(() => {
'use strict';
const $ = s => document.querySelector(s);
const demo = window.waDemo;
const historyPreview=document.body.hasAttribute('data-history-preview');
const paths = {
  home:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  visits:'M3 3v18h18M7 15l4-4 3 2 6-7M15 6h5v5',
  history:'M3 12a9 9 0 1 0 3-6L3 9m0-5v5h5m4-2v5l3 2',
  usage:'M4 20V10h4v10zM10 20V4h4v16zM16 20v-7h4v7z',
  models:'M12 2l9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5',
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
const pages = {home:'实时概览',visits:'访问分析',usage:'功能使用',history:'历史统计',models:'模型配置',system:'网站接口',alerts:'告警中心'};
const labels = {visitors:'独立访客',accounts:'登录账号',views:'访问次数',logins:'登录次数',registrations:'新增注册',
  homepage_ms:'官网首页',ready_ms:'就绪接口',
  chat:'对话消息',work:'工作请求',uploads:'文件上传',requests:'请求次数',errors:'错误次数',latency_ms:'接口响应',db_ms:'数据库查询',
  guest_accounts:'新增游客账号',senders:'发言正式账号',guest_senders:'发言游客账号',messages:'用户消息',sessions:'新建会话'};
const blue='#325fe9',teal='#0aab90',purple='#805be0',amber='#e99630';
const colors = {visitors:blue,accounts:teal,views:blue,logins:purple,registrations:amber,chat:blue,work:purple,uploads:teal,
  homepage_ms:blue,ready_ms:teal,
  messages:blue,requests:blue,errors:amber,latency_ms:blue,db_ms:teal};
const groups = {visits:['visitors','accounts','views','logins','registrations'],usage:['chat','work','uploads'],
  history:['registrations','messages','sessions','senders','guest_senders','guest_accounts','uploads','visitors','views','accounts','logins']};
const build='__WA_REVISION__';
let streaming=false,retryAt=0;
let archive=null,historyPeriod='month',historyFailure=false;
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
  const daily=el.dataset.set==='daily',historical=el.dataset.set==='history',keys=el.dataset.fields.split(',');
  const points=historical?historicalPoints():daily?data.usage.daily:el.dataset.set==='probes'?data.checks:data.system.samples;
  const w=svg.clientWidth,h=svg.clientHeight;
  if(!w||!h) return;
  const top=13,bottom=h-28,left=w<380?37:46,right=w-20;
  const at=(d,k)=>daily&&(!data.usage.first_record||d.day<data.usage.first_record)?null:d[k];
  const values=points.flatMap(d=>keys.map(k=>at(d,k))).filter(Number.isFinite);
  const suffix=keys.some(key=>key.endsWith('_ms'))?' ms':'';
  const max=Math.max(1,...values);
  const roundTo=10**Math.floor(Math.log10(Math.max(1,max/4)));
  const step=roundTo*Math.ceil(max/4/roundTo);
  const x=i=>points.length<=1?(left+right)/2:left+i*(right-left)/(points.length-1);
  const y=v=>bottom-(bottom-top)*v/(step*4);
  const tick=d=>historical&&historyPeriod==='month'?d.day:daily||historical?d.day.slice(5).replace('-','/'):clock(d.time).slice(0,points.length<=6?8:5);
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
  if(!values.length) html+=text(w/2,h/2,'middle',historical?'暂无记录':'等待采样');
  svg.innerHTML=html+`<path class="guide" d="M0 ${top}V${bottom}" stroke="#8394ac" stroke-dasharray="3 3" visibility="hidden"/>`;
  const guide=svg.querySelector('.guide');
  tip.hidden=true;
  svg.onpointermove=e=>{
    if(!points.length)return;
    const i=Math.max(0, Math.min(points.length-1,Math.round((e.clientX-svg.getBoundingClientRect().left-left)/(right-left)*(points.length-1))));
    const d=points[i];
    guide.setAttribute('transform','translate('+x(i)+')');
    guide.setAttribute('visibility','visible');
    tip.textContent=[daily||historical?d.day:clock(d.time),...keys.map(k=>labels[k]+'   '+unit(at(d,k),suffix))].join('\n');
    tip.hidden=false;
    tip.style.left=Math.min(w-tip.offsetWidth,Math.max(0,x(i)+(x(i)>w/2?-tip.offsetWidth-9:9)))+'px';
  };
  svg.onpointerleave=()=>{tip.hidden=true;guide.setAttribute('visibility','hidden');};
}
function trafficSummary(totals){
  return `<section><div class="row"><h2>网站累计数据</h2>${demo?'':navButton('history','历史统计')}</div>
    ${trafficRows(totals)}
    <p class="note">按监控启用后已采集的事件统计。访客按浏览器去重，登录账号按正式账号去重。</p></section>`;
}
function trafficRows(totals){
  return ['visitors','views','accounts','logins'].map(key=>
    `<div class="row traffic"><span>${keyLabel(key)}</span><b>${totals[key]==null?'暂无记录':num(totals[key])}</b></div>`).join('');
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
const modelTime=m=>m?.checked_at?new Date(m.checked_at).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai',hour12:false}):'未核对';
const modelTitle=key=>key==='deepseek-v4-pro'?'DeepSeek V4 Pro':key||'待核实';
const modelMode=m=>m?.source==='runtime'?'运行时配置':m?.watch?'SSH 持续核对':m?'SSH 核对快照':'暂无核对结果';
function modelSummary(){
  const m=data.models;
  if(!m)return '';
  const g=m.gateway||{};
  const local=m.endpoint==='local'&&m.default==='openclaw/default';
  const target=local?(g.agent||g.default):m.default;
  return `<section class="modelBrief"><div>${icon('models')}<b>默认模型</b>
    <strong>${esc(modelTitle(target))}</strong></div><p>${modelMode(m)} · ${modelTime(m)} 北京时间</p>
    ${navButton('models','模型详情')}</section>`;
}
function modelPage(){
  const m=data.models;
  if(!m)return '<section><h2>暂无模型核对结果</h2><p>请检查服务器核对文件或 API 版本。页面不会使用代码默认值代替生产配置。</p></section>';
  const g=m.gateway||{}, r=m.recent, snapshot=m.source==='inspection';
  const alias=m.default==='openclaw/default'&&m.endpoint==='local';
  const model=alias?(g.agent||g.default):m.default;
  const endpoint=({local:'同机接口',custom:'自定义服务',unknown:'未确认'})[m.endpoint]||m.endpoint;
  const name=x=>esc(x||'未核实');
  const list=xs=>!Array.isArray(xs)?'未核实':xs.length?xs.map(name).join('、'):'未列出';
  const line=(key,val)=>`<div><dt>${key}</dt><dd>${val}</dd></div>`;
  const route=(label,title,detail)=>`<div><small>${label}</small><b>${name(title)}</b><p>${detail}</p></div>`;
  const source=snapshot?(m.model_source==='file'?'网站服务配置文件':m.model_source==='process'?'运行进程环境':'来源待核实'):'当前 API 进程';
  const check=g.status==='process_config'?'运行中网关对应的配置文件':g.status==='file_only'?'网关配置文件':g.status==='multiple'?'检测到多个配置，无法唯一确定':g.status==='not_local'?'未关联同机网关':'网关配置暂不可读';
  const aux=m.aux_active===false?'沿用请求配置':name(m.aux);
  const observed=r?.returned;
  const ambiguous=observed?.startsWith('openclaw');
  const differing=observed&&!ambiguous&&model&&!model.startsWith('openclaw')&&model!==observed;
  return `<section class="modelHero">
      <div class="modelTop"><h2>默认调用路径</h2><span>${modelMode(m)} · ${modelTime(m)} 北京时间</span></div>
      <div class="modelRoute">${route('网站请求',m.default,source)}
      ${icon('arrow')}${route('服务入口',alias?'OpenClaw':endpoint,alias?'同机网关 · 默认路由':'按网站配置访问')}
      ${icon('arrow')}${route(alias?'默认智能体模型':'请求的模型',modelTitle(model),model?name(model):'需核对上游配置')}</div>
      <p>${snapshot?'保留最近一次服务器只读核对结果。':'配置来自当前服务，网关配置约每 10 秒重新检查。'}用户自选模型、任务路由和失败重试可能改变单次请求使用的模型。</p>
    </section>
    ${m.newer_env||m.running===false?'<section class="modelWarn">服务未运行或配置文件晚于进程启动，当前生效值需要复核。</section>':''}
    <div class="equal modelDetails"><section><h2>网关配置</h2>
      <dl>${line('默认模型',name(g.default))}${line('默认智能体',name(g.agent))}${line('备用模型',list(g.fallbacks))}</dl><p>${check}</p>
    </section><section><h2>任务与工具</h2><dl>
      ${line('网站模型池',list(m.pool))}${snapshot?'':line('工作模式首选',name(m.work))}
      ${line('协议辅助模型',aux)}${line('DeepSeek 联网工具',m.web==null?'未核实':m.web?'允许按需请求':'已关闭')}</dl>
      <p>工具开关只表示允许请求。实际是否联网需查看服务方返回的证据。</p></section></div>
    <section class="modelEvents"><div class="modelTop"><h2>最近响应</h2><span>${r?'当前进程 · 近 5 分钟':'尚未接入正式站点的响应统计'}</span></div>
      ${r?`<div class="modelReadings"><div><small>完成响应</small><b>${num(r.completed)}</b></div>
        <div><small>其中携带联网工具</small><b>${num(r.search_requests)}</b></div>
        <div><small>最近响应的 model 字段</small><b>${r.completed?name(observed):'暂无响应'}</b></div>
        <div><small>上次响应时间</small><b>${r.at?clock(r.at,true):'—'}</b></div></div>
        <p>${differing?'响应标识与默认配置不同，请核对服务方映射或备用路由。':ambiguous?'上游仅返回网关别名，无法由此判断底层模型。':'按服务端默认接口、凭据和模型匹配，排除用户自定义接口。'}仅记录返回的标识，不保存对话内容。重启后重新统计。</p>`:
        '<p>本机核对读取配置，未读取用户对话或发起付费模型调用。当前无法据此确认每次请求的实际模型。</p>'}
    </section>`;
}
function overview(){
  const {usage:u,system:s,presence:p}=data;
  const t=u.daily.at(-1),sum=d=>d.chat+d.work+d.uploads;
  return `<div class="stats">
   ${card('当前在线',num(p.total),'登录 '+num(p.accounts)+'　游客 '+num(p.guests),'system',teal,onlineHistory)}
   ${card('今日独立访客',num(t.visitors),'访问 '+num(t.views)+' 次','users',blue,u.daily.map(d=>d.visitors))}
   ${card('今日登录账号',num(t.accounts),'新增注册 '+num(t.registrations)+' 个','person',purple,u.daily.map(d=>d.accounts))}
   ${card('今日功能使用',num(sum(t)),'对话与工作 '+num(t.chat+t.work)+' 次','chat',amber,u.daily.map(sum))}
  </div>
  ${modelSummary()}
  <div class="grid">${chart('访问与登录趋势',['visitors','accounts'],'daily',tabs({7:'近 7 天',30:'近 30 天'},days,'days'))}${trafficSummary(u.lifetime)}</div>
  <div class="equal">${breakdown(t,'今日功能分布')}
    <section><div class="row"><h2>最近告警</h2>${navButton('alerts','全部告警')}</div>
    ${s.incidents.slice(0,3).map(eventRow).join('')||empty}</section>
  </div>`;
}
function tableRows(){
  if(page==='history')return archive.daily.slice().reverse().map(row=>
    [row.day,...groups.history.map(key=>row[key]??'—')]);
  return data.usage.daily.slice().reverse().map(d=>[d.day,...groups[page].map(k=>
    !data.usage.first_record||d.day<data.usage.first_record?'—':d[k])]);
}
function historicalPoints(){
  if(historyPeriod==='day')return archive.daily;
  const months=new Map();
  for(const row of archive.daily){
    const day=row.day.slice(0,7);
    if(!months.has(day))months.set(day,{day});
    const month=months.get(day);
    for(const key of ['messages','registrations']){
      if(row[key]!=null)month[key]=(month[key]||0)+row[key];
    }
  }
  return [...months.values()];
}
function historyPage(){
  if(historyFailure)return '<section role="alert">历史数据加载失败，请点击右上角刷新重试。</section>';
  if(!archive)return '<section role="status">正在汇总网站历史数据…</section>';
  if(!archive.daily.length)return '<section>当前数据库还没有可统计的历史记录。</section>';
  const totals=archive.totals,backup=archive.source==='snapshot';
  const source=backup?esc(archive.snapshot_date)+' 服务器备份':'网站数据库 · 保留至今的记录';
  return `<div class="tableHead origin">
      <div><b>${source}</b><p>记录范围　${esc(archive.start)} 至 ${esc(archive.end)} · 北京时间${backup?' · 仅含这份备份中保存的数据':''}</p></div>
      ${backup?'<a href="https://wirelessagent.plus/assets/admin.html#workspace" target="_blank" rel="noopener noreferrer">打开线上监控 ↗</a>':'<small>进入本页或手动刷新时更新</small>'}
    </div>
    <div class="stats">
      ${card('正式账号',num(totals.registrations),'另有 '+num(totals.guest_accounts)+' 个游客账号','users',blue)}
      ${card('发过消息的正式账号',num(totals.senders),'另有 '+num(totals.guest_senders)+' 个游客账号发言','person',teal)}
      ${card('用户消息',num(totals.messages),'不含助手回复和系统消息','chat',purple)}
      ${card('会话总数',num(totals.sessions),'包含未发送消息的会话','history',amber)}
    </div>
    <div class="grid">
      ${chart('用户消息与新增注册',['messages','registrations'],'history',tabs({month:'按月',day:'按日'},historyPeriod,'period'))}
      <section><h2>访问与登录</h2>${trafficRows(totals)}
        <p class="note">${archive.traffic_start?'最早事件记录于 '+esc(archive.traffic_start)+'。按已采集的事件去重。':'当前数据源没有访问或登录事件。游客账号数和发言账号数不能用于推算访客或登录人数。'}</p>
      </section>
    </div>
    <section><div class="tableHead"><h2>每日明细</h2>${data.role==='admin'?'<button data-do="download">'+icon('down')+'导出 CSV</button>':''}</div>
    <p class="note">横线表示暂无记录。发言账号按现存会话的归属去重，不能跨日相加。已删除的记录无法统计。${backup?'备份不包含之后的活动，线上监控需要正式管理员权限。':''}</p>
    <div class="scroll"><table><thead><tr><th>日期</th>${groups.history.map(key=>'<th>'+labels[key]+'</th>').join('')}</tr></thead>
    <tbody>${tableRows().map(row=>'<tr>'+row.map(value=>'<td>'+esc(value)+'</td>').join('')+'</tr>').join('')}</tbody></table></div></section>`;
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
    <section><div class="tableHead"><h2>每日明细</h2>${data.role==='viewer'?'':'<button data-do="download">'+icon('down')+'导出 CSV</button>'}</div>
    <div class="scroll"><table><thead><tr><th>日期</th>${keys.map(k=>'<th>'+labels[k]+'</th>').join('')}</tr></thead>
    <tbody>${tableRows().map(row=>'<tr>'+row.map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')}</tbody></table></div>
    <p class="note">${visits?'周期人数按整个时间段去重。独立访客按浏览器识别，登录账号按正式账号识别。':'对话和工作在消息提交成功时计次，文件在上传成功时计次。'}
    ${u.first_record?'最早记录于 '+u.first_record+'。':'暂无统计记录。'}</p></section>`;
}
function systemPage(){
  if(data.archive)return websiteStatus();
  const s=data.system,p=s.samples.at(-1)||{};
  return `<div class="stats">
   ${card('数据库查询',unit(p.db_ms,' ms'),p.time?(p.db_ms==null?'连接失败':'最近一次连接探测'):'等待采样','db',teal)}
   ${card('平均响应',unit(p.latency_ms,' ms'),'最近 5 分钟 · 响应头','system',blue)}
   ${card('接口请求',num(p.requests),'最近 5 分钟','usage',purple)}
   ${card('接口错误率',unit(p.error_pct,'%'),'HTTP 5xx 共 '+num(p.errors)+' 次','warn',amber)}
   </div>
   ${chart('网站接口请求与错误',['requests','errors'],'system','<small>每个点统计此前 5 分钟</small>')}
   ${chart('响应时间',['latency_ms','db_ms'],'system','<small>单位为毫秒</small>')}
   <p>每 10 秒采样一次。接口请求包括网站内的各项操作，访问次数只统计打开或刷新主页。服务重启后重新采样。</p>`;
}
function websiteStatus(){
  const check=data.site_check;
  function statusCard(name,point,key){
    const value=!point?'检查中…':point.ok==null?'未能确认':point.ok?'正常':'响应异常';
    const detail=point?.status?'HTTP '+point.status+' · '+num(point.milliseconds)+' ms':point?'请求超时或连接失败':'等待网站响应';
    return card(name,value,detail,key,point?.ok?teal:amber);
  }
  return `<div class="tableHead origin"><div><b>wirelessagent.plus</b>
      <p>${check?'上次检查 '+clock(check.time,true)+' · 北京时间':'正在检查网站'}</p></div>
      <a href="https://wirelessagent.plus/" target="_blank" rel="noopener noreferrer">访问网站 ↗</a></div>
    <div class="equal">${statusCard('官网首页',check?.homepage,'home')}${statusCard('网站接口与数据库',check?.ready,'db')}</div>
    ${modelSummary()}
    <section class="officialAccess"><div><h2>在线人数、独立访客、登录与功能使用</h2>
      <p>需要官网监控权限。请在官网使用获授权的正式账号登录。</p></div>
      <a href="https://wirelessagent.plus/assets/admin.html#workspace" target="_blank" rel="noopener noreferrer">查看实时运营数据 ↗</a>
    </section>
    ${chart('网站响应时间',['homepage_ms','ready_ms'],'probes','<small>最近 60 次检查 · 毫秒</small>')}
    <p>在本页前台打开并启用自动刷新时，约每 10 秒检查一次官网首页及就绪接口。响应时间包含网络传输，连接超时会显示空缺。公开检查不计入工作台访客数。</p>`;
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
  const active=data.system?.incidents.filter(e=>!e.end)||[];
  const menu=data.archive?{system:'网站实时状态',models:'模型配置',history:'网站历史统计'}:pages;
  $('#auto').hidden=Boolean(data.archive&&page==='history');
  $('#bell').hidden=Boolean(data.archive);
  $('#heading').textContent=menu[page];
  $('#name').textContent=data.admin;
  $('#role').textContent=data.role==='viewer'?'只读成员':'管理员';
  $('#manageViewers').hidden=demo||data.role!=='admin';
  $('#avatar').textContent=data.admin?.slice(0,1)||'A';
  $('#nav').innerHTML=Object.entries(menu).filter(([key])=>!demo||!['history','models'].includes(key)).map(([k,title])=>
    `<button data-page="${k}" class="${k===page?'active':''}" ${k===page?'aria-current="page"':''}>${icon(k)}${title}${k==='alerts'&&active.length?'<i>'+active.length+'</i>':''}</button>`).join('');
  if(data.archive)$('#nav').insertAdjacentHTML('afterbegin','<a class="officialLink" href="https://wirelessagent.plus/assets/admin.html#workspace" target="_blank" rel="noopener noreferrer">'+icon('users')+'访客与登录 ↗</a>');
  $('#bell').classList.toggle('has',!!active.length);
  $('#stamp').textContent=data.archive?'WirelessAgent · wirelessagent.plus':'最后更新 '+clock(data.system.now,true);
  $('#footnote').textContent=page==='history'?'仅展示网站汇总数据 · 北京时间':data.archive?'北京时间 · 公开可用性检查':page==='home'?'在线人数按最近 90 秒估算 · 北京时间':'北京时间 · 每 10 秒刷新';
  if(data.archive&&page==='models'){
    $('#stamp').textContent='WirelessAgent · '+modelMode(data.models);
    $('#footnote').textContent=data.models?.watch?'约每 30 秒核对一次 · 北京时间':'本机保存的脱敏结果 · 北京时间';
  }
  if(!data.archive&&page!=='history'&&!demo){
    const valid=revision=>/^[a-f0-9]{40}$/.test(revision)?revision.slice(0,7):'未标记';
    const front=valid(build),api=valid(data.system.revision);
    $('#footnote').textContent='北京时间 · 前端 '+front+' · API '+api+(front!==api?' · 请核对版本':'');
  }
  if(!offline){
    const urgent=active.filter(e=>e.level==='critical');
    $('#bar').hidden=!urgent.length||page==='alerts';
    $('#bar').innerHTML=urgent.length?esc(urgent.map(e=>e.title).join('、'))+navButton('alerts','查看告警'):'';
  }
  const scroll=$('.scroll')?.scrollTop||0;
  const left=$('.scroll')?.scrollLeft||0;
  $('#content').innerHTML=({home:overview,visits:analysis,usage:analysis,history:historyPage,models:modelPage,system:systemPage,alerts})[page]();
  if($('.scroll'))$('.scroll').scrollTo(left,scroll);
  document.querySelectorAll('.chart').forEach(draw);
}
function controls(){
  $('#live').className=offline?'bad':auto?'':'off';
  $('#live').textContent=offline?'连接中断':page==='history'?(data?.archive?'历史备份':'历史汇总'):!auto?'已暂停':data?.archive?(page==='models'?modelMode(data.models):'公开检查'):demo?'演示中':streaming?'实时推送':retryAt>Date.now()?'轮询中':'同步中';
  $('#auto').innerHTML=icon(auto?'pause':'play')+(auto?'暂停刷新':'继续刷新');
  $('#auto').setAttribute('aria-pressed',String(auto));
}
function loginScreen(message=''){
  $('#viewers').close();
  $('#guide').close();
  $('#manageViewers').hidden=true;
  clearTimeout(timer);
  seq++;
  request?.abort();
  data=null;token='';source='admin';streaming=false;retryAt=0;
  archive=null;historyFailure=false;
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
  $('#auth').reset();byEmail=false;loginMode();
}
function start(key,mode){
  token=key;source=mode;
  $('#login').hidden=true;
  $('#shell').hidden=false;
  $('#heading').textContent='正在加载…';
  page=!demo&&location.hash==='#models'?'models':!demo&&location.hash==='#history'?'history':!demo&&location.hash==='#live'?'system':'home';days=7;auto=true;offline=false;
  controls();refresh();
}
function acceptSnapshot(snapshot){
  const active=new Set((snapshot.system?.incidents||[]).filter(e=>!e.end).map(e=>e.code+e.start));
  if([...active].some(key=>!lastActive.has(key)))sound();
  lastActive=active;data=snapshot;offline=false;
  if(data.presence)onlineHistory.push(data.presence.total);
  if(onlineHistory.length>30)onlineHistory.shift();
  render();controls();
}
async function receiveLive(current,controller){
  const url='/api/analytics/monitor/live?days='+days;
  let watchdog;
  function arm(){
    clearTimeout(watchdog);
    watchdog=setTimeout(()=>controller.abort(),18000);
  }
  try{
    arm();
    const response=await fetch(url,{headers:{Authorization:'Bearer '+token},signal:controller.signal,cache:'no-store',redirect:'error'});
    if(current!==seq)return;
    if([401,403].includes(response.status)){loginScreen('登录或监控权限失效，请重新登录。');return;}
    if(!response.ok||!response.headers.get('content-type')?.includes('text/event-stream'))throw Error();
    const reader=response.body.getReader(),decoder=new TextDecoder();
    let buffer='';
    while(current===seq){
      const {value,done}=await reader.read();
      if(current!==seq)return;
      if(done)throw Error();
      buffer+=decoder.decode(value,{stream:true});
      const frames=buffer.split(/\r?\n\r?\n/);
      buffer=frames.pop();
      for(const frame of frames){
        if(!frame.startsWith('data:'))continue;
        const snapshot=JSON.parse(frame.slice(5));
        if([401,403].includes(snapshot.status)){loginScreen('登录或监控权限失效，请重新登录。');return;}
        streaming=true;arm();acceptSnapshot(snapshot);
      }
    }
  }catch{
    if(current===seq){
      controller.abort();streaming=false;retryAt=Date.now()+30000;
      offline=true;$('#bar').hidden=false;$('#bar').textContent='实时连接中断，上次数据可能已过时。5 秒后重新查询。';
      controls();
    }
  }finally{clearTimeout(watchdog);}
}
async function refresh(reloadHistory=false){
  clearTimeout(timer);
  request?.abort();
  streaming=false;
  const current=++seq;
  if(document.hidden||(!token&&!demo))return;
  $('#live').textContent='正在同步';
  request=new AbortController();
  const controller=request;
  const timeout=setTimeout(()=>controller.abort(),8000);
  $('#reload').disabled=true;
  try{
    let snapshot;
    if(demo){
      snapshot=demo.snapshot(days);
    }else{
      const probe=page==='system'&&!document.hidden&&(!data||data.archive);
      const res=await fetch('/api/analytics/monitor?days='+days+(probe?'&probe=true':''),{
        headers:{Authorization:'Bearer '+token},signal:request.signal,cache:'no-store'
      });
      if(current!==seq)return;
      if(res.status===401||res.status===403){
        loginScreen(res.status===403?'当前账号没有监控权限。':'登录已过期，请重新登录。');
        return;
      }
      if(!res.ok)throw new Error('monitor');
      snapshot=await res.json();
      if(current!==seq)return;
      if(snapshot.archive){
        archive=snapshot.archive;
        if(!['system','models'].includes(page))page='history';
        historyFailure=false;
      }else if(page==='history'&&(reloadHistory||(!archive&&!historyFailure))){
        try{
          const historical=await fetch('/api/analytics/history',{
            headers:{Authorization:'Bearer '+token},signal:controller.signal,cache:'no-store'
          });
          if(current!==seq)return;
          if([401,403].includes(historical.status)){loginScreen('监控权限已失效，请重新登录。');return;}
          if(!historical.ok)throw new Error('history');
          const report=await historical.json();
          if(current!==seq)return;
          archive=report;historyFailure=false;
        }catch{
          if(current!==seq)return;
          archive=null;historyFailure=true;
        }
      }
    }
    if(current!==seq)return;
    acceptSnapshot(snapshot);
    if(!data.archive&&!demo&&page!=='history'&&auto&&Date.now()>=retryAt){
      clearTimeout(timeout);$('#reload').disabled=false;
      await receiveLive(current,controller);
    }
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
      if(auto&&!document.hidden)timer=setTimeout(refresh,retryAt>Date.now()?5000:10000);
    }
  }
}
function navigate(next){
  if(!data||!pages[next]||(data.archive&&!['history','system','models'].includes(next)))return;
  const fromHistory=page==='history';
  page=next;
  if(data.archive||page==='models'||location.hash==='#models')history.replaceState(null,'',page==='models'?'#models':page==='system'?'#live':page==='history'?'#history':location.pathname+location.search);
  if(data.archive&&['system','models'].includes(next))refresh();
  if(page==='history'&&!data.archive){archive=null;historyFailure=false;refresh(true);}
  if(next==='home'&&![7,30].includes(days)){days=7;refresh();}
  else if(!data.archive&&fromHistory&&next!=='history')refresh();
  render();controls();
  window.scrollTo(0,0);
}
function download(){
  if(data.role==='viewer')return;
  const range=page==='history'?archive:data.usage;
  const lines=[['日期',...groups[page].map(k=>labels[k])],...tableRows()];
  const csv='\uFEFF'+lines.map(row=>row.join(',')).join('\r\n');
  const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
  const a=document.createElement('a');
  a.href=url;a.download='WirelessAgent-'+(demo?'模拟数据-':data.archive?'历史备份-':'')+pages[page]+'-'+range.start+'-'+range.end+'.csv';
  a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);
}
document.addEventListener('click',async event=>{
  const btn=event.target.closest('button');
  if(!btn)return;
  const d=btn.dataset;
  if(d.page)navigate(d.page);
  if(d.days){days=Number(d.days);refresh();}
  if(d.filter){filter=d.filter;render();}
  if(d.period){historyPeriod=d.period;render();}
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
async function manageViewers(method='GET',body){
  if(data?.role!=='admin'||demo)return;
  const currentToken=token,dialog=$('#viewers'),status=$('#viewerMessage'),list=$('#viewerRows');
  const buttons=dialog.querySelectorAll('button:not(#closeViewers)');
  buttons.forEach(button=>button.disabled=true);
  status.textContent='正在处理…';
  try{
    const send=async(verb,payload)=>{
      const response=await fetch('/api/analytics/viewers',{
        method:verb,headers:{Authorization:'Bearer '+currentToken,'Content-Type':'application/json'},
        body:payload?JSON.stringify(payload):undefined,cache:'no-store',redirect:'error',signal:AbortSignal.timeout(8000)
      });
      if(currentToken!==token)throw Error();
      if([401,403].includes(response.status))loginScreen('请重新登录管理员账号。');
      if(!response.ok)throw Error();
      return response.json();
    };
    const changed=method!=='GET'?await send(method,body):null;
    const rows=await send('GET');
    if(currentToken!==token||!dialog.open)return;
    status.textContent=!changed?'共 '+rows.length+' 个成员账号':
      method==='POST'||body?.action==='reissue'?'新账号 '+changed.username+'，初始密码同账号。请在 24 小时内激活。':
      changed.enabled?'账号已启用，请重新登录。':'账号已停用，原有会话已失效。';
    list.replaceChildren();
    for(const viewer of rows){
      const row=document.createElement('div');
      row.className='row';
      const name=document.createElement('strong');
      name.textContent=viewer.username;
      const state=document.createElement('span');
      state.className=!viewer.enabled?'dim':viewer.pending?'pending':'good';
      state.textContent=!viewer.enabled?'已停用':viewer.expired?'已过期':viewer.pending?'待激活':'已启用';
      row.append(name,state);
      for(const action of ['reissue',viewer.enabled?'disable':'enable']){
        const button=document.createElement('button');
        button.textContent={disable:'停用',enable:'启用',reissue:'重新发号'}[action];
        button.onclick=()=>{
          const prompt=action==='reissue'?'确认重新发号？旧号立即失效，新号需要重新激活。':'确认'+button.textContent+'账号 '+viewer.username+'？';
          if(confirm(prompt))manageViewers('PATCH',{username:viewer.username,action});
        };
        row.append(button);
      }
      list.append(row);
    }
  }catch{
    if(dialog.open)status.textContent='未能确认账号状态，请重新打开列表核对。';
  }finally{buttons.forEach(button=>button.disabled=false);}
}
$('#manageViewers').onclick=()=>{$('#viewers').showModal();manageViewers();};
$('#closeViewers').onclick=()=>$('#viewers').close();
$('#viewers').onclose=()=>{$('#viewerRows').replaceChildren();$('#viewerMessage').textContent='';};
$('#issue').onclick=()=>manageViewers('POST');
let byEmail=false;
function loginMode(activate=false){
  const form=$('#auth'),fields=form.elements;
  $('#activation').hidden=!activate;
  fields.email.readOnly=fields.password.readOnly=activate;
  for(const field of [fields.new_password,fields.confirm]){
    field.disabled=!activate;field.required=activate;field.value='';
  }
  fields.email.type=byEmail?'email':'text';
  fields.email.inputMode=byEmail?'email':'numeric';
  fields.email.placeholder=byEmail?'已授权的官网邮箱':'14 位数字账号';
  fields.email.pattern=byEmail?'.+':'[1-9][0-9]{13}';
  form.querySelector('h1').textContent=activate?'设置登录密码':'登录监控后台';
  form.querySelector('p').textContent=activate?'初始密码仅供激活。设置新密码后才能查看网站数据。':
    historyPreview?'本机预览仅接受本机数字账号，初始密码同账号。查看官网状态和历史备份，请勿输入官网密码。':
    byEmail?'仅限已获得监控权限的官网管理员。':'请输入 14 位数字账号。首次登录时，初始密码与账号相同。';
  form.querySelector('.primary').textContent=activate?'修改密码并登录':'登录监控后台';
  $('#switchLogin').textContent=activate?'返回登录':byEmail?'使用数字账号':'使用官网授权邮箱';
  $('#switchLogin').hidden=historyPreview&&!activate;
  $('#workspace').hidden=historyPreview||activate||!localStorage.getItem('token');
  if(activate)fields.new_password.focus();
}
$('#switchLogin').onclick=()=>{
  if($('#activation').hidden)byEmail=!byEmail;
  $('#auth').reset();$('#message').textContent='';loginMode();
};
$('#auth').onsubmit=async event=>{
  event.preventDefault();
  const form=event.currentTarget,button=form.querySelector('.primary');
  const body=Object.fromEntries(new FormData(form));
  body.email=body.email.trim();
  if(body.new_password&&body.new_password!==body.confirm){
    $('#message').textContent='两次输入的新密码不一致。';return;
  }
  delete body.confirm;
  button.disabled=$('#switchLogin').disabled=true;
  $('#message').textContent='';
  try{
    const response=await fetch('/api/analytics/login',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body),signal:AbortSignal.timeout(10000),redirect:'error',cache:'no-store'});
    const result=await response.json().catch(()=>({}));
    if(!response.ok){
      $('#message').textContent=response.status===429?'尝试次数过多，请稍后再试。':
        response.status===422&&typeof result.detail==='string'?result.detail:'请核对账号、密码和监控权限。初始密码过期后请联系管理员重新发号。';
      if(response.status===403){form.elements.password.value='';loginMode();}
      return;
    }
    if(result.change_required){loginMode(true);return;}
    if(!result.access_token)throw Error();
    form.reset();loginMode();
    sessionStorage.setItem(tabKey,result.access_token);start(result.access_token,'admin');
  }catch{$('#message').textContent='无法确认登录状态，请检查网络后重试。';}
  finally{button.disabled=$('#switchLogin').disabled=false;}
};
$('#auto').onclick=()=>{auto=!auto;clearTimeout(timer);++seq;request?.abort();streaming=false;$('#reload').disabled=false;controls();if(auto)refresh();};
$('#reload').innerHTML=icon('reload');$('#reload').onclick=()=>refresh(true);
$('#help').innerHTML=icon('help')+'统计口径';
$('#bell').innerHTML=icon('alerts');$('#bell').onclick=()=>navigate('alerts');
$('#exit').innerHTML=icon('exit');$('#exit').onclick=()=>loginScreen('已退出监控后台。');
$('#workspace').onclick=()=>start(localStorage.getItem('token'),'workspace');
window.addEventListener('resize',()=>{if(data)document.querySelectorAll('.chart').forEach(draw);});
window.addEventListener('hashchange',()=>{
  if(location.hash==='#models')navigate('models');
  else if(data?.archive)navigate(location.hash==='#live'?'system':'history');
});
window.addEventListener('storage',e=>{if(source==='workspace'&&(e.key==='token'||!e.key))loginScreen('工作台登录状态已变化。');});
window.addEventListener('pageshow',e=>{if(e.persisted&&!demo)location.reload();});
document.addEventListener('visibilitychange',()=>{
  if(document.hidden){++seq;request?.abort();clearTimeout(timer);streaming=false;}
  else if((token||demo)&&(!data||auto))refresh();
});
if(demo){
  $('#demo').hidden=false;$('#previewLabel').hidden=false;$('#exit').hidden=true;
  $('#simulate').onclick=()=>{
    $('#simulate').textContent=demo.toggle()?'恢复接口':'模拟接口异常';refresh();
  };
  start('','preview');
}else if(!historyPreview&&location.hash==='#workspace'&&localStorage.getItem('token')){
  history.replaceState(null,'',location.pathname);
  start(localStorage.getItem('token'),'workspace');
}else if(sessionStorage.getItem(tabKey)){
  start(sessionStorage.getItem(tabKey),'admin');
}else loginScreen();
})();
