/** Read-only Orca mapping for trusted Runbox paths; not runtime or launch authority. */
import {realpath, stat} from 'node:fs/promises';
import {isAbsolute, relative} from 'node:path';

const opaque = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}(?![\s\S])/u.test(value);
const localPath = value => typeof value === 'string' && value.length <= 4096 &&
  !/^[\\/]{2}|[\u0000-\u001f\u007f]/u.test(value) && isAbsolute(value) &&
  (process.platform !== 'win32' || /^[a-z]:[\\/]/iu.test(value));
const equalPath = (left,right) => localPath(left) && localPath(right) && relative(left,right) === '';

async function canonical(path) {
  if (!localPath(path)) return null;
  const resolved = await realpath(path);
  return equalPath(path,resolved) && (await stat(resolved)).isDirectory() ? resolved : null;
}

function unique(list, kind, path) {
  if (list?.truncated !== false || !Array.isArray(list[kind]) || list[kind].length > 4096) return null;
  const rows = list[kind];
  const matching = rows.filter(row => row?.hostId === 'local' && equalPath(row.path,path));
  const row = matching[0];
  return matching.length === 1 && opaque(row.id) &&
    rows.filter(other => other?.id === row.id).length === 1 ? row : null;
}

/**
 * Inputs are independent canonical paths from the selected Runbox, not
 * searchable labels or renderer input. Never inspect paths from Orca rows.
 */
export async function resolveLocalLeadWorkspace(orca,{repo,worktree} = {}) {
  try {
    if (orca?.api?.major !== 1 || !Number.isSafeInteger(orca.api.minor) || orca.api.minor < 10 ||
        !['project.list','workspace.list'].every(method => orca.host.has(method))) return null;
    const [root,checkout] = await Promise.all([canonical(repo),canonical(worktree)]);
    if (!root || !checkout || equalPath(root,checkout)) return null;
    const project = unique(await orca.host.call('project.list',{}),'projects',root);
    if (project?.kind !== 'git') return null;
    const projectId = project.id;
    const workspace = unique(await orca.host.call('workspace.list',{}),'workspaces',checkout);
    if (workspace?.kind !== 'worktree' || workspace.projectId !== projectId) return null;
    const workspaceId = workspace.id;
    if (!await canonical(root) || !await canonical(checkout)) return null;
    return {projectId,workspaceId};
  } catch {
    return null;
  }
}
