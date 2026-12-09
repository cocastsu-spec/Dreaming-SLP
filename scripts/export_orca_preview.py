"""Archive only an allowlisted, verified Orca staging folder. Do not install it."""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from .verify_worker_install import StageVerificationError, _is_redirect, _manifest, _snapshot


def export(stage, output):
    stage, output = Path(stage), Path(output)
    if (not stage.is_absolute() or stage.resolve(strict=True) != stage
            or not output.is_absolute() or output.suffix.lower() != ".zip"
            or output.parent.resolve(strict=True) != output.parent
            or _is_redirect(output.parent.lstat()) or not output.parent.is_dir()
            or output.is_relative_to(stage)):
        raise ValueError("PREVIEW_PATH_UNCONFIRMED")
    files, stage_sha = _snapshot(stage)
    _manifest(files["orca-plugin.json"])
    with TemporaryDirectory(prefix="dslp-preview-",dir=output.parent) as temp:
        staged = Path(temp)/"preview.zip"
        with ZipFile(staged,"w",compression=ZIP_STORED,allowZip64=False) as archive:
            for name, data in sorted(files.items()):
                item = ZipInfo(name,date_time=(1980,1,1,0,0,0))
                item.create_system = 3
                item.external_attr = (stat.S_IFREG | 0o644) << 16
                archive.writestr(item,data)
        with staged.open("rb") as stream:
            digest = file_digest(stream,"sha256").hexdigest()
        # Publish complete bytes once, without overwriting an existing bundle.
        # A local filesystem without hard-link support fails closed.
        os.link(staged,output)
    return {"classification":"STAGED_PREVIEW_ONLY","files":len(files),
            "stageSha256":stage_sha,"zipSha256":digest,"installedAcceptance":"NOT_RUN"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    opts = parser.parse_args()
    try:
        result = export(opts.stage,opts.output)
    except FileExistsError:
        result = {"error":"PREVIEW_OUTPUT_ALREADY_EXISTS"}
    except (ValueError,OSError,RuntimeError,StageVerificationError):
        result = {"error":"PREVIEW_EXPORT_UNCONFIRMED"}
    print(json.dumps(result,sort_keys=True))
    return 2 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
