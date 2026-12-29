const test=require('node:test'), assert=require('node:assert/strict');
const vm=require('node:vm'), fs=require('node:fs');
const script=fs.readFileSync(__dirname+'/../app/estate-outage.js','utf8');
function display(origin,flags={}){
  let now=Date.UTC(2026,11,28,19), poll, tick, visible=false;
  const nodes={}, banner={hidden:false}, store=new Map();
  const root={getElementById:()=>({append(){}}),querySelector:q=>nodes[q]??={}};
  const body={append(){visible=true}};
  const document={body,head:{append:style=>nodes.css=style},getElementById:id=>id==='offline'?banner:{textContent:'Updated'},
    querySelector:q=>q==='#stage > *'?{}:null,
    createElementNS:()=>({setAttribute(){},style:{}}),
    createElement:()=>({style:{},attachShadow:()=>root,isConnected:true,remove(){visible=false}})};
  const context={document,window:{},location:{origin,pathname:'/'},Date:{now:()=>now},AbortSignal,
    localStorage:{getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)},
    setTimeout:f=>poll=f,setInterval:f=>{tick=f;return 1},fetch:async()=>({ok:false})};
const boot=()=>{context.window={__pitvOrigins:{miami:['https://miami.example'],baiamonte:['https://estate.example','http://127.0.0.1:18101']},...flags};visible=false;vm.runInNewContext(script,context)};
  boot();
  return {banner,context,boot,nodes,visible:()=>visible,advance:ms=>{now+=ms;tick()},poll:()=>poll()};
}
test('Frame: minute clock without losing recovery, lighter Miami only on selected board',()=>{
  const flags={__pitvSteady:true};
  const d=display('http://127.0.0.1:18101',flags);
  d.advance(9000);assert.equal(d.nodes.time.textContent,'0 h 00 min');
  d.advance(60000);assert.equal(d.nodes.time.textContent,'0 h 01 min');
  d.banner.hidden=true;d.advance(1000);assert.ok(!d.visible());
  const url='https://miami.example';
  assert.equal(display(url).nodes.css,undefined);
  assert.equal(display(url,flags).nodes.css.id,'steady-75');
  const panel=display(url,flags);
  panel.context.CSSStyleSheet=class {replaceSync(text){this.text=text}};
  panel.context.document.adoptedStyleSheets=['original'];
  panel.boot();
  assert.equal(panel.context.document.adoptedStyleSheets[0],'original');
  assert.match(panel.context.document.adoptedStyleSheets[1].text,/transition:none/);
  for(const site of ['https://estate.example','http://127.0.0.1:18101']){
    const live=display(site,flags);
    assert.equal(live.nodes.css.id,'steady-75');
    live.advance(9000);assert.ok(live.visible());
    live.banner.hidden=true;live.advance(1000);assert.ok(!live.visible());
    assert.equal(display(site).nodes.css,undefined);
  }
});
test('Baiamonte: timer survives refresh and clears on recovery',()=>{
  const d=display('http://127.0.0.1:18101');
  d.advance(9000);assert.ok(d.visible());d.boot();d.advance(60000);
  assert.equal(d.nodes.time.textContent,'00:01:09');
  d.banner.hidden=true;d.advance(1000);assert.ok(!d.visible());
  d.banner.hidden=false;d.advance(1000);assert.ok(!d.visible());
});
test('Miami: debounce, detect cached outage, then recover',async()=>{
  const d=display('https://miami.example');
  await new Promise(setImmediate);
  d.advance(15000);assert.ok(!d.visible());
  await d.poll();d.advance(9000);assert.ok(d.visible());
  assert.equal(d.nodes.h1.textContent,'Miami Shores is unreachable');
  d.context.fetch=async()=>({ok:true,json:async()=>({pages:[{}]})});
  await d.poll();assert.ok(!d.visible());
});
test('No watcher on unrelated dashboards',()=>{
  assert.equal(display('https://other.example').context.window.__estateWatch,undefined);
});
test('Empty retry document retains the outage time until the dashboard returns',()=>{
  const d=display('https://estate.example');
  d.advance(10000);
  const doc=d.context.document;
  doc.getElementById=()=>null;
  doc.readyState='complete';doc.body.textContent='';
  d.boot();d.advance(3000);
  assert.ok(d.visible());assert.equal(d.nodes.time.textContent,'00:00:13');
  doc.getElementById=id=>id==='offline'?{hidden:true}:{textContent:'Updated'};
  d.advance(1000);assert.ok(!d.visible());
});
