// Only a local, credential-free SDK handshake. No agents or workspaces are created.
import { resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';
import { probeLocalPaseo } from '../orca/worker/paseo-native.mjs';

export async function probeDuringStartup(endpoint, {probe=probeLocalPaseo, wait=delay}={}) {
  let report;
  let attempts=0;
  for (const lag of [0,1000,2000]) {
    if (lag) await wait(lag);
    attempts++;
    report=await probe({endpoint});
    // Retry only the read-only transport check, not malformed endpoints,
    // dependency failures, uncertain cleanup, provider or state operations.
    if (report.transport!=='connection_unavailable') break;
  }
  return {...report,attempts};
}

async function cli() {
  const args=process.argv.slice(2);
  const startup=args.length===2 && args[0]==='--wait-startup';
  if (!startup && (args.length !== 1 || args[0].startsWith('--'))) {
    console.error('Usage: node scripts/probe_paseo.mjs [--wait-startup] ws://127.0.0.1:PORT/ws');
    process.exitCode=2;
    return;
  }
  const timer=setTimeout(()=>{
    console.log(JSON.stringify({transport:'deadline_unconfirmed',providerAuth:'not_tested',nativeTurn:'not_tested'}));
    process.exit(1);
  },22000);
  try {
    const result=startup ? await probeDuringStartup(args[1]) : await probeLocalPaseo({endpoint:args[0]});
    console.log(JSON.stringify(result));
    process.exitCode=result.transport==='daemon_connected'?0:1;
  } finally { clearTimeout(timer); }
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href===import.meta.url) await cli();
