from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import probe_orca_folder_install as probe


class FolderInstallProbeTests(unittest.TestCase):
    def test_scoped_stale_check_then_exact_non_dev_install(self):
        for foreign, expected in ((False,probe.PASS),(True,"FOLDER_INSTALL_CHALLENGE_UNCONFIRMED")):
            with self.subTest(foreign=foreign), TemporaryDirectory() as folder:
                root=Path(folder).resolve()
                profile=root/"primary"/"profile"
                profile.mkdir(parents=True)
                requested=root/"folder-install-plugin"
                fingerprint="ap1-"+"a"*32
                calls=[]
                rows=[]
                grants={"execution":"trusted-worker","capabilities":[{"kind":cap} for cap in probe.CAPABILITIES]}
                content="e"*64
                installed={"pluginKey":probe.KEY,"version":"0.1.0","execution":"trusted-worker","isDev":False,
                           "bundled":False,"hasWorker":True,"needsReconsent":False,"status":"idle",
                           "capabilities":grants["capabilities"],"panels":[{"id":"slp-control"}],
                           "source":{"kind":"local-path","contentHash":content}}

                def rpc(_cli,_env,*args,local=True):
                    def ok(result):
                        return 0,{"ok":True,"result":result}
                    if args==("plugin","list"):
                        return ok({"plugins":list(rows)})
                    if args==("plugin","system","on"):
                        return ok({"enabled":True,"plugins":[]})
                    if args==("plugin","inspect",str(requested)) and not local:
                        return ok({"path":str(requested),"valid":True,"contentHash":content,
                                   "plugin":{"pluginKey":probe.KEY,"version":"0.1.0","needsApproval":True,"grants":grants}})
                    if args[:3]==("plugin","install",str(requested)):
                        calls.append(args[3:])
                        if not args[3:]:
                            data={"approvalFingerprint":fingerprint,"pluginKey":"foreign.plugin" if foreign else probe.KEY,
                                  "version":"0.1.0","isDev":False,"grants":grants}
                            return 3,{"ok":False,"error":{"code":"approval_required","data":data}}
                        if args[4] != fingerprint:
                            return 3,{"ok":False,"error":{"code":"approval_stale"}}
                        rows.append(installed)
                        return ok({"pluginKey":probe.KEY,"plugin":installed})
                    self.fail(f"Unexpected fixture call: {args!r}")

                with patch.object(probe,"_rpc",side_effect=rpc),patch.object(probe,"_stock_reference",return_value={}):
                    self.assertEqual(probe.inspect_folder_install("pinned",{"ORCA_USER_DATA_PATH":str(profile)},root),expected)
                self.assertEqual(calls,[()] if foreign else [(),("--approve",fingerprint[:-1]+"0"),("--approve",fingerprint)])
                self.assertFalse(probe.valid_installed({**installed,"isDev":True},content))
                self.assertFalse(probe.valid_installed({**installed,"source":{"kind":"git","contentHash":content}},content))


    def test_tampered_preview_never_reaches_orca_install(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            profile = root/"primary"/"profile"
            profile.mkdir(parents=True)
            real_export = probe.export

            def tamper(stage, archive):
                result = real_export(stage,archive)
                with archive.open("ab") as handle:
                    handle.write(b"changed after export")
                return result

            with patch.object(probe,"export",side_effect=tamper),patch.object(probe,"_rpc") as rpc:
                result = probe.inspect_folder_install("pinned",{"ORCA_USER_DATA_PATH":str(profile)},root)
            self.assertEqual(result,"FOLDER_INSTALL_PREVIEW_FAILED")
            rpc.assert_not_called()
            self.assertFalse((root/"folder-install-plugin").exists())
