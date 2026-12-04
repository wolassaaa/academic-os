const assert=require('node:assert/strict'),path=require('node:path');
const M=require(path.resolve(process.argv[2],'src/academic_os/web/board/now-model.js'));

// Any 401 sends the page to login; a 404 means the remote end does not offer the data; anything else unusable is "offline".
assert.equal(M.classify([{status:200},{status:200},{status:200}]),'ok');
assert.equal(M.classify([{status:200},{status:401},{error:true}]),'auth');
assert.equal(M.classify([{status:200},{status:404},{status:200}]),'unavailable');
assert.equal(M.classify([{status:200},{error:true},{status:200}]),'offline');
assert.equal(M.classify([{status:200},{status:502},{status:200}]),'offline');
assert.equal(M.classify([{status:200},{status:200,error:true},{status:200}]),'offline');
assert.equal(M.loginUrl(),'/?next=%2Fboard%2Fnow.html');

const context={timezone:'Asia/Hong_Kong',now:'2026-12-14T00:30:00+00:00'};  // 08:30 in Hong Kong
const brief={health:'正常',mail_pending:2,missed_checkins:[{item_id:'a',title:'Essay',start:'2026-12-13T02:00:00+00:00'}],
  today_blocks:[{item_id:'a',title:'Essay',course:'WRIT1001',start:'2026-12-14T00:00:00+00:00',end:'2026-12-14T01:00:00+00:00'},
    {item_id:'b',title:'Lab report',course:'',start:'2026-12-14T06:00:00+00:00',end:'2026-12-14T07:30:00+00:00'}],
  due_72h:[{item_id:'a',title:'Essay',course:'WRIT1001',due_at:'2026-12-14T10:30:00+00:00',hours_remaining:10,scheduled:true},
    {item_id:'c',title:'Quiz 4',course:'MATH1010',due_at:'2026-12-16T00:00:00+00:00',hours_remaining:47.5,scheduled:false}]};
const digest={missing:[{id:'d',title:'Problem set 3',course:'MATH1010',due_at:'2026-12-11T15:59:00+00:00',hours_remaining:-56.5}]};
const view=M.view(brief,digest,context,'2026-12-14T00:31:05+00:00');
assert.equal(view.stamp,'更新于 08:31');
assert.match(view.date,/12月14日/);
assert.deepEqual(view.health,{ok:true,text:'正常'});
assert.deepEqual(view.blocks.map(b=>[b.time,b.phase,b.href]),[['08:00–09:00','current','task.html?item=a'],['14:00–15:30','next','task.html?item=b']]);
assert.deepEqual(view.due.map(d=>[d.left,d.urgent,d.scheduled]),[['剩 10 小时',true,true],['剩 48 小时',false,false]]);
assert.equal(view.due[0].when,'周一 18:30');
assert.equal(view.missing[0].when,'周五 23:59');
assert.deepEqual(view.missing.map(m=>[m.late,m.href]),[['逾期 2 天','task.html?item=d']]);
assert.equal(view.mail,2);assert.equal(view.missed,1);

assert.equal(M.remaining(0.4),'剩不到 1 小时');
assert.equal(M.remaining(NaN),'剩余时间未知');
assert.equal(M.overdue(-0.5),'刚过截止');
assert.equal(M.overdue(-5),'逾期 5 小时');
assert.equal(M.itemHref('x&y=1'),'task.html?item=x%26y%3D1');
assert.equal(M.view({...brief,health:'后台未运行'},digest,context,context.now).health.ok,false);

// Malformed data never renders as if it were current.
assert.throws(()=>M.view({...brief,due_72h:null},digest,context,context.now),/schema/);
assert.throws(()=>M.view(brief,{},context,context.now),/schema/);
assert.throws(()=>M.view(brief,digest,{timezone:'Asia/Hong_Kong',now:'not a date'},context.now),/schema/);
assert.equal(M.staleStamp(null),'连不上');
assert.equal(M.staleStamp(view),'连不上 · 数据停在 08:31');
console.log('PASS: now page states (live/auth/unavailable/offline), remaining hours, overdue and stale labels.');
