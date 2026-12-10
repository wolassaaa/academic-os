const assert=require('node:assert/strict'),path=require('node:path');
const M=require(path.resolve(process.argv[2],'src/academic_os/web/board/board-model.js'));
const now=new Date('2026-12-15T09:00:00+08:00');
const blocks=[
  {start:'2026-12-17T14:00:00+08:00',end:'2026-12-17T15:00:00+08:00'},
  {start:'2026-12-14T14:00:00+08:00',end:'2026-12-14T15:00:00+08:00'},
  {start:'2026-12-15T14:00:00+08:00',end:'2026-12-15T15:30:00+08:00'},
];
const item={scheduled_start:'2026-12-15T14:00:00+08:00',scheduled_end:'2026-12-15T15:30:00+08:00',study_blocks:blocks};
const plan=M.studyBlocks(item,now);
assert.deepEqual(plan.blocks.map(b=>b.start),[blocks[1].start,blocks[2].start,blocks[0].start],'blocks are listed in time order');
assert.deepEqual(plan.blocks.map(b=>b.state),['done','next','later'],'past blocks are done, the first unfinished one is next');
assert.deepEqual(plan.blocks.map(b=>b.minutes),[60,90,60]);
assert.equal(plan.total,3);
assert.equal(plan.remaining,2);
assert.equal(plan.next.start,blocks[2].start);
// a single schedule without study_blocks is one block
const single=M.studyBlocks({scheduled_start:'2026-12-16T10:00:00+08:00',scheduled_end:'2026-12-16T11:00:00+08:00'},now);
assert.equal(single.total,1);assert.equal(single.next.start,'2026-12-16T10:00:00+08:00');
// nothing scheduled, or malformed blocks, never throws
assert.deepEqual(M.studyBlocks({},now),{blocks:[],total:0,remaining:0,next:null});
assert.equal(M.studyBlocks({study_blocks:[{start:'bad',end:null},{start:'2026-12-16T10:00:00+08:00',end:'2026-12-16T11:00:00+08:00'}]},now).total,1);
assert.equal(M.studyBlocks({study_blocks:'constructor'},now).total,0);
console.log('PASS: every study block is listed in order with done/next/later state; single schedules and malformed data are safe.');
