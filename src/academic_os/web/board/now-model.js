/* View logic for the resident "now" page. No DOM and no network: tests/board_now.test.cjs runs it in node. */
(function(root){
  'use strict';
  const HOUR=3600000;
  const LIMITS={blocks:4,due:4,missing:3};
  const valid=value=>Number.isFinite(new Date(value).getTime());
  function format(value,timezone,options){return valid(value)?new Intl.DateTimeFormat('zh-CN',{timeZone:timezone,...options}).format(new Date(value)):'';}
  function clock(value,timezone){return format(value,timezone,{hour:'2-digit',minute:'2-digit',hourCycle:'h23'})||'--:--';}
  function day(value,timezone){return format(value,timezone,{month:'long',day:'numeric',weekday:'short'});}
  function when(value,timezone){return format(value,timezone,{weekday:'short',hour:'2-digit',minute:'2-digit',hourCycle:'h23'})||'时间待核对';}
  function remaining(hours){
    if(!Number.isFinite(hours))return '剩余时间未知';
    if(hours<1)return '剩不到 1 小时';
    return '剩 '+Math.round(hours)+' 小时';
  }
  function overdue(hours){
    if(!Number.isFinite(hours))return '已过截止';
    const late=-hours;
    if(late<1)return '刚过截止';
    if(late<48)return '逾期 '+Math.round(late)+' 小时';
    return '逾期 '+Math.floor(late/24)+' 天';
  }
  function itemHref(id){return 'task.html?'+new URLSearchParams({item:String(id)});}
  function hoursUntil(due,now,fallback){return valid(due)?(new Date(due).getTime()-now)/HOUR:Number(fallback);}
  function text(value){return typeof value==='string'?value:'';}
  // One result per request: {status} for an HTTP answer, {error:true} when nothing usable came back.
  function classify(results){
    if(results.some(r=>r&&r.status===401))return 'auth';
    if(results.some(r=>r&&r.status===404))return 'unavailable';
    if(results.some(r=>!r||r.error||!(r.status>=200&&r.status<300)))return 'offline';
    return 'ok';
  }
  function view(brief,digest,context,fetchedAt){
    const ok=brief&&Array.isArray(brief.today_blocks)&&Array.isArray(brief.due_72h)&&Array.isArray(brief.missed_checkins)&&Number.isInteger(brief.mail_pending)&&typeof brief.health==='string'
      &&digest&&Array.isArray(digest.missing)&&context&&typeof context.timezone==='string'&&valid(context.now);
    if(!ok)throw new Error('schema');
    const timezone=context.timezone,now=new Date(context.now).getTime();
    const blocks=brief.today_blocks.map(b=>{const start=new Date(b.start).getTime(),end=new Date(b.end).getTime();
      return {title:text(b.title),course:text(b.course),href:itemHref(b.item_id),time:clock(b.start,timezone)+'–'+clock(b.end,timezone),
        phase:end<=now?'past':start<=now?'current':'next'};});
    const due=brief.due_72h.map(d=>{const hours=hoursUntil(d.due_at,now,d.hours_remaining);
      return {title:text(d.title),course:text(d.course),href:itemHref(d.item_id),left:remaining(hours),when:when(d.due_at,timezone),urgent:hours<24,scheduled:!!d.scheduled};});
    const missing=digest.missing.map(m=>({title:text(m.title),course:text(m.course),href:itemHref(m.id),late:overdue(hoursUntil(m.due_at,now,m.hours_remaining)),when:when(m.due_at,timezone)}));
    return {date:day(context.now,timezone),stamp:'更新于 '+clock(fetchedAt,timezone),fetchedAt,timezone,
      health:{ok:brief.health==='正常',text:brief.health},blocks,due,missing,mail:brief.mail_pending,missed:brief.missed_checkins.length};
  }
  function staleStamp(last){return last?'连不上 · 数据停在 '+clock(last.fetchedAt,last.timezone):'连不上';}
  function loginUrl(){return '/?'+new URLSearchParams({next:'/board/now.html'});}
  const api={LIMITS,classify,view,clock,remaining,overdue,itemHref,staleStamp,loginUrl};
  if(typeof module!=='undefined'&&module.exports)module.exports=api;
  else root.AcademicNowModel=api;
})(typeof globalThis!=='undefined'?globalThis:this);
