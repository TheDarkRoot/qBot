/* ---- telefon: tam ekran, ana ekran kısayolu, parmak izi, profil fotoğrafı, ana menü düzeni ---- */
const LS={get:k=>{try{return localStorage[k]||''}catch(e){return ''}},set:(k,v)=>{try{if(v)localStorage[k]=v;else delete localStorage[k]}catch(e){}}};
const tgv=(a,b)=>{const[x,y]=(HP.get('tgWebAppVersion')||'0').split('.').map(Number);return x>a||x==a&&(y||0)>=b};
/* Telegram'a sorar, yanıtını bekler; süre dolarsa null döner. */
const tgAsk=(n,d,ev,ms=8000)=>new Promise(r=>{const t=setTimeout(()=>{delete WT[ev];r(null)},ms);WT[ev]=x=>{clearTimeout(t);r(x||{})};post(n,d)});
/* tam ekran: üstte durum çubuğu ve Telegram'ın iki düğmesi kadar boşluk bırakılır */
const FU={on:false,s:{},c:{}},safe=()=>{const r=document.documentElement,t=(+FU.s.top||0)+(+FU.c.top||0),b=(+FU.s.bottom||0)+(+FU.c.bottom||0);r.classList.toggle('full',FU.on);if(FU.on){r.style.setProperty('--st',`max(env(safe-area-inset-top),${t}px)`);r.style.setProperty('--sb',`max(env(safe-area-inset-bottom),${b}px)`)}else{r.style.removeProperty('--st');r.style.removeProperty('--sb')}};
EV.safe_area_changed=d=>{FU.s=d||{};safe()};EV.content_safe_area_changed=d=>{FU.c=d||{};safe()};
EV.fullscreen_changed=d=>{FU.on=!!(d&&d.is_fullscreen);post('web_app_request_safe_area');post('web_app_request_content_safe_area');safe();if(pg=='look')paint()};
EV.fullscreen_failed=d=>{if(d&&d.error=='ALREADY_FULLSCREEN')return EV.fullscreen_changed({is_fullscreen:true});LS.set('qfull','');toast(T('Telegram bu cihazda tam ekrana izin vermiyor.'),true);if(pg=='look')paint()};
TG.full=async on=>{LS.set('qfull',on?'1':'');post(on?'web_app_request_fullscreen':'web_app_exit_fullscreen');return true};
/* ana ekran kısayolu */
EV.home_screen_checked=d=>{S.hs=d&&d.status;if(pg=='look')paint()};EV.home_screen_added=()=>{S.hs='added';toast(T('Kısayol telefonun ana ekranına eklendi'));if(pg=='look')paint()};EV.home_screen_failed=()=>toast(T('Telegram bu cihazda kısayol ekleyemiyor.'),true);
ACT.hsc=()=>post('web_app_add_to_home_screen');
/* parmak izi: anahtar telefonda, parmak izinin arkasında durur; modem yalnızca özetini bilir */
const BIO={ok:false,on:false,g:false,id:'',t:''},bioN=()=>BIO.t=='face'?T('Yüz tanıma'):T('Parmak izi');
EV.biometry_info_received=d=>{d=d||{};BIO.ok=!!(d.available&&d.device_id);BIO.g=!!d.access_granted;BIO.id=d.device_id||'';BIO.t=d.type||'';BIO.on=BIO.ok&&BIO.g&&!!d.token_saved;if(pg=='me'||pg=='secure')paint()};
const bioOn=async()=>{if(!BIO.g){const d=await tgAsk('web_app_biometry_request_access',{reason:T('Kritik işlemleri PIN yerine onaylamak için')},'biometry_info_received',120000);if(!d||!d.access_granted){toast(T('Telegram ayarlarından izin verilmeden kullanılamaz.'),true);return false}}
const r=await act(()=>api('bio',{a:'set',device:BIO.id}));if(!r)return false;const u=await tgAsk('web_app_biometry_update_token',{token:r.key},'biometry_token_updated',60000);
if(!u||u.status!='updated'){api('bio',{a:'drop',device:BIO.id}).catch(()=>{});toast(T('Açılamadı, tekrar deneyin.'),true);return false}BIO.on=true;toast(T('Artık PIN yerine kullanabilirsiniz'));return true};
const bioOff=async()=>{if(!await act(()=>api('bio',{a:'drop',device:BIO.id}),T('Kapatıldı')))return false;BIO.on=false;await tgAsk('web_app_biometry_update_token',{token:''},'biometry_token_updated',4000);return true};
TG.bio=on=>on?bioOn():bioOff();
/* true: onaylandı, false: PIN sorulsun, null: kilitli */
const bioUse=async()=>{const d=await tgAsk('web_app_biometry_request_auth',{reason:T('Bu işlemi onaylayın')},'biometry_auth_requested',60000);if(!d||d.status!='authorized'||!d.token)return false;try{await api('bio',{a:'use',device:BIO.id,key:d.token});return true}catch(e){if(e.message=='pin_locked'){toast(why(e),true);return null}if(e.message=='bio_gone'){BIO.on=false;post('web_app_biometry_update_token',{token:''});toast(T('PIN değiştiği için bir kez PIN girmeniz gerekiyor.'),true)}else toast(why(e),true);return false}};
const bioR=()=>me.pin&&BIO.ok?swr('finger',C.gn,bioN(),T('Bu telefonda PIN yerine kullanılır, PIN yedek kalır'),'bio',BIO.on):'';
/* profil fotoğrafı: önce baş harf görünür, fotoğraf gelince yerini alır */
const AV={},av=(p,c)=>{const id=p.id;if(id&&!(id in AV)){AV[id]='';api('avatar?id='+id).then(r=>{if(r.img){AV[id]=r.img;paint()}}).catch(()=>{})}return `<span class="${c}">${AV[id]?`<img src="${E(AV[id])}" alt="">`:ini(p)}</span>`};
/* ana menü düzeni */
let HN_;const hN=()=>HN_||(HN_={wa:['bell',C.rd,T('Dikkat kartı')],sp:['activity',C.cy,T('Hız grafiği')],tr:['list',C.cy,T('Torrentler')],dk:['folder',C.am,me.role=='admin'?T('Dosyalar'):T('Disk')],sy:['router',C.vi,T('Sistem')],pc:['monitor',C.te,T('Bilgisayarım')],tm:['keyboard',C.gy,T('Terminal')],st:['cog',C.pk,T('Ayarlar')]});
const hAll=()=>me.role=='admin'?Object.keys(hN()):['wa','sp','tr','dk'],hOrd=()=>{const a=hAll(),o=((me.look||{}).order||[]).filter(k=>a.includes(k));a.forEach((k,i)=>{if(!o.includes(k))o.splice(Math.min(i,o.length),0,k)});return o},hOff=()=>(me.look||{}).off||[];
const hSave=async(order,off)=>{const old=me.look;me.look={order,off};paint();const r=await act(()=>api('look',{order,off}));if(!r){me.look=old;paint()}return r};
P.look=[()=>{const o=hOrd(),f=hOff();return sub(T('Görünüm'))+`<div class="h2">${T('Ana menü kartları')}</div><p class="nt" style="padding-top:6px">${T('Oklarla sırasını değiştirin, istemediğinizi kapatın.')}</p><section class="card">${o.map((k,i)=>`<div class="li lk ${f.includes(k)?'no':''}">${tile(hN()[k][0],hN()[k][1])}<div><b>${hN()[k][2]}</b></div><button class="mo" data-hm="${i}" data-d="-1" ${i?'':'disabled'} aria-label="${T('Yukarı')}">${I('up1')}</button><button class="mo" data-hm="${i}" data-d="1" ${i<o.length-1?'':'disabled'} aria-label="${T('Aşağı')}">${I('dn1')}</button><label class="sw"><input type="checkbox" data-hv="${k}" ${f.includes(k)?'':'checked'} aria-label="${hN()[k][2]}"></label></div>`).join('')}</section>${(me.look||{}).order?`<button class="bt" style="margin-bottom:12px" data-act="hrs">${I('undo')}${T('İlk hâline döndür')}</button>`:''}
${tgv(8,0)?`<div class="h2" style="margin-top:20px">${T('Bu telefonda')}</div><section class="card">${swr('expand',C.vi,T('Tam ekran'),T('Telegram\'ın üst çubuğu gizlenir'),'full',FU.on||!!LS.get('qfull'))}${S.hs=='unsupported'?'':S.hs=='added'?li(tile('phone',C.gn),T('Ana ekran kısayolu'),T('Eklendi'),`<span style="color:var(--ok);font-size:20px">${I('check')}</span>`):go2('phone',C.gn,T('Ana ekran kısayolu'),T('qBot tek dokunuşla açılır'),'data-act="hsc"')}</section>`:''}`},null,0,null,()=>{if(go.from!='look')UP.look=go.from=='home'?'home':me.role=='admin'?'set':'me';if(tgv(8,0))post('web_app_check_home_screen')}];
ON.push(x=>{if(!x.hm)return;const o=hOrd(),i=+x.hm,j=i+ +x.d;[o[i],o[j]]=[o[j],o[i]];hSave(o,hOff());return true});ACT.hrs=()=>hSave([],[]).then(r=>{if(r){me.look={};paint()}});
document.addEventListener('change',e=>{const k=e.target.dataset.hv;if(k)hSave(hOrd(),e.target.checked?hOff().filter(x=>x!=k):[...hOff(),k])});
/* bildirimdeki düğme: "sayfa" ya da "sayfa-ayrıntı" */
const openAt=s=>{const[p,...r]=s.split('-'),x=r.join('-');if(p=='tor'&&/^[0-9a-f]{40,64}$/i.test(x)){S.T=null;S.Th=x.toLowerCase();S.tab='info';UP.tor='list';return 'tor'}if(p=='list'){if(FLT[x]){fl=x;fcat='';q=''}return 'list'}return P[p]&&(me.role=='admin'||p=='asks'||p=='me'||p=='lim'&&me.control)&&!['wait','ftext','addp','pcset'].includes(p)?p:'home'};
const tgStart=()=>{if(tgv(7,2))post('web_app_biometry_get_info');if(tgv(8,0)&&LS.get('qfull'))post('web_app_request_fullscreen')};
