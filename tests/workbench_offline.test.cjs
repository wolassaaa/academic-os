// The workbench (web/app.js) going offline never wipes what the owner typed but has not saved, or is typing:
// like a timed refresh, it then only updates the connection line. Synthetic state, no browser.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const app=fs.readFileSync(path.resolve(process.argv[2],'src/academic_os/web/app.js'),'utf8');
const found=app.match(/window\.addEventListener\('offline',(\(\)=>\{.*?\})\);\n/);
assert.ok(found,'app.js must handle the offline event');
function offline({unsaved=false,dialogOpen=false,focused='BODY'}={}){
  const calls=[],state={offline:false,unsaved};
  const handler=new Function('state','dialog','document','renderPage','updateConnection','return '+found[1])(
    state,{open:dialogOpen},{activeElement:{tagName:focused}},()=>calls.push('render'),()=>calls.push('connection'));
  handler();
  return {calls,offline:state.offline};
}
assert.deepEqual(offline(),{calls:['render'],offline:true});
for(const situation of [{unsaved:true},{dialogOpen:true},{focused:'INPUT'},{focused:'TEXTAREA'},{focused:'SELECT'}])
  assert.deepEqual(offline(situation),{calls:['connection'],offline:true},JSON.stringify(situation));
console.log('PASS: going offline keeps unsaved or in-progress input and only marks the connection.');
