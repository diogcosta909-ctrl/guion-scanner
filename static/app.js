document.addEventListener('click',async e=>{
  const b=e.target.closest('[data-copy]');
  if(!b)return;
  const t=document.getElementById(b.dataset.copy).innerText;
  try{await navigator.clipboard.writeText(t)}catch(_){const r=document.createRange();r.selectNode(document.getElementById(b.dataset.copy));getSelection().removeAllRanges();getSelection().addRange(r);document.execCommand('copy')}
  const o=b.textContent;b.textContent='¡Copiado!';setTimeout(()=>b.textContent=o,1400);
});
const cmp=document.getElementById('cmp');
if(cmp){const f=()=>{const n=document.querySelectorAll('.chk:checked').length;cmp.disabled=n<2||n>5;cmp.textContent=n>1?`Comparar (${n})`:'Comparar'};
document.addEventListener('change',f);f()}
document.querySelectorAll('form[data-busy]').forEach(f=>f.addEventListener('submit',()=>{const b=f.querySelector('button[type=submit],button:not([type])');if(b){b.disabled=true;b.textContent=f.dataset.busy}}));

if(location.hash.length>1){try{const t=document.querySelector(location.hash);if(t&&t.tagName=='DETAILS')t.open=true}catch(_){}}
(function(){const ch=[...document.querySelectorAll('.chips[data-tabs] a')];if(!ch.length)return;
const secs=[...document.querySelectorAll('section.sec')];
const show=()=>{let id=(location.hash||'#resumen').slice(1);if(!secs.some(s=>s.id==id))id='resumen';
secs.forEach(s=>s.classList.toggle('on',s.id==id));ch.forEach(c=>c.classList.toggle('on',c.getAttribute('href')=='#'+id))};
window.addEventListener('hashchange',()=>{show();window.scrollTo(0,0)});show()})();

(function(){const sp=document.querySelector('[data-study="1"]');if(!sp)return;
const tick=async()=>{try{const s=await (await fetch('/estudio/estado')).json();
const el=sp.querySelector('.st');if(el)el.textContent=s.running?({solo:'① Estudiando vídeos… ',comparacion:'② Comparando… ',final:'③ Estudios finales… '}[s.phase]?({solo:'① Estudiando vídeos… ',comparacion:'② Comparando… ',final:'③ Estudios finales… '}[s.phase]+s.done+'/'+s.total):s.phase=='cuenta'?'SCAN: cuenta…':'SCAN: estudio final…'):'';
if(s.running)setTimeout(tick,3000);else location.reload()}catch(_){setTimeout(tick,5000)}};tick()})();

(function(){const sp=document.querySelector('[data-guia="1"]');if(!sp)return;
const tick=async()=>{try{const s=await (await fetch('/guia/estado')).json();
const el=sp.querySelector('.st');if(el)el.textContent=s.running?(s.total?('Corrigiendo… '+s.done+'/'+s.total+' tandas de días'):'Leyendo la guía…'):'';
if(s.running)setTimeout(tick,3000);else location.reload()}catch(_){setTimeout(tick,5000)}};tick()})();

(function(){const bx=document.querySelector('[data-gen]');if(!bx)return;
const tick=async()=>{try{const s=await (await fetch('/generar/'+bx.dataset.gen+'/estado')).json();
if(s.status==='running')setTimeout(tick,3000);else location.reload()}catch(_){setTimeout(tick,5000)}};tick()})();

(function(){const sel=document.querySelector('select[name=series_id]');if(!sel)return;
const panels=[...document.querySelectorAll('[data-gsid]')];if(!panels.length)return;const dia=document.querySelector('input[name=dia]');
const upd=()=>{panels.forEach(p=>p.hidden=p.dataset.gsid!=sel.value)};
const open=()=>{const p=panels.find(p=>!p.hidden);if(!p||!dia||!dia.value)return;const d=p.querySelector('details.gd[data-dia="'+dia.value+'"]');if(d){p.querySelector('details.gall').open=true;p.querySelectorAll('details.gd').forEach(x=>x.open=x===d);d.scrollIntoView({block:'nearest'})}};
sel.addEventListener('change',()=>{upd();open()});if(dia)dia.addEventListener('input',open);upd()})();

(function(){const sel=document.querySelector('select[name=series_id]');if(!sel)return;const bl=[...document.querySelectorAll('[data-solo]')];if(!bl.length)return;
const upd=()=>{const s=sel.value==='-1';bl.forEach(b=>b.hidden=(b.dataset.solo==='suelto')!==s)};sel.addEventListener('change',upd);upd()})();

(function(){const bx=document.querySelector('[data-poll]');if(!bx)return;
const tick=async()=>{try{const s=await (await fetch(bx.dataset.poll)).json();const el=bx.querySelector('.st');
if(el&&s.step)el.textContent=s.step+(s.total?' ('+(s.done||0)+'/'+s.total+')':'');
if(s.running)setTimeout(tick,3000);else location.reload()}catch(_){setTimeout(tick,5000)}};tick()})();
