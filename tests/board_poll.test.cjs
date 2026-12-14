// The board's quiet 60 s re-read (service-controller.js) never undoes an owner decision made while it was in flight,
// and it redraws when only the source health changed. Fake DOM, synthetic data.
const assert=require('node:assert/strict'),path=require('node:path');
const repo=process.argv[2];
const file=name=>path.resolve(repo,'src/academic_os/web/board',name);
class El{constructor(tag){this.tagName=String(tag).toUpperCase();this.dataset={};this.children=[];this.listeners={};this.hidden=false;this.textContent='';this.open=false;this.returnValue='';this.disabled=false;}
  setAttribute(k,v){this[k]=v;} getAttribute(k){return this[k];} append(...c){this.children.push(...c);} before(){} after(){} replaceChildren(...c){this.children=c;}
  addEventListener(t,f){(this.listeners[t]||=[]).push(f);} focus(){} contains(){return false;}
  showModal(){this.open=true;} close(value){if(!this.open)return;this.open=false;if(value!==undefined)this.returnValue=value;(this.listeners.close||[]).forEach(f=>f());}
  click(){(this.listeners.click||[]).forEach(f=>f({currentTarget:this}));}}
const tick=async(n=10)=>{for(let i=0;i<n;i++)await new Promise(r=>setTimeout(r,0));};
const deferred=()=>{let resolve;const p=new Promise(r=>resolve=r);p.resolve=resolve;return p;};

function boot(adapter){
  const dialogs=[],main=new El('main'),intervals=[],drawn=[];
  global.document={body:new El('body'),visibilityState:'visible',
    createElement(t){const e=new El(t);if(t==='dialog')dialogs.push(e);return e;},
    querySelector(s){if(s==='main.dashboard')return main;if(s==='dialog[open]')return dialogs.find(d=>d.open)||null;return s==='.workarea'||s==='.service-status'?new El('div'):null;},
    querySelectorAll(){return [];},addEventListener(){}};
  global.location={href:'http://127.0.0.1:9/board/index.html',search:'',pathname:'/board/index.html'};
  global.setInterval=f=>{intervals.push(f);return 1;};global.addEventListener=()=>{};
  for(const name of Object.keys(globalThis).filter(k=>k.startsWith('AcademicService')||k.startsWith('AcademicBoard')||k==='AcademicFocus'||k==='AcademicCompletion'))delete globalThis[name];
  global.AcademicBoardModel=require(file('board-model.js'));
  global.AcademicServiceAdapter=adapter;
  global.AcademicBoardRefresh=s=>drawn.push(s);
  for(const name of ['service-controller.js','service-actions.js','focus-actions.js']){delete require.cache[file(name)];require(file(name));}
  return {dialogs,intervals,drawn};
}

function snapshot(server){
  return {mode:'service',now:'2026-12-15T02:00:00Z',timezone:'Asia/Hong_Kong',
    items:[{id:'it-1',title:'Essay',status:server.status,version:server.version,source_due_at:'2026-12-20T15:59:00Z'}],
    focusPrefs:{revision:server.revision,choices:{...server.choices}},canFocus:true,canComplete:true,remote:false,remoteFull:false,
    username:'fixture',health:server.health,healthUnavailable:false};
}

function service(){
  const server={status:'pending',version:1,choices:{},revision:0,health:{sources:[]}};let next=null;
  const adapter={
    load(){const answer=next||Promise.resolve(snapshot(server));next=null;return answer;},
    hold(){next=deferred();return next;},
    async setFocus(id,mode,revision){if(revision!==server.revision)throw Object.assign(new Error('conflict'),{code:'conflict'});server.choices={...server.choices,[id]:mode};server.revision+=1;return {revision:server.revision,choices:{...server.choices}};},
    async complete(item){if(item.version!==server.version)throw Object.assign(new Error('conflict'),{code:'conflict'});server.status='completed';server.version+=1;return {id:item.id,status:'completed',version:server.version};},
  };
  return {server,adapter};
}

(async()=>{
  // 1) Focus: the 60 s re-read was answered before the owner chose "设为重点" but arrives after it.
  {
    const {server,adapter}=service();const page=boot(adapter);
    await AcademicBoardData.load();await tick();
    const before=snapshot(server),late=adapter.hold();
    page.intervals[0]();await tick();
    AcademicFocus.set('it-1','focus');await tick();
    assert.deepEqual(server.choices,{'it-1':'focus'});
    late.resolve(before);await tick();
    assert.deepEqual(page.drawn.at(-1).focusPrefs,{revision:1,choices:{'it-1':'focus'}});
    assert.equal(AcademicServiceCurrent().focusPrefs.revision,1);
    AcademicFocus.set('it-1','pool');await tick();  // the next choice is built from the decision, not the old read
    assert.deepEqual(server.choices,{'it-1':'pool'});assert.equal(server.revision,2);
  }
  // 2) Completion: the same with "标记完成".
  {
    const {server,adapter}=service();const page=boot(adapter);
    await AcademicBoardData.load();await tick();
    const before=snapshot(server),late=adapter.hold();
    page.intervals[0]();await tick();
    AcademicCompletion.request(AcademicServiceCurrent().items[0],new El('button'));
    page.dialogs[0].children.find(c=>c.tagName==='DIV').children.find(b=>b.textContent==='确认完成').click();await tick();
    assert.equal(server.status,'completed');
    late.resolve(before);await tick();
    assert.deepEqual([page.drawn.at(-1).items[0].status,page.drawn.at(-1).items[0].version],['completed',2]);
    assert.equal(AcademicServiceCurrent().items[0].status,'completed');
  }
  // 3) Only the health changed (a first Moodle sync with no assignments): the board still redraws, so it stops
  // saying that no source has ever synced.
  {
    const {server,adapter}=service();server.health={sources:[{id:'moodle',status:'error',last_success:null}]};
    const page=boot(adapter);
    await AcademicBoardData.load();await tick();
    assert.equal(AcademicBoardModel.sourceCoverage(page.drawn.at(-1).health),'none');
    server.health={sources:[{id:'moodle',status:'ok',last_success:'2026-12-15T02:03:00Z'}]};
    page.intervals[0]();await tick();
    assert.equal(AcademicBoardModel.sourceCoverage(page.drawn.at(-1).health),'some');
    const count=page.drawn.length;page.intervals[0]();await tick();
    assert.equal(page.drawn.length,count);  // nothing drawn changed: no redraw
  }
  console.log('PASS: a background re-read never undoes an owner decision, and a health-only change is redrawn.');
})().catch(e=>{console.error(e);process.exitCode=1;});
