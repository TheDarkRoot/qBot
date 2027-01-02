/* ---- Android uygulaması (android/): sayfa onun içinde açıkken telefonla konuştuğu yer ---- */
const APP=window.qBotApp||null,appR=(t,s)=>go2('phone',C.vi,t,s,'data-act="apps"');ACT.apps=()=>APP&&APP.settings();
/* parmak izi: anahtar uygulamada, telefonun okuyucusunun arkasında durur; hesabın adıyla saklanır */
const fgA=(a,o={})=>new Promise(r=>{window.qbFinger=k=>{window.qbFinger=null;r(k||'')};APP.finger(JSON.stringify({a,who:me.name,...o}))}),fgS=()=>{if(!APP||!APP.finger)return;const s=APP.finger(JSON.stringify({a:'state',who:me.name}));BIO.id='app:'+APP.id();BIO.ok=s!='none'&&!!APP.id();BIO.on=s=='on';if(pg=='acct'||pg=='secure')paint()};
if(APP&&APP.finger)Object.assign(BIO,{g:true,allow:async()=>true,keep:async k=>await fgA('keep',{key:k,title:T('Kritik işlemleri parmak iziyle onaylamak için'),no:T('Vazgeç')})=='ok',ask:()=>fgA('ask',{title:T('Bu işlemi onaylayın'),no:me.pw?T('Parolayla onayla'):T('PIN ile onayla')}).then(k=>{fgS();return k}),drop:async()=>APP.finger(JSON.stringify({a:'drop'}))});
/* uygulamanın getirdiği iş: açılacak sayfa, paylaşılan bağlantı, açılan .torrent dosyaları */
const appP=()=>{let p={};try{p=JSON.parse(APP.pending()||'{}')}catch(e){}if(p.go)ntG({p:p.go});if(p.add!=null)setTimeout(()=>addSheet(p.add),300);if(p.files&&p.files.length)setTimeout(()=>dropT(p.files.map(f=>new File([Uint8Array.from(atob(f.b),c=>c.charCodeAt(0))],f.n,{type:'application/x-bittorrent'}))),300)};
/* uygulamanın yeni sürümü: qBot günde bir kez bakar (me.app), sayfa kendi sürümüyle karşılaştırır. İndirmeyi tarayıcı yapar, imzayı Android denetler */
const vNew=(a,b)=>{a=a.split('.');b=b.split('.');for(let i=0;i<3;i++)if(+a[i]!=+b[i])return +a[i]>+b[i];return false},apvC=(/qBotApp\/(\d+\.\d+\.\d+)/.exec(navigator.userAgent)||[])[1]||'',apvN=()=>APP&&apvC&&me.app&&me.app.v&&vNew(me.app.v,apvC)?me.app.v:'';
const apvS=()=>sht('download',C.gn,T('Uygulamanın yeni sürümü var'),T('Sizdeki {0}, yenisi {1}',apvC,me.app.v),`<p style="line-height:1.55;margin:0 0 16px">${T('İndirme bitince dosyayı açıp güncellemeyi onaylayın. Ayarlarınız ve girişiniz olduğu gibi kalır.')}</p><div class="qa"><button class="bt" data-act="close">${T('Sonra')}</button><button class="bt p" data-act="apvd">${I('download')}${T('İndir')}</button></div>`);
ACT.apvs=()=>apvS();ACT.apvd=()=>{close();link(me.app.url)};HK.app=()=>{if(pg!='acct')go('acct');if(apvN())apvS()};
const apvR=()=>apvN()?go2('download',C.gn,T('Uygulamanın yeni sürümü var'),T('Sizdeki {0}, yenisi {1}',apvC,me.app.v),'data-act="apvs"'):!APP&&/Android/.test(navigator.userAgent)&&me.app&&me.app.v?go2('phone',C.vi,T('Android uygulaması'),T('Bildirimler, parmak izi ve paylaşma menüsüyle'),'data-act="apvd"'):'';
/* her sürüm için bir kez, başka bir iş açılmadıysa kendiliğinden söylenir */
const apvQ=()=>setTimeout(()=>{const v=apvN();if(!v||dg.open||pg!='home')return;try{if(localStorage.qapv==v)return;localStorage.qapv=v}catch(e){return}apvS()},1600);
/* girişten sonra: uygulamaya kendi anahtarı verilir; bildirimleri onunla sorar, ev ve dış adres arasında onunla geçer */
const appS=()=>{if(!APP)return;api('applink',{id:APP.id()}).then(r=>APP.pair(JSON.stringify(r))).catch(()=>{}).then(fgS).finally(()=>{appP();apvQ()});window.qbNative=appP};
/* telefonun geri tuşu: açık olanı kapatır, yoksa bir üst sayfaya döner. 0: ana sayfadayız */
window.qbBack=()=>{if(!me.name)return 0;const p=$('#pal'),b=$('#bp');if(p.open){p.close();return 1}if(!b.hidden){b.hidden=true;return 1}if(HE.on&&!dg.open){ACT.hec();return 1}if(vw.open||dg.open||pg!='home'){goBack();return 1}return 0};
