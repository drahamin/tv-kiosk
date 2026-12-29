// Standalone, offline and scoped to the two managed TV dashboards. No external assets.
(() => {
  const standby=location.protocol==='file:' && window.__pitvStandby;
  const origin=standby || location.origin;
  const miami=window.__pitvOrigins.miami.includes(origin);
  if ((!miami && !window.__pitvOrigins.baiamonte.includes(origin))
      || (!standby && !['/','/tv','/tv/'].includes(location.pathname)) || !document.body || window.__estateWatch) return;
  const steady=window.__pitvSteady===true;
  if(steady && !standby){
    const css=document.createElement('style');
    css.id='steady-75';
    css.textContent='*,*:before,*:after{transition:none!important;animation-duration:0.01ms!important;animation-iteration-count:1!important;backdrop-filter:none!important;will-change:auto!important}';
    // Miami's self-only stylesheet policy leaves inline style tags inert.
    try {
      const sheet=new CSSStyleSheet();
      sheet.replaceSync(css.textContent);
      document.adoptedStyleSheets=[...document.adoptedStyleSheets,sheet];
    } catch { document.head.append(css); }
  }
  const key='pitv-connection-lost', formatter=new Intl.DateTimeFormat(miami?'en-US':'en-GB',
    {timeZone:miami?'America/New_York':'Europe/Rome',hour:'2-digit',minute:'2-digit'});
  let start=0, host, clock, local, title, note, checked=0, status;
  const checkTime=new Intl.DateTimeFormat('en-GB',{timeZone:miami?'America/New_York':'Europe/Rome',
    hour:'2-digit',minute:'2-digit',second:'2-digit'});
  try { if(!standby)start=Number(localStorage.getItem(key))||0 } catch {}
  const persist=value=>{
    start=value;
    if(standby)return;
    try { if(value)localStorage.setItem(key,String(value));else localStorage.removeItem(key) } catch {}
  };
  function render(){
    host=document.createElement('div');
    host.id='pitv-estate-offline';
    host.style.cssText='position:fixed;inset:0;z-index:2147483500;pointer-events:none;display:block';
    const root=host.attachShadow({mode:'open'});
    root.innerHTML=`<style>
    *{box-sizing:border-box}
    main{position:absolute;inset:0;overflow:hidden;background:radial-gradient(ellipse at 70% 91%,#70404a,transparent 40%),linear-gradient(#071525,#15344a 66%,#be765d);color:#fff8e6;text-align:center;font:2.4vmin system-ui,sans-serif}
    svg{position:absolute;bottom:0;left:0;width:100%;height:100%}
    header,footer{position:absolute;left:5vw;right:5vw;display:flex;align-items:center;justify-content:space-between;letter-spacing:.19em;font-size:1.8vmin;font-weight:600}
    header{top:7vh}footer{bottom:5vh;color:#c4d6d4}
    section{position:absolute;top:17vh;width:100%}
    small{display:block;font-size:1.75vmin;letter-spacing:.26em;color:#edc690;font-weight:600}
    h1{font:normal 7vmin Georgia,serif;margin:2.1vmin 0 1.6vmin}
    p{color:#e1e9ec;margin:0 auto 3.6vmin;line-height:1.55;max-width:84vw}
    time{display:block;font:300 8.6vmin/1.2 system-ui;font-variant-numeric:tabular-nums;letter-spacing:.08em}
    b{color:#9de3cb} i{display:inline-block;background:#ffc576;width:1.1vmin;height:1.1vmin;border-radius:50%;animation:pulse 2.8s ease-in-out infinite}
    @keyframes pulse{50%{opacity:.28}}
    @keyframes drift{to{transform:translate(32px,-14px);opacity:.15}}
    .steam{animation:drift 7s ease-in-out infinite alternate}
    .star{animation:pulse 4s ease-in-out infinite alternate}
    @keyframes ripple{from{transform:scale(.35);opacity:1}to{transform:scale(1.6);opacity:0}}
    .wave{transform-box:fill-box;transform-origin:center;animation:ripple 3s ease-out infinite}
    @media(prefers-reduced-motion:reduce){*{animation:none!important}}
    ${steady?'*{animation:none!important;transition:none!important}main{background:#102a3c!important}.wave{display:none}':''}
    </style>
    <main><svg viewBox="0 0 1600 900" preserveAspectRatio="none" aria-hidden="true">
    <defs><radialGradient id="glow"><stop stop-color="#ffdda2" stop-opacity=".32"/><stop offset="1" stop-color="#ffdda2" stop-opacity="0"/></radialGradient>
    <pattern id="vines" width="52" height="43" patternUnits="userSpaceOnUse"><path d="M26 42V12m0 16Q6 25 6 10q17 0 20 18m0-7Q32 3 47 6q-4 15-21 15" fill="#24504b" stroke="#386159" stroke-width="2"/></pattern></defs>
    <g fill="#ffebbe" id="stars"></g>
    <circle cx="1310" cy="217" r="139" fill="url(#glow)"/><circle cx="1310" cy="217" r="40" fill="#ffe9be"/>
    ${miami ? `<path fill="#1b344e" d="M0 675V590h70v-55h58v120h70v-48h62v-82h80v128h96v-56h80v67h615v-72h70v-54h53v110h34V500h73v130h30v-57h64v81h145v70H0Z"/>
    <path fill="#0e293e" d="M0 670H1600V900H0Z"/>
    <path class="star" fill="#ffd8ac" d="M1200 684h210l-190 5zm32 22h155l-126 5zm36 26h80l-98 3zM273 552h45v5h-45zm0 26h45v5h-45zm1026-48h48v5h-48zm0 28h48v5h-48z"/>
    <g fill="#081c2c"><path d="M0 793Q400 740 820 824Q1200 794 1600 786V900H0Z"/>
    <path d="M174 814Q220 670 167 520Q249 650 202 814ZM172 525Q90 460 22 561Q91 521 172 525Q74 548 102 651Q122 563 172 525Q247 560 261 615Q278 527 172 525Q278 481 331 529Q256 444 172 525Q188 427 120 413Q163 468 172 525Z"/></g>
    <g fill="#f4dec6" style="animation:drift 10s ease-in-out infinite alternate"><path d="M925 710h108l-16 13h-79zm53-9v-75l-45 75zm6 0v-58l37 58z"/></g>` : `
    <path class="steam" d="M1140 603q-49-53 37-74t70-53" stroke="#f9c7a5" opacity=".3" stroke-width="7" fill="none" stroke-linecap="round"/>
    <path d="M0 672L230 580 468 655 710 690 892 652 1080 591 1130 585 1160 592 1200 589 1420 658 1600 630V900H0" fill="#283947"/>
    <path d="M1000 617l80-26 50-6 30 7 40-3 91 29-86-17-23 8-15-7-35-5-28 12-18-5Z" fill="#e0b89c"/>
    <path d="M0 620Q278 654 820 759Q1160 668 1600 659V900H0" fill="#142f35"/>
    <path d="M0 710Q650 635 1600 842V900H0" fill="#0a2127"/>
    <path d="M0 738Q480 660 988 780L0 830ZM1600 695Q1280 705 960 787L1600 820Z" fill="url(#vines)"/>
    <g fill="#0a1b21"><path d="M0 823Q950 753 1600 821V900H0Z"/><path d="M245 696v-62l50-39 52 39v62zM320 700v-51h107v51z"/>
    <ellipse cx="187" cy="624" rx="13" ry="87"/><ellipse cx="219" cy="649" rx="11" ry="66"/></g>
    <g fill="#ffce85"><circle cx="296" cy="631" r="5"/><circle class="wave" cx="296" cy="631" r="25" stroke="#ffce85" fill="none" stroke-width="2"/><path d="M269 659h11v14h-11zm34 0h11v14h-11zm55 0h11v14h-11zm37 0h11v14h-11z"/></g>`}</svg>
    <header>${miami?"MIAMI　·　SHORES":"BAIAMONTE　·　TENUTA"} <span id="local"></span></header>
    <section><small><i></i>　${miami?"HOME LIVE":"VINEYARD LIVE"}</small><h1></h1><p></p>
    <small>OUTAGE　·　TIME SINCE DETECTION</small><time></time></section>
    <footer><b>●　RETRYING AUTOMATICALLY</b><span id="check"></span></footer></main>`;
    status=root.querySelector('#check');
    for(let i=1;i<68;i++){
      const c=document.createElementNS('http://www.w3.org/2000/svg','circle');
      c.setAttribute('cx',i*397%1600);c.setAttribute('cy',i*197%540);
      c.setAttribute('r',i%3===0?1.7:.8);
      if(i%5===0){c.setAttribute('class','star');c.style.animationDelay=-i*.37+'s'}
      root.getElementById('stars').append(c);
    }
    title=root.querySelector('h1');note=root.querySelector('p');
    clock=root.querySelector('time');local=root.getElementById('local');
    document.body.append(host);
    if(steady && standby){
      const splash=document.querySelector('body>main');
      if(splash)splash.style.display='none';
    }
  }
  let misses=0;
  // The Miami dashboard can continue rotating cached tiles after a lost playlist.
  async function checkDashboard(){
    if(!miami && !host){setTimeout(checkDashboard,5000);return}
    const started=Date.now();
    try{
      const response=await fetch(miami?'api/playlist':'api/display-data',{cache:'no-store',signal:AbortSignal.timeout(10000)});
      if(!response.ok)throw Error();
      const data=await response.json();
      if(miami ? !Array.isArray(data?.pages)||!data.pages.length : !data?.display)throw Error();
      misses=0;
      if(!miami && host && start && start<=started){
        if(typeof window.refresh==='function')window.refresh(true);
        else location.reload();
      }
    } catch { misses++ }
    checked=Date.now();
    if(!miami && host && misses)window.__pitvRetryUntil=checked+50000;
    tick();
    setTimeout(checkDashboard,miami?(misses?15000:60000):30000);
  }
  const tick=()=>{
    const banner=document.getElementById('offline'), now=Date.now();
    // A proxy retry may produce an empty HTML document rather than a banner.
    // Leave recovery to the controller; never obscure a login or setup page.
    const blank=document.readyState==='complete' && !banner && !document.getElementById('stage')
      && !document.body.textContent.trim() && !document.querySelector('form,iframe,video,canvas,img');
    const notice=miami && document.querySelector('#stage > .notice:only-child');
    const loading=notice && !notice.hidden && /^(Loading the Miami display|Miami display unavailable)/.test(notice.textContent.trim());
    const connecting=!miami && document.getElementById('updated')?.textContent.trim().startsWith('Connecting');
    if(!standby && !blank && (miami ? misses<2 && !loading : !banner || banner.hidden && !connecting)){
      if(miami ? misses || !document.querySelector('#stage > *') : !banner)return;
      if(start)persist(0);
      delete window.__pitvRetryUntil;
      if(host){host.remove();host=null}
      return;
    }
    const reported=window.__pitvOutageObserved;
    if(!start||start>now)persist(reported||now);
    if(now-start<(connecting||loading?45000:8000)&&!host&&!reported)return;
    if(!host||!host.isConnected)render();
    if(standby){checked=window.__pitvLastCheck;misses=1}
    const stamp=checked ? (misses?'LAST CHECK　':'RECONNECTING　')+(steady?formatter:checkTime).format(checked) : 'CHECKING LIVE DATA';
    if(status.textContent!==stamp)status.textContent=stamp;
    if(!title.textContent){
      title.textContent=miami?'Miami Shores is unreachable':'Baiamonte is unreachable';
      note.textContent='Live data is unavailable. The dashboard will return when it reconnects.';
    }
    const s=Math.floor((now-start)/1000);
    const elapsed=steady ? Math.floor(s/3600)+' h '+String(Math.floor(s/60)%60).padStart(2,'0')+' min'
      : [Math.floor(s/3600),Math.floor(s/60)%60,s%60].map(x=>String(x).padStart(2,'0')).join(':');
    const wall=formatter.format(now)+(miami?'　MIAMI':'　SICILY');
    if(clock.textContent!==elapsed)clock.textContent=elapsed;
    if(local.textContent!==wall)local.textContent=wall;
  };
  window.__estateWatch=setInterval(tick,1000);
  tick();
  if(!standby)checkDashboard();
})();
