/* ---- iskelet: bölümler, başlık, alt pencere, yenileme ---- */
/* Botun ana menüsüyle aynı sıra. [sayfa, simge, renk, ad, çubuktaki kısa ad] */
const SEC=[['pc','monitor',C.te,T('Bilgisayarım'),T('Bilgisayar')],['term','keyboard',C.gy,T('Terminal'),T('Terminal')],['sys','router',C.vi,T('Sistem'),T('Sistem')],['list','list',C.cy,T('Torrentler'),T('Torrentler')],['files','folder',C.am,T('Dosya Yöneticisi'),T('Dosyalar')],['set','cog',C.pk,T('Ayarlar'),T('Ayarlar§çubuk')]];
/* Alt sayfanın üst sayfası; burada olmayanlar ana menüye döner. */
const UP={pcset:'pc',speed:'sys',disk:'sys',svc:'sys',traffic:'sys',logs:'sys',upd:'sys',opkg:'upd',dlog:'disk',slog:'speed',search:'list',eng:'search',tor:'list',bulk:'list',addp:'list',asks:'list',rss:'list',cats:'list',lim:'list',qprof:'lim',ftext:'files',ftrash:'files',du:'files'};
/* BK.sayfa: geri tuşuna sayfanın kendi yanıtı; true dönerse başka bir şey yapılmaz. */
const BK={};
const secs=()=>me.role=='admin'?SEC:SEC.filter(s=>s[0]=='list');
const sub=(t,x='')=>`<header><button class="bk" data-act="up" aria-label="${T('Geri')}">${I('left')}</button><h1 style="flex:1">${t}</h1>${x}</header>`,hb=(a,i,l,on)=>`<button class="ib ${on?'on':''}" style="margin:0" data-act="${a}" aria-label="${l}">${I(i)}</button>`;
/* ---- alt pencereler ---- */
const dg=$('#dg'),vw=$('#vw');let op=null,pinR=null;
const open=h=>{dg.innerHTML=h;dg.open||dg.showModal();back()},close=()=>{op=null;dg.open&&dg.close()};
dg.addEventListener('close',()=>{dg.querySelectorAll('video,audio').forEach(v=>{v.removeAttribute('src');v.load()});op=null;if(pinR){pinR(false);pinR=null}back()});
const askPin=async()=>{if(BIO.on){close();const r=await bioUse();if(r!==false)return !!r}return pinS()};
/* Açık pencerenin 'close' olayı sonradan gelir; PIN penceresi ondan önce açılırsa olay PIN'i vazgeçilmiş sayar. */
const pinS=()=>new Promise(r=>{const go=()=>{pinR=r;open(`<form class="sh" id="pf"><div class="hd">${tile('lock',C.am)}<div><h2>${T('PIN gerekli')}</h2><div style="color:var(--mut);font-size:14px">${T('Bu işlem için qBot PIN kodunuzu girin.')}</div></div></div><input class="pin" id="pi" type="password" inputmode="numeric" autocomplete="off" aria-label="PIN"><p class="er" id="pe" role="alert" hidden></p>${BIO.ok&&!BIO.on?`<label class="sw"><span>${T('Bundan sonra PIN yerine: {0}',bioN())}</span><input type="checkbox" id="pb"></label>`:''}<button class="bt p">${T('Onayla')}</button></form>`);$('#pi').focus()};if(dg.open){dg.addEventListener('close',go,{once:true});close()}else go()});
const ask=(ic,h,p,btn,fn,x='')=>{ask.fn=fn;open(`<div class="sh"><div class="hd">${tile(ic,C.rd)}<div style="min-width:0"><h2>${h}</h2><div style="color:var(--mut);font-size:14px;overflow-wrap:anywhere">${p}</div></div></div>${x}<div class="qa"><button class="bt" data-act="close">${T('Vazgeç')}</button><button class="bt dd" data-act="yes">${btn}</button></div></div>`)};
const field=(ic,h,l,v,btn,fn)=>{field.fn=fn;open(`<form class="sh" id="ff"><div class="hd">${tile(ic,C.br)}<h2>${h}</h2></div><label class="fd"><span>${l}</span><textarea id="fv" rows="2">${E(v)}</textarea></label><button class="bt p">${btn}</button></form>`);$('#fv').focus()};

const back=()=>post('web_app_setup_back_button',{is_visible:dg.open||vw.open||pg!='home'}),goBack=()=>{if(vw.open)vwX();else if(dg.open)close();else if(BK[pg]&&BK[pg]());else if(pg!='home')go(go.fx==pg?'find':UP[pg]||'home',1)};
/* Sayfa: P.ad=[çiz, veri iste, saniye, yerinde güncelle]. Yerinde güncelleme yoksa değişen sayfa baştan çizilir. */
function draw(){const p=P[pg];paint.h=p[0]();$('#app').innerHTML=paint.h;$('#app').className='';$('nav').hidden=pg=='wait';let r=pg;while(UP[r])r=UP[r];$$('nav [data-go]').forEach(b=>b.dataset.go==r?b.setAttribute('aria-current','page'):b.removeAttribute('aria-current'));back();offB();fitN();if(p[3])p[3]()}
function paint(){const p=P[pg];if(p[3])return p[3]();const h=p[0]();if(paint.h!=h){paint.h=h;$('#app').innerHTML=h}}
/* Alt çubuktaki adlar her dilde kendi sütununa sığsın. */
const fitN=()=>{const n=$('nav');if(n.hidden||fitN.w==innerWidth)return;fitN.w=innerWidth;$$('nav em').forEach(e=>{e.style.fontSize='';const w=e.scrollWidth,m=e.parentNode.clientWidth-3;if(w>m&&m>0)e.style.fontSize=Math.max(8,Math.floor(parseFloat(getComputedStyle(e).fontSize)*m/w*10)/10)+'px'})};addEventListener('resize',()=>fitN());
/* Bağlantı koptuysa eski bilgi ekranda kalır; bunu her sayfada küçük bir şerit söyler. */
const offB=()=>{const e=$('#of');e.textContent=off;e.hidden=!off||pg=='home'||pg=='wait'};
let tk=0,fail=0,tmr,fresh=false;
const busy=on=>$$('.hc,nav .ad').forEach(b=>b.classList.toggle('go',on));
async function load(){clearTimeout(tmr);const my=++tk,pgn=pg,p=P[pg];if(document.hidden||!p[1])return busy(false);
try{await p[1]();if(my!=tk||pgn!=pg)return;fail=0;off='';offB();if($('#app .spin:not(.sm)'))inT=0;paint();toY()}catch(e){if(my!=tk||pgn!=pg)return;if(!e.b)console.error(e);if(e.s==401||e.s==403&&e.message=='forbidden')return gate(why(e),1);fail++;off=e.message=='qbt'?T('qBittorrent yanıt vermiyor'):T('Bağlantı yok');offB();const c=$('#cn');if(c){c.textContent=off;c.parentNode.parentNode.parentNode.className='off'}
if($('#app .spin:not(.sm)')){toast(why(e),true);$('#app .spin:not(.sm)').outerHTML=`<div class="em">${I('alert')}<b>${T('Bilgi alınamadı')}</b><br>${E(why(e))}<br><br><button class="bt" data-act="refresh">${I('refresh')}${T('Tekrar dene')}</button>${e.message=='qbt'&&me.role=='admin'?`<br><br><button class="bt" data-go="setup">${I('wrench')}${T('Kurulum')}</button>`:''}</div>`}else if(!p[2])toast(why(e),true)}
finally{if(my==tk)busy(false)}
const d=typeof p[2]=='function'?p[2]():p[2];if(my==tk&&d)tmr=setTimeout(load,Math.min(20,d*(1+fail))*1000)}
/* Geri dönünce sayfa bırakıldığı yerden açılır; içeriği sonradan geliyorsa konum o zaman uygulanır. */
const SY={};let wantY=0;const toY=()=>{if(!wantY)return;scrollTo(0,wantY);if(Math.abs(scrollY-wantY)<3)wantY=0};
addEventListener('touchmove',()=>wantY=0,{passive:true});addEventListener('wheel',()=>wantY=0,{passive:true});
const LV={},go=(p,bk)=>{if(LV[pg]&&pg!=p&&LV[pg](p,bk)===false)return;if(pg!='wait')SY[pg]=scrollY;go.from=pg;if(p!=go.fx)go.fx='';pg=p;inT=0;wantY=bk?SY[p]||0:0;if(P[p][4])P[p][4]();draw();if(wantY)toY();else scrollTo(0,0);load()},gate=(m,q)=>{clearTimeout(tmr);tk++;$('nav').hidden=$('#of').hidden=true;close();$('#app').innerHTML=`<div class="em" style="padding-top:22vh"><div style="display:grid;place-items:center;margin-bottom:18px">${LOGO(84)}</div><b style="font-size:19px;color:var(--tx)">qBot</b><br><br>${E(m)}${q?`<br><br><button class="bt p" data-act="quit">${T('Mini App\'i kapat')}</button>`:''}</div>`};
ACT.close=close;ACT.quit=()=>post('web_app_close');ACT.up=goBack;ACT.yes=()=>{ask.wf=!!($('#wf')&&$('#wf').checked);const f=ask.fn;close();f()};
/* Yenile: her şeyi yeniden sorar, halkaları baştan doldurur ve bittiğini söyler. */
ACT.refresh=async()=>{if(ACT.refresh.on)return;ACT.refresh.on=1;if($('#app .em .bt[data-act=refresh]'))draw();const m=$('#app'),t=Date.now(),was=pg;busy(true);m.classList.add('rf');fresh=true;fail=0;try{await load();if(pg=='home')await home.w}finally{fresh=false}
busy(true);await new Promise(r=>setTimeout(r,Math.max(0,850-(Date.now()-t))));busy(false);m.classList.remove('rf');ACT.refresh.on=0;if(was!=pg)return;if(!fail){inT=0;if(P[pg][1]){paint.h='';$$('.t').forEach(e=>e._h='');paint()}toast(T('Yenilendi'))}};
document.addEventListener('click',e=>{if(e.target==dg)return close();const b=e.target.closest('button');if(!b||b.type=='submit'&&b.form)return;const x=b.dataset;buzz();if(x.go)return go(x.go);if(x.act&&ACT[x.act])return ACT[x.act](x,b);for(const f of ON)if(f(x,b))return});
/* Form gönderimi: FORM.kimlik=async(form)=>{}; düğme iş bitene kadar kapalı kalır. */
const FORM={pf:async()=>{const p=$('#pe');try{await api('pin',{pin:$('#pi').value});const r=pinR,w=$('#pb')&&$('#pb').checked;pinR=null;close();if(w)await bioOn();r(true)}catch(er){buzz('error');p.hidden=false;p.textContent=er.message=='pin_wrong'?`${T('PIN yanlış. {0} deneme hakkınız kaldı.',er.b.left)}`:why(er);$('#pi').value='';$('#pi').focus()}},ff:async()=>{const v=$('#fv').value.replace(/[\r\n]+/g,' ').trim();if(v)await field.fn(v)}};
document.addEventListener('submit',async e=>{e.preventDefault();const f=e.target,b=f.querySelector('.bt.p');if(b){if(b.disabled)return;b.disabled=true}try{if(FORM[f.id])await FORM[f.id](f)}finally{if(b)b.disabled=false}});
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&tok)load()});

/* ---- ortak parçalar ---- */
/* Anahtar satırı: TG.ad(açık mı) iş yapar; başarısız olursa anahtar eski yerine döner. */
const TG={},swr=(i,c,l,s,n,on)=>`<label class="li" style="cursor:pointer">${tile(i,c)}<div><b style="white-space:normal">${l}</b>${s?`<small>${s}</small>`:''}</div><span class="sw" style="margin:0"><input type="checkbox" data-tg="${n}" ${on?'checked':''}></span></label>`;
document.addEventListener('change',async e=>{const t=e.target,n=t.dataset.tg;if(!n)return;const r=await TG[n](t.checked);if(!r)t.checked=!t.checked;else{paint.h='';load()}});
const rd=n=>($(`#dg [name=${n}]:checked`)||{}).value,sht=(i,c,t,s,b)=>open(`<div class="sh"><div class="hd">${tile(i,c)}<div style="min-width:0"><h2>${t}</h2>${s?`<small style="color:var(--mut)">${s}</small>`:''}</div></div>${b}</div>`);
const go2=(i,c,t,s,a)=>li(tile(i,c),t,s,I('right'),a);
/* Kayıt penceresi: kopyala ve indir */
const rep=(i,c,t,s,txt,dl)=>{rep.t=txt;rep.dl=dl;sht(i,c,t,s,`<pre class="rp">${E(txt)}</pre><div class="qa"><button class="bt" data-act="rcp">${I('copy')}${T('Kopyala')}</button><button class="bt" data-act="rdl">${I('download')}${T('İndir')}</button></div>`)};
ACT.rcp=()=>cp(rep.t,T('Kopyalandı'));ACT.rdl=()=>getf(rep.dl);
const getf=async f=>{const r=await act(f);if(r)link(r.url+'?dl')};
/* Otomatik test ayarı: disk ve hız testi aynı pencereyi kullanır */
const FQ={daily:T('Her gün'),weekly:T('Her pazartesi'),monthly:T('Her ayın 1\'i')},hh=h=>String(h).padStart(2,'0')+':00',autoL=s=>s.auto_enabled?`${FQ[s.auto_frequency]}, ${hh(s.auto_hour)}`:T('Kapalı');
const autoS=(t,s,x,end,save)=>{autoS.f=save;open(`<form class="sh" id="asf" novalidate><div class="hd">${tile('calendar',C.vi)}<h2>${t}</h2></div><label class="sw"><span>${T('Otomatik test açık')}</span><input type="checkbox" id="as-on" ${s.auto_enabled?'checked':''}></label><div class="fd"><span>${T('Ne sıklıkla?')}</span></div>${rad('af',Object.entries(FQ),s.auto_frequency)}<label class="fd"><span>${T('Saat')}</span><select id="as-h">${[...Array(24)].map((_,h)=>`<option value="${h}" ${h==s.auto_hour?'selected':''}>${hh(h)}</option>`).join('')}</select></label>${x}<p class="nt" style="padding:0 0 12px">${end}</p><button class="bt p">${I('check')}${T('Kaydet')}</button></form>`)};
const keepS=(v,save)=>{keepS.f=save;open(`<form class="sh" id="kpf" novalidate><div class="hd">${tile('history',C.am)}<h2>${T('Kaç kayıt saklansın?')}</h2></div>${inp('kp-n',T('Kayıt sayısı'),v,T('1 ile 200 arası. Sınır aşılınca en eski kayıt silinir.'),'type="number" min="1" max="200" inputmode="numeric"')}<button class="bt p">${I('check')}${T('Kaydet')}</button></form>`)};
FORM.asf=async()=>{if(await act(()=>api(...autoS.f({auto_enabled:$('#as-on').checked,auto_frequency:rd('af'),auto_hour:+$('#as-h').value})),T('Kaydedildi'))){close();S.sl&&(P.disk.e=1);load()}};
FORM.kpf=async()=>{const n=+$('#kp-n').value;if(!(n>=1&&n<=200&&n%1==0))return toast(T('1 ile 200 arası bir sayı yazın.'),true);if(await act(()=>api(keepS.f,{history_keep:n}),T('Kaydedildi'))){close();S.sl&&(P.disk.e=1);load()}};
/* Bot yeniden başlarken bekler; geri gelince fn çalışır. chk: güncelleme hatasını da izler. */
const reopen=(p,m)=>{try{sessionStorage.qtok=tok;sessionStorage.qpg=p;if(m)sessionStorage.qmsg=m}catch(e){}location.reload()};
const orb=(x,done)=>`<div class="orb ${done?'ok':''}" aria-hidden="true"><i></i><i></i><i></i><u></u><div>${x}</div></div>`;
P.wait=[()=>{const w=S.w,n=w.n;return `<div class="em wt" role="status">${orb(n>=w.l.length?I('check'):LOGO(84),n>=w.l.length)}<b class="wtt">${E(n>=w.l.length?T('Hazır'):w.t)}</b><p>${E(w.s)}</p><ol class="stps">${w.l.map((s,i)=>`<li class="${i<n?'ok':i==n?'on':''}"><i>${i<n?I('check'):''}</i>${s}</li>`).join('')}</ol></div>`},null,0];
const waitBoot=async(t,s,fn,chk)=>{const b=me.boot,end=Date.now()+12*6e4;const st=n=>{if(S.w.n!=n&&pg=='wait'){S.w.n=n;paint()}};S.w={t,s,n:0,l:chk?[T('İndirme & Kurulum'),T('Yeniden başlatma')]:[T('Yeniden başlatma')]};go('wait');while(Date.now()<end){await new Promise(r=>setTimeout(r,2500));try{const r=await api('update?brief=1');if(me.boot!=b){if(pg!='wait')return;st(9);buzz('success');await new Promise(f=>setTimeout(f,1500));return pg=='wait'?fn():0}if(chk&&r.error)return fn(r.error)}catch(e){if(!e.s&&chk)st(1);if(e.s==401)return gate(T('qBot yeniden başladı. Devam etmek için Mini App\'i kapatıp yeniden açın.'),1)}}gate(T('Beklenenden uzun sürdü. Birkaç dakika sonra Mini App\'i yeniden açın.'),1)};
