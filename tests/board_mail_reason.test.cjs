const assert=require('node:assert/strict'),path=require('node:path');
const R=require(path.resolve(process.argv[2],'src/academic_os/web/board/mail-review-model.js'));
const {create}=require(path.resolve(process.argv[2],'src/academic_os/web/board/mail-adapter.js'));
const item={id:'c1',title:'Fixture',course:'',version:2,source_due_at:null,evidence:[{source:'gmail:fixture'}],mail_review:{state:'pending',revision:0},
  mail_reason:{summary:'发件人是学校地址；标题有“quiz”',suggestion:{action:'confirm',text:'建成待办，截止 12月20日 18:00'}}};
// One line for why, one for the suggested action; nothing when the server sent no reason.
assert.deepEqual(R.reasonLines(item),{why:'为什么进来：发件人是学校地址；标题有“quiz”',suggest:'建议：建成待办，截止 12月20日 18:00',action:'confirm'});
assert.equal(R.reasonLines({...item,mail_reason:undefined}),null);
assert.equal(R.reasonLines({...item,mail_reason:{summary:'x',suggestion:{action:'delete-all',text:'y'}}}).action,'review');
// The course is part of the confirm payload only when the form has the field; trimmed and bounded.
assert.deepEqual(R.changes(item,{title:'T',local:'',exact:'',course:'  ABCD1234 '}),{title:'T',source_due_at:null,course:'ABCD1234'});
assert.equal('course' in R.changes(item,{title:'T',local:'',exact:''}),false);
assert.throws(()=>R.changes(item,{title:'T',local:'',exact:'',course:'x'.repeat(201)}),e=>e.code==='course');
// Outcome labels: edited confirm names the fields, ignore names the reason.
assert.equal(R.outcome({mail_review:{state:'confirmed',edited_fields:['title','source_due_at']}}),'修改后确认 · 改了标题、截止');
assert.equal(R.outcome({mail_review:{state:'ignored',ignore_reason:'duplicate'}}),'已驳回 · 重复');
assert.equal(R.outcome({mail_review:{state:'confirmed'}}),'');
assert.deepEqual(R.IGNORE_REASONS.map(r=>r[0]),['','not_task','duplicate','handled','other']);
const calls=[];
const transport=async(url,o)=>{calls.push([url,o]);if(url.endsWith('/session'))return{ok:true,status:200,json:async()=>({authenticated:true,remote:false,username:'fixture',csrf_token:'csrf-fixture'})};return{ok:true,status:200,json:async()=>({...item,version:3,mail_review:{state:'ignored',revision:1,ignore_reason:'not_task'}})};};
(async()=>{
  const a=create(transport);await a.session();
  await a.review(item,'ignore',{},'key-1','fixture','not_task');
  assert.deepEqual(JSON.parse(calls.at(-1)[1].body),{action:'ignore',expected_version:2,changes:{},reason:'not_task'});
  const n=calls.length;
  await assert.rejects(a.review(item,'ignore',{},'key-2','fixture','spam'),e=>e.code==='invalid');
  await assert.rejects(a.review(item,'confirm',{},'key-3','fixture','duplicate'),e=>e.code==='invalid');
  assert.equal(calls.length,n);
  console.log('PASS: candidate reason/suggestion lines, course in confirm payload, edited/ignore outcome labels, ignore reason sent and validated.');
})().catch(e=>{console.error(e);process.exitCode=1});
