import assert from 'node:assert/strict';
import {mkdir,mkdtemp,realpath,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import test from 'node:test';
import {resolveLocalLeadWorkspace} from '../orca/worker/lead-workspace.mjs';

async function fixture(t) {
  const temp=await mkdtemp(join(tmpdir(),'Đối chiếu Orca '));
  t.after(()=>rm(temp,{recursive:true,force:true}));
  const root=await realpath(temp);
  const [repo,worktree,neighbor]=['repo','run A','run B'].map(path=>join(root,path));
  await Promise.all([repo,worktree,neighbor].map(path=>mkdir(path)));
  const project={path:repo,hostId:'local',kind:'git',id:'project'};
  const exact={path:worktree,hostId:'local',kind:'worktree',id:'workspace-a',projectId:project.id};
  const other={...exact,path:neighbor,id:'workspace-b'};
  const bind=(workspaces=[other,exact],projects=[project],truncated=false)=>{
    const calls=[];
    return {calls,api:{major:1,minor:10},host:{has:()=>true,async call(method,args) {
      calls.push([method,args]);
      if (method==='project.list') return {projects,truncated};
      if (method==='workspace.list') return {workspaces,truncated};
      throw Error('unexpected host call');
    }}};
  };
  return {paths:{repo,worktree},project,exact,other,bind};
}

test('maps only the independently registered local paths under the exact Git project',async t=>{
  const f=await fixture(t);
  const orca=f.bind([{...f.other,name:'same-title'}, {...f.exact,name:'same-title'}]);
  assert.deepEqual(await resolveLocalLeadWorkspace(orca,f.paths),{projectId:'project',workspaceId:'workspace-a'});
  assert.deepEqual(orca.calls,[['project.list',{}],['workspace.list',{}]]);
  assert.equal(await resolveLocalLeadWorkspace(orca,{...f.paths,worktree:f.paths.repo}),null);
});

test('rejects neighbor paths, duplicate IDs, wrong projects, truncated or remote rows',async t=>{
  const f=await fixture(t);
  for(const orca of [
    f.bind([f.other]),f.bind([{...f.exact,hostId:'ssh:other'}]),
    f.bind([f.exact,{...f.exact,id:'duplicate-path'}]),
    f.bind([f.exact,{...f.other,id:f.exact.id}]),
    f.bind([{...f.exact,projectId:'neighbor'}]),
    f.bind([f.exact],[f.project,{...f.project,id:'duplicate-project'}]),
    f.bind([f.exact],[f.project],true),
  ]) assert.equal(await resolveLocalLeadWorkspace(orca,f.paths),null);
  const missing=f.bind();
  assert.equal(await resolveLocalLeadWorkspace(missing,{...f.paths,worktree:f.paths.worktree+' unavailable'}),null);
  assert.equal(missing.calls.length,0);
});
