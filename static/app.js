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
