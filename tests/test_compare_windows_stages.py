from copy import deepcopy
import unittest

from scripts.compare_windows_stages import compare


class WindowsStageComparison(unittest.TestCase):
    commit = "a"*40

    def receipt(self, mode):
        return {
            "schemaVersion":2,"platform":"Windows","candidate":self.commit,
            "classification":"STAGING_ONLY","outcome":"STAGING_TESTS_PASS",
            "nativeGui":"NOT_RUN","provider":"NOT_RUN","cleanOrcaInstall":"NOT_RUN",
            "sourceArchiveGitBlobs":"MATCHED","extractedGitBlobs":"MATCHED",
            "stageCleanup":"REMOVED","scratchRootMode":mode,"sourceArchiveFiles":150,
            "scratchRootLeafHasSpace":mode=="EXPLICIT","scratchRootLeafHasNonAscii":mode=="EXPLICIT",
            "pythonExitCode":0,"pythonTests":499,"pythonTestsSkipped":0,
            "nodeExitCode":0,"nodeTestFiles":8,"nodeTests":95,
            "package":{"packageInventorySha256":"b"*64,"orcaManifestSha256":"c"*64,
                       "orcaPluginVersion":"0.1.0","verifiedFileCount":50},
            "evidence":{**dict.fromkeys(("cleanSource","sourceArchive","extractedSource","packageStage",
                         "manifestAndFiles","packagedBridge","pythonSuite","nodeSuite"),"PASS"),
                        "orcaOfflineValidate":"NOT_RUN"},
        }

    def test_exact_package_and_counts_remain_staging_only(self):
        result = compare(self.receipt("DEFAULT"),self.receipt("EXPLICIT"),self.commit)
        self.assertEqual(result["candidate"],self.commit)
        self.assertEqual(result["classification"],"WINDOWS_STAGING_PATH_COMPARISON_ONLY")
        self.assertIs(result["samePackageAndTestCounts"],True)
        self.assertEqual(result["cleanOrcaInstall"],"NOT_RUN")
        self.assertEqual(result["nodeTests"],95)

    def test_wrong_path_candidate_or_untrusted_fields_fail_closed(self):
        original = self.receipt("EXPLICIT")
        for field, value in (("candidate","b"*40),("scratchRootMode","DEFAULT"),
                             ("nativeGui","PASS"),("path","private-path"),("nodeExitCode",False),
                             ("pythonSuiteResult","PASS")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError,"^STAGE_RECEIPT_INVALID$"):
                compare(self.receipt("DEFAULT"),{**original,field:value},self.commit)

    def test_explicit_path_must_observe_both_features_and_report_neither_path(self):
        short, explicit = self.receipt("DEFAULT"), self.receipt("EXPLICIT")
        for field in ("scratchRootLeafHasSpace","scratchRootLeafHasNonAscii"):
            for value in (False, 1, None):
                with self.subTest(field=field,value=value), self.assertRaisesRegex(ValueError,"^STAGE_PATH_FEATURES_INVALID$"):
                    compare(short,{**explicit,field:value},self.commit)
        # The system temp root may itself contain both features.
        result = compare({**short,"scratchRootLeafHasSpace":True,"scratchRootLeafHasNonAscii":True},
                         explicit,self.commit)
        self.assertIs(result["explicitRootLeafHasSpace"],True)
        self.assertIs(result["explicitRootLeafHasNonAscii"],True)
        self.assertEqual(result["hostAuthenticity"],"NOT_ASSESSED")
        self.assertNotIn("scratchRootLeaf",result)

    def test_package_and_count_drift_fail_even_if_each_run_passed(self):
        for group,key,new_value in (("package","packageInventorySha256","d"*64),
                                    (None,"nodeTests",94),(None,"pythonTestsSkipped",1)):
            candidate = deepcopy(self.receipt("EXPLICIT"))
            (candidate if group is None else candidate[group])[key] = new_value
            with self.assertRaisesRegex(ValueError,"^STAGE_PATH_PARITY_MISMATCH$"):
                compare(self.receipt("DEFAULT"),candidate,self.commit)

    def test_pinned_offline_receipts_are_compared_but_do_not_certify_install(self):
        regular, unicode = self.receipt("DEFAULT"), self.receipt("EXPLICIT")
        for source in (regular,unicode):
            source["evidence"]["orcaOfflineValidate"] = "PASS"
            source["package"].update(orcaCliSha256="d"*64,canonicalStageSha256="e"*64)
        opts = {"expected_orca_sha":"d"*64,"expected_stage_sha":"e"*64}
        result = compare(regular,unicode,self.commit,**opts)
        self.assertEqual(result["orcaOfflineValidate"],"PASS")
        self.assertEqual(result["package"]["canonicalStageSha256"],"e"*64)
        self.assertEqual(result["cleanOrcaInstall"],"NOT_RUN")
        with self.assertRaisesRegex(ValueError,"^STAGE_OFFLINE_PINS_REQUIRED$"):
            compare(regular,unicode,self.commit,expected_orca_sha="d"*64)
        with self.assertRaisesRegex(ValueError,"^STAGE_EVIDENCE_INVALID$"):
            compare(regular,unicode,self.commit)
        with self.assertRaisesRegex(ValueError,"^STAGE_EVIDENCE_INVALID$"):
            compare(regular,self.receipt("EXPLICIT"),self.commit,**opts)
        for key in ("orcaCliSha256","canonicalStageSha256"):
            drift = deepcopy(unicode)
            drift["package"][key] = "f"*64
            with self.subTest(pin=key), self.assertRaisesRegex(ValueError,"^STAGE_OFFLINE_PIN_MISMATCH$"):
                compare(regular,drift,self.commit,**opts)

    def test_preview_hash_matches_both_windows_paths_and_independent_reference(self):
        short, unicode = self.receipt("DEFAULT"), self.receipt("EXPLICIT")
        expected = "d"*64
        with self.assertRaisesRegex(ValueError,"^STAGE_PREVIEW_SHA_MISMATCH$"):
            compare(short,unicode,self.commit,expected_preview_sha=expected)
        for source in (short,unicode):
            source["evidence"]["previewExport"] = "PASS"
            source["package"]["previewZipSha256"] = expected
        result = compare(short,unicode,self.commit,expected_preview_sha=expected)
        self.assertIs(result["previewZipMatchesReference"],True)
        self.assertEqual(result["package"]["previewZipSha256"],expected)
        self.assertEqual(result["cleanOrcaInstall"],"NOT_RUN")
        unicode["package"]["previewZipSha256"] = "e"*64
        with self.assertRaisesRegex(ValueError,"^STAGE_PREVIEW_SHA_MISMATCH$"):
            compare(short,unicode,self.commit,expected_preview_sha=expected)
