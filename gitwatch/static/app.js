'use strict';
const $=(s,root=document)=>root.querySelector(s);
const esc=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
let preferenceStorage;
try { preferenceStorage = window.localStorage; } catch { /* Storage may be disabled. */ }
const i18n = GitWatchI18n.create({storage:preferenceStorage,languages:navigator.languages || [navigator.language]});
const t = i18n.t;
const shortTime=value=>value?new Date(value*1000).toLocaleString(i18n.locale,{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'}):t('never');
const intervalLabel=minutes=>minutes%60===0?t('hours',{count:minutes/60}):t('minutes',{count:minutes});
let state=null,refreshBusy=false,refreshQueued=false,toastTimer,settingsRevision=0,editingRepo=null,deleteId=null;
let branchTimer=null,branchWanted='',repoSaving=false;
const kinds={push:'push',rewrite:'rewrite',branch_created:'branchCreated',branch_deleted:'branchDeleted',release:'release',prerelease:'prerelease'};
const deliveries={pending:['queued','warning'],sent:['sent','good'],disabled:['telegramDisabled',''],skipped:['skipped','']};
async function api(path,method='GET',body){
  let response;
  try { response=await fetch(path,{method,headers:{'Accept-Language':i18n.language,...(method==='GET'?{}:{'Content-Type':'application/json','X-GitWatch':'1'})},body:method==='GET'?undefined:JSON.stringify(body??{}),signal:AbortSignal.timeout(90000)}); }
  catch { throw new Error(t('networkError')); }
  let data;try{data=await response.json();}catch{throw new Error(t('incompleteResponse'));}
  if(!response.ok)throw new Error(data.error||t('requestError'));
  return data;
}
function toast(message,error=false){clearTimeout(toastTimer);const node=$('#toast');(document.querySelector('dialog[open]')||document.body).append(node);node.textContent=message;node.className='toast'+(error?' error':'');node.hidden=false;toastTimer=setTimeout(()=>node.hidden=true,5000);}
function errorIn(form,error){const node=$('.form-error',form);node.textContent=error?.message||'';node.hidden=!error;}
async function submit(form,action){
  const buttons=[...form.querySelectorAll('button')];buttons.forEach(b=>b.disabled=true);errorIn(form,null);
  try{await action();await refresh();}catch(error){errorIn(form,error);}finally{buttons.forEach(b=>b.disabled=false);}
}
const hostOf=repo=>repo.full_name.split('/').length===2?'github.com':repo.full_name.split('/')[0];
const sourceOf=repo=>state.hosts[hostOf(repo)].label;
const tagOnly=repo=>state.hosts[hostOf(repo)].tags;
function nextCheck(repo){
  if(!repo.enabled)return t('paused');
  if(repo.checking)return t('checkingHost',{host:sourceOf(repo)});
  if(repo.last_error)return t('needsAttention');
  if(!repo.initialized)return t('firstCheck');
  const retry=Math.max(repo.next_check,state.cooldowns[hostOf(repo)]||0);
  const seconds=Math.ceil(retry-state.now);
  if(seconds<=0)return t('checkQueued');
  return t('next')+' '+(seconds<60?t('nextSec',{count:seconds}):t('nextMin',{count:Math.ceil(seconds/60)}));
}

const icon=name=>'<i aria-hidden="true" class="icon '+name+'"></i>';
function avatar(repo){
  const path=repo.full_name.split('/').slice(0,-1);
  const owner=path.at(-1);
  const initials=owner.replace(/^~/,'').slice(0,2).toUpperCase();
  if(hostOf(repo)==='git.sr.ht')return '<span class="avatar" aria-hidden="true"><span>'+esc(initials)+'</span></span>';
  const src='/api/avatars/'+path.map(part=>encodeURIComponent(part.toLowerCase())).join('/');
  return '<span class="avatar" aria-hidden="true"><span>'+esc(initials)+'</span>'
    +'<img src="'+esc(src)+'" decoding="async" loading="lazy" alt="" width="160" height="160"></span>';
}
document.addEventListener('load',event=>{
  const image=event.target;
  if(image.matches?.('.avatar img'))image.parentNode.classList.add('loaded');
},true);
document.addEventListener('error',event=>{
  const image=event.target;
  if(!image.matches?.('.avatar img')||image.dataset.retried)return;
  image.dataset.retried='1';
  setTimeout(()=>{if(image.isConnected)image.src=image.src;},2500);
},true);
const isRelease=e=>e.kind==='release'||e.kind==='prerelease';
const titleOf=repo=>repo.display_name||repo.full_name.split('/').at(-1);
const canonical=repo=>repo.display_name&&repo.display_name!==repo.full_name?repo.display_name+' ('+repo.full_name+')':repo.full_name;
function repoHeading(repo){
  const path=repo.full_name.split('/').slice(hostOf(repo)==='github.com'?0:hostOf(repo)==='gitflic.ru'?2:1).join('/');
  const label=titleOf(repo)+' · '+sourceOf(repo);
  return '<a class="repo-title" href="'+esc(repo.url)+'" title="'+esc(canonical(repo))+'" aria-label="'+esc(label)+'" target="_blank" rel="noopener noreferrer">'
    +'<span>'+esc(titleOf(repo))+'</span>'+icon('arrow-up-right')+'</a>'
    +'<div class="repo-path" title="'+esc(repo.full_name)+'">'+sourceOf(repo)+' · '+esc(path)+'</div>';
}
const controls=document.querySelectorAll('[data-view]');
const currentPage=()=>location.hash==='#activity'?'activity':'overview';
let view='cards',lastEvents='',lastLanguage='',activeMenu=null;
try{if(preferenceStorage?.getItem('gitwatch.view')==='rows')view='rows';}catch{}

const labels=GitWatchLabels;
const pageLabels={};
for(const [page,section] of [['overview','#overview-page'],['activity','#activity-page']]){
  const bar=$('.label-bar',$(section));
  const options=document.createElement('div');
  options.className='label-options';
  options.setAttribute('role','group');
  options.dataset.i18nAriaLabel='labelFilters';
  const sort=document.createElement('label');
  sort.className='label-sort';
  const recent=page==='activity'?'eventDate':'addedDate';
  sort.innerHTML='<select data-i18n-aria-label="labelSort">'
    +'<option value="recent" data-i18n="'+recent+'"></option>'
    +'<option value="grouped" data-i18n="groupByTag"></option></select>';
  bar.append(options,sort);
  const select=$('select',sort);
  select.value=labels.readOrder(preferenceStorage,page);
  pageLabels[page]={bar,options,select,selected:new Set(),signature:''};
  select.addEventListener('change',()=>{
    if(!labels.writeOrder(preferenceStorage,page,select.value))toast(t('sessionOnly'));
    filterPage();
  });
}

function labelChip(label,action,title){
  const key=labels.key(label);
  let hue=0;
  for(const char of key)hue=(hue*31+char.codePointAt(0))%6;
  return '<button type="button" class="label-chip hue-'+hue+'" data-label-action="'+action
    +'" data-label="'+esc(key)+'" aria-label="'+esc(title)+'" title="'+esc(title)+'">'
    +'<bdi>'+esc(label)+'</bdi>'+(action==='remove'?icon('x'):'')+'</button>';
}
function itemLabels(item){
  if(!item.labels.length)return '';
  return '<div class="item-labels">'+item.labels.map(label=>labelChip(label,'filter',t('filterLabel',{label}))).join('')+'</div>';
}
function renderLabelBar(items){
  const current=pageLabels[currentPage()];
  const {bar,options,selected}=current;
  const {options:available,untagged}=labels.collect(items,i18n.locale);
  bar.hidden=!available.length;
  const signature=JSON.stringify([i18n.language,available,untagged]);
  if(signature!==current.signature){
    const valid=new Set(available.map(entry=>entry.id));
    if(untagged&&available.length)valid.add('');
    for(const key of selected)if(!valid.has(key))selected.delete(key);
    const focused=options.contains(document.activeElement)?document.activeElement.dataset.label:undefined;
    const choice=(id,label,count)=>'<button type="button" data-label-action="filter" data-label="'+esc(id)+'">'
      +'<bdi>'+esc(label)+'</bdi><small>'+count+'</small></button>';
    options.innerHTML='<button type="button" data-label-action="all">'+t('allLabels')+'</button>'
      +available.map(({id,label,count})=>choice(id,label,count)).join('')
      +(untagged?choice('',t('noLabels'),untagged):'');
    current.signature=signature;
    if(focused!==undefined)([...options.children].find(el=>el.dataset.label===focused)||options.firstChild).focus({preventScroll:true});
  }
  for(const button of options.children){
    button.setAttribute('aria-pressed',String(button.dataset.label===undefined?!selected.size:selected.has(button.dataset.label)));
  }
  return current;
}

// A pending final tag is submitted even when the user skips Enter.
const labelInput=$('#label-input');
let draftLabels=[];
function labelError(message=''){
  $('#label-error').hidden=!message;
  $('#label-error').textContent=message;
  labelInput.setAttribute('aria-invalid',String(!!message));
}
function suggestLabels(){
  const query=labels.key(labels.clean(labelInput.value.split(',').at(-1)));
  const chosen=new Set(draftLabels.map(labels.key));
  const available=labels.collect(state?.repos||[],i18n.locale).options
    .filter(({id})=>!chosen.has(id)&&id.includes(query)).slice(0,8);
  $('#suggested-labels').innerHTML=chosen.size>=10?'':available.map(({label})=>labelChip(label,'add',label)).join('');
}
function renderDraft(){
  $('#chosen-labels').innerHTML=draftLabels.map(label=>labelChip(label,'remove',t('removeLabel',{label}))).join('');
  suggestLabels();
}
function acceptLabels(input=labelInput.value){
  try{draftLabels=labels.merge(draftLabels,input);}
  catch(error){
    labelError(t(error.message));labelInput.focus();return false;
  }
  labelError();labelInput.value='';renderDraft();return true;
}
labelInput.addEventListener('input',()=>{
  labelError();
  if(labelInput.value.endsWith(','))acceptLabels();
  else suggestLabels();
});
labelInput.addEventListener('keydown',event=>{
  if(event.isComposing)return;
  if(event.key==='Enter'||event.key===','){
    event.preventDefault();acceptLabels();
  }
  if(event.key==='Backspace'&&!event.repeat&&!labelInput.value&&draftLabels.length){
    draftLabels.pop();labelError();renderDraft();
  }
});
$('#add-label').addEventListener('click',()=>{acceptLabels();labelInput.focus();});
document.addEventListener('click',event=>{
  const button=event.target.closest('button[data-label-action]');
  if(!button||button.disabled)return;
  const action=button.dataset.labelAction,id=button.dataset.label;
  if(action==='add'||action==='remove'){
    if(action==='remove'){
      draftLabels=draftLabels.filter(label=>labels.key(label)!==id);
      labelError();renderDraft();
    }else{
      const parts=labelInput.value.split(',');
      parts[parts.length-1]=button.textContent;
      acceptLabels(parts.join(','));
    }
    labelInput.focus();
    return;
  }
  const {selected}=pageLabels[currentPage()];
  if(action==='all')selected.clear();
  else if(selected.has(id))selected.delete(id);
  else selected.add(id);
  filterPage();
});

const hasVersion=repo=>repo.tracking!=='commits'&&!!repo.release_key&&!!repo.latest_tag;
function versionControl(repo){
  if(!hasVersion(repo))return '';
  const tag=repo.latest_tag, previous=repo.installed_tag;
  const title=t(repo.installed?'clearVersion':'markVersion',{name:titleOf(repo),tag});
  const link=repo.latest_url;
  let history='';
  if(previous&&!repo.installed){
    const same=previous===tag;
    history='<span class="previous" title="'+esc(t('installedPreviously',{tag:previous}))+'">'
      +esc(same?t('newerRelease'):previous)+'</span>'+icon('arrow-up-right');
  }
  return '<div class="version-row"><div class="version-tags">'+history
    +'<a class="version" title="'+esc(tag)+'" href="'+esc(link)+'" target="_blank" rel="noopener noreferrer">'+esc(tag)+'</a></div>'
    +'<button class="installed" type="button" data-action="installed" data-id="'+repo.id+'" data-key="'+esc(repo.release_key)
    +'" aria-pressed="'+repo.installed+'" aria-label="'+esc(title)+'" title="'+esc(title)+'">'
    +'<span class="tick">'+icon('check')+'</span>'+t(repo.installed?'installed':'markInstalled')+'</button></div>';
}

function repoInfo(repo){
  const sections=[];
  const branches=Object.keys(repo.heads||{});
  if(repo.tracking!=='commits'){
    const tags=tagOnly(repo);
    const label=repo.include_prereleases?t(tags?'tagPreviews':'releasePreviews'):t(tags?'tags':'monitorReleases');
    const hint=tags?label:t(repo.include_prereleases?'previews':'stable');
    sections.push('<span class="scope" title="'+esc(hint)+'">'+icon('tag')+esc(label)+'</span>');
  }
  if(repo.tracking!=='releases'){
    let label=repo.mode==='all'?t('allBranches')+(repo.initialized?' · '+branches.length:''):repo.mode==='default'?(branches[0]||t('defaultBranch')):repo.branch;
    sections.push('<span class="scope" title="'+esc(label)+'">'+icon('git-branch')+'<span>'+esc(label)+'</span></span>');
  }
  sections.push('<span class="interval" title="'+esc(t('every',{interval:intervalLabel(repo.interval_minutes)}))+'">'+icon('clock-3')+esc(intervalLabel(repo.interval_minutes))+'</span>');
  return '<div class="repo-sources">'+sections.join('')+'</div>'+versionControl(repo);
}

function repoAction(action,id,symbol,label,title,disabled=false){
  return '<button class="icon-button" data-action="'+action+'" data-id="'+id+'" aria-label="'+esc(label)+'" title="'+esc(title)+'"'+(disabled?' disabled':'')+'>'+icon(symbol)+'</button>';
}

function repoMarkup(repo){
  const id=repo.id, label={name:canonical(repo)};
  const toggle=repo.enabled?'pause':'resume';
  return '<div class="repo-top">'+avatar(repo)
    +'<div class="repo-identity">'+repoHeading(repo)+'</div></div>'+itemLabels(repo)
    +'<div class="more"><button class="icon-button" data-action="more" data-id="'+id+'" aria-expanded="false" aria-controls="options-'+id+'" aria-label="'+esc(t('actions',label))+'">'+icon('ellipsis')+'</button>'
    +'<div class="options" id="options-'+id+'" hidden>'
    +'<button data-action="edit" data-id="'+id+'">'+icon('pencil')+t('edit')+'</button>'
    +'<a href="'+esc(repo.url)+'" target="_blank" rel="noopener noreferrer">'+icon(hostOf(repo)==='github.com'?'github':'globe')+t('onHost',{host:sourceOf(repo)})+'</a>'
    +'<button class="danger" data-action="delete" data-id="'+id+'">'+icon('trash-2')+t('remove')+'</button></div></div>'
    +'<div class="repo-meta">'+repoInfo(repo)+'</div>'
    +(repo.last_error?'<div class="repo-message">'+esc(repo.last_error)+'</div>':'')
    +'<div class="repo-bottom"><span class="repo-status" tabindex="0"><span class="dot"></span><span class="next"></span>'
    +'<span class="last"></span></span><div class="repo-controls">'
    +repoAction('check',id,'refresh-cw',t('checkRepo',label),t('checkNow'),!repo.enabled)
    +repoAction('toggle',id,repo.enabled?'pause':'play',t(toggle+'Repo',label),t(toggle))
    +'</div></div>';
}

function eventRow(event){
  const delivery=deliveries[event.delivery]||['',''];
  const release=isRelease(event);
  const eventLabel=release&&tagOnly(event)?(event.kind==='prerelease'?'pretag':'tag'):kinds[event.kind];
  const info=release?'<code>'+esc(event.tag)+'</code>':icon('git-branch')+esc(event.branch)
    +(event.sha?' · <code>'+esc(event.sha.slice(0,8))+'</code>':'')
    +(event.commit_count!==null?' · '+esc(t('commits',{count:event.commit_count})):'' );
  let details='<div class="event-detail">'+icon(release?'tag':'git-commit-horizontal')+esc(t(eventLabel||'changes'))+info+'</div>';
  if(event.summary){
    const body='<div class="event-summary">'+esc(event.summary)+'</div>';
    details+=body;
    if(event.summary.length>180||event.summary.split('\n').length>3){
      details+='<button class="text-button expand" data-action="expand" aria-expanded="false">'+t('showMore')+'</button>';
    }
  }
  if(release&&event.downloads?.length){
    const links=event.downloads.map(asset=>'<a href="'+esc(asset.url)+'" target="_blank" rel="noopener noreferrer">'+icon('download')+esc(asset.name)+'</a>');
    details+='<div class="release-downloads">'+links.join('')+'</div>';
  }
  if(event.error)details+='<div class="repo-message">'+esc(event.error)+'</div>';
  return '<article class="event-row" data-event="'+event.id+'">'+avatar(event)
    +'<div class="event-content">'+repoHeading(event)+itemLabels(event)
    +details+'</div><div class="event-time"><time>'+shortTime(event.created)+'</time><span class="delivery '+delivery[1]+'">'
    +(event.delivery==='sent'?icon('check-check'):'')+(delivery[0]?esc(t(delivery[0])):'—')+'</span></div></article>';
}

function closeMenu(restore=false){
  if(!activeMenu)return;
  const trigger=activeMenu;
  activeMenu=null;
  trigger.setAttribute('aria-expanded','false');
  trigger.nextElementSibling.hidden=true;
  trigger.closest('article').classList.remove('menu-open');
  if(restore)trigger.focus({preventScroll:true});
}

function toggleMenu(trigger){
  const wasOpen=activeMenu===trigger;
  closeMenu();
  if(wasOpen)return;
  activeMenu=trigger;
  trigger.setAttribute('aria-expanded','true');
  trigger.closest('article').classList.add('menu-open');
  const menu=trigger.nextElementSibling;
  menu.hidden=false;
  const rect=trigger.getBoundingClientRect();
  menu.classList.toggle('above',rect.bottom+menu.offsetHeight+12>innerHeight && rect.top>menu.offsetHeight+12);
  menu.querySelector('button').focus({preventScroll:true});
}
document.addEventListener('pointerdown',e=>{if(!e.target.closest('.more'))closeMenu();});
document.addEventListener('focusin',e=>{if(activeMenu&&!activeMenu.parentNode.contains(e.target))closeMenu();});
document.addEventListener('keydown',e=>{
  if(e.key==='Escape'&&activeMenu){e.preventDefault();closeMenu(true);}
  if(e.key==='/'&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&!document.querySelector('dialog[open]')&&!e.target.matches('input,textarea,select')){
    e.preventDefault();
    $(currentPage()==='activity'?'#event-search':'#repo-search').focus();
  }
});

const revealObserver='IntersectionObserver' in window?new IntersectionObserver(entries=>{
  for(const entry of entries){
    if(!entry.isIntersecting)continue;
    revealObserver.unobserve(entry.target);
    if(!matchMedia('(prefers-reduced-motion: reduce)').matches){
      entry.target.animate([{opacity:0,transform:'translateY(12px)'},{opacity:1,transform:'translateY(0)'}],
        {duration:420,delay:entry.target.revealDelay||0,fill:'backwards',easing:'cubic-bezier(.2,.72,.24,1)'});
    }
  }
},{rootMargin:'0px 0px 28px'}):null;

function renderRepos(){
  const list=$('#repo-list');
  list.setAttribute('aria-busy','false');
  const available=new Map([...list.querySelectorAll('article')].map(el=>[el.dataset.repo,el]));
  list.querySelector('.loading')?.remove();
  let index=0;
  for(const repo of state.repos){
    const id=String(repo.id);
    let node=available.get(id);
    if(!node){
      node=document.createElement('article');
      node.className='repo-row';
      node.dataset.repo=id;
      node.revealDelay=index<6?(index%3)*45:0;
      list.insertBefore(node,list.children[index]||null);
      revealObserver?.observe(node);
    }
    available.delete(id);
    const signature=JSON.stringify([i18n.language,repo.revision,repo.labels,repo.full_name,repo.display_name,repo.latest_tag,repo.release_key,repo.enabled,repo.tracking,repo.initialized,repo.last_error,Object.keys(repo.heads||{})]);
    const installation=JSON.stringify([repo.installed,repo.installed_tag]);
    if(node.renderKey!==signature){
      const focused=node.contains(document.activeElement)?document.activeElement.dataset.action:null;
      if(activeMenu&&node.contains(activeMenu))closeMenu();
      node.innerHTML=repoMarkup(repo);
      node.renderKey=signature;
      if(focused)node.querySelector('[data-action="'+focused+'"]')?.focus({preventScroll:true});
    }else if(hasVersion(repo)&&node.installKey!==installation){
      const focused=document.activeElement===$('.installed',node);
      $('.version-row',node).outerHTML=versionControl(repo);
      if(focused)$('.installed',node).focus({preventScroll:true});
    }
    node.installKey=installation;
    node.dataset.status=!repo.enabled?'paused':repo.checking?'checking':repo.last_error?'error':!repo.initialized?'pending':'active';
    $('.next',node).textContent=nextCheck(repo);
    $('.last',node).textContent=t('lastChecked',{time:shortTime(repo.last_checked)});
    index++;
  }
  for(const node of available.values()){
    revealObserver?.unobserve(node);
    if(activeMenu&&node.contains(activeMenu))closeMenu();
    node.remove();
  }
  $('#empty-repos').hidden=!!state.repos.length;
}

function renderEvents(){
  const key=JSON.stringify(state.events);
  if(key===lastEvents&&lastLanguage===i18n.language)return;
  const list=$('#events-list');
  const expanded=[...list.querySelectorAll('.expanded')].map(n=>n.dataset.event);
  for(const item of list.children)revealObserver?.unobserve(item);
  list.innerHTML=state.events.map(eventRow).join('');
  for(const item of list.children){
    if(expanded.includes(item.dataset.event))expandEvent($('.expand',item));
    if(!lastEvents||item.offsetTop>window.scrollY+innerHeight)revealObserver?.observe(item);
  }
  lastEvents=key;lastLanguage=i18n.language;
  $('#empty-events').hidden=!!state.events.length;
}
function expandEvent(button){
  if(!button)return;
  const expanded=button.closest('.event-row').classList.toggle('expanded');
  button.setAttribute('aria-expanded',String(expanded));
  button.textContent=t(expanded?'showLess':'showMore');
}
function arrangeItems(list,nodes,visible,grouped,selected){
  const headings=new Map([...list.querySelectorAll('.tag-heading')].map(node=>[node.dataset.group,node]));
  const groups=grouped?labels.groups(visible,i18n.locale,selected):[{items:visible}];
  let index=0;
  function place(node){
    if(node!==list.children[index])list.insertBefore(node,list.children[index]||null);
    index++;
  }
  for(const {id,label,items} of groups){
    if(grouped){
      let heading=headings.get(id);
      if(!heading){
        heading=document.createElement('h2');
        heading.className='tag-heading';
        heading.dataset.group=id;
        heading.innerHTML=icon('tag')+'<bdi></bdi><small></small>';
      }
      headings.delete(id);
      const title=$('bdi',heading),count=$('small',heading);
      const name=label||t('noLabels');
      if(title.textContent!==name)title.textContent=name;
      if(count.textContent!==String(items.length))count.textContent=items.length;
      place(heading);
    }
    for(const item of items)place(nodes.get(String(item.id)));
  }
  for(const heading of headings.values())heading.remove();
}
function filterPage(){
  if(!state)return;
  const activity=currentPage()==='activity';
  const query=$(activity?'#event-search':'#repo-search').value.normalize('NFC').trim().toLowerCase();
  const filter=activity?$('#event-filter').value:'all';
  const items=activity?state.events:state.repos;
  const list=$(activity?'#events-list':'#repo-list');
  const {bar,selected,select}=renderLabelBar(items);
  const nodes=new Map([...list.querySelectorAll('article')].map(node=>[activity?node.dataset.event:node.dataset.repo,node]));
  const focus=list.contains(document.activeElement)?document.activeElement:null;
  const visible=[];
  for(const item of items){
    const node=nodes.get(String(item.id));
    const matchesText=!query||[sourceOf(item),item.full_name,item.display_name,item.latest_tag,item.installed_tag,item.tag,item.branch,item.summary,...item.labels.map(label=>'#'+label)].some(v=>v?.toLowerCase().includes(query));
    const matchesFilter=filter==='all'||(filter==='pending'?item.delivery==='pending':isRelease(item)===(filter==='releases'));
    node.hidden=!matchesText||!matchesFilter||!labels.matches(item.labels,selected);
    if(!node.hidden)visible.push(item);
    for(const chip of node.querySelectorAll('.item-labels button'))chip.setAttribute('aria-pressed',String(selected.has(chip.dataset.label)));
  }
  arrangeItems(list,nodes,visible,!bar.hidden&&select.value==='grouped',selected);
  if(focus&&document.activeElement!==focus)focus.focus({preventScroll:true});
  $('#no-results').hidden=!items.length||visible.length>0;
}
function switchPage(animate=false){
  closeMenu();
  const activity=currentPage()==='activity';
  $('#overview-page').hidden=activity;$('#activity-page').hidden=!activity;
  $('#page-title').dataset.i18n=activity?'headingHistory':'heading';
  $('#page-title').textContent=t($('#page-title').dataset.i18n);
  document.title='Git Watch · '+$('#page-title').textContent;
  for(const a of document.querySelectorAll('nav a')){
    if(a.hash==='#'+currentPage())a.setAttribute('aria-current','page');
    else a.removeAttribute('aria-current');
  }
  if(activity&&state)renderEvents();
  filterPage();
  if(animate){
    window.scrollTo({top:0,behavior:'instant'});
    $('#page-title').focus({preventScroll:true});
    if(!matchMedia('(prefers-reduced-motion: reduce)').matches){
      for(const node of [$('#stage'),$('#page-title')])node.animate([{opacity:0,transform:'translateY(9px)'},{opacity:1,transform:'translateY(0)'}],{duration:320,easing:'cubic-bezier(.2,.72,.24,1)'});
    }
  }
}
function setView(value){
  view=value;
  $('#repo-list').classList.toggle('compact',view==='rows');
  for(const button of controls)button.setAttribute('aria-pressed',String(button.dataset.view===view));
}
for(const button of controls)button.addEventListener('click',()=>{
  if(button.dataset.view===view)return;
  setView(button.dataset.view);
  try{preferenceStorage?.setItem('gitwatch.view',view);}catch{}
  if(!matchMedia('(prefers-reduced-motion: reduce)').matches)$('#repo-list').animate([{opacity:.4},{opacity:1}],{duration:240});
});
for(const input of document.querySelectorAll('.toolbar input,.toolbar select'))input.addEventListener('input',filterPage);
window.addEventListener('hashchange',()=>switchPage(true));
setView(view);

function render(){
  GitWatchBranchLoader.hosts=state.hosts;
  const list=$('#host-list');
  if(!list.childElementCount){
    const paths={'github.com':'/owner/repo','gitlab.com':'/group/repo','gitflic.ru':'/project/owner/repo','git.sr.ht':'/~owner/repo'};
    list.innerHTML=Object.entries(state.hosts).map(([host,info])=>
      '<li><strong>'+esc(info.label)+'</strong><span>'+esc(host+(paths[host]||''))+'</span></li>').join('');
    if($('#repo-dialog').open){namePlaceholder();requestBranches();}
  }
  const stats={'#stat-active':state.stats.active+' / '+state.repos.length,'#stat-events':state.stats.events,'#stat-pending':state.stats.pending};
  for(const [selector,value] of Object.entries(stats)){
    const el=$(selector);
    if(el.textContent!==String(value)){
      el.textContent=value;
      if(!matchMedia('(prefers-reduced-motion: reduce)').matches)el.animate([{opacity:.4,transform:'translateY(3px)'},{opacity:1,transform:'translateY(0)'}],{duration:280});
    }
  }
  $('#check-all').disabled=!state.stats.active||$('#check-all').classList.contains('busy');
  $('#service-status').textContent=state.running?t('running'):t('stopped');
  $('#service-light').className='dot'+(state.running?' live':'');
  renderRepos();
  if(currentPage()==='activity')renderEvents();
  filterPage();
  const tg=state.settings.telegram;
  const tgStatus=t(tg.error?'connectionError':tg.connected?'connected':tg.configured?'waitingStart':'notConfigured');
  $('#tg-badge').textContent=tgStatus;
  $('#tg-badge').className='badge '+(tg.error?'bad':tg.connected?'good':'');
  $('#tg-light').className='dot '+(tg.error?'bad':tg.connected?'live':'');
  $('#tg-settings-button').title='Telegram · '+tgStatus;
  $('#tg-settings-button').setAttribute('aria-label','Telegram · '+tgStatus);
  $('#tg-content').innerHTML=tg.configured?'<div class="username">@'+esc(tg.username)+'</div><p>'+t(tg.connected?'botConnected':'botWaiting')+'</p>':'<p>'+t('telegramIntro')+'</p>';
  if(tg.error)$('#tg-content').innerHTML+='<p class="repo-message">'+esc(tg.error)+'</p>';
  if(tg.proxy_enabled)$('#tg-content').innerHTML+='<span class="badge">'+t('viaProxy')+'</span>';
  $('#bot-link').hidden=!tg.bot_username;
  $('#bot-link').href=tg.bot_username?'https://t.me/'+encodeURIComponent(tg.bot_username)+'?start=gitwatch':'#';
  $('#tg-test').hidden=!tg.connected;
  $('#tg-buttons').hidden=!tg.bot_username&&!tg.connected;
  $('#updated').textContent=t('updated',{time:new Date(state.now*1000).toLocaleTimeString(i18n.locale)});
  const rate=state.github;
  const info=rate.remaining>=0?t('rate',{remaining:rate.remaining,limit:rate.limit,time:new Date(rate.reset*1000).toLocaleTimeString(i18n.locale)}):'';
  $('#rate-info').textContent=info;
  $('#rate-panel').hidden=!info;
  $('#api-usage span').textContent='GitHub API'+(info?' · '+rate.remaining+' / '+rate.limit:'');
  $('#api-usage').title=info||t('githubAccess');
  const limited=rate.retry_at>state.now;
  $('#global-error').hidden=!limited;
  $('#rate-settings').hidden=!limited;
  if(limited){
    const anonymous=!state.settings.github_configured&&rate.limit===60&&rate.remaining===0;
    const message=t(anonymous?'anonymousRatePause':'ratePause',{time:new Date(Math.ceil(rate.retry_at)*1000).toLocaleTimeString(i18n.locale)});
    if($('#global-message').textContent!==message)$('#global-message').textContent=message;
  }
}
async function refresh(){
  if(refreshBusy){refreshQueued=true;return;}
  refreshBusy=true;const requestedLanguage=i18n.language;
  try{
    const next=await api('/api/state');
    if(requestedLanguage===i18n.language){state=next;render();}else{refreshQueued=true;}
  }catch(error){
    if(requestedLanguage===i18n.language){
      $('#global-message').textContent=t('refreshError',{message:error.message});$('#rate-settings').hidden=true;$('#global-error').hidden=false;
      $('#service-status').textContent=t('offline');$('#service-light').className='dot bad';
    }else{refreshQueued=true;}
  }finally{
    refreshBusy=false;if(refreshQueued){refreshQueued=false;refresh();}
  }
}
function repoUrl(){return $('#repo-form').elements.url.value.trim();}
function namePlaceholder(){
  const parsed=GitWatchBranchLoader.parse(repoUrl());
  const info=parsed&&state?.hosts[parsed.host];
  const fields=$('#repo-form').elements;
  fields.display_name.placeholder=parsed?.project||t('namePlaceholder');
  const hint=$('#private-hint > span');
  if(!info)hint.textContent=t('privateRepoHelp');
  else if(info.tags)hint.textContent=t('hostTags',{host:info.label,note:t(info.kind+'Note')});
  else hint.textContent=t(info.kind==='github'?'gitHubReady':'hostReady',{host:info.label});
  fields.tracking.querySelector('[value=releases]').textContent=t(info?.tags?'tagsOnly':'releasesOnly');
  fields.tracking.querySelector('[value=both]').textContent=t(info?.tags?'tagsBoth':'both');
  $('#prerelease-field span').textContent=t(info?.tags?'includePreviewTags':'includePrereleases');
}
function savedBranch(){
  return editingRepo?.mode==='branch'&&editingRepo.url===repoUrl()?editingRepo.branch:'';
}
function branchSelected(data){
  const selected=$('#repo-form').elements.branch.value;
  return !!selected&&(data.loaded||selected===savedBranch());
}
function branchAvailability(data){
  const form=$('#repo-form'),tracking=form.elements.tracking.value;
  const specific=tracking!=='releases'&&form.elements.mode.value==='branch';
  $('#mode-field').hidden=tracking==='releases';
  $('#prerelease-field').hidden=tracking==='commits';
  $('#branch-field').hidden=!specific;form.elements.branch.required=specific;
  $('#save-repo').disabled=repoSaving||(specific&&!branchSelected(data));
  $('#refresh-branches').disabled=repoSaving||data.loading||!GitWatchBranchLoader.projectName(repoUrl());
}
function renderBranchChoices(data){
  const form=$('#repo-form'),select=form.elements.branch,status=$('#branch-status');
  const savedMissing=data.loaded&&editingRepo?.mode==='branch'&&editingRepo.url===data.url&&branchWanted===editingRepo.branch&&!data.branches.includes(branchWanted);
  let placeholder=data.loading?t('branchesLoading'):data.error?t('branchLoadError'):data.loaded?t(data.branches.length?'chooseBranch':'branchesEmpty'):t('enterRepoFirst');
  select.innerHTML=`<option value="">${placeholder}</option>`+data.branches.map(branch=>`<option value="${esc(branch)}">${esc(branch)}${branch===data.defaultBranch?t('branchDefaultSuffix'):''}</option>`).join('');
  if(savedMissing)select.innerHTML+=`<option value="${esc(branchWanted)}">${esc(branchWanted)}${t('branchMissingSuffix')}</option>`;
  if(!data.loaded&&savedBranch()){
    select.add(new Option(savedBranch(), savedBranch(), false, true));
  }
  if(data.loaded){
    select.value=data.branches.includes(branchWanted)||savedMissing?branchWanted:data.branches.includes(data.defaultBranch)?data.defaultBranch:data.branches[0]||'';
    branchWanted=select.value;
  }
  select.disabled=repoSaving||data.loading||!data.loaded||(!data.branches.length&&!savedMissing);
  select.setAttribute('aria-busy',String(data.loading));
  status.className=data.error?'form-error':'field-help';
  status.textContent=data.loading?t('branchesFetching'):data.error?data.error:savedMissing?t('branchMissing'):data.loaded?(data.branches.length?t('branchesFound',{count:data.branches.length})+(data.defaultBranch?t('defaultBranchName',{name:data.defaultBranch}):''):t('branchesEmptyHelp')):t('branchesPaste');
  branchAvailability(data);
}
const branchLoader=new GitWatchBranchLoader(url=>api('/api/repos/branches','POST',{url}),renderBranchChoices,{invalid:()=>t('branchReadError'),failed:()=>t('branchLoadError')});
function requestBranches(force=false){
  clearTimeout(branchTimer);const url=repoUrl();
  const fields=$('#repo-form').elements;
  if(fields.tracking.value==='releases'||fields.mode.value!=='branch')return;
  if(!GitWatchBranchLoader.projectName(url))return;
  if(!force&&branchLoader.state.url===url&&(branchLoader.state.loading||branchLoader.state.loaded))return;
  branchLoader.load(url);
}
function openRepo(repo=null){
  const form=$('#repo-form');form.reset();editingRepo=repo?{...repo}:null;errorIn(form,null);
  $('#repo-dialog-title').textContent=repo?t('repoEdit'):t('repoAdd');
  form.elements.url.disabled=!!repo;form.elements.url.value=repo?.url||'';form.elements.mode.value=repo?.mode||'all';branchWanted=repo?.branch||'';form.elements.interval_minutes.value=repo?.interval_minutes||5;
  form.elements.tracking.value=repo?.tracking||'releases';
  draftLabels=[...(repo?.labels||[])];
  labelError();renderDraft();
  form.elements.display_name.value=repo?.display_name||'';
  $('#private-hint').hidden=!!repo;
  $('#host-guide').open=false;
  form.elements.include_prereleases.checked=!!repo?.include_prereleases;
  namePlaceholder();branchLoader.reset(repoUrl());$('#repo-dialog').showModal();
  (repo?form.elements.display_name:form.elements.url).focus({preventScroll:true});
  requestBranches();
}
function section(tab){
  for(const button of document.querySelectorAll('[data-section]')){
    const current=button.dataset.section===tab;
    button.setAttribute('aria-pressed',String(current));
    document.getElementById(button.getAttribute('aria-controls')).hidden=!current;
  }
}
for(const button of document.querySelectorAll('[data-section]'))button.addEventListener('click',()=>section(button.dataset.section));
function openSettings(tab='telegram'){
  section(tab);
  if(!state){toast(t('waitConnection'),true);return;}
  settingsRevision=state.settings.revision;const tg=state.settings.telegram;$('#telegram-form').reset();$('#github-form').reset();errorIn($('#telegram-form'),null);errorIn($('#github-form'),null);
  $('#telegram-form').elements.username.value=tg.username?'@'+tg.username:'';
  $('#tg-token-note').textContent=tg.configured?t('tokenSaved'):t('tokenServer');
  $('#gh-token-note').textContent=state.settings.github_configured?t('githubTokenSavedNote'):t('githubWithoutToken');
  $('#tg-disconnect').hidden=!tg.configured;$('#gh-remove').hidden=!state.settings.github_configured;$('#settings-dialog').showModal();
}
document.addEventListener('click',async event=>{
  const close=event.target.closest('[data-close]');if(close){document.getElementById(close.dataset.close).close();return;}
  const button=event.target.closest('[data-action]');if(!button||button.disabled)return;
  const action=button.dataset.action;const repo=state?.repos.find(r=>r.id===Number(button.dataset.id));
  if(action==='more'){toggleMenu(button);return;}
  if(action==='expand'){expandEvent(button);return;}
  if(action==='reset'){
    const activity=currentPage()==='activity';
    const search=$(activity?'#event-search':'#repo-search');
    pageLabels[currentPage()].selected.clear();
    if(activity)$('#event-filter').value='all';
    search.value='';filterPage();search.focus();return;
  }
  if(action==='telegram'||action==='github'){openSettings(action);return;}
  if(activeMenu)closeMenu(true);
  if(action==='add'){openRepo();return;}if(action==='settings'){openSettings();return;}if(action==='edit'&&repo){openRepo(repo);return;}
  if(action==='delete'&&repo){deleteId=repo.id;$('#confirm-text').textContent=t('confirmRemoveBody',{name:canonical(repo)});errorIn($('#confirm-form'),null);$('#confirm-dialog').showModal();return;}
  const started=performance.now();
  if(action==='installed'&&repo){
    if(button.getAttribute('aria-busy')==='true')return;
    button.setAttribute('aria-busy','true');
    const installed=button.getAttribute('aria-pressed')!=='true';
    try{
      await api('/api/repos/'+repo.id+'/installed','PUT',{release_key:button.dataset.key,installed});
      toast(t(installed?'markedVersion':'unmarkedVersion',{name:titleOf(repo),tag:repo.latest_tag}));
    }catch(error){toast(error.message,true);}
    finally{await refresh();button.removeAttribute('aria-busy');}
    return;
  }
  button.disabled=true;
  button.classList.add('busy');
  try{
    if(action==='check-all'||action==='check'){await api(action==='check'?`/api/repos/${repo.id}/check`:'/api/check','POST');toast(t('checkRequested'));}
    if(action==='toggle'){await api(`/api/repos/${repo.id}`,'PATCH',{enabled:!repo.enabled,revision:repo.revision});toast(repo.enabled?t('monitoringPaused'):t('monitoringResumed'));}
    if(action==='test'){await api('/api/telegram/test','POST');toast(t('testSent'));}
    if(action==='disconnect'){await api('/api/telegram/disconnect','POST');$('#settings-dialog').close();toast(t('telegramDisconnected'));}
    if(action==='remove-github'){await api('/api/github','PUT',{token:'',revision:settingsRevision});$('#settings-dialog').close();toast(t('githubTokenRemoved'));}
    await refresh();
  }catch(error){toast(error.message,true);}finally{
    if(action==='check-all'||action==='check')await new Promise(done=>setTimeout(done,Math.max(0,600-performance.now()+started)));
    button.disabled=action==='check-all'&&!state?.stats.active;button.classList.remove('busy');
  }
});
$('#repo-form [name=mode]').addEventListener('change',()=>{branchAvailability(branchLoader.state);requestBranches();});
$('#repo-form [name=tracking]').addEventListener('change',()=>{branchAvailability(branchLoader.state);requestBranches();});
$('#repo-form [name=url]').addEventListener('input',()=>{namePlaceholder();clearTimeout(branchTimer);branchWanted='';branchLoader.reset(repoUrl());branchTimer=setTimeout(requestBranches,650);});
$('#repo-form [name=url]').addEventListener('change',()=>requestBranches());
$('#repo-form [name=branch]').addEventListener('change',event=>{branchWanted=event.target.value;branchAvailability(branchLoader.state);});
$('#refresh-branches').addEventListener('click',()=>requestBranches(true));
$('#repo-dialog').addEventListener('close',()=>{clearTimeout(branchTimer);branchLoader.reset();});
$('#repo-form').addEventListener('submit',async event=>{
  event.preventDefault();
  const form=event.currentTarget,fields=form.elements;
  if(repoSaving||!acceptLabels())return;
  repoSaving=true;
  await submit(form,async()=>{
    const tracking=fields.tracking.value;
    const data={tracking,labels:draftLabels,display_name:fields.display_name.value.trim(),include_prereleases:tracking!=='commits'&&fields.include_prereleases.checked,
      interval_minutes:Number(fields.interval_minutes.value)};
    if(tracking!=='releases'){
      data.mode=fields.mode.value;
      data.branch=fields.branch.value;
      if(data.mode==='branch'&&!branchSelected(branchLoader.state)){
        throw new Error(t('waitBranches'));
      }
    }
    if(editingRepo){
      data.revision=editingRepo.revision;
      await api('/api/repos/'+editingRepo.id,'PATCH',data);
    }else{
      data.url=fields.url.value;
      await api('/api/repos','POST',data);
    }
    $('#repo-dialog').close();
    toast(editingRepo?t('settingsSaved'):t('repoAdded'));
  });
  repoSaving=false;
  branchAvailability(branchLoader.state);
});
$('#telegram-form').addEventListener('submit',event=>{event.preventDefault();const form=event.currentTarget;submit(form,async()=>{await api('/api/telegram','PUT',{token:form.elements.token.value.trim(),username:form.elements.username.value.trim(),revision:settingsRevision});form.elements.token.value='';$('#settings-dialog').close();toast(t('telegramSaved'));});});
$('#github-form').addEventListener('submit',event=>{event.preventDefault();const form=event.currentTarget;submit(form,async()=>{if(!form.elements.token.value.trim())throw new Error(t('enterGithubToken'));await api('/api/github','PUT',{token:form.elements.token.value.trim(),revision:settingsRevision});form.elements.token.value='';$('#settings-dialog').close();toast(t('githubTokenSaved'));});});
$('#confirm-form').addEventListener('submit',event=>{event.preventDefault();submit(event.currentTarget,async()=>{await api(`/api/repos/${deleteId}`,'DELETE');$('#confirm-dialog').close();toast(t('repoRemoved'));});});
for(const dialog of document.querySelectorAll('dialog'))dialog.addEventListener('close',()=>{if(dialog.contains($('#toast'))){$('#toast').hidden=true;document.body.append($('#toast'));}for(const input of dialog.querySelectorAll('input[type=password]'))input.value='';});
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
function settingsNotes(){
  if(!state)return;
  $('#tg-token-note').textContent=t(state.settings.telegram.configured?'tokenSaved':'tokenServer');
  $('#gh-token-note').textContent=t(state.settings.github_configured?'githubTokenSavedNote':'githubWithoutToken');
}
function translatePage(){
  document.documentElement.lang=i18n.language;document.title=t('title');i18n.apply(document);
  $('#language-select').value=i18n.language;
  if($('#repo-dialog').open)renderDraft();
  switchPage();document.dispatchEvent(new Event('languagechange'));
  $('#repo-dialog-title').textContent=t(editingRepo?'repoEdit':'repoAdd');
  const deleting=state?.repos.find(repo=>repo.id===deleteId);
  if(deleting)$('#confirm-text').textContent=t('confirmRemoveBody',{name:canonical(deleting)});
  for(const input of document.querySelectorAll('input,select'))input.setCustomValidity('');
  $('#toast').hidden=true;settingsNotes();if(state)render();namePlaceholder();renderBranchChoices(branchLoader.state);
}
function changeLanguage(language){
  if(!i18n.setLanguage(language))return;
  translatePage();
  if($('#repo-dialog').open&&(branchLoader.state.loading||branchLoader.state.error))requestBranches(true);
  refresh();
}
$('#language-select').addEventListener('change',event=>changeLanguage(event.target.value));
window.addEventListener('storage',event=>{if(event.key===GitWatchI18n.storageKey&&event.newValue!==i18n.language)changeLanguage(event.newValue);});
document.addEventListener('invalid',event=>event.target.setCustomValidity(t(event.target.name==='interval_minutes'?'invalidInterval':'required')),true);
document.addEventListener('reset',event=>{for(const field of event.target.elements)field.setCustomValidity?.('');});
for(const name of ['input','change'])document.addEventListener(name,event=>event.target.setCustomValidity?.(''));
translatePage();setInterval(()=>{if(!document.hidden)refresh();},5000);refresh();

// Progressive enhancement: the visible forms remain the primary interface.
const modelContext=document.modelContext;
if(modelContext?.registerTool){
  const lifetime=new AbortController();window.addEventListener('pagehide',()=>lifetime.abort(),{once:true});
  const tools=[
    {name:'read_repository_monitor',title:'Read repository monitor',description:'Read current repositories, polling state and recent changes across all supported Git hosts. Never returns tokens.',inputSchema:{type:'object',properties:{},additionalProperties:false},annotations:{readOnlyHint:true,untrustedContentHint:true},execute:async()=>{await refresh();if(!state)throw new Error('Monitor unavailable');return {repos:state.repos,stats:state.stats};}},
    {name:'start_repository_setup',title:'Open repository setup',description:'Open the repository setup form. Does not create a repository monitor until the user saves the form.',inputSchema:{type:'object',properties:{},additionalProperties:false},annotations:{readOnlyHint:false},execute:async input=>{if(!input||typeof input!=='object'||Object.keys(input).length)throw new Error('Expected an empty object');openRepo();return {form:'open'};}}
  ];
  for(const tool of tools){try{Promise.resolve(modelContext.registerTool(tool,{signal:lifetime.signal})).catch(()=>{});}catch{}}
}
