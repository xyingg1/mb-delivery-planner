/* Delivery confirmation form, used by the driver page and the planner.
   SignForm(box, {cars:[names], save: async ({name, sign, photo, note}) => {}}) */
window.SignForm=(box,{cars,save})=>{
  const el=(t,p={},...k)=>{const e=Object.assign(document.createElement(t),p);e.append(...k);return e};
  const css='display:block;width:100%;box-sizing:border-box;min-height:50px;font:inherit;color:inherit;background:transparent;border:1px solid #6b6f74;padding:10px 12px;margin-top:4px';
  const lab=(t,i)=>{i.style.cssText=css;return el('label',{style:'display:block;margin:14px 0'},t,i)};
  const name=el('input',{autocomplete:'off',maxLength:80}),note=el('input',{maxLength:300,placeholder:'For example: scratch on the left door'}),pic=el('input',{type:'file',accept:'image/*'});pic.setAttribute('capture','environment');
  const cv=el('canvas',{style:'display:block;width:100%;height:170px;background:#fff;touch-action:none;margin-top:4px;cursor:crosshair'});cv.setAttribute('role','img');cv.setAttribute('aria-label','Signature box');
  const clear=el('button',{type:'button',textContent:'Clear signature',className:'btn sm',style:'margin-top:8px'}),ok=el('button',{type:'button',textContent:'Confirm delivery',className:'btn acc go',style:'margin-top:18px'}),msg=el('p',{});msg.setAttribute('role','status');
  box.replaceChildren(el('p',{textContent:'Cars handed over: '+cars.join(', ')}),lab('Received by (name)',name),el('div',{},'Signature',cv,clear),lab('Damage or missing items (optional)',note),lab('Photo (optional)',pic),ok,msg);
  const W=700,H=Math.round(W*170/Math.max(260,cv.clientWidth||500));cv.width=W;cv.height=H;const c=cv.getContext('2d');let len=0,last=null;
  const wipe=()=>{c.fillStyle='#fff';c.fillRect(0,0,W,H);c.lineWidth=4;c.lineCap=c.lineJoin='round';c.strokeStyle='#111';len=0};wipe();clear.onclick=wipe;
  const at=e=>{const r=cv.getBoundingClientRect();return [(e.clientX-r.left)*W/r.width,(e.clientY-r.top)*H/r.height]};
  cv.onpointerdown=e=>{e.preventDefault();cv.setPointerCapture(e.pointerId);last=at(e)};
  cv.onpointermove=e=>{if(!last)return;const p=at(e);c.beginPath();c.moveTo(...last);c.lineTo(...p);c.stroke();len+=Math.hypot(p[0]-last[0],p[1]-last[1]);last=p};
  cv.onpointerup=cv.onpointercancel=()=>{last=null};
  const shrink=async f=>{const b=await createImageBitmap(f),k=Math.min(1,1200/Math.max(b.width,b.height)),p=el('canvas',{width:Math.round(b.width*k),height:Math.round(b.height*k)});p.getContext('2d').drawImage(b,0,0,p.width,p.height);for(const q of [.75,.6,.45,.3]){const u=p.toDataURL('image/jpeg',q);if(u.length<850000)return u}throw new Error('This photo is too large.')};
  ok.onclick=async()=>{const n=name.value.trim();if(n.length<2){msg.textContent='Type the name of the person who received the cars.';name.focus();return}if(len<60){msg.textContent='Ask them to sign in the white box.';return}
    ok.disabled=true;msg.textContent='Saving…';try{let photo=null;if(pic.files[0])try{photo=await shrink(pic.files[0])}catch(e){throw new Error('The photo could not be read. Take it again or leave it out.')}
      await save({name:n,sign:cv.toDataURL('image/png'),photo,note:note.value.trim()});msg.textContent='Saved.'}catch(e){msg.textContent=e.message;ok.disabled=false}};
};
