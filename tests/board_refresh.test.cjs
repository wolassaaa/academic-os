const assert=require('node:assert/strict'),path=require('node:path');
const M=require(path.resolve(process.argv[2],'src/academic_os/web/board/board-model.js'));

// A dead backend is shown as stale data with the time it stopped, never as a quiet empty week.
const sameDay=new Date('2026-12-14T15:40:00+00:00');  // 23:40 in Hong Kong, the day the data stopped
assert.equal(M.staleStamp('2026-12-14T00:31:05+00:00','Asia/Hong_Kong',sameDay),'连不上 · 数据停在 08:31');
assert.equal(M.staleStamp('2026-12-14T15:05:00+00:00','Asia/Hong_Kong',sameDay),'连不上 · 数据停在 23:05');
// A tab left open across days: data from an earlier day carries its date, so it never looks minutes old.
assert.equal(M.staleStamp('2026-12-14T00:31:05+00:00','Asia/Hong_Kong',new Date('2026-12-15T00:40:00+00:00')),'连不上 · 数据停在 12/14 08:31');
assert.equal(M.staleStamp('2026-12-14T15:05:00+00:00','Asia/Hong_Kong',new Date('2026-12-14T16:10:00+00:00')),'连不上 · 数据停在 12/14 23:05');
assert.equal(M.staleStamp('not a date','Asia/Hong_Kong'),'连不上');
assert.equal(M.staleStamp(null,'Asia/Hong_Kong'),'连不上');

// No session yet is "please sign in"; only a session this page already had can have expired.
assert.equal(M.authNotice('auth',false),'请先登录。');
assert.equal(M.authNotice('auth',true),'登录已过期，请重新登录。');
assert.equal(M.authNotice('setup',false),'先在工作台初始化账户。');

// The login link brings the owner back to the same board page, in the form the workbench accepts as next=.
const next=href=>new URLSearchParams(href.slice(2)).get('next');
assert.equal(M.loginHref('/board/',''),'/?next=%2Fboard%2Findex.html');
assert.equal(next(M.loginHref('/board/index.html','')),'/board/index.html');
assert.equal(next(M.loginHref('/board/tasks.html','?range=week&q=%E4%BD%9C%E4%B8%9A')),'/board/tasks.html?range=week&q=%E4%BD%9C%E4%B8%9A');
assert.equal(next(M.loginHref('/board/task.html','?item=abc-1')),'/board/task.html?item=abc-1');
assert.equal(next(M.loginHref('/board/mail-detail.html','?key=school%3Aa')),'/board/mail-detail.html?key=school%3Aa');
// Anything unexpected falls back to the board itself rather than carrying it along.
assert.equal(next(M.loginHref('/elsewhere/x.html','')),'/board/index.html');
assert.equal(next(M.loginHref('/board/task.html','?item=<x>')),'/board/task.html');
for(const href of [M.loginHref('/board/',''),M.loginHref('/board/task.html','?item=abc-1'),M.loginHref('/board/tasks.html','?range=week&q=%E4%BD%9C%E4%B8%9A')])
  assert.match(next(href),/^\/board\/[a-z-]+\.html(\?[\w%=&.*~+-]*)?$/);

// "No source has ever synced" is different from "this week is empty"; unknown health claims nothing.
// Same rule as the morning brief (brief.source_gap): only a deadline source with a successful read counts.
const ok='2026-12-15T00:00:00+00:00';
assert.equal(M.sourceCoverage(null),'unknown');
assert.equal(M.sourceCoverage({}),'unknown');
assert.equal(M.sourceCoverage({sources:[]}),'none');
assert.equal(M.sourceCoverage({sources:[{id:'job:sources_sync',last_success:ok},{id:'job:calendar_sync',last_success:ok},{id:'notify:workbench',last_success:ok},{id:'calendar:write',last_success:ok}]}),'none');
assert.equal(M.sourceCoverage({sources:[{id:'job:sources_sync',last_success:ok},{id:'moodle',last_success:ok}]}),'some');
assert.equal(M.sourceCoverage({sources:[{id:'moodle:fixture',status:'partial',last_success:ok}]}),'some');
assert.equal(M.sourceCoverage({sources:[{id:'gmail:personal',status:'ok',last_success:ok}]}),'some');
// Only ever failed, or only a Google connection test or a local file: still nothing has synced.
assert.equal(M.sourceCoverage({sources:[{id:'moodle',status:'error',last_success:null}]}),'none');
assert.equal(M.sourceCoverage({sources:[{id:'google:personal',status:'ok',last_success:ok},{id:'local:ics',status:'ok',last_success:ok}]}),'none');
console.log('PASS: stale stamp, sign-in wording, login next= link, and no-source detection for the board.');
