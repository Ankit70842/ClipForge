importScripts('pairing.js');
let busy = false;
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
async function bridge(path, body) {
  const r = await fetch('http://127.0.0.1:8777' + path, {
    method: 'POST', headers: {'Content-Type':'application/json','Authorization':'Bearer '+CLIPS_PAIRING},
    body: JSON.stringify(body), signal: AbortSignal.timeout(10000)
  });
  if (!r.ok) throw new Error('Local worker unavailable or receipt needs attention');
  return r.json();
}
async function badge(enabled) {
  await chrome.action.setBadgeText({text: enabled ? 'ON' : 'OFF'});
  await chrome.action.setBadgeBackgroundColor({color: enabled ? '#377c38' : '#666666'});
}
chrome.runtime.onInstalled.addListener(async () => {
  await chrome.storage.local.set({enabled:false});
  await badge(false);
  chrome.alarms.create('submit', {periodInMinutes:0.5});
});
chrome.action.onClicked.addListener(async () => {
  const {enabled} = await chrome.storage.local.get('enabled');
  await chrome.storage.local.set({enabled:!enabled});
  await badge(!enabled);
  if (!enabled) await run();
});
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === 'submit') run(); });
chrome.runtime.onMessage.addListener((message,sender,respond) => {
  if(sender.id!==chrome.runtime.id || message?.kind!=='receipt' || !sender.tab || !sender.url?.startsWith('https://contentrewards.com/c/')) return;
  (async()=>{
    try {
      const {id,nonce,status,receipt}=message;
      await bridge('/finish',{id,nonce,status,receipt});
      await chrome.storage.local.set({lastResult:{id,status,receipt},inFlight:null});
      respond({saved:true});
    } catch { respond({saved:false}); }
  })();
  return true;
});

async function run() {
  if (busy || !(await chrome.storage.local.get('enabled')).enabled) return;
  busy=true;
  // Keep the event worker alive while a platform's server checks a fresh post.
  const keepAlive=setInterval(()=>chrome.storage.local.get('enabled'),15000);
  let job, tab;
  try {
    ({job}=await bridge('/claim',{}));
    if (!job) return;
    // A new tab avoids changing any tab the user is working in.
    const target=job.verify_only?'https://contentrewards.com/c/submissions':job.campaign_url;
    tab=await chrome.tabs.create({url:target, active:true});
    let loaded=false;
    for (let i=0;i<40;i++) {
      await pause(500);
      const current=await chrome.tabs.get(tab.id);
      if (current.status==='complete') {
        if (current.url!==target) throw new Error('Login or navigation required; finish manually');
        loaded=true; break;
      }
    }
    if (!loaded) throw new Error('Campaign page did not load');
    await chrome.storage.local.set({inFlight:{id:job.id,tabId:tab.id,started:Date.now()}});
    const results=await chrome.scripting.executeScript({target:{tabId:tab.id},func:submitVisibleForm,args:[job]});
    const result=results[0]?.result;
    if (!result) throw new Error('No browser receipt; verify manually');
    if(!result.saved) throw new Error('Browser result was not acknowledged; verify the portal');
    await chrome.storage.local.set({lastResult:{id:job.id,...result},inFlight:null});
    if (result.status==='submitted') await chrome.tabs.remove(tab.id);
    else await chrome.action.setBadgeText({text:'CHECK'});
  } catch (error) {
    if (job) {
      // Injection may have clicked Submit before being interrupted. An unknown
      // result must never cause a duplicate attempt.
      try { await bridge('/finish',{id:job.id,nonce:job.nonce,status:'uncertain',receipt:String(error.message).slice(0,1800)}); } catch {}
    }
    await chrome.action.setBadgeText({text:'CHECK'});
  } finally { clearInterval(keepAlive);busy=false; }
}

async function submitVisibleForm(job) {
  let sent=false;
  let stage='campaign page';
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const visible=e=>!!e && !e.closest('[aria-hidden="true"],[inert]') && getComputedStyle(e).visibility==='visible' && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const label=e=>(e.getAttribute('aria-label') || e.innerText || e.textContent).replace(/\s+/g,' ').trim();
  const buttons=(root,text)=>[...root.querySelectorAll('button')].filter(e=>visible(e) && label(e) && (label(e)===text || label(e).replaceAll(text,'').trim()===''));
  const wait=async fn=>{for(let i=0;i<50;i++){const x=fn();if(x)return x;await sleep(300);}throw new Error('Expected control unavailable at '+stage+'; buttons: '+[...document.querySelectorAll('main button,#main-content button,[role="dialog"] button')].filter(visible).map(label).slice(0,20).join(' | ').slice(0,700));};
  const acknowledge=async result=>{
    // Sending from the page wakes the background worker even if Chrome suspended
    // the original long-running executeScript caller. Never submit again for ACK.
    for(let i=0;i<3;i++) {
      try {
        const response=await chrome.runtime.sendMessage({kind:'receipt',id:job.id,nonce:job.nonce,...result});
        if(response?.saved)return {...result,saved:true};
      }catch{}
      await sleep(500);
    }
    return {...result,saved:false};
  };
  try {
    if(job.verify_only) {
      if(location.href!=='https://contentrewards.com/c/submissions') throw new Error('Reconciliation requires the submissions page');
      stage='existing submission card';
      await wait(()=>[...document.querySelectorAll('a[href]')].find(e=>visible(e) && e.href===job.post_url));
      const links=[...document.querySelectorAll('a[href]')].filter(e=>visible(e) && e.href===job.post_url);
      let card;
      for(const link of links) {
        let node=link.parentElement;
        for(let i=0;node && i<8;i++,node=node.parentElement) {
          const postLinks=[...node.querySelectorAll('a[href]')].map(e=>e.href).filter(u=>/^https:\/\/www\.(youtube\.com|instagram\.com)\//.test(u));
          if(node.textContent.includes(job.campaign_title) && postLinks.length && postLinks.every(u=>u===job.post_url)) {card=node;break;}
        }
        if(card)break;
      }
      if(!card || !job.campaign_title) throw new Error('Matching post and campaign card could not be verified; no resubmission attempted');
      return await acknowledge({status:'submitted',receipt:'Verified existing Content Rewards submission card for '+job.post_url+' in '+job.campaign_title+' at '+new Date().toISOString()+'. No resubmission was attempted.'});
    }
    if(location.href!==job.campaign_url || Date.now()/1000>job.deadline-45) throw new Error('Wrong campaign or insufficient submission time');
    stage='campaign main';
    const main=await wait(()=>[...document.querySelectorAll('#main-content,main,[role="main"]')].find(visible));
    stage='open form';
    const open=await wait(()=>buttons(main,'Submit clip').find(e=>!e.disabled));
    // Responsive headers can expose two open-form buttons. Both belong to the
    // exact approved campaign's main section. Opening a form is safe to retry
    // while React finishes hydrating; the final Submit action is never retried.
    let dialog;
    for(let i=0;i<30;i++) {
      dialog=[...document.querySelectorAll('[role="dialog"]')].find(e=>visible(e) && e.textContent.includes('Posted from one of your'));
      if(dialog) break;
      if(i%5===0) open.click();
      await sleep(400);
    }
    if(!dialog) throw new Error('Campaign submission dialog did not open; no post was submitted');
    stage='link field';
    const inputs=[...dialog.querySelectorAll('input,textarea')].filter(e=>visible(e) && (e.getAttribute('aria-label')==='Clip link' || e.placeholder==='Paste a link'));
    if(inputs.length!==1) throw new Error('Submission link field changed');
    const input=inputs[0];
    const descriptor=Object.getOwnPropertyDescriptor(input.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype,'value');
    descriptor.set.call(input,job.post_url); input.dispatchEvent(new Event('input',{bubbles:true})); input.dispatchEvent(new Event('change',{bubbles:true}));
    const label="I've read the requirements and accept that non-compliant clips may be auto-rejected.";
    const boxes=[...dialog.querySelectorAll('input[type="checkbox"],[role="checkbox"]')].filter(visible);
    if(boxes.length!==1 || !dialog.textContent.includes(label)) throw new Error('Campaign acknowledgement changed; review manually');
    if(!boxes[0].checked && boxes[0].getAttribute('aria-checked')!=='true') boxes[0].click();
    stage='final Submit button';
    const submit=await wait(()=>buttons(dialog,'Submit clip').find(e=>!e.disabled && e.getAttribute('aria-disabled')!=='true'));
    if(Date.now()/1000>job.deadline-30) throw new Error('Submission window is ending');
    sent=true; submit.click();
    stage='success receipt';
    await wait(()=>[...document.querySelectorAll('[role="dialog"]')].some(e=>visible(e) && e.textContent.includes('Clip submitted') && e.textContent.includes('now part of the campaign')));
    return await acknowledge({status:'submitted',receipt:'Content Rewards displayed Clip submitted and now part of the campaign after submitting '+job.post_url+' at '+new Date().toISOString()});
  } catch(error) {
    return await acknowledge({status:sent?'uncertain':'needs_attention',receipt:String(error.message).slice(0,1800)});
  }
}
