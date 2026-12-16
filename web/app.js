const $=id=>document.getElementById(id);
let registering=false;
let token=sessionStorage.getItem('nova_access_token');
const chatMessages=[];
let conversationId=sessionStorage.getItem('nova_conversation_id');
async function checkApi(){try{const r=await fetch('/health');if(!r.ok)throw Error();$('api-status').textContent='Online';$('api-status').previousElementSibling.style.background='#72d6a0'}catch{$('api-status').textContent='Offline'}}
function showWorkspace(email){$('auth-panel').hidden=true;$('workspace').hidden=false;$('profile').textContent=(email||'Workspace')+' · Sign out';loadTasks();loadVault();renderAgentGrid();loadConversations();loadTools();loadMemory();loadDispatch();loadApprovalsFull();loadSessions();loadWorkspace()}
function showAuth(){token=null;sessionStorage.removeItem('nova_access_token');chatMessages.length=0;$('auth-panel').hidden=false;$('workspace').hidden=true;$('profile').textContent='Guest workspace';$('task-list').replaceChildren();$('approval-list').replaceChildren();$('vault-list').replaceChildren();$('vault-key').value='';$('chat-messages').replaceChildren();appendChatBubble('assistant',"Hello. I'm NOVA BRAIN. What would you like to work on?");$('chat-error').textContent='';}
$('profile').addEventListener('click',()=>{if(token)showAuth()});
document.querySelectorAll('.nav[data-panel]').forEach(button=>button.addEventListener('click',()=>{document.querySelectorAll('.nav').forEach(x=>x.classList.remove('active'));button.classList.add('active');document.querySelectorAll('.workspace-panel').forEach(x=>x.hidden=true);const panel=$(button.dataset.panel);panel.hidden=false;if(button.dataset.scroll){$(button.dataset.scroll).scrollIntoView({behavior:'smooth'})}else panel.scrollIntoView({behavior:'smooth',block:'start'})}));
$('auth-switch').addEventListener('click',()=>{registering=!registering;$('auth-title').textContent=registering?'Create your NOVA account':'Welcome to NOVA';$('auth-description').textContent=registering?'Your private workspace starts here.':'Sign in to access your private workspace.';$('auth-submit').textContent=registering?'Create account':'Sign in';$('auth-switch').textContent=registering?'Already registered? Sign in':'New here? Create an account';$('password').autocomplete=registering?'new-password':'current-password';$('auth-error').textContent=''});
$('auth-form').addEventListener('submit',async e=>{e.preventDefault();const button=$('auth-submit');button.disabled=true;button.textContent='Please wait…';$('auth-error').textContent='';try{const response=await fetch(registering?'/v1/auth/register':'/v1/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:$('email').value.trim(),password:$('password').value})});const data=await response.json();if(!response.ok)throw Error(data.detail||'Authentication failed');token=data.access_token;sessionStorage.setItem('nova_access_token',token);showWorkspace(data.email)}catch(err){$('auth-error').textContent=err.message}finally{button.disabled=false;button.textContent=registering?'Create account':'Sign in'}});
async function loadTasks(){if(!token)return;try{const r=await fetch('/v1/tasks',{headers:{Authorization:'Bearer '+token}});if(r.status===401){showAuth();return}if(!r.ok)throw Error('Could not load tasks');const tasks=await r.json();$('task-list').replaceChildren();if(!tasks.length){$('task-list').textContent='No tasks yet.'}for(const task of tasks){const item=document.createElement('div');item.className='task-row';const title=document.createElement('b');title.textContent=task.instruction;const meta=document.createElement('small');meta.textContent=task.status.replaceAll('_',' ').toUpperCase()+' · priority '+(task.priority??0)+' · '+(task.progress??0)+'%'+(task.stage?' · '+task.stage:'')+' · attempt '+(task.attempt??0)+' · '+new Date(task.created_at).toLocaleString();item.append(title,meta);if(task.status==='queued'){const run=document.createElement('button');run.className='small-action';run.textContent='Run NOVA analysis';run.addEventListener('click',()=>runTask(task.id,run));item.append(run)}if(task.result?.agents?.length){const details=document.createElement('details');const summary=document.createElement('summary');summary.textContent='View agent analysis';details.append(summary);for(const agent of task.result.agents){const block=document.createElement('div');block.className='agent-output';const name=document.createElement('b');name.textContent=agent.key.toUpperCase();const output=document.createElement('p');output.textContent=agent.output;block.append(name,output);details.append(block)}item.append(details)}$('task-list').append(item)}await loadApprovals()}catch(err){$('task-list').textContent=err.message}}
async function loadApprovals(){if(!token)return;try{const response=await fetch('/v1/approvals',{headers:{Authorization:'Bearer '+token}});if(!response.ok)throw Error();const items=(await response.json()).filter(x=>x.decision==='pending');$('approval-list').replaceChildren();if(!items.length){$('approval-list').textContent='No pending approvals.';return}for(const approval of items){const row=document.createElement('div');row.className='task-row';const text=document.createElement('b');text.textContent=approval.instruction;const note=document.createElement('small');note.textContent='This records your consent only; it does not execute the task.';row.append(text,note);for(const decision of ['approved','rejected']){const button=document.createElement('button');button.className='small-action';button.textContent=decision==='approved'?'Approve plan':'Reject';button.addEventListener('click',async()=>{button.disabled=true;try{const r=await fetch('/v1/approvals/'+approval.id,{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:JSON.stringify({decision})});if(!r.ok)throw Error('Could not save decision');await loadTasks()}catch(e){button.disabled=false;note.textContent=e.message}});row.append(button)}$('approval-list').append(row)}}catch{$('approval-list').textContent='Could not load approvals.'}}
async function runTask(id,button){button.disabled=true;button.textContent='Agents working…';try{const response=await fetch('/v1/tasks/'+id+'/run',{method:'POST',headers:{Authorization:'Bearer '+token}});const data=await response.json();if(!response.ok)throw Error(data.detail||'Analysis failed');await loadTasks()}catch(error){button.disabled=false;button.textContent='Run NOVA analysis';$('result').hidden=false;$('task-status').textContent='NOT RUN';$('result-message').textContent=error.message}}
$('refresh-tasks').addEventListener('click',loadTasks);
$('send').addEventListener('click',async()=>{const instruction=$('command').value.trim();if(!instruction){$('command').focus();return}const button=$('send');button.disabled=true;button.textContent='Preparing…';try{const response=await fetch('/v1/tasks',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:JSON.stringify({instruction})});const data=await response.json();if(response.status===401){showAuth();throw Error('Please sign in again.')}if(!response.ok)throw Error(data.detail||'Request failed');const preview=await fetch('/v1/plan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({instruction})});const plan=preview.ok?await preview.json():{agents:[],note:'Plan preview unavailable.'};$('result').hidden=false;$('task-status').textContent=String(data.status||'QUEUED').toUpperCase();$('result-message').textContent=data.message+' '+(plan.note||'');$('agents').replaceChildren(...plan.agents.map(agent=>{const el=document.createElement('span');el.className='agent';el.textContent=agent.name;return el}));$('command').value='';await loadTasks()}catch(error){$('result').hidden=false;$('task-status').textContent='ERROR';$('result-message').textContent=error.message;$('agents').replaceChildren()}finally{button.disabled=false;button.textContent='Prepare plan ↗'}});
$('chat-form').addEventListener('submit',async e=>{e.preventDefault();const content=$('chat-input').value.trim();if(!content)return;const button=$('chat-send');button.disabled=true;$('chat-error').textContent='';chatMessages.push({role:'user',content});appendChatBubble('user',content);$('chat-input').value='';try{const response=await fetch('/v1/chat',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:JSON.stringify({messages:chatMessages.slice(-20),conversation_id:conversationId})});const data=await response.json();if(!response.ok)throw Error(data.detail||'Chat request failed');conversationId=data.conversation_id;sessionStorage.setItem('nova_conversation_id',conversationId);chatMessages.push({role:'assistant',content:data.reply});appendChatBubble('assistant',data.reply);await loadConversations()}catch(err){$('chat-error').textContent=err.message;chatMessages.pop()}finally{button.disabled=false}});
function appendChatBubble(role,content){const bubble=document.createElement('div');bubble.className='chat-bubble '+role;bubble.textContent=content;$('chat-messages').append(bubble);$('chat-messages').scrollTop=$('chat-messages').scrollHeight}
async function loadConversations(){if(!token)return;try{const response=await fetch('/v1/conversations',{headers:{Authorization:'Bearer '+token}});if(!response.ok)throw Error();const items=await response.json();const picker=$('conversation-picker');picker.replaceChildren();const blank=document.createElement('option');blank.value='';blank.textContent='Recent conversations';picker.append(blank);for(const item of items){const option=document.createElement('option');option.value=item.id;option.textContent=item.title;picker.append(option)}if(conversationId&&!items.some(x=>x.id===conversationId))conversationId=null;if(!conversationId&&items.length){conversationId=items[0].id;sessionStorage.setItem('nova_conversation_id',conversationId)}picker.value=conversationId||'';if(conversationId)await loadConversation(conversationId)}catch{$('chat-error').textContent='Could not load saved conversations.'}}
async function loadConversation(id){const response=await fetch('/v1/conversations/'+id+'/messages',{headers:{Authorization:'Bearer '+token}});if(!response.ok)throw Error('Could not load this conversation');const items=await response.json();chatMessages.length=0;$('chat-messages').replaceChildren();for(const item of items){chatMessages.push({role:item.role,content:item.content});appendChatBubble(item.role,item.content)}if(!items.length)appendChatBubble('assistant',"Hello. I'm NOVA BRAIN. What would you like to work on?")}
$('conversation-picker').addEventListener('change',async()=>{conversationId=$('conversation-picker').value||null;if(conversationId)sessionStorage.setItem('nova_conversation_id',conversationId);else sessionStorage.removeItem('nova_conversation_id');chatMessages.length=0;$('chat-messages').replaceChildren();if(conversationId)await loadConversation(conversationId);else appendChatBubble('assistant',"Hello. I'm NOVA BRAIN. What would you like to work on?")});
$('new-conversation').addEventListener('click',()=>{conversationId=null;sessionStorage.removeItem('nova_conversation_id');chatMessages.length=0;$('conversation-picker').value='';$('chat-messages').replaceChildren();appendChatBubble('assistant',"New conversation started. What would you like to work on?")});
function renderAgentGrid(){const agents=[['NOVA BRAIN','Coordinates the three-stage task analysis.','Active in analysis'],['RESEARCH','Structures evidence gathering and unknowns.','Prompt role'],['CODER','Proposes code and tests.','Prompt role'],['SECURITY','Reviews privacy and safety risks.','Prompt role'],['EXECUTOR','Plans safe steps; no commands are run.','Not connected'],['BROWSER','Plans browser workflows; no browsing is run.','Not connected'],['ANALYST','Analyzes and compares information.','Prompt role'],['TESTER','Designs validation cases; does not run tests.','Prompt role'],['SHADOW','Independently reviews model outputs.','Active in analysis'],['SIMULATOR','Describes outcomes and failure modes.','Prompt role']];$('agent-grid').replaceChildren();for(const [name,desc,state] of agents){const card=document.createElement('div');card.className='agent-card';const title=document.createElement('b');title.textContent=name;const p=document.createElement('p');p.textContent=desc;const small=document.createElement('small');small.textContent=state;card.append(title,p,small);$('agent-grid').append(card)}}
async function loadVault(){if(!token)return;try{const response=await fetch('/v1/vault/secrets',{headers:{Authorization:'Bearer '+token}});if(!response.ok)throw Error();const secrets=await response.json();$('vault-list').replaceChildren();if(!secrets.length){$('vault-list').textContent='No saved provider keys.';return}for(const secret of secrets){const row=document.createElement('div');row.className='task-row';const label=document.createElement('b');label.textContent=secret.provider+' · '+secret.label;const date=document.createElement('small');date.textContent='Encrypted credential saved';const remove=document.createElement('button');remove.className='small-action';remove.textContent='Delete key';remove.addEventListener('click',async()=>{const r=await fetch('/v1/vault/secrets/'+secret.id,{method:'DELETE',headers:{Authorization:'Bearer '+token}});if(r.ok)loadVault()});row.append(label,date,remove);$('vault-list').append(row)}}catch{$('vault-list').textContent='Could not load vault.'}}
$('vault-form').addEventListener('submit',async e=>{e.preventDefault();const button=$('vault-save');button.disabled=true;$('vault-message').textContent='Encrypting on server…';try{const response=await fetch('/v1/vault/secrets',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:JSON.stringify({provider:$('vault-provider').value,label:'default',value:$('vault-key').value})});const data=await response.json();if(!response.ok)throw Error(data.detail||'Could not save key');$('vault-key').value='';$('vault-message').textContent='Key encrypted and saved. The secret will not be shown again.';await loadVault()}catch(err){$('vault-message').textContent=err.message}finally{button.disabled=false}});
checkApi();
if(token){fetch('/v1/tasks',{headers:{Authorization:'Bearer '+token}}).then(r=>r.ok?showWorkspace('Workspace'):showAuth()).catch(showAuth)}else showAuth();

async function api(path,options={}){const r=await fetch(path,{...options,headers:{'Content-Type':'application/json',Authorization:'Bearer '+token,...(options.headers||{})}});const data=await r.json().catch(()=>({}));if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:(data.detail?.message||'Request failed'));return data}
async function loadTools(){if(!token)return;try{const data=await api('/v1/tools');const sel=$('tool-name');sel.replaceChildren();$('tool-list').replaceChildren();for(const tool of data.tools){const o=document.createElement('option');o.value=tool.name;o.textContent=tool.name+' · '+tool.risk+(tool.requires_approval?' · approval':'');sel.append(o);const row=document.createElement('div');row.className='task-row';const b=document.createElement('b');b.textContent=tool.name;const s=document.createElement('small');s.textContent=tool.description+' · '+tool.permission+' · '+tool.risk;row.append(b,s);$('tool-list').append(row)}}catch(e){$('tool-output').textContent=e.message}}
$('refresh-tools').addEventListener('click',loadTools);
$('tool-form').addEventListener('submit',async e=>{e.preventDefault();try{const args=JSON.parse($('tool-args').value||'{}');const data=await api('/v1/tools/'+$('tool-name').value+'/run',{method:'POST',body:JSON.stringify({args})});$('tool-output').textContent=JSON.stringify(data.output)}catch(err){$('tool-output').textContent=err.message;loadApprovalsFull()}});
async function loadMemory(){if(!token)return;try{const items=(await api('/v1/memory')).memories||[];$('memory-list').replaceChildren();if(!items.length){$('memory-list').textContent='No memories yet.';return}for(const m of items){const row=document.createElement('div');row.className='task-row';const b=document.createElement('b');b.textContent=m.title;const s=document.createElement('small');s.textContent=m.content;row.append(b,s);$('memory-list').append(row)}}catch(e){$('memory-message').textContent=e.message}}
$('refresh-memory').addEventListener('click',loadMemory);
$('memory-form').addEventListener('submit',async e=>{e.preventDefault();try{await api('/v1/memory',{method:'POST',body:JSON.stringify({title:$('memory-title').value,content:$('memory-content').value,tags:$('memory-tags').value.split(',').map(x=>x.trim()).filter(Boolean)})});$('memory-title').value='';$('memory-content').value='';$('memory-tags').value='';$('memory-message').textContent='Saved.';loadMemory()}catch(err){$('memory-message').textContent=err.message}});
async function loadDispatch(){if(!token)return;try{const items=(await api('/v1/dispatch')).assignments||[];$('dispatch-list').replaceChildren();if(!items.length){$('dispatch-list').textContent='No dispatches yet.';return}for(const d of items){const row=document.createElement('div');row.className='task-row';const b=document.createElement('b');b.textContent=d.instruction;const s=document.createElement('small');s.textContent=d.status+' · '+(d.progress_percent??d.progress??0)+'% · '+(d.steps||[]).map(x=>x.agent+':'+x.status).join(' → ');row.append(b,s);$('dispatch-list').append(row)}}catch(e){$('dispatch-message').textContent=e.message}}
$('refresh-dispatch').addEventListener('click',loadDispatch);
$('dispatch-form').addEventListener('submit',async e=>{e.preventDefault();try{await api('/v1/dispatch',{method:'POST',body:JSON.stringify({instruction:$('dispatch-instruction').value})});$('dispatch-instruction').value='';loadDispatch()}catch(err){$('dispatch-message').textContent=err.message}});
async function loadApprovalsFull(){if(!token)return;try{const items=await api('/v1/approvals');const box=$('approvals-full-list');box.replaceChildren();if(!items.length){box.textContent='No approvals.';return}for(const a of items){const row=document.createElement('div');row.className='task-row';const b=document.createElement('b');b.textContent=a.kind==='tool'?('Tool: '+a.tool_name):(a.instruction||'Task approval');const s=document.createElement('small');s.textContent=a.decision+(a.expires_at?' · expires '+new Date(a.expires_at).toLocaleString():'')+(a.decision_reason?' · '+a.decision_reason:'');row.append(b,s);if(a.decision==='pending'){for(const decision of ['approved','rejected']){const btn=document.createElement('button');btn.className='small-action';btn.textContent=decision==='approved'?'Approve':'Reject';btn.addEventListener('click',async()=>{const reason=prompt('Reason (optional)')||'';await api('/v1/approvals/'+a.id,{method:'POST',body:JSON.stringify({decision,reason})});loadApprovalsFull();loadTasks()});row.append(btn)}}if(a.kind==='tool'&&a.decision==='approved'&&!a.executed_at){const btn=document.createElement('button');btn.className='small-action';btn.textContent='Execute once';btn.addEventListener('click',async()=>{try{const data=await api('/v1/approvals/'+a.id+'/execute',{method:'POST',body:'{}'});alert(JSON.stringify(data.output))}catch(err){alert(err.message)}loadApprovalsFull()});row.append(btn)}box.append(row)}}catch(e){$('approvals-full-list').textContent=e.message}}
$('refresh-approvals').addEventListener('click',loadApprovalsFull);


async function loadSessions(){if(!token)return;try{const data=await api('/v1/auth/sessions');$('email-verified-note').textContent=data.email_verified?'Email verified.':'Email not verified yet.';const box=$('session-list');box.replaceChildren();if(!data.sessions.length){box.textContent='No sessions.';return}for(const s of data.sessions){const row=document.createElement('div');row.className='task-row';const b=document.createElement('b');b.textContent=s.device+(s.current?' · this device':'');const small=document.createElement('small');small.textContent=(s.active?'Active':'Revoked/expired')+' · created '+new Date(s.created_at).toLocaleString()+' · expires '+new Date(s.expires_at).toLocaleString();row.append(b,small);if(s.active){const btn=document.createElement('button');btn.className='small-action';btn.textContent='Revoke session';btn.addEventListener('click',async()=>{await api('/v1/auth/sessions/'+s.id,{method:'DELETE'});if(s.current){showAuth()}else loadSessions()});row.append(btn)}box.append(row)}}catch(e){$('sessions-message').textContent=e.message}}
$('refresh-sessions').addEventListener('click',loadSessions);
$('verify-form').addEventListener('submit',async e=>{e.preventDefault();try{const data=await api('/v1/auth/email-verify/request',{method:'POST',body:'{}'});$('sessions-message').textContent=data.message+' Delivery: '+data.email_delivery}catch(err){$('sessions-message').textContent=err.message}});
$('verify-confirm').addEventListener('click',async()=>{try{const r=await fetch('/v1/auth/email-verify/confirm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:$('verify-token').value.trim()})});if(!r.ok){const d=await r.json().catch(()=>({}));throw Error(d.detail||'Verification failed')}$('sessions-message').textContent='Email verified.';loadSessions()}catch(err){$('sessions-message').textContent=err.message}});
$('reset-request-form').addEventListener('submit',async e=>{e.preventDefault();try{const r=await fetch('/v1/auth/password-reset/request',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:$('reset-email').value.trim()})});const d=await r.json();$('reset-message').textContent=d.message+' Delivery: '+d.email_delivery}catch(err){$('reset-message').textContent=err.message}});
$('reset-confirm-form').addEventListener('submit',async e=>{e.preventDefault();try{const r=await fetch('/v1/auth/password-reset/confirm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:$('reset-token').value.trim(),new_password:$('reset-password').value})});if(!r.ok){const d=await r.json().catch(()=>({}));throw Error(d.detail||'Reset failed')}$('reset-message').textContent='Password changed. Sign in with the new password.'}catch(err){$('reset-message').textContent=err.message}});

async function loadBrowserTasks(){if(!token)return;try{const tasks=await api('/v1/tasks');const box=$('browser-task-list');box.replaceChildren();if(!tasks.length){box.textContent='No tasks yet.';return}for(const task of tasks.slice(0,20)){const row=document.createElement('div');row.className='task-row';const b=document.createElement('b');b.textContent=task.instruction;const s=document.createElement('small');s.textContent=task.status+' · priority '+(task.priority??0)+' · '+(task.progress??0)+'%'+(task.stage?' · '+task.stage:'')+' · attempt '+(task.attempt??0)+(task.available_at?' · retry after '+new Date(task.available_at).toLocaleString():'');row.append(b,s);if(['queued','scheduled','running','awaiting_approval'].includes(task.status)){const btn=document.createElement('button');btn.className='small-action';btn.textContent='Cancel';btn.addEventListener('click',async()=>{try{await api('/v1/tasks/'+task.id+'/cancel',{method:'POST',body:'{}'});loadBrowserTasks();loadTasks()}catch(err){$('browser-message').textContent=err.message}});row.append(btn)}box.append(row)}}catch(e){$('browser-task-list').textContent=e.message}}
$('refresh-browser-tasks').addEventListener('click',loadBrowserTasks);
$('browser-form').addEventListener('submit',async event=>{event.preventDefault();const url=$('browser-url').value.trim();if(!url)return;try{await api('/v1/browser/fetch',{method:'POST',body:JSON.stringify({url})});$('browser-message').textContent='Fetched.'}catch(err){$('browser-message').textContent=err.message.includes('approval')||err.message.includes('Approval')?'Approval requested. Open Approvals, approve it, then Execute once to read the page.':err.message}loadApprovalsFull()});

async function loadWorkspace(){if(!token)return;try{const prefs=(await api('/v1/preferences')).preferences;$('pref-language').value=prefs.language;$('pref-theme').value=prefs.theme;$('pref-agent').value=prefs.default_agent;const notes=await api('/v1/notifications');const box=$('notification-list');box.replaceChildren();if(!notes.notifications.length){box.textContent='No notifications.'}for(const n of notes.notifications){const row=document.createElement('div');row.className='task-row';const b=document.createElement('b');b.textContent=(n.is_read?'':'● ')+n.title;const s=document.createElement('small');s.textContent=n.body+' · '+new Date(n.created_at).toLocaleString();row.append(b,s);if(!n.is_read){const btn=document.createElement('button');btn.className='small-action';btn.textContent='Mark read';btn.addEventListener('click',async()=>{await api('/v1/notifications/'+n.id+'/read',{method:'POST',body:'{}'});loadWorkspace()});row.append(btn)}box.append(row)}const m=await api('/v1/metrics');$('metrics-line').textContent='Uptime '+m.runtime.uptime_seconds+'s · requests '+m.runtime.total_requests+' · tasks '+m.workspace.tasks+' · memories '+m.workspace.memories+' · unread '+m.workspace.unread_notifications}catch(e){$('workspace-message').textContent=e.message}}
$('refresh-workspace').addEventListener('click',loadWorkspace);
$('preferences-form').addEventListener('submit',async e=>{e.preventDefault();try{await api('/v1/preferences',{method:'PUT',body:JSON.stringify({values:{language:$('pref-language').value,theme:$('pref-theme').value,default_agent:$('pref-agent').value}})});$('workspace-message').textContent='Settings saved.';loadWorkspace()}catch(err){$('workspace-message').textContent=err.message}});
$('read-all-notifications').addEventListener('click',async()=>{await api('/v1/notifications/read-all',{method:'POST',body:'{}'});loadWorkspace()});
$('export-data').addEventListener('click',async()=>{try{const data=await api('/v1/data/export');const blob=new Blob([JSON.stringify(data,null,2)],{type:'application/json'});const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='nova-export.json';a.click();URL.revokeObjectURL(a.href);$('workspace-message').textContent='Export downloaded. It contains no passwords or vault keys.'}catch(err){$('workspace-message').textContent=err.message}});
$('import-form').addEventListener('submit',async e=>{e.preventDefault();try{const payload=JSON.parse($('import-json').value);const r=await api('/v1/data/import',{method:'POST',body:JSON.stringify(payload)});$('workspace-message').textContent='Imported '+r.memories_added+' memories, skipped '+r.memories_skipped+'.';loadWorkspace();loadMemory()}catch(err){$('workspace-message').textContent=err.message}});


/* =====================================================================
   Enhanced workspace experience: sandbox, tool filtering, memory
   search/summary/related, richer dispatch cards, toast + shortcuts.

   This section is additive. The original compact loaders above stay in
   place; at install time (bottom of this section) the enhanced
   renderers replace loadTools/loadMemory/loadDispatch and their
   Refresh buttons, so every existing caller (showWorkspace, the save
   forms, ...) picks up the richer UI without any other code changing.
   Endpoints that may not exist on a given server yet are always
   handled gracefully: the UI says so plainly and falls back to data
   it already has instead of pretending something was saved.
   ===================================================================== */
(() => {
  'use strict';

  /* ---------- small shared helpers ---------- */

  const UNAVAILABLE = new Set([404, 405, 501]);
  let toastTimer = null;

  function showToast(message, kind = 'info') {
    const toast = $('toast');
    if (!toast) return;
    toast.textContent = message;
    toast.className = 'toast toast-' + kind;
    toast.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => { toast.hidden = true; }, 4200);
  }

  function hideToast() {
    const toast = $('toast');
    if (toast) toast.hidden = true;
    window.clearTimeout(toastTimer);
  }

  // Like the original api(), but the thrown error carries the HTTP
  // status so callers can tell "endpoint not there yet" (404/405/501)
  // apart from a real failure.
  async function novaApi(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        Authorization: 'Bearer ' + token,
        ...(options.headers || {}),
      },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401) showAuth();
      const detail = typeof data.detail === 'string'
        ? data.detail
        : (data.detail && data.detail.message) || data.message || 'Request failed';
      const error = new Error(detail);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function isUnavailable(error) {
    return Boolean(error) && UNAVAILABLE.has(error.status);
  }

  // Accept the several list shapes the API uses or may grow into:
  // a bare array, or {memories|assignments|tools|results|items|related: [...]}.
  function listFrom(data, keys) {
    if (Array.isArray(data)) return data;
    if (!data || typeof data !== 'object') return [];
    for (const key of keys) {
      if (Array.isArray(data[key])) return data[key];
    }
    return [];
  }

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function badge(text, kind) {
    return make('span', 'badge' + (kind ? ' badge-' + kind : ''), text);
  }

  function formatDate(value) {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString(undefined, {
      year: 'numeric', month: 'short', day: 'numeric',
      hour: '2-digit', minute: '2-digit',
    });
  }

  function setStatus(id, message) {
    const node = $(id);
    if (node) node.textContent = message || '';
  }

  /* ---------- tools: search, category filter, JSON help ---------- */

  let allTools = [];

  // Ready-to-run argument examples for the built-in registry. If the
  // server later ships example/examples/args_example or an input
  // schema per tool, those win over this table.
  const TOOL_EXAMPLES = {
    calc: { expression: '2 + 3 * 4' },
    text_stats: { text: 'NOVA counts words, characters and lines.' },
    json_validate: { json: '{"ok": true, "items": [1, 2, 3]}' },
    sha256: { text: 'nova' },
    utc_now: {},
    echo: { text: 'Hello from NOVA' },
    slugify: { text: 'Hello NOVA Executor!' },
    word_frequency: { text: 'nova nova executor brain nova' },
    extract_links: { text: 'See https://example.com or mail team@example.com' },
    base64_encode: { text: 'nova' },
    base64_decode: { base64: 'bm92YQ==' },
    url_encode: { text: 'hello nova executor' },
    url_decode: { text: 'hello%20nova%20executor' },
    temperature_convert: { value: 25, from: 'c' },
    length_convert: { value: 10, from: 'km', to: 'mi' },
    date_add: { date: '2026-12-16', days: 7 },
    days_between: { start: '2026-12-16', end: '2027-01-01' },
    csv_to_json: { csv: 'name,role\nNOVA,brain\nAtlas,executor' },
    json_format: { json: '{"b":2,"a":1}' },
    uuid_generate: {},
    password_strength: { password: 'example-password-123' },
    random_token: { length: 24 },
    number_stats: { numbers: [4, 8, 15, 16, 23, 42] },
    http_get: { url: 'https://example.com/' },
    browser_fetch: { url: 'https://example.com/' },
  };

  function toolCategory(tool) {
    if (tool.category) return String(tool.category);
    if (tool.group) return String(tool.group);
    const permission = String(tool.permission || '');
    const parts = permission.split('.').filter(Boolean);
    if (parts.length > 1) return parts[1];
    return permission || String(tool.risk || 'general');
  }

  function exampleFromSchema(schema) {
    const properties = schema && schema.properties;
    if (!properties || typeof properties !== 'object') return null;
    const example = {};
    for (const [key, spec] of Object.entries(properties)) {
      const type = spec && spec.type;
      if (spec && spec.example !== undefined) example[key] = spec.example;
      else if (spec && spec.default !== undefined) example[key] = spec.default;
      else if (type === 'number' || type === 'integer') example[key] = 0;
      else if (type === 'boolean') example[key] = false;
      else if (type === 'array') example[key] = [];
      else if (type === 'object') example[key] = {};
      else example[key] = '';
    }
    return example;
  }

  function toolExample(tool) {
    if (!tool) return {};
    if (tool.example && typeof tool.example === 'object') return tool.example;
    if (Array.isArray(tool.examples) && tool.examples.length) {
      const first = tool.examples[0];
      if (first && typeof first === 'object') {
        return first.args && typeof first.args === 'object' ? first.args : first;
      }
    }
    if (tool.args_example && typeof tool.args_example === 'object') return tool.args_example;
    const fromSchema = exampleFromSchema(tool.input_schema || tool.schema || tool.parameters);
    if (fromSchema) return fromSchema;
    return TOOL_EXAMPLES[tool.name] || {};
  }

  function selectedTool() {
    const name = $('tool-name') ? $('tool-name').value : '';
    return allTools.find((tool) => tool.name === name) || null;
  }

  function updateToolHelp() {
    const tool = selectedTool();
    const exampleBox = $('tool-json-example');
    const help = $('tool-json-help');
    if (!exampleBox || !help) return;
    if (!tool) {
      exampleBox.textContent = '{}';
      help.textContent = 'No tool is selected. Clear the filters or refresh the registry.';
      return;
    }
    exampleBox.textContent = JSON.stringify(toolExample(tool), null, 2);
    const approval = tool.requires_approval
      ? ' This tool is high risk: running it creates a human approval request first.'
      : ' This tool runs immediately.';
    help.textContent =
      tool.name + ' — ' + (tool.description || 'No description.') + approval +
      ' Arguments must be one JSON object: keys and text values use double quotes,' +
      ' numbers and true/false do not. Tap "Use this example" to fill the box.';
    document.querySelectorAll('#tool-list .tool-card').forEach((card) => {
      const isCurrent = card.dataset.tool === tool.name;
      card.classList.toggle('selected', isCurrent);
      const button = card.querySelector('button');
      if (button) button.setAttribute('aria-current', isCurrent ? 'true' : 'false');
    });
  }

  function filteredTools() {
    const query = ($('tool-search') ? $('tool-search').value : '').trim().toLowerCase();
    const category = $('tool-category') ? $('tool-category').value : '';
    return allTools.filter((tool) => {
      if (category && toolCategory(tool) !== category) return false;
      if (!query) return true;
      const haystack = [
        tool.name, tool.description, toolCategory(tool), tool.permission,
        tool.risk, ...(Array.isArray(tool.tags) ? tool.tags : []),
      ].join(' ').toLowerCase();
      return query.split(/\s+/).every((word) => haystack.includes(word));
    });
  }

  function renderTools() {
    const list = $('tool-list');
    const select = $('tool-name');
    if (!list || !select) return;
    const previous = select.value;
    const visible = filteredTools();

    select.replaceChildren();
    for (const tool of visible) {
      const option = document.createElement('option');
      option.value = tool.name;
      option.textContent = tool.name + ' · ' + (tool.risk || 'risk n/a') +
        (tool.requires_approval ? ' · approval' : '');
      select.append(option);
    }
    if (visible.some((tool) => tool.name === previous)) {
      select.value = previous;
    } else if (visible.length) {
      select.value = visible[0].name;
    }
    const runButton = $('tool-run');
    if (runButton) runButton.disabled = visible.length === 0;

    list.replaceChildren();
    if (!allTools.length) {
      list.append(make('p', 'chat-intro', 'No tools loaded yet. Tap Refresh.'));
    } else if (!visible.length) {
      list.append(make('p', 'chat-intro',
        'No tools match this search. Try a shorter word or clear the filters.'));
    }
    for (const tool of visible) {
      const card = make('article', 'task-row tool-card');
      card.dataset.tool = tool.name;
      const head = make('div', 'card-head');
      head.append(make('b', '', tool.name));
      const badges = make('span', 'badge-row');
      badges.append(badge(toolCategory(tool)));
      badges.append(badge(String(tool.risk || 'risk n/a'),
        tool.risk === 'high' ? 'danger' : tool.risk === 'medium' ? 'warn' : 'ok'));
      if (tool.requires_approval) badges.append(badge('approval required', 'warn'));
      head.append(badges);
      card.append(head);
      card.append(make('small', '', tool.description || ''));
      if (tool.permission) card.append(make('small', 'card-meta', 'Permission: ' + tool.permission));
      const choose = make('button', 'small-action', 'Select & show JSON example');
      choose.type = 'button';
      choose.setAttribute('aria-current', 'false');
      choose.addEventListener('click', () => {
        select.value = tool.name;
        updateToolHelp();
        const args = $('tool-args');
        if (args && (args.value.trim() === '' || args.value.trim() === '{}')) {
          args.value = JSON.stringify(toolExample(tool), null, 2);
          setStatus('tool-json-status', 'Example arguments for ' + tool.name + ' filled in. Edit them, then run the tool.');
        }
        select.focus();
      });
      card.append(choose);
      list.append(card);
    }

    setStatus('tool-filter-status', allTools.length
      ? 'Showing ' + visible.length + ' of ' + allTools.length + ' tools.'
      : '');
    updateToolHelp();
  }

  function populateToolCategories() {
    const select = $('tool-category');
    if (!select) return;
    const previous = select.value;
    const categories = [...new Set(allTools.map(toolCategory))].sort();
    select.replaceChildren();
    const all = document.createElement('option');
    all.value = '';
    all.textContent = 'All categories';
    select.append(all);
    for (const category of categories) {
      const option = document.createElement('option');
      option.value = category;
      option.textContent = category;
      select.append(option);
    }
    if (categories.includes(previous)) select.value = previous;
  }

  async function loadToolsEnhanced() {
    if (!token) return;
    setStatus('tool-filter-status', 'Loading tools…');
    try {
      const data = await novaApi('/v1/tools');
      allTools = listFrom(data, ['tools', 'items', 'results']);
      populateToolCategories();
      renderTools();
    } catch (error) {
      setStatus('tool-filter-status', '');
      $('tool-output').textContent = error.message;
    }
  }

  function initToolControls() {
    const search = $('tool-search');
    if (!search) return;
    search.addEventListener('input', renderTools);
    $('tool-category').addEventListener('change', renderTools);
    $('tool-filter-clear').addEventListener('click', () => {
      search.value = '';
      $('tool-category').value = '';
      renderTools();
      search.focus();
    });
    $('tool-name').addEventListener('change', updateToolHelp);
    $('tool-example-use').addEventListener('click', () => {
      const tool = selectedTool();
      if (!tool) return;
      $('tool-args').value = JSON.stringify(toolExample(tool), null, 2);
      setStatus('tool-json-status', 'Example for ' + tool.name + ' inserted. Edit the values before running.');
      $('tool-args').focus();
    });
    $('tool-json-format').addEventListener('click', () => {
      const box = $('tool-args');
      try {
        const parsed = JSON.parse(box.value || '{}');
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('Arguments must be a JSON object like {"text":"hello"}, not a list or a single value.');
        }
        box.value = JSON.stringify(parsed, null, 2);
        setStatus('tool-json-status', 'JSON is valid and formatted.');
      } catch (error) {
        setStatus('tool-json-status', 'JSON problem: ' + error.message);
        showToast('Tool arguments are not valid JSON yet.', 'error');
      }
    });
  }

  /* ---------- sandbox ---------- */

  const SANDBOX_EXAMPLES = {
    squares: [
      '# Print each number and its square',
      'for i in range(1, 6):',
      '    print(i, i * i)',
    ].join('\n'),
    words: [
      '# Count how often each word appears',
      "text = 'nova brain nova executor nova'",
      'counts = {}',
      'for word in text.split():',
      '    if word in counts:',
      '        counts[word] = counts[word] + 1',
      '    else:',
      '        counts[word] = 1',
      'print(counts)',
    ].join('\n'),
    fibonacci: [
      '# First ten Fibonacci numbers',
      'a = 0',
      'b = 1',
      'for i in range(10):',
      '    print(a)',
      '    next_value = a + b',
      '    a = b',
      '    b = next_value',
    ].join('\n'),
    stats: [
      '# Simple statistics over a list',
      'numbers = [4, 8, 15, 16, 23, 42]',
      'total = 0',
      'for n in numbers:',
      '    total = total + n',
      "print('count', len(numbers))",
      "print('total', total)",
      "print('average', total / len(numbers))",
      "print('largest', max(numbers))",
    ].join('\n'),
  };

  function updateSandboxCounter() {
    const code = $('sandbox-code');
    const counter = $('sandbox-counter');
    if (!code || !counter) return;
    const length = code.value.length;
    counter.textContent = length.toLocaleString() + ' / 4,000 characters';
    counter.classList.toggle('counter-warn', length > 3600);
    const run = $('sandbox-run');
    if (run && !run.dataset.running) run.disabled = code.value.trim() === '';
  }

  async function runSandbox(event) {
    if (event) event.preventDefault();
    const codeBox = $('sandbox-code');
    const runButton = $('sandbox-run');
    const code = codeBox.value;
    if (!code.trim()) {
      setStatus('sandbox-status', 'Write some code first, or tap one of the examples.');
      codeBox.focus();
      return;
    }
    if (!token) {
      setStatus('sandbox-status', 'Sign in first: the sandbox runs inside your workspace.');
      return;
    }
    runButton.disabled = true;
    runButton.dataset.running = 'true';
    runButton.textContent = 'Running…';
    $('sandbox-panel').setAttribute('aria-busy', 'true');
    $('sandbox-error').textContent = '';
    setStatus('sandbox-status', 'Running in the restricted sandbox…');
    const started = performance.now();
    try {
      const data = await novaApi('/v1/sandbox/run', {
        method: 'POST',
        body: JSON.stringify({ code }),
      });
      const elapsed = Math.max(1, Math.round(performance.now() - started));
      const output = typeof data.output === 'string' ? data.output : '';
      $('sandbox-output').textContent = output || '(the code printed nothing)';
      $('sandbox-output-box').hidden = false;
      $('sandbox-meta').textContent =
        (data.steps !== undefined ? data.steps + ' steps · ' : '') + elapsed + ' ms';
      $('sandbox-result').textContent = data.result !== null && data.result !== undefined
        ? 'Last value: ' + data.result
        : '';
      $('sandbox-copy').disabled = output === '';
      setStatus('sandbox-status', 'Done. The code ran with no imports, files or network access.');
      showToast('Sandbox finished.', 'success');
    } catch (error) {
      $('sandbox-output-box').hidden = true;
      $('sandbox-copy').disabled = true;
      $('sandbox-error').textContent = isUnavailable(error)
        ? 'The sandbox endpoint is not available on this server yet, so nothing ran.'
        : 'Sandbox error: ' + error.message;
      setStatus('sandbox-status', 'Nothing was executed outside the sandbox.');
      showToast('Sandbox could not run that code.', 'error');
    } finally {
      delete runButton.dataset.running;
      runButton.textContent = 'Run safely';
      $('sandbox-panel').removeAttribute('aria-busy');
      updateSandboxCounter();
    }
  }

  function initSandbox() {
    const form = $('sandbox-form');
    if (!form) return;
    const codeBox = $('sandbox-code');
    codeBox.value = SANDBOX_EXAMPLES.squares;
    updateSandboxCounter();
    codeBox.addEventListener('input', updateSandboxCounter);
    codeBox.addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        form.requestSubmit();
      }
    });
    form.addEventListener('submit', runSandbox);
    document.querySelectorAll('.sandbox-example').forEach((button) => {
      button.addEventListener('click', () => {
        const example = SANDBOX_EXAMPLES[button.dataset.example];
        if (!example) return;
        codeBox.value = example;
        $('sandbox-error').textContent = '';
        setStatus('sandbox-status', 'Example loaded. Tap "Run safely" when you are ready.');
        updateSandboxCounter();
        codeBox.focus();
      });
    });
    $('sandbox-clear').addEventListener('click', () => {
      codeBox.value = '';
      $('sandbox-output-box').hidden = true;
      $('sandbox-error').textContent = '';
      $('sandbox-copy').disabled = true;
      setStatus('sandbox-status', 'Cleared.');
      updateSandboxCounter();
      codeBox.focus();
    });
    $('sandbox-copy').addEventListener('click', async () => {
      const text = $('sandbox-output').textContent;
      try {
        await navigator.clipboard.writeText(text);
        showToast('Sandbox output copied.', 'success');
      } catch {
        setStatus('sandbox-status', 'Copy was blocked by the browser. Long-press the output to copy it manually.');
      }
    });
  }

  /* ---------- memory: search, summary, related ---------- */

  let allMemories = [];
  let memorySummaryUnavailable = false;

  function memoryMeta(memory) {
    const parts = [];
    if (memory.pinned) parts.push('pinned');
    if (memory.importance !== undefined && memory.importance !== null) {
      parts.push('importance ' + memory.importance + '/5');
    }
    if (Array.isArray(memory.tags) && memory.tags.length) {
      parts.push('tags: ' + memory.tags.join(', '));
    }
    const when = formatDate(memory.updated_at || memory.created_at);
    if (when) parts.push(when);
    if (memory.score !== undefined && memory.score !== null) {
      parts.push('match score ' + memory.score);
    }
    return parts.join(' · ');
  }

  function renderMemoryCards(items, container, emptyText, withRelated) {
    container.replaceChildren();
    if (!items.length) {
      container.append(make('p', 'chat-intro', emptyText));
      return;
    }
    for (const memory of items) {
      const card = make('article', 'task-row memory-card');
      const head = make('div', 'card-head');
      head.append(make('b', '', memory.title || 'Untitled memory'));
      if (memory.pinned) head.append(badge('pinned', 'warn'));
      card.append(head);
      card.append(make('small', '', memory.content || ''));
      const meta = memoryMeta(memory);
      if (meta) card.append(make('small', 'card-meta', meta));
      if (withRelated && memory.id) {
        const related = make('button', 'small-action', 'Related memories');
        related.type = 'button';
        related.addEventListener('click', () => loadRelatedMemories(memory));
        card.append(related);
      }
      container.append(card);
    }
  }

  function summaryStat(label, value) {
    const box = make('div', 'summary-stat');
    box.append(make('b', '', value));
    box.append(make('span', '', label));
    return box;
  }

  function renderLocalSummary(items, note) {
    const stats = $('memory-summary-stats');
    if (!stats) return;
    const tagCounts = new Map();
    for (const memory of items) {
      for (const tag of memory.tags || []) {
        tagCounts.set(tag, (tagCounts.get(tag) || 0) + 1);
      }
    }
    const topTags = [...tagCounts.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, 5)
      .map(([tag, count]) => tag + ' (' + count + ')');
    const pinned = items.filter((memory) => memory.pinned).length;
    $('memory-summary-text').textContent = note ||
      (items.length
        ? 'You have ' + items.length + ' saved ' + (items.length === 1 ? 'memory' : 'memories') +
          (topTags.length ? '. Most used tags: ' + topTags.join(', ') + '.' : '.')
        : 'No memories yet. Save your first one below and NOVA will summarise it here.');
    stats.replaceChildren(
      summaryStat('memories', items.length),
      summaryStat('pinned', pinned),
      summaryStat('tags', tagCounts.size),
    );
  }

  function renderServerSummary(data, items) {
    const stats = $('memory-summary-stats');
    if (!stats || !data || typeof data !== 'object') return false;
    const total = data.total ?? data.count ?? data.total_memories ?? data.memories_count;
    const pinned = data.pinned ?? data.pinned_count;
    const text = data.summary || data.text || data.overview || data.description;
    let tags = data.top_tags || data.tags || [];
    if (tags && !Array.isArray(tags) && typeof tags === 'object') {
      tags = Object.entries(tags).map(([tag, count]) => ({ tag, count }));
    }
    const tagLabels = (Array.isArray(tags) ? tags : []).slice(0, 5).map((entry) =>
      typeof entry === 'string' ? entry : entry.tag || entry.name || '');
    if (total === undefined && !text && !tagLabels.length) return false;
    $('memory-summary-text').textContent = text ||
      ('You have ' + (total ?? items.length) + ' saved memories' +
        (tagLabels.filter(Boolean).length
          ? '. Most used tags: ' + tagLabels.filter(Boolean).join(', ') + '.'
          : '.'));
    const boxes = [summaryStat('memories', total ?? items.length)];
    if (pinned !== undefined) boxes.push(summaryStat('pinned', pinned));
    if (tagLabels.filter(Boolean).length) {
      boxes.push(summaryStat('top tags', tagLabels.filter(Boolean).join(', ')));
    }
    stats.replaceChildren(...boxes);
    return true;
  }

  async function loadMemorySummary(items, force) {
    if (!$('memory-summary')) return;
    if (memorySummaryUnavailable && !force) {
      renderLocalSummary(items,
        'Server summary is not available yet, so this summary is calculated on your device from the memories below.');
      return;
    }
    try {
      const data = await novaApi('/v1/memory/summary');
      if (!renderServerSummary(data, items)) renderLocalSummary(items);
    } catch (error) {
      if (isUnavailable(error)) memorySummaryUnavailable = true;
      renderLocalSummary(items, isUnavailable(error)
        ? 'Server summary is not available yet, so this summary is calculated on your device from the memories below.'
        : 'The server summary could not be loaded (' + error.message + '), so this summary is calculated on your device.');
    }
  }

  async function loadMemoryEnhanced(forceSummary) {
    if (!token) return;
    try {
      const data = await novaApi('/v1/memory');
      allMemories = listFrom(data, ['memories', 'items', 'results']);
      const searchBox = $('memory-search');
      if (searchBox) searchBox.value = '';
      setStatus('memory-search-status', allMemories.length
        ? 'Showing all ' + allMemories.length + ' memories.'
        : '');
      renderMemoryCards(allMemories, $('memory-list'), 'No memories yet.', true);
      await loadMemorySummary(allMemories, Boolean(forceSummary));
    } catch (error) {
      $('memory-message').textContent = error.message;
    }
  }

  function localMemorySearch(query) {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    return allMemories.filter((memory) => {
      const haystack = [memory.title, memory.content, ...(memory.tags || [])]
        .join(' ').toLowerCase();
      return words.every((word) => haystack.includes(word));
    });
  }

  async function searchMemories(query) {
    const trimmed = query.trim();
    if (!trimmed) {
      await loadMemoryEnhanced(false);
      return;
    }
    setStatus('memory-search-status', 'Searching memory for "' + trimmed + '"…');
    try {
      const data = await novaApi('/v1/memory/search?q=' + encodeURIComponent(trimmed));
      const items = listFrom(data, ['memories', 'results', 'items', 'related']);
      renderMemoryCards(items, $('memory-list'),
        'No memories match "' + trimmed + '".', true);
      setStatus('memory-search-status',
        items.length + ' ' + (items.length === 1 ? 'memory' : 'memories') +
        ' found for "' + trimmed + '".');
    } catch (error) {
      if (!isUnavailable(error) && error.status === 401) return;
      // The dedicated search endpoint may not exist yet: the memory
      // list endpoint already accepts ?q=, and after that we can
      // still filter what is already loaded. Say which path was used.
      try {
        const data = await novaApi('/v1/memory?q=' + encodeURIComponent(trimmed));
        const items = listFrom(data, ['memories', 'items', 'results']);
        renderMemoryCards(items, $('memory-list'),
          'No memories match "' + trimmed + '".', true);
        setStatus('memory-search-status',
          'Dedicated memory search is not available on this server yet; ' +
          'used the built-in memory search instead. ' + items.length + ' found.');
      } catch {
        const items = localMemorySearch(trimmed);
        renderMemoryCards(items, $('memory-list'),
          'No loaded memories match "' + trimmed + '".', true);
        setStatus('memory-search-status',
          'Memory search could not reach the server, so only already-loaded ' +
          'memories were filtered on this device. ' + items.length + ' found.');
      }
    }
  }

  function localRelatedMemories(memory) {
    const words = (text) => new Set(
      String(text || '').toLowerCase().match(/[a-z0-9\u0600-\u06ff]{3,}/g) || []);
    const ownWords = words(memory.title + ' ' + memory.content);
    const ownTags = new Set(memory.tags || []);
    return allMemories
      .filter((candidate) => candidate.id !== memory.id)
      .map((candidate) => {
        let score = 0;
        for (const tag of candidate.tags || []) if (ownTags.has(tag)) score += 3;
        for (const word of words(candidate.title + ' ' + candidate.content)) {
          if (ownWords.has(word)) score += 1;
        }
        return { candidate, score };
      })
      .filter((entry) => entry.score > 0)
      .sort((a, b) => b.score - a.score)
      .slice(0, 6)
      .map((entry) => entry.candidate);
  }

  async function loadRelatedMemories(memory) {
    const box = $('memory-related');
    if (!box) return;
    box.hidden = false;
    $('memory-related-title').textContent =
      'RELATED TO: ' + String(memory.title || 'memory').toUpperCase();
    setStatus('memory-related-status', 'Looking for related memories…');
    $('memory-related-list').replaceChildren();
    box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    try {
      const data = await novaApi(
        '/v1/memory/' + encodeURIComponent(memory.id) + '/related');
      const items = listFrom(data, ['related', 'memories', 'results', 'items'])
        .filter((item) => item.id !== memory.id);
      renderMemoryCards(items, $('memory-related-list'),
        'No related memories were returned for this one yet.', false);
      setStatus('memory-related-status', items.length
        ? items.length + ' related ' + (items.length === 1 ? 'memory' : 'memories') + ' from the server.'
        : '');
    } catch (error) {
      const items = localRelatedMemories(memory);
      renderMemoryCards(items, $('memory-related-list'),
        'No obviously related memories among the ones already loaded.', false);
      setStatus('memory-related-status', isUnavailable(error)
        ? 'Related memories are not available on this server yet; these matches were ' +
          'calculated on your device from shared tags and words.'
        : 'Related memories could not be loaded (' + error.message +
          '); showing on-device matches from shared tags and words instead.');
    }
  }

  function initMemoryControls() {
    const form = $('memory-search-form');
    if (!form) return;
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      return searchMemories($('memory-search').value);
    });
    $('memory-search-clear').addEventListener('click', () => loadMemoryEnhanced(false));
    $('memory-related-close').addEventListener('click', () => {
      $('memory-related').hidden = true;
    });
  }

  /* ---------- dispatch: stages, dependencies, progress, actions ----------
     Optional server actions, each handled gracefully if absent:
       POST /v1/dispatch/{id}/retry
       POST /v1/dispatch/{id}/cancel
       POST /v1/dispatch/{id}/steps/{index}/note   body: {note, text}
     The existing POST /v1/dispatch/{id}/advance marks a step done. */

  // Remembered per page load so a missing endpoint is explained once
  // and its button disabled, instead of failing silently every tap.
  // Refresh clears this, in case the server was updated meanwhile.
  const dispatchUnavailableActions = new Set();

  function stepStatusKind(status) {
    const value = String(status || '').toLowerCase();
    if (['done', 'completed', 'complete', 'success'].includes(value)) return 'ok';
    if (['failed', 'error', 'cancelled', 'canceled'].includes(value)) return 'danger';
    if (['running', 'in_progress', 'active'].includes(value)) return 'warn';
    return '';
  }

  function dispatchProgress(dispatch) {
    const steps = Array.isArray(dispatch.steps) ? dispatch.steps : [];
    if (dispatch.progress_percent !== undefined && dispatch.progress_percent !== null) {
      return Math.max(0, Math.min(100, Number(dispatch.progress_percent) || 0));
    }
    if (dispatch.progress !== undefined && dispatch.progress !== null) {
      const raw = Number(dispatch.progress) || 0;
      return Math.max(0, Math.min(100, raw <= 1 ? raw * 100 : raw));
    }
    if (!steps.length) return 0;
    const done = steps.filter((step) =>
      ['done', 'completed', 'complete'].includes(String(step.status).toLowerCase())).length;
    return Math.round((done * 100) / steps.length);
  }

  function dependencyLabel(step) {
    const depends = step.depends_on ?? step.dependsOn ?? step.dependencies;
    if (depends === null || depends === undefined || depends === '') {
      return 'No dependency — can start first';
    }
    const list = Array.isArray(depends) ? depends : [depends];
    const labels = list.map((entry) =>
      typeof entry === 'number' ? 'step ' + (entry + 1) : String(entry));
    return 'Depends on ' + labels.join(', ');
  }

  async function dispatchAction(dispatch, action, button, statusNode) {
    const labels = { retry: 'Retry', cancel: 'Cancel' };
    if (action === 'cancel' && button.dataset.confirming !== 'true') {
      button.dataset.confirming = 'true';
      button.textContent = 'Tap again to cancel';
      statusNode.textContent = 'Cancelling stops this dispatch. Tap the button again to confirm.';
      window.setTimeout(() => {
        delete button.dataset.confirming;
        button.textContent = labels.cancel;
      }, 4000);
      return;
    }
    button.disabled = true;
    button.textContent = action === 'retry' ? 'Retrying…' : 'Cancelling…';
    try {
      await novaApi('/v1/dispatch/' + encodeURIComponent(dispatch.id) + '/' + action, {
        method: 'POST',
        body: '{}',
      });
      showToast(action === 'retry' ? 'Dispatch retry requested.' : 'Dispatch cancelled.', 'success');
      await loadDispatchEnhanced(false);
    } catch (error) {
      button.disabled = false;
      button.textContent = labels[action];
      delete button.dataset.confirming;
      if (isUnavailable(error)) {
        dispatchUnavailableActions.add(action);
        button.disabled = true;
        button.title = 'Not available on this server yet';
        statusNode.textContent =
          labels[action] + ' is not available on this server yet, so nothing changed. ' +
          'Refresh after the server is updated to try again.';
      } else {
        statusNode.textContent = labels[action] + ' failed: ' + error.message;
      }
      showToast(labels[action] + ' did not go through.', 'error');
    }
  }

  async function advanceDispatch(dispatch, button, statusNode) {
    button.disabled = true;
    button.textContent = 'Saving…';
    try {
      await novaApi('/v1/dispatch/' + encodeURIComponent(dispatch.id) + '/advance', {
        method: 'POST',
        body: JSON.stringify({ result: '' }),
      });
      showToast('Step marked done. The next stage is now active.', 'success');
      await loadDispatchEnhanced(false);
    } catch (error) {
      button.disabled = false;
      button.textContent = 'Mark current step done';
      statusNode.textContent = 'Could not advance this dispatch: ' + error.message;
    }
  }

  function stepNoteForm(dispatch, step, index, statusNode) {
    const details = make('details', 'step-note');
    details.append(make('summary', '', 'Add a note to this step'));
    const form = make('form', 'note-form');
    const input = document.createElement('input');
    input.type = 'text';
    input.maxLength = 500;
    input.required = true;
    input.placeholder = 'Note for step ' + (index + 1);
    input.setAttribute('aria-label', 'Note for step ' + (index + 1));
    const submit = make('button', 'small-action', 'Save note');
    submit.type = 'submit';
    if (dispatchUnavailableActions.has('note')) {
      submit.disabled = true;
      submit.title = 'Not available on this server yet';
    }
    form.append(input, submit);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const note = input.value.trim();
      if (!note) return;
      submit.disabled = true;
      submit.textContent = 'Saving…';
      try {
        await novaApi(
          '/v1/dispatch/' + encodeURIComponent(dispatch.id) +
            '/steps/' + index + '/note',
          { method: 'POST', body: JSON.stringify({ note, text: note }) });
        showToast('Note saved on step ' + (index + 1) + '.', 'success');
        await loadDispatchEnhanced(false);
      } catch (error) {
        submit.disabled = false;
        submit.textContent = 'Save note';
        if (isUnavailable(error)) {
          dispatchUnavailableActions.add('note');
          submit.disabled = true;
          statusNode.textContent =
            'Step notes are not available on this server yet, so your note was NOT saved. ' +
            'It is still in the box above if you want to copy it.';
        } else {
          statusNode.textContent = 'Note could not be saved: ' + error.message;
        }
      }
    });
    details.append(form);
    return details;
  }

  function renderDispatchCard(dispatch) {
    const steps = Array.isArray(dispatch.steps) ? dispatch.steps : [];
    const status = String(dispatch.status || 'unknown');
    const progress = dispatchProgress(dispatch);
    const card = make('article', 'task-row dispatch-card');

    const head = make('div', 'card-head');
    head.append(make('b', '', dispatch.instruction || 'Dispatch'));
    head.append(badge(status, stepStatusKind(status)));
    card.append(head);

    const created = formatDate(dispatch.created_at);
    if (created) card.append(make('small', 'card-meta', 'Created ' + created));

    const progressWrap = make('div', 'progress-wrap');
    const bar = make('div', 'progress-bar');
    bar.setAttribute('role', 'progressbar');
    bar.setAttribute('aria-valuemin', '0');
    bar.setAttribute('aria-valuemax', '100');
    bar.setAttribute('aria-valuenow', String(progress));
    bar.setAttribute('aria-label', 'Dispatch progress');
    const fill = make('span', 'progress-fill');
    fill.style.width = progress + '%';
    bar.append(fill);
    progressWrap.append(bar, make('span', 'progress-label', progress + '%'));
    card.append(progressWrap);

    const doneCount = steps.filter((step) =>
      ['done', 'completed', 'complete'].includes(String(step.status).toLowerCase())).length;
    card.append(make('small', 'card-meta',
      steps.length
        ? doneCount + ' of ' + steps.length + ' stages done. Stages run in dependency order.'
        : 'No stages were returned for this dispatch.'));

    const statusNode = make('p', 'panel-status');
    statusNode.setAttribute('role', 'status');
    statusNode.setAttribute('aria-live', 'polite');

    if (steps.length) {
      const timeline = make('ol', 'step-timeline');
      steps.forEach((step, position) => {
        const index = step.index !== undefined && step.index !== null ? step.index : position;
        const item = make('li', 'step-item step-' + (stepStatusKind(step.status) || 'pending'));
        const stepHead = make('div', 'card-head');
        stepHead.append(make('b', '',
          'Step ' + (Number(index) + 1) + ' · ' +
          (step.agent_name || step.agent || 'Agent')));
        stepHead.append(badge(String(step.status || 'pending'), stepStatusKind(step.status)));
        item.append(stepHead);
        if (step.title) item.append(make('small', '', step.title));
        item.append(make('small', 'card-meta', dependencyLabel(step)));
        const result = step.result || step.output || step.summary;
        if (result) item.append(make('p', 'step-result', 'Result so far: ' + result));
        const notes = Array.isArray(step.notes) ? step.notes.join('\n') : step.note;
        if (notes) item.append(make('p', 'step-result', 'Note: ' + notes));
        const failure = step.error || step.failure_reason;
        if (failure) item.append(make('p', 'step-error', 'Problem: ' + failure));
        item.append(stepNoteForm(dispatch, step, index, statusNode));
        timeline.append(item);
      });
      card.append(timeline);
    }

    card.append(statusNode);

    const actions = make('div', 'button-row');
    const lower = status.toLowerCase();
    if (steps.some((step) => String(step.status).toLowerCase() === 'running')) {
      const advance = make('button', 'small-action', 'Mark current step done');
      advance.type = 'button';
      advance.addEventListener('click', () => advanceDispatch(dispatch, advance, statusNode));
      actions.append(advance);
    }
    if (['failed', 'error', 'cancelled', 'canceled'].includes(lower)) {
      const retry = make('button', 'small-action', 'Retry');
      retry.type = 'button';
      if (dispatchUnavailableActions.has('retry')) {
        retry.disabled = true;
        retry.title = 'Not available on this server yet';
      }
      retry.addEventListener('click', () => dispatchAction(dispatch, 'retry', retry, statusNode));
      actions.append(retry);
    }
    if (['running', 'pending', 'queued', 'in_progress', 'active'].includes(lower)) {
      const cancel = make('button', 'small-action danger-action', 'Cancel');
      cancel.type = 'button';
      if (dispatchUnavailableActions.has('cancel')) {
        cancel.disabled = true;
        cancel.title = 'Not available on this server yet';
      }
      cancel.addEventListener('click', () => dispatchAction(dispatch, 'cancel', cancel, statusNode));
      actions.append(cancel);
    }
    if (actions.children.length) card.append(actions);
    return card;
  }

  async function loadDispatchEnhanced(force) {
    if (!token) return;
    if (force) dispatchUnavailableActions.clear();
    try {
      const data = await novaApi('/v1/dispatch');
      const items = listFrom(data, ['assignments', 'dispatches', 'items', 'results']);
      const list = $('dispatch-list');
      list.replaceChildren();
      if (!items.length) {
        list.append(make('p', 'chat-intro',
          'No dispatches yet. Describe an instruction above and NOVA will split it across agents.'));
        setStatus('dispatch-summary', '');
        return;
      }
      const counts = {};
      for (const item of items) {
        const key = String(item.status || 'unknown').toLowerCase();
        counts[key] = (counts[key] || 0) + 1;
      }
      setStatus('dispatch-summary',
        items.length + ' dispatch' + (items.length === 1 ? '' : 'es') + ': ' +
        Object.entries(counts).map(([key, count]) => count + ' ' + key).join(' · ') + '.');
      for (const dispatch of items) list.append(renderDispatchCard(dispatch));
    } catch (error) {
      $('dispatch-message').textContent = error.message;
    }
  }

  /* ---------- keyboard shortcuts + toast dismissal ---------- */

  function isTypingTarget(target) {
    return Boolean(target) && (
      target.isContentEditable ||
      ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));
  }

  function panelButtons() {
    const byPanel = new Map();
    document.querySelectorAll('.nav[data-panel]').forEach((button) => {
      if (!byPanel.has(button.dataset.panel)) byPanel.set(button.dataset.panel, button);
    });
    return [...byPanel.values()];
  }

  function toggleShortcutHelp(force) {
    const help = $('shortcut-help');
    if (!help) return;
    help.hidden = force !== undefined ? !force : !help.hidden;
    if (!help.hidden) {
      help.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }

  function initShortcuts() {
    const openButton = $('shortcut-help-open');
    if (openButton) openButton.addEventListener('click', () => toggleShortcutHelp(true));
    const closeButton = $('shortcut-help-close');
    if (closeButton) closeButton.addEventListener('click', () => toggleShortcutHelp(false));
    const toast = $('toast');
    if (toast) toast.addEventListener('click', hideToast);

    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        toggleShortcutHelp(false);
        hideToast();
        return;
      }
      // Never steal keys while the person is typing, and never fight
      // the browser/OS over Ctrl or Cmd combinations. Alt+digit,
      // "/" and "?" outside text fields are the only shortcuts.
      if (isTypingTarget(event.target) || event.ctrlKey || event.metaKey) return;

      if (event.altKey && /^[1-9]$/.test(event.key)) {
        const button = panelButtons()[Number(event.key) - 1];
        if (button) {
          event.preventDefault();
          button.click();
          showToast('Opened ' + button.textContent.trim().replace(/\s+/g, ' ') + '.');
        }
        return;
      }
      if (event.altKey) return;

      if (event.key === '/') {
        event.preventDefault();
        if (!$('tools-panel').hidden) {
          $('tool-search').focus();
        } else if (!$('memory-panel').hidden) {
          $('memory-search').focus();
        } else {
          const toolsButton = panelButtons()
            .find((button) => button.dataset.panel === 'tools-panel');
          if (toolsButton) toolsButton.click();
          window.setTimeout(() => $('tool-search').focus(), 60);
        }
      } else if (event.key === '?') {
        event.preventDefault();
        toggleShortcutHelp();
      }
    });
  }

  /* ---------- install the enhanced renderers ---------- */

  function installEnhancedWorkspace() {
    initToolControls();
    initSandbox();
    initMemoryControls();
    initShortcuts();

    // Swap the compact originals for the enhanced versions. Refresh
    // buttons captured the original function references, so rebind
    // them; every other caller looks the name up when it runs and
    // therefore gets the enhanced version automatically. Refresh also
    // re-checks endpoints that were previously unavailable.
    const refreshTools = $('refresh-tools');
    if (refreshTools) {
      refreshTools.removeEventListener('click', loadTools);
      refreshTools.addEventListener('click', () => loadToolsEnhanced());
    }
    const refreshMemory = $('refresh-memory');
    if (refreshMemory) {
      refreshMemory.removeEventListener('click', loadMemory);
      refreshMemory.addEventListener('click', () => loadMemoryEnhanced(true));
    }
    const refreshDispatch = $('refresh-dispatch');
    if (refreshDispatch) {
      refreshDispatch.removeEventListener('click', loadDispatch);
      refreshDispatch.addEventListener('click', () => loadDispatchEnhanced(true));
    }

    loadTools = loadToolsEnhanced;
    loadMemory = loadMemoryEnhanced;
    loadDispatch = loadDispatchEnhanced;
  }

  installEnhancedWorkspace();
})();
