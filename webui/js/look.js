/* ---- WebUI görünümü: tema, renk, çubuk ve daire biçimleri; hesapla birlikte saklanır ---- */
const UI={theme:'auto',accent:'violet',bar:'glow',ring:'water',list:'wide',motion:matchMedia('(prefers-reduced-motion:reduce)').matches?'less':'full',cols:['p','z','d','u','e','r','c','a'],slim:false,box:true,desk:false,bell:true,sound:false,mute:[]};
const mLt=matchMedia('(prefers-color-scheme:light)'),wide_=matchMedia(PHZ?'not all':'(min-width:900px)'),wideS=()=>wide_.matches,rootE=document.documentElement;
theme=()=>{const lt=UI.theme=='light'||UI.theme=='auto'&&mLt.matches,c=rootE.classList;c.toggle('light',lt);c.toggle('dark',!lt);$('meta[name=theme-color]').content=lt?'#eef1fb':'#080c1c';if(window.qBotApp)window.qBotApp.theme(lt?'#eef1fb':'#080c1c',lt);for(const k of ['accent','bar','motion'])rootE.dataset[k]=UI[k];document.body.classList.toggle('slim',UI.slim);try{localStorage.qlook=JSON.stringify([UI.theme,UI.accent,UI.motion])}catch(e){}};
mLt.addEventListener('change',()=>theme());
/* Değişiklik hemen görünür; sunucu kabul etmezse geri alınır. */
const setUI=async(o,quiet)=>{const old=Object.fromEntries(Object.keys(o).map(k=>[k,UI[k]]));Object.assign(UI,o);theme();if(!quiet){paint.h='';paint()}const r=await act(()=>api('looks',o));if(!r){Object.assign(UI,old);theme();paint.h='';paint()}return r};
/* Hareketli logo: sayfa açılınca ve üzerine her gelindiğinde 5 kez oynar, sonra durur. Çerçeveden ışık geçer, robot uyanıp çevresine bakar, anten sinyal yayar, ok iner. */
let lgoN=0;const LOGOW=s=>{const u='lw'+(++lgoN);return `<svg class="lgo" width="${s}" height="${s}" viewBox="0 0 100 100" aria-hidden="true"><defs><clipPath id="${u}c"><rect width="100" height="100" rx="28"/></clipPath><linearGradient id="${u}s"><stop stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#fff" stop-opacity=".55"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient></defs><rect class="gl" width="100" height="100" rx="28" fill="url(#lg)"/><g clip-path="url(#${u}c)"><rect width="100" height="100" fill="url(#lg)"/><path class="sh2" d="M-46 -10h26l-24 120h-26z" fill="url(#${u}s)"/><g class="wv" fill="none" stroke="#fff" stroke-width="2.6"><circle cx="45" cy="22.6" r="8"/><circle cx="45" cy="22.6" r="8"/></g></g><g class="hd2"><g fill="none" stroke="#fff" stroke-width="6.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="45" cy="46" r="14.6"/><path d="M45 31v-7"/><g class="ar"><path d="M59.6 39v37"/><path d="M51 67.4l8.6 8.6 8.6-8.6"/></g></g><circle class="an" cx="45" cy="22.6" r="4.5" fill="#fff"/><g class="ey" fill="#fff"><circle cx="39.8" cy="46" r="3"/><circle cx="50.2" cy="46" r="3"/></g></g></svg>`};
const lgP=e=>{if(!e||UI.motion!='full'||e.classList.contains('pl'))return;e.classList.add('pl');clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove('pl'),13100)};
document.addEventListener('pointerover',e=>{const b=e.pointerType!='touch'&&e.target.closest&&e.target.closest('.sbl,.mb2,.orb,.idl,.lgb2');if(b&&!b.contains(e.relatedTarget)){const l=b.querySelector('.lgo');if(l){l.classList.remove('pl');void l.getBoundingClientRect();lgP(l)}}});
/* Hız basamağı: hızlandıkça hareket de hızlanır. */
const stepV=v=>v>5e6?3:v>5e5?2:1,moves=t=>t.k=='down'?t.d>0:t.k=='seed'&&t.u>0;
const pbar=(p,k,v,go,st=UI.bar)=>`<div class="pb ${k} ${st} ${go?'go':''}" data-v="${v}" style="--p:${p}"><i></i></div>`;
const wring=(p,k,v,go,st=UI.ring)=>`<div class="wtr ${k} ${st} ${go?'go':''}" data-v="${v}" style="--p:${p}">${st=='water'?'<u></u>':ring(p/100,k=='err'?'var(--er)':k=='pause'?'var(--mut)':pv(p/100),42,11)}<b>${T('%{0}',Math.floor(p))}</b></div>`;
/* Sürekli hareketler hep aynı saatte yürür: satır yenilense de dalga kaldığı yerden devam eder. */
const LOOP=/^(beam|wvx|colr|strp|wvr|fallv|erb|arr|ant|flo|sea)$/;
document.addEventListener('animationstart',e=>{if(!LOOP.test(e.animationName))return;for(const a of e.target.getAnimations({subtree:true}))if(LOOP.test(a.animationName)&&a.startTime)a.startTime=0});
const seeO=new IntersectionObserver(l=>l.forEach(x=>x.target.classList.toggle('offv',!x.isIntersecting)),{rootMargin:'80px'});
new MutationObserver(l=>{for(const m of l)for(const n of m.addedNodes)if(n.nodeType==1&&pg=='list')(n.matches('tr[data-h],.t[data-id]')?[n]:n.querySelectorAll('tr[data-h],.t[data-id]')).forEach(e=>seeO.observe(e))}).observe($('#app'),{childList:true,subtree:true});
/* sahibin sayfalarına giden satırlar öbür hesaplarda görünmez */
const ownH=e=>{if(!me.sec||me.owner||e.nodeType!=1)return;for(const b of [...(e.matches('[data-go]')?[e]:[]),...e.querySelectorAll('[data-go]')])if(!b.hidden&&!can(b.dataset.go)){b.hidden=true;b.style.display='none';const c=b.closest('.card');if(c&&![...c.children].some(x=>x.style.display!='none'))c.style.display='none'}};
new MutationObserver(l=>l.forEach(m=>m.addedNodes.forEach(ownH))).observe(document.body,{childList:true,subtree:true});
/* Yenilenmeyen parçaya dokunmadan içerik değiştirme */
const setH=(e,h)=>{if(e&&e._h!=h){e._h=h;e.innerHTML=h;return true}},setT=(e,t)=>{if(e&&e._x!=t){e._x=t;e.textContent=t}};
/* Üst çubuktaki hızlar yeni değere kayarak gider. */
const slide=(e,to,f)=>{if(!e)return;const from=e._v||0;if(from==to&&e._s)return;e._v=to;e._s=1;cancelAnimationFrame(e._r);if(UI.motion!='full'||document.hidden){e.textContent=f(to);return}const t0=performance.now(),go=t=>{const k=Math.min(1,(t-t0)/700),x=from+(to-from)*(1-(1-k)**3);e.textContent=f(x);if(k<1)e._r=requestAnimationFrame(go)};e._r=requestAnimationFrame(go)};
/* Uzun süren işte düğme döner, iş bitince onay işaretine döner. */
HK.busy=(b,r)=>{if(!r||!r.then||!b)return;const t=setTimeout(()=>b.classList.add('bz'),180);r.then(v=>{clearTimeout(t);if(!b.classList.contains('bz'))return;b.classList.remove('bz');if(v&&b.isConnected){b.classList.add('okk');setTimeout(()=>b.classList.remove('okk'),800)}},()=>{clearTimeout(t);b.classList.remove('bz')})};
document.addEventListener('submit',e=>{const b=e.target.querySelector('.bt.p');if(!b)return;const t=setInterval(()=>{if(!b.disabled||!b.isConnected){clearInterval(t);b.classList.remove('bz')}else if(++n>2)b.classList.add('bz')},90);let n=0},true);
/* İndirme aynı adresten gelir: yeni sekme açmadan başlar. Başka siteler yeni sekmede açılır. */
HK.link=u=>{const a=document.createElement('a'),x=new URL(u,location.href);a.href=x.href;if(x.origin!=location.origin||x.search=='?play'){a.target='_blank';a.rel='noopener'}(dg.open?dg:document.body).append(a);a.click();a.remove()};
HK.out=()=>{if(HK.left)return;HK.left=1;try{if(P[pg]&&!['wait','addp','ftext'].includes(pg))sessionStorage.qpg=pg}catch(e){}location.reload()};
HK.shut=e=>{clearTimeout(tmr);if(e.s==401)return HK.out();$('#app').innerHTML=sub('')+em('lock',T('Bu bölüm size kapalı'),T('Açılmasını yöneticinizden isteyebilirsiniz.'))};
ACT.quit=()=>location.reload();
