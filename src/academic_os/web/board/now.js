/* The resident "now" page: live data every 60 seconds; when Academic OS cannot be reached it says so and never
   passes older data off as current. Data lives only in memory; the service worker keeps the page shell only. */
(function(){
  'use strict';
  const M=globalThis.AcademicNowModel;
  const REFRESH=60000,TIMEOUT=15000;
  const $=id=>document.getElementById(id);
  let last=null,busy=false;

  if('serviceWorker' in navigator)navigator.serviceWorker.register('now-sw.js',{scope:'now'}).catch(()=>{});

  function el(tag,cls,...children){const node=document.createElement(tag);if(cls)node.className=cls;for(const child of children)if(child!=null&&child!=='')node.append(child);return node;}
  async function get(path){
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),TIMEOUT);
    try{
      const response=await fetch('/api/v1/'+path,{credentials:'same-origin',cache:'no-store',headers:{Accept:'application/json'},signal:controller.signal});
      if(!response.ok)return {status:response.status};
      try{return {status:response.status,body:await response.json()};}catch{return {status:response.status,error:true};}
    }catch{return {error:true};}
    finally{clearTimeout(timer);}
  }
  function notice(title,text,{retry=false,link=null}={}){
    $('now-alert').hidden=false;$('now-alert-title').textContent=title;$('now-alert-text').textContent=text;$('now-retry').hidden=!retry;
    const a=$('now-alert-link');a.hidden=!link;if(link){a.textContent=link.text;a.href=link.href;}
  }
  function setState(state){document.body.dataset.state=state;}
  function unreachable(reason){
    setState(last?'stale':'offline');
    $('now-data').hidden=!last;
    $('now-stamp').textContent=M.staleStamp(last);
    const title=reason==='schema'?'读取失败':'连不上 Academic OS';
    const detail=reason==='schema'?'返回的数据不完整，会自动重试。':'请确认电脑开着、Academic OS 在运行、这台设备的 Tailscale 已连接。';
    notice(title,last?'下面是 '+M.clock(last.fetchedAt,last.timezone)+' 的旧数据，不代表现在。'+detail:detail,{retry:true});
  }
  function unavailable(){
    last=null;setState('unavailable');$('now-data').hidden=true;$('now-stamp').textContent='不可用';
    notice('这里看不到“现在”页','远程只读模式不提供这些数据。在运行 Academic OS 的电脑上把 remote_access 设为 "full"，并用 tailscale serve 访问。',{link:{text:'打开概览',href:'index.html'}});
  }
  function more(count,href){return count>0?el('li','now-more',Object.assign(el('a','','还有 '+count+' 项'),{href})):null;}
  function list(id,entries,limit,row,overflowHref){
    const root=$(id),shown=entries.slice(0,limit);
    root.replaceChildren(...shown.map(entry=>{const a=row(entry);a.href=entry.href;return el('li','',a);}));
    const extra=more(entries.length-shown.length,overflowHref);if(extra)root.append(extra);
    $(id.replace('list-','empty-')).hidden=entries.length>0;
  }
  function sub(...parts){return el('span','now-sub',...parts.filter(Boolean).flatMap((part,i)=>i?[' · ',part]:[part]));}
  function count(id,value,alarm){const node=$(id);node.querySelector('b').textContent=String(value);node.classList.toggle('is-zero',value===0);node.classList.toggle('is-alarm',!!alarm&&value>0);}
  function render(model){
    setState('live');$('now-alert').hidden=true;$('now-data').hidden=false;
    $('now-date').textContent=model.date;$('now-stamp').textContent=model.stamp;
    const health=$('now-health');health.hidden=model.health.ok;health.textContent=model.health.ok?'':'系统有问题：'+model.health.text;
    $('now-health-ok').hidden=!model.health.ok;
    count('count-due',model.due.length,model.due.some(d=>d.urgent));count('count-missing',model.missing.length,true);count('count-mail',model.mail,false);
    list('list-blocks',model.blocks,M.LIMITS.blocks,b=>el('a','now-row '+b.phase,el('span','now-lead',b.time),el('span','now-title',b.title),sub(b.course,b.phase==='current'?'进行中':'')),'index.html');
    list('list-due',model.due,M.LIMITS.due,d=>el('a','now-row',el('span','now-lead'+(d.urgent?' is-urgent':''),d.left),el('span','now-title',d.title),
      sub(d.course,d.when,el('span','now-tag'+(d.scheduled?' is-ok':''),d.scheduled?'已安排':'未安排'))),'index.html');
    list('list-missing',model.missing,M.LIMITS.missing,m=>el('a','now-row',el('span','now-lead is-late',m.late),el('span','now-title',m.title),sub(m.course,m.when)),'tasks.html');
    const missed=$('note-missed');missed.hidden=!model.missed;missed.textContent=model.missed?'昨天有 '+model.missed+' 个学习块还没打卡':'';
  }
  async function refresh(){
    if(busy)return;busy=true;document.body.setAttribute('aria-busy','true');
    try{
      const results=await Promise.all(['board-context','brief/morning','digest/weekly'].map(get));
      const state=M.classify(results);
      if(state==='auth'){location.replace(M.loginUrl());return;}
      if(state==='unavailable'){unavailable();return;}
      if(state!=='ok'){unreachable('offline');return;}
      let model;
      try{model=M.view(results[1].body,results[2].body,results[0].body,new Date().toISOString());}catch{unreachable('schema');return;}
      last=model;render(model);
    }finally{busy=false;document.body.removeAttribute('aria-busy');}
  }
  $('now-retry').addEventListener('click',refresh);
  document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')refresh();});
  window.addEventListener('online',refresh);
  window.addEventListener('pageshow',event=>{if(event.persisted)refresh();});
  setInterval(()=>{if(document.visibilityState!=='hidden')refresh();},REFRESH);
  refresh();
})();
