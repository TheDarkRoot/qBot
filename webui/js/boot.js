/* ---- WebUI: dil ve oturum. Ortak betiklerin (webapp/js) beklediği adlar burada tanımlanır. ---- */
const AB='/ui/api/',WEB=true,HK={},HP=new URLSearchParams(''),BOOT={};let LG='tr',LC='tr-TR',L={},PR=null;
const PF_={ru:['one','few','many'],uk:['one','few','many'],pl:['one','few','many']};
const T=(k,...a)=>{let s=L[k]||k.split('§')[0];if(s.includes('||')){const f=s.split('||'),i=(PF_[LG]||['one','other']).indexOf(PR.select(parseFloat(String(a[0]).replace(/[^\d.,]/g,''))||0));s=f[i<0?f.length-1:Math.min(i,f.length-1)]}return a.length?s.replace(/\{(\d)\}/g,(_,i)=>a[i]):s};
/* Mini App'e ya da Telegram'a göre yazılmış metinlerin buradaki karşılığı. */
const SWAP=()=>{for(const [a,b] of [
['Oturum sona erdi. Mini App\'i kapatıp yeniden açın.',T('Oturumunuz sona erdi. Yeniden giriş yapın.')],
['Beklenenden uzun sürdü. Birkaç dakika sonra Mini App\'i yeniden açın.',T('Beklenenden uzun sürdü. Birkaç dakika sonra sayfayı yenileyin.')],
['Mini App\'i kapat',T('Yenile')],
['Mini App\'i kapatabilirsiniz, bitince bildirim gelir.',T('Bu sayfayı kapatabilirsiniz, bitince bildirim gelir.')],
['Mini App ve dosya indirme bağlantıları bu ayarları kullanır.',T('WebUI, Mini App ve indirme bağlantıları bu ayarları kullanır.')],
['Mini App bundan sonra {0} adresinden açılır. Adres yanlışsa yalnızca sohbetten düzeltebilirsiniz.',T('Mini App ve indirme bağlantıları bundan sonra {0} adresini kullanır.')],
['Web erişimini tümden kapatmak bu sayfayı da kapatır, bu yüzden yalnızca sohbetten yapılabilir.',T('Mini App, Telegram Bağlantısı sayfasından açılıp kapatılır.')],
['Bu dosyanın biçimini telefonunuz burada oynatamıyor. İndirip ya da bağlantısını kopyalayıp VLC gibi bir oynatıcıda açabilirsiniz.',T('Tarayıcınız bu dosyanın biçimini oynatamıyor. İndirip ya da bağlantısını kopyalayıp VLC gibi bir oynatıcıda açabilirsiniz.')],
['Komut {0} dakika geçerlidir. Komutu bilgisayara taşımanın kolay yolu, bu sayfayı bilgisayardaki Telegram\'da açmaktır.',T('Komutun geçerlilik süresi: {0} dk')],
['Sohbete gönder',T('Telegram\'a gönder')],['Kopyalanamadı. Metne basılı tutup kopyalayın.',T('Kopyalanamadı')],
['Ana menü kartları, tam ekran, kısayol',T('Tema, renk, hareketli çubuklar, ana sayfa kartları')],
['qBot buradan durdurulamaz, çünkü Mini App de onunla birlikte kapanır.',T('qBot buradan durdurulamaz.')]
])if(b)L[a]=b};
/* kurulum teklifi sayfa çizilmeden de gelebilir */
addEventListener('beforeinstallprompt',e=>{e.preventDefault();HK.inst=e;if(HK.instD)HK.instD()});
(async()=>{const get=async n=>{const r=await fetch(AB+n,{headers:{'X-QBot':'1'}}),j=await r.json();if(!r.ok){BOOT.s=r.status;BOOT.b=j;throw 0}return j};
try{BOOT.me=await get('session')}catch(e){}
try{LG=(BOOT.me?BOOT.me.lang:localStorage.qlang||navigator.language||'tr').slice(0,2).toLowerCase();if(BOOT.me)localStorage.qlang=LG}catch(e){}
if(LG!='tr')try{const w=await get('words?l='+LG);L=w.words;LG=w.lang}catch(e){LG='tr'}
SWAP();LC=LG=='tr'?'tr-TR':LG+'-u-ca-gregory-nu-latn';PR=new Intl.PluralRules(LG);document.documentElement.lang=LG;if(LG=='fa'||LG=='ar')document.documentElement.dir='rtl';MAIN()})();
