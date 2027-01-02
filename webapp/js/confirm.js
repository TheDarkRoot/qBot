/* ---- sohbetteki kritik düğmenin onayı: parola sohbete yazılmaz, burada parmak izi ya da parola sorulur ---- */
UP.ok='home';
P.ok=[()=>{const o=S.ok,h=(c,i,t,s,x='')=>sub(T('Onay'))+`<section class="card pad" style="text-align:center"><span class="tl" style="background:${c};width:72px;height:72px;border-radius:23px;font-size:36px;margin:6px auto 14px">${I(i)}</span><h2 style="font-size:20px;letter-spacing:-.03em;overflow-wrap:anywhere">${t}</h2><p class="nt" style="padding:4px 0 14px">${s}</p>${x}</section>`;
if(!o)return sub(T('Onay'))+spin;if(o.no)return h(C.gy,'clock',T('Onay bekleyen işlem yok'),M.confirm_gone);if(o.done)return h(C.gn,'check',T('Onaylandı'),T('İşlem sohbette sürüyor.'));
return h(C.am,'lock',E(o.what)||T('Onay'),T('Sohbette bastığınız düğme onayınızı bekliyor.'),`${BIO.on?`<button class="bt p" style="margin-bottom:12px" data-act="okb">${I('finger')}${T('{0} ile onayla',bioN())}</button>`:''}<form id="okf">${pinIn('okp')}<p class="er" id="oke" role="alert" hidden></p><button class="bt p${BIO.on?' p2':''}">${I('check')}${T('Onayla')}</button></form>`)},
async()=>{if(S.ok&&S.ok.t==S.okt)return;try{const r=await api('confirm?id='+encodeURIComponent(S.okt||''));me.pw=!!r.pw;S.ok={...r,t:S.okt}}catch(e){if(e.message!='confirm_gone')throw e;S.ok={no:1,t:S.okt}}cnB()},0];
const cnS=async p=>{await api('confirm',{id:S.okt,...p});S.ok={done:1,t:S.okt};paint();buzz('success');setTimeout(()=>post('web_app_close'),1300)},
cnN=e=>{if(e.message!='confirm_gone')return false;S.ok={no:1,t:S.okt};paint();return true};
ACT.okb=async()=>{const k=await bioKey();if(k)try{await cnS(k)}catch(e){if(!cnN(e)){bioBad(e);paint()}}};
FORM.okf=async()=>{try{await cnS({pin:$('#okp').value})}catch(e){if(cnN(e))return;const p=$('#oke');p.textContent=why(e);p.hidden=false;buzz('error');$('#okp').value='';$('#okp').focus()}};
/* parmak izi açıksa kendiliğinden bir kez sorulur */
const cnB=()=>{const o=S.ok;if(!o||!o.what&&o.no||o.done||!BIO.on||o.asked)return;o.asked=1;paint();ACT.okb()};
