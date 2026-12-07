"""Recover an exact private Dreaming-SLP Git bundle into a fresh local checkout."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

_BRANCH = "dots/cross-platform"
_REF = "refs/heads/" + _BRANCH
_COMMIT = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")
_SHA256 = re.compile(r"[a-f0-9]{64}")


class RecoveryRejected(ValueError):
    pass


def recover(bundle, destination, candidate, bundle_sha256, git):
    if not (_COMMIT.fullmatch(candidate) and _SHA256.fullmatch(bundle_sha256)):
        raise RecoveryRejected("INVALID_PINS")
    bundle, destination, git = map(Path,(bundle,destination,git))
    if os.name == "nt" and any(not re.fullmatch(r"[A-Za-z]:",p.drive) for p in (bundle,destination,git)):
        raise RecoveryRejected("INVALID_LOCAL_PATH")
    if not (bundle.is_absolute() and bundle.is_file() and bundle.resolve() == bundle and
            destination.is_absolute() and destination.parent.is_dir() and
            destination.parent.resolve() == destination.parent and git.is_absolute() and git.is_file()):
        raise RecoveryRejected("INVALID_LOCAL_PATH")
    if os.path.lexists(destination):
        raise RecoveryRejected("DESTINATION_EXISTS")
    with TemporaryDirectory(prefix=".dslp-recovery-",dir=destination.parent) as scratch:
        temp = Path(scratch)
        copy = temp/"verified.bundle"
        digest = hashlib.sha256()
        # Git reads only the private copy whose bytes matched the detached hash.
        with bundle.open("rb") as src, copy.open("xb") as dst:
            total = 0
            while block := src.read(1024*1024):
                total += len(block)
                if total > 128*1024*1024:
                    raise RecoveryRejected("BUNDLE_LIMIT")
                digest.update(block)
                dst.write(block)
        if not hmac.compare_digest(digest.hexdigest(),bundle_sha256):
            raise RecoveryRejected("BUNDLE_DIGEST_MISMATCH")
        global_config, templates = temp/"empty-config",temp/"templates"
        global_config.touch()
        templates.mkdir()
        env = {k:v for k,v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=str(global_config),GIT_CONFIG_NOSYSTEM="1",
                   GIT_TERMINAL_PROMPT="0",GIT_ALLOW_PROTOCOL="file",GIT_LFS_SKIP_SMUDGE="1")

        def call(cwd, *args):
            try:
                return subprocess.run([str(git),"--no-replace-objects","-C",str(cwd),*args],
                    capture_output=True,stdin=subprocess.DEVNULL,env=env,timeout=90,check=True).stdout
            except (OSError,subprocess.SubprocessError):
                raise RecoveryRejected("GIT_RECOVERY_FAILED") from None

        mode = "sha1" if len(candidate)==40 else "sha256"
        wanted = (candidate+" "+_REF).encode("ascii")
        if call(temp,"bundle","list-heads",str(copy)).strip() != wanted:
            raise RecoveryRejected("BUNDLE_REF_MISMATCH")
        # mkdir is the no-overwrite claim; an interruption leaves a local
        # incomplete directory for inspection rather than deleting user files.
        try:
            destination.mkdir()
        except FileExistsError:
            raise RecoveryRejected("DESTINATION_EXISTS") from None
        call(destination,"init","--quiet","--initial-branch="+_BRANCH,
             "--object-format="+mode,"--template="+str(templates))
        call(destination,"bundle","verify",str(copy))
        call(destination,"fetch","--quiet","--no-tags","--no-recurse-submodules",
             str(copy),_REF+":refs/dslp-recovery/candidate")
        if call(destination,"rev-parse","--verify","refs/dslp-recovery/candidate^{commit}").strip() != candidate.encode("ascii"):
            raise RecoveryRejected("CHECKOUT_SHA_MISMATCH")
        call(destination,"switch","--quiet","--no-guess","-C",_BRANCH,candidate)
        call(destination,"update-ref","-d","refs/dslp-recovery/candidate")
        if (call(destination,"symbolic-ref","HEAD").strip()!=_REF.encode("ascii") or
            call(destination,"rev-parse","--verify","HEAD^{commit}").strip()!=candidate.encode("ascii") or
            call(destination,"status","--porcelain=v1","--untracked-files=all") or call(destination,"remote")):
            raise RecoveryRejected("CHECKOUT_UNVERIFIED")
    return {"status":"RECOVERED_LOCAL_ONLY","candidate":candidate,"branch":_BRANCH,"remoteConfigured":False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle",required=True,type=Path)
    parser.add_argument("--destination",required=True,type=Path)
    parser.add_argument("--candidate",required=True)
    parser.add_argument("--bundle-sha256",required=True)
    parser.add_argument("--git",type=Path)
    args = parser.parse_args()
    try:
        git = args.git or (Path(found).resolve() if (found := shutil.which("git")) else None)
        if git is None:
            raise RecoveryRejected("GIT_UNAVAILABLE")
        print(json.dumps(recover(args.bundle,args.destination,args.candidate,args.bundle_sha256,git)))
    except RecoveryRejected as error:
        print(json.dumps({"status":"FAIL","reason":str(error)}))
        return 2
    except (OSError,RuntimeError):
        print(json.dumps({"status":"FAIL","reason":"RECOVERY_IO_FAILED"}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
