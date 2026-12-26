const {test}=require('node:test');
const assert=require('node:assert/strict');
const BranchLoader=require('../gitwatch/static/branch-loader.js');

test('repository name hints and branch lookup accept both hosts and release links',()=>{
  for(const url of [
    'owner/project', 'github.com/owner/project.git', 'https://github.com/owner/project/releases',
    'https://git.gtahub.st/owner/project', 'git.gtahub.st/team_name/project.git',
    ' https://git.gtahub.st/team.name/project/releases/ ',
  ])assert.equal(BranchLoader.projectName(url),'project',url);
  assert.equal(BranchLoader.projectName('owner/releases'),'releases');
  const project='a'.repeat(100);
  assert.equal(BranchLoader.projectName('git.gtahub.st/'+'a'.repeat(40)+'/'+project+'.git'),project);
});

test('incomplete and unsupported URLs do not trigger automatic branch lookup',()=>{
  for(const url of [
    'git.gtahub.st/owner', 'owner_name/project', 'github.com/team.name/project',
    'https://git.gtahub.st.evil.test/owner/project', 'http://git.gtahub.st/owner/project',
    'git.gtahub.st/owner/project?x=1', 'git.gtahub.st/owner/project#readme',
    'git.gtahub.st/owner/project/releases/tag/v1', 'git.gtahub.st/owner/project/tree/main',
    'git.gtahub.st/../project', 'owner/..', 'owner/.git', 'owner/project//', 'owner/'+'a'.repeat(101),
    'a'.repeat(40)+'/project', 'git.gtahub.st/'+'a'.repeat(41)+'/project',
  ])assert.equal(BranchLoader.projectName(url),'',url);
});

test('late responses cannot replace choices for a new repository',async()=>{
  const pending=new Map();
  const loader=new BranchLoader(url=>new Promise(resolve=>pending.set(url,resolve)),()=>{});
  const first=loader.load('owner/first');
  const second=loader.load('git.gtahub.st/owner/first');
  pending.get('git.gtahub.st/owner/first')({branches:['release'],default_branch:'release'});
  await second;
  pending.get('owner/first')({branches:['main'],default_branch:'main'});
  await first;
  assert.equal(loader.state.url,'git.gtahub.st/owner/first');
  assert.deepEqual(loader.state.branches,['release']);
});

test('closing or changing the form immediately invalidates an unfinished request',async()=>{
  let resolve;
  const loader=new BranchLoader(()=>new Promise(r=>resolve=r),()=>{});
  const request=loader.load('owner/first');
  loader.reset('owner/new');
  resolve({branches:['main'],default_branch:'main'});
  await request;
  assert.equal(loader.state.url,'owner/new');
  assert.equal(loader.state.loaded,false);
  assert.deepEqual(loader.state.branches,[]);
});

test('errors clear old choices and retry can recover, including empty repositories',async()=>{
  let failure=false,branches=['main'];
  const loader=new BranchLoader(async()=>{if(failure)throw new Error('GitHub unavailable');return {branches,default_branch:'main'};},()=>{});
  await loader.load('owner/project');
  failure=true;
  await loader.load('owner/project');
  assert.equal(loader.state.error,'GitHub unavailable');
  assert.equal(loader.state.loaded,false);
  assert.deepEqual(loader.state.branches,[]);
  failure=false;branches=[];
  await loader.load('owner/project');
  assert.equal(loader.state.loaded,true);
  assert.equal(loader.state.error,'');
  assert.deepEqual(loader.state.branches,[]);
});

test('host registry handles nested GitLab groups and site-specific links',()=>{
  class Loader extends BranchLoader {
    static hosts={...BranchLoader.hosts,'gitlab.com':{kind:'gitlab'},'gitflic.ru':{kind:'gitflic'},
      'bitbucket.org':{kind:'bitbucket'},'git.sr.ht':{kind:'sourcehut'},'codeberg.org':{kind:'forgejo'}};
  }
  for(const [host,path] of [['gitlab.com','a/b/project/-/releases'],['gitflic.ru','project/team/project/release'],
    ['bitbucket.org','team/project/src'],['git.sr.ht','~name/project/refs'],['codeberg.org','team/project.git']]){
    assert.deepEqual(Loader.parse('https://'+host+'/'+path),{host,project:'project'});
  }
  for(const url of ['https://gitlab.com.evil.test/a/b','gitlab.com/a/b/-/tree/main','gitflic.ru/name/project',
    'https://git.sr.ht/name/project','gitlab.com/a/../b','https://constructor/a/b','codeberg.org/a/b/c']){
    assert.equal(Loader.parse(url),null,url);
  }
});
