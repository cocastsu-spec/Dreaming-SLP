// Only a local, credential-free SDK handshake. No agents or workspaces are created.
import { probeLocalPaseo } from '../orca/worker/paseo-native.mjs';

if (process.argv.length !== 3) {
  console.error('Usage: node scripts/probe_paseo.mjs ws://127.0.0.1:PORT/ws');
  process.exitCode = 2;
} else {
  const result = await probeLocalPaseo({endpoint:process.argv[2]});
  console.log(JSON.stringify(result));
  process.exitCode = result.transport === 'daemon_connected' ? 0 : 1;
}
