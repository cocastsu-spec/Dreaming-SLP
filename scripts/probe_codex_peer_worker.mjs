// Test-only composition; this does not register an observer in the packaged plugin.
import { createInterface } from 'node:readline';
import { register } from '../orca/worker/main.mjs';

const [, , python, data, mode] = process.argv;
const lines = createInterface({input:process.stdin, crlfDelay:Infinity});
const frames = lines[Symbol.asyncIterator]();
const receive = async () => {
  const frame = await frames.next();
  if (frame.done || frame.value.length > 4096) throw new Error('FIXTURE_PROTOCOL');
  return JSON.parse(frame.value);
};
const send = value => process.stdout.write(JSON.stringify(value)+'\n');
try {
  const scope = await receive();
  const handlers = new Map();
  register({
    panels:{handle:(name, handler)=>handlers.set(name,handler)},
    storage:{get:key=>key==='portable.runs.v1' ? [scope.run] : null},
  }, {python,data,source:process.cwd()}, {
    async readPeerObservation(request,{signal}) {
      if (signal.aborted || !Object.isFrozen(request)) return null;
      send({request});
      return (await receive()).observation;
    },
  });
  const reply = await handlers.get(mode==='stop' ? 'dreaming.stopPeer' :
    mode==='goal' ? 'dreaming.goalStatus' : 'dreaming.peerActivity')(scope,
    {panel:{surface:'panel',contributionId:'slp-control'}});
  send({reply});
} catch {
  process.exitCode = 2;
} finally {
  lines.close();
  process.stdin.destroy();
}
