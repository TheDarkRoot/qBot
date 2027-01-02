/* ---- dil ve oturum: arayüz ancak metinleri geldikten sonra kurulur ---- */
/* AB: isteklerin adresi. WEB ve HK'yi yalnızca WebUI kullanır (webui/js/boot.js). */
const AB='/app/api/',WEB=false,HK={},HP=new URLSearchParams(location.hash.slice(1)),BOOT={};let LG='tr',LC='tr-TR',L={},PR=null;
/* T(metin,değer…): seçili dildeki karşılığı. "tekil||çoğul" biçimleri ilk değere göre seçilir; § sonrası yalnızca çevirmene not. */
const PF_={ru:['one','few','many'],uk:['one','few','many'],pl:['one','few','many']};
const T=(k,...a)=>{let s=L[k]||k.split('§')[0];if(s.includes('||')){const f=s.split('||'),i=(PF_[LG]||['one','other']).indexOf(PR.select(parseFloat(String(a[0]).replace(/[^\d.,]/g,''))||0));s=f[i<0?f.length-1:Math.min(i,f.length-1)]}return a.length?s.replace(/\{(\d)\}/g,(_,i)=>a[i]):s};
(async()=>{const get=async(n,o)=>{const r=await fetch(AB+n,o),j=await r.json();if(!r.ok){BOOT.s=r.status;BOOT.b=j;throw 0}return j};let old='';try{old=sessionStorage.qtok||'';delete sessionStorage.qtok}catch(e){}
try{BOOT.me=await (old?get('session',{headers:{Authorization:'Bearer '+old}}).then(m=>({...m,token:old})):Promise.reject(0)).catch(e=>{if(!HP.get('tgWebAppData'))throw e;return get('login',{method:'POST',body:JSON.stringify({init:HP.get('tgWebAppData')})})})}catch(e){}
try{LG=(BOOT.me?BOOT.me.lang:(JSON.parse(new URLSearchParams(HP.get('tgWebAppData')||'').get('user')||'{}').language_code||navigator.language||'tr')).slice(0,2).toLowerCase()}catch(e){}
if(LG!='tr')try{const w=await get('words?l='+LG);L=w.words;LG=w.lang}catch(e){LG='tr'}
LC=LG=='tr'?'tr-TR':LG+'-u-ca-gregory-nu-latn';PR=new Intl.PluralRules(LG);document.documentElement.lang=LG;if(LG=='fa'||LG=='ar')document.documentElement.dir='rtl';MAIN()})();
