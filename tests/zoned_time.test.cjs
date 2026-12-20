// The browser runs in one zone, the owner's deadlines live in the configured one: inputs must follow the configured zone.
process.env.TZ='Asia/Seoul';
const assert=require('node:assert/strict'),path=require('node:path');
const Z=require(path.resolve(process.argv[2],'src/academic_os/web/board/zoned-time.js'));
const R=require(path.resolve(process.argv[2],'src/academic_os/web/board/mail-review-model.js'));

// 01:30Z is 09:30 in Hong Kong and 10:30 in Seoul; the box shows what the table shows.
assert.equal(Z.toInput('2026-12-21T01:30:00Z','Asia/Hong_Kong'),'2026-12-21T09:30');
assert.equal(Z.toInput('2026-12-21T01:30:59.900Z','Asia/Hong_Kong'),'2026-12-21T09:30');
assert.equal(Z.toInput('',  'Asia/Hong_Kong'),'');
assert.equal(Z.toInput(null,'Asia/Hong_Kong'),'');
assert.equal(Z.toInput('garbage','Asia/Hong_Kong'),'');
// Typing Moodle's 23:59 (Hong Kong) stores 23:59 Hong Kong, not 23:59 Seoul (an hour early).
assert.equal(Z.fromInput('2026-12-21T23:59','Asia/Hong_Kong'),'2026-12-21T15:59:00.000Z');
assert.equal(Z.fromInput('2026-12-21T23:59','Asia/Seoul'),'2026-12-21T14:59:00.000Z');
assert.equal(Z.fromInput('','Asia/Hong_Kong'),null);
assert.equal(Z.toInput(Z.fromInput('2026-03-01T00:00','Asia/Hong_Kong'),'Asia/Hong_Kong'),'2026-03-01T00:00');
// Month, year and leap-day edges.
assert.equal(Z.fromInput('2028-02-29T00:30','Asia/Hong_Kong'),'2028-02-28T16:30:00.000Z');
assert.equal(Z.toInput('2026-12-31T16:30:00Z','Asia/Hong_Kong'),'2027-01-01T00:30');
assert.throws(()=>Z.fromInput('2026-02-30T12:00','Asia/Hong_Kong'),e=>e.code==='invalid');
assert.throws(()=>Z.fromInput('2026-12-21 23:59','Asia/Hong_Kong'),e=>e.code==='invalid');
// Daylight saving in the configured zone: a skipped time does not exist, a repeated one has two instants.
assert.deepEqual(Z.instants('2026-03-08T02:30','America/New_York'),[]);
assert.deepEqual(Z.instants('2026-11-01T01:30','America/New_York').map(t=>new Date(t).toISOString()),['2026-11-01T05:30:00.000Z','2026-11-01T06:30:00.000Z']);
assert.throws(()=>Z.fromInput('2026-03-08T02:30','America/New_York'),e=>e.code==='gap');
// A repeated hour resolves to the earlier instant: a deadline never moves later by accident.
assert.equal(Z.fromInput('2026-11-01T01:30','America/New_York'),'2026-11-01T05:30:00.000Z');
assert.equal(Z.toInput('2026-11-01T06:30:00Z','America/New_York'),'2026-11-01T01:30');
// Without a configured zone the browser zone is used, as before.
assert.equal(Z.toInput('2026-12-21T01:30:00Z'),'2026-12-21T10:30');

// Mail review in the board edits deadlines in the configured zone too.
const item={id:'a',title:'Fixture',version:3,source_due_at:'2026-12-21T01:30:00.000Z',evidence:[{source:'gmail:fixture'}],mail_review:{state:'pending',revision:0}};
assert.equal(R.localInput(item.source_due_at,'Asia/Hong_Kong'),'2026-12-21T09:30');
assert.equal(R.changes(item,{title:'Edited',local:'2026-12-21T09:30',exact:''},'Asia/Hong_Kong').source_due_at,item.source_due_at);
assert.equal(R.changes(item,{title:'Edited',local:'2026-12-21T23:59',exact:''},'Asia/Hong_Kong').source_due_at,'2026-12-21T15:59:00.000Z');
assert.throws(()=>R.changes(item,{title:'Edited',local:'2026-03-08T02:30',exact:''},'America/New_York'),e=>e.code==='time-gap');
assert.throws(()=>R.changes(item,{title:'Edited',local:'2026-11-01T01:30',exact:''},'America/New_York'),e=>e.code==='time-ambiguous');
console.log('PASS: datetime-local values follow the configured time zone (not the browser), with DST gaps and repeats handled.');
