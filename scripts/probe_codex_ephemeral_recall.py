"""Exercise simulated private recall on one live, disposable Codex stdio thread."""
import argparse
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
from secrets import token_hex
import stat
import subprocess
from tempfile import TemporaryDirectory
import time

from dreaming_slp.native_probe import MAX_MESSAGE, ProbeError, Rpc, _ephemeral_identity, _pinned_binary
from .probe_codex_cold_fixture import FIXTURE_INPUTS, FixtureBlocked, configure, loopback, session


class ProbeRpc(Rpc):
    """Observe exact completion notifications without writing the stream to disk."""

    def __init__(self, process, timeout):
        self.turn_events = Queue(maxsize=32)
        super().__init__(process,timeout)

    def _read(self):
        while True:
            raw = self.process.stdout.readline(MAX_MESSAGE+1)
            bounded = raw if raw and len(raw)<=MAX_MESSAGE else None
            try:
                if bounded is not None:
                    message = json.loads(bounded)
                    if type(message) is dict and "id" not in message and message.get("method") in (
                            "item/completed","turn/completed"):
                        self.turn_events.put_nowait(message)
                        continue
                self.messages.put_nowait(bounded)
            except (Full,ValueError,RecursionError):
                self.overflow.set()
                return
            if bounded is None:
                return

    def complete(self, thread_id, turn_id, expected):
        deadline = time.monotonic()+10
        outputs = []
        while time.monotonic()<deadline and not self.overflow.is_set():
            try:
                event = self.turn_events.get(timeout=max(0,deadline-time.monotonic()))
            except Empty:
                return False
            args = event.get("params")
            if type(args) is not dict or args.get("threadId")!=thread_id:
                return False
            if event["method"]=="item/completed":
                if args.get("turnId")!=turn_id:
                    return False
                item = args.get("item")
                if type(item) is dict and item.get("type")=="agentMessage":
                    outputs.append(item.get("text"))
                if len(outputs)>1:
                    return False
            else:
                turn = args.get("turn")
                return (type(turn) is dict and turn.get("id")==turn_id and turn.get("status")=="completed"
                        and outputs==[expected])
        return False


def matches_model_input(value, index, token):
    if type(value) is not list or index not in (0,1):
        return False
    rows = [row for row in value if type(row) is dict and row.get("role")=="user"]
    expected = FIXTURE_INPUTS[index]
    if index==0:
        expected += " Synthetic value: "+token
    current = [row for row in rows if expected in json.dumps(row,ensure_ascii=False)]
    if len(current)!=1 or current[0] is not rows[-1]:
        return False
    if json.dumps(value,ensure_ascii=False).count(token)!=1:
        return False
    # Turn two must see the token in its earlier context, not as new input or
    # from the first fake response. The fixture server never invents context.
    return index==0 or token not in json.dumps(current[0]) and any(
        (FIXTURE_INPUTS[0]+" Synthetic value: "+token) in json.dumps(row) for row in rows[:-1])


def clean_sinks(root, token):
    patterns = [token.encode(enc) for enc in ("utf-8","utf-16-le","utf-16-be")]
    seen, total = 0,0
    todo = [root]
    while todo:
        path = todo.pop()
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info,"st_file_attributes",0) & getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0x400)):
            return False
        seen += 1
        if seen>2000:
            return False
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(path) as listing:
                for row in listing:
                    todo.append(Path(row.path))
                    if len(todo)+seen>2000:
                        return False
        elif stat.S_ISREG(info.st_mode) and info.st_nlink==1:
            total += info.st_size
            if total>64*1024*1024:
                return False
            with path.open("rb") as handle:
                data = handle.read(info.st_size+1)
                if len(data)!=info.st_size or any(key in data for key in patterns):
                    return False
        else:
            return False
    return True


def start_turn(rpc, thread_id, text):
    response = rpc.request("turn/start",{"threadId":thread_id,"input":[
        {"type":"text","text":text,"text_elements":[]}]})
    result = response.get("result")
    row = result.get("turn") if type(result) is dict else None
    turn = row.get("id") if type(row) is dict else None
    if type(turn) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}",turn):
        raise FixtureBlocked("turn_identity")
    return turn


def cold_resume_without_history(rpc, thread_id):
    """Verify that the pinned provider refuses the old thread, not any failure."""
    reply = rpc.request("thread/resume",{"threadId":thread_id,"excludeTurns":True})
    if type(reply) is not dict or "result" in reply:
        return False
    error = reply.get("error")
    message = error.get("message") if type(error) is dict else None
    if type(message) is not str or len(message)>1024 or error.get("code") not in (-32600,-32602,-32603):
        return False
    return re.search(r"\bno rollout found for thread id "+re.escape(thread_id)+r"(?:$|[\s.)])",
                     message,re.IGNORECASE) is not None



def exercise(executable, signature, root, provider, report):
    env = configure(root,provider.server_address[1])
    workspace = root/"workspace"
    token = "slp-ephemeral-"+token_hex(18)
    first_reply = "Local fixture acknowledged."
    provider.fixture_input_check = lambda value: matches_model_input(value,provider.fixture_calls,token)
    provider.fixture_reply_text = lambda index: first_reply if index==0 else token
    report["stage"] = "ephemeral-readiness"
    with session(executable,signature,root,env,workspace=workspace,rpc_type=ProbeRpc) as rpc:
        result = rpc.request("thread/start",{
            "cwd":str(workspace),"ephemeral":True,"sandbox":"read-only","approvalPolicy":"never"})
        thread_id = _ephemeral_identity(result,workspace)
        if not thread_id or _ephemeral_identity(rpc.request("thread/read",{
                "threadId":thread_id,"includeTurns":False}),workspace)!=thread_id:
            return False
        # Consume exactly once after a fresh native thread read. This
        # disposable stdio path does not claim an Orca terminal cursor.
        report["stage"] = "first-delivery"
        initial = start_turn(rpc,thread_id,FIXTURE_INPUTS[0]+" Synthetic value: "+token)
        if not rpc.complete(thread_id,initial,first_reply):
            return False
        report["stage"] = "same-live-thread-recall"
        recalled = start_turn(rpc,thread_id,FIXTURE_INPUTS[1])
        if recalled==initial or not rpc.complete(thread_id,recalled,token):
            return False
    report["stage"] = "owned-sinks-after-exit"
    if provider.fixture_calls!=2 or provider.fixture_rejected or not clean_sinks(root,token):
        return False
    report["stage"] = "cold-resume-denial"
    # The first App Server is already shut down. Reopen only the disposable
    # profile. Never resend the marker, start a new thread or turn, or select
    # a persistent mode to make a private recovery test pass.
    with session(executable,signature,root,env,workspace=workspace) as cold:
        if not cold_resume_without_history(cold,thread_id):
            return False
    report["coldRecovery"] = "REFUSED_NO_ROLLOUT"
    report["stage"] = "owned-sinks-after-cold-denial"
    return provider.fixture_calls==2 and not provider.fixture_rejected and clean_sinks(root,token)


def inspect(executable, sha):
    report = {"classification":"CODEX_EPHEMERAL_RECALL_UNCONFIRMED","stage":"executable-pin",
              "model":"LOOPBACK_FIXTURE_ONLY","providerAuth":"NOT_TESTED","installedAcceptance":"NOT_RUN",
              "orcaTerminal":"NOT_RUN","coldRecovery":"NOT_RUN","inputSource":"AUTOMATED_SYNTHETIC"}
    path = Path(executable)
    if not path.is_absolute() or type(sha) is not str or not re.fullmatch(r"[a-f0-9]{64}",sha):
        return report
    pin, signature = _pinned_binary(path,sha)
    if pin!="matched":
        return report
    report["stage"] = "private-fixture"
    try:
        with TemporaryDirectory(prefix="dslp-ephemeral-recall-") as temp, loopback() as provider:
            if not exercise(path,signature,Path(temp).resolve(strict=True),provider,report):
                return report
    except (OSError,ValueError,FixtureBlocked,ProbeError,subprocess.SubprocessError):
        return report
    return {**report,"classification":"CODEX_EPHEMERAL_LIVE_RECALL_LOOPBACK_ONLY","stage":"verified",
            "sameNativeThread":True,"oneDelivery":True,"recallWithoutResend":True,"ownedFilesCanaryAbsent":True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("--sha256",required=True)
    args=parser.parse_args()
    report=inspect(args.executable,args.sha256)
    print(json.dumps(report,sort_keys=True))
    return 0 if report["classification"]=="CODEX_EPHEMERAL_LIVE_RECALL_LOOPBACK_ONLY" else 2


if __name__=="__main__":
    raise SystemExit(main())
