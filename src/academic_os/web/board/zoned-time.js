/* <input type="datetime-local"> values read and written in the configured time zone, not the browser's.
   No DOM and no network: tests/zoned_time.test.cjs runs it in node. Without a zone the browser zone is used. */
(function(root){
  'use strict';
  class ZonedTimeError extends Error{constructor(code){super(code);this.code=code;}}
  const pad=n=>String(n).padStart(2,'0');
  const formats=new Map();
  function format(zone){
    const make=()=>new Intl.DateTimeFormat('en-US',{timeZone:zone||undefined,hourCycle:'h23',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'});
    if(!zone)return make();  // the browser zone can change while the page is open
    if(!formats.has(zone))formats.set(zone,make());
    return formats.get(zone);
  }
  function wall(ms,zone){const p={};for(const part of format(zone).formatToParts(new Date(ms)))p[part.type]=part.value;return {year:Number(p.year),month:Number(p.month),day:Number(p.day),hour:Number(p.hour)%24,minute:Number(p.minute),second:Number(p.second)};}
  // Minutes the zone is ahead of UTC at this instant.
  function offset(ms,zone){const w=wall(ms,zone),second=Math.floor(ms/1000)*1000;return Math.round((Date.UTC(w.year,w.month-1,w.day,w.hour,w.minute,w.second)-second)/60000);}
  function toInput(value,zone){
    if(!value)return '';const d=new Date(value);if(!Number.isFinite(d.getTime()))return '';
    const w=wall(d.getTime(),zone);return String(w.year).padStart(4,'0')+'-'+pad(w.month)+'-'+pad(w.day)+'T'+pad(w.hour)+':'+pad(w.minute);
  }
  // Every instant whose wall clock in the zone reads `local`: none in a skipped hour, two in a repeated one.
  function instants(local,zone){
    const m=/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(String(local||''));if(!m)throw new ZonedTimeError('invalid');
    const [year,month,day,hour,minute]=m.slice(1).map(Number),guess=Date.UTC(year,month-1,day,hour,minute);
    const check=new Date(guess);if(hour>23||minute>59||check.getUTCFullYear()!==year||check.getUTCMonth()!==month-1||check.getUTCDate()!==day)throw new ZonedTimeError('invalid');
    const found=new Set();
    for(const near of [guess-86400000,guess,guess+86400000]){const at=guess-offset(near,zone)*60000;if(toInput(at,zone)===local)found.add(at);}
    return [...found].sort((a,b)=>a-b);
  }
  // ISO instant for a wall-clock value; a repeated hour takes the earlier instant, so a deadline never moves later.
  function fromInput(local,zone){
    if(!local)return null;const found=instants(local,zone);if(!found.length)throw new ZonedTimeError('gap');
    return new Date(found[0]).toISOString();
  }
  const api={toInput,fromInput,instants,ZonedTimeError};
  if(typeof module!=='undefined'&&module.exports)module.exports=api;
  else root.AcademicZonedTime=api;
})(typeof globalThis!=='undefined'?globalThis:this);
