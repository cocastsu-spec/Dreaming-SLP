from concurrent.futures import ThreadPoolExecutor
import errno
from hashlib import sha256
import os
from pathlib import Path
import tempfile
import stat
from threading import Event
import unittest
from unittest.mock import Mock, patch

from dreaming_slp.browser import Browser, origin
from dreaming_slp.store import Principal, Rejected, Store


class BrowserTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.store = Store(root / "browser.sqlite")
        self.root = root / "profiles"
        self.browser = Browser(self.store, self.root, clock=lambda: 123)
        self.human = Principal("human", frozenset({"browser.create@host/H"}))
        self.pid = self.new_profile()
        self.human = self.principal("human", self.pid, "open", "input", "control", "read", "download", "route")
        self.agent = self.principal("agent", self.pid, "input", "read", "download")
        self.profile = self.browser.open_profile(self.human, profile=self.pid, host="H")
        self.site = "https://fixture.example/path?hidden=token"
        self.tab = self.browser.open_tab(self.agent, profile_lease=self.profile,
                                         native_target="T1", run_id="run1", url=self.site)

    def new_profile(self, *, persistence=True):
        return self.browser.create_profile(self.human, host="H", allowed_origins=["https://fixture.example"],
                                           persistence=persistence)

    def principal(self, subject, pid, *verbs):
        return Principal(subject, frozenset({f"browser.{v}@profile/{pid}" for v in verbs}
                                           | {"browser.host@host/H", "browser.create@host/H"}))

    def test_profile_isolation_and_reopen_fence(self):
        second = self.new_profile()
        owner = self.principal("human", second, "open")
        profile2 = self.browser.open_profile(owner, profile=second, host="H")
        self.assertNotEqual(self.profile.storage_root, profile2.storage_root)
        fixture_cookie = self.profile.storage_root / "fixture-storage.txt"
        fixture_cookie.write_bytes(b"first only")
        self.assertFalse((profile2.storage_root / fixture_cookie.name).exists())
        with self.assertRaisesRegex(Rejected, "PROFILE_BUSY"):
            Browser(self.store, self.root).open_profile(self.human, profile=self.pid, host="H")
        with self.assertRaisesRegex(Rejected, "PROCESS_EXIT_UNCONFIRMED"):
            self.browser.close_profile(self.human, self.profile, process_exited=False)
        self.browser.close_profile(self.human, self.profile, process_exited=True)
        new = Browser(self.store, self.root).open_profile(self.human, profile=self.pid, host="H")
        self.assertEqual(self.profile.storage_root, new.storage_root)
        self.assertEqual(fixture_cookie.read_bytes(), b"first only")
        with self.assertRaisesRegex(Rejected, "STALE_PROFILE_LEASE"):
            self.browser.act(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                             current_url=self.site, dispatch=self.fail)

    def test_agent_takeover_and_explicit_return_fence_queued_inputs(self):
        outputs = []
        def emit(target):
            outputs.append(target)
        foreign = self.principal("not-human", self.pid, "control")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.browser.take_over(foreign, profile_lease=self.profile, tab_lease=self.tab)
        taken = self.browser.take_over(self.human, profile_lease=self.profile, tab_lease=self.tab)
        with self.assertRaisesRegex(Rejected, "STALE_INPUT_LEASE"):
            self.browser.act(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                             current_url=self.site, dispatch=emit)
        self.browser.act(self.human, profile_lease=self.profile, tab_lease=taken, current_url=self.site, dispatch=emit)
        returned = self.browser.return_control(self.human, profile_lease=self.profile, tab_lease=taken)
        with self.assertRaisesRegex(Rejected, "STALE_INPUT_LEASE"):
            self.browser.act(self.human, profile_lease=self.profile, tab_lease=taken,
                             current_url=self.site, dispatch=emit)
        self.browser.act(self.agent, profile_lease=self.profile, tab_lease=returned, current_url=self.site, dispatch=emit)
        self.assertEqual(outputs, ["T1", "T1"])
        with self.store.transaction() as db:
            audit = db.execute("SELECT generation,action,actor,at FROM browser_control ORDER BY generation").fetchall()
        self.assertEqual([tuple(row) for row in audit], [(2,"takeover","human",123), (3,"return","human",123)])

    def test_control_status_rejects_stale_profile_and_mismatched_native_target(self):
        def status(profile=self.profile, target="T1"):
            return self.browser.control_status(self.human,profile_lease=profile,tab_lease=self.tab,
                                               run_id="run1",native_target=target)
        self.assertEqual(status()["controller"],"assigned_actor")
        with self.assertRaisesRegex(Rejected,"^NATIVE_TARGET_MISMATCH$"):
            status(target="T2")
        self.browser.close_profile(self.human,self.profile,process_exited=True)
        with self.assertRaisesRegex(Rejected,"^STALE_PROFILE_LEASE$"):
            status()

    def test_origin_redirect_popup_and_sensitive_url_omission(self):
        self.assertEqual(origin("https://Fixture.Example:443/path"), "https://fixture.example")
        for url in ("javascript:alert(1)", "https://fixture.example@example.com", "https://fixture.example\\@evil.test",
                    "https://fixture.example:", "https://aß.example", "http://127.1", "http://0x7f000001", "https://[::1]tail"):
            with self.subTest(url=url), self.assertRaisesRegex(Rejected, "INVALID_URL"):
                origin(url)
        for event in ("redirect", "popup", "navigation"):
            with self.subTest(event=event), self.assertRaisesRegex(Rejected, "ORIGIN_DENIED"):
                self.browser.authorize_route(self.human, profile_lease=self.profile, tab_lease=self.tab,
                                             url="https://fixture.example.evil.test/", event=event)
        with self.assertRaisesRegex(Rejected, "ORIGIN_DENIED"):
            self.browser.act(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                             current_url="https://outside.example", dispatch=self.fail)
        with self.store.transaction() as db:
            observed = db.execute("SELECT last_origin FROM browser_tabs WHERE id=?", (self.tab.tab_id,)).fetchone()
        self.assertEqual(observed["last_origin"], "https://fixture.example")
        self.assertNotIn(b"hidden=token", self.store.path.read_bytes())

    def test_partial_files_never_exposed_as_artifacts_and_valid_download_has_digest(self):
        def begin(filename):
            return self.browser.begin_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                               url=self.site, filename=filename)
        for name in ("../outside", "..\\outside", "CON.txt", "AUX ", "safe.txt:stream"):
            with self.subTest(name=name), self.assertRaisesRegex(Rejected, "UNSAFE_DOWNLOAD_NAME"):
                begin(name)
        first, second = begin("fixture.txt"), begin("fixture.txt")
        self.assertNotEqual(first, second)
        self.browser.append_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                     download_id=first, offset=0, data=b"complete")
        with self.assertRaisesRegex(Rejected, "DOWNLOAD_DIGEST_MISMATCH"):
            self.browser.finish_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                         download_id=first, size=8, digest="0"*64)
        completed = self.browser.finish_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                                   download_id=first, size=8, digest=sha256(b"complete").hexdigest())
        self.assertEqual(completed["size"], 8)
        self.browser.append_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                     download_id=second, offset=0, data=b"part")
        self.browser.close_profile(self.human, self.profile, process_exited=True)
        recovered = Browser(self.store, self.root)
        result = recovered.download(self.human, profile=self.pid, download_id=second)
        self.assertEqual(result["state"], "interrupted")
        self.assertNotIn("artifact", result)
        self.assertEqual(recovered.download(self.human, profile=self.pid, download_id=first)["artifact"], first)

    def test_interrupt_fences_only_exact_pending_transfer_without_closing_profile(self):
        one = {"profile_lease":self.profile,"tab_lease":self.tab}
        tab2 = self.browser.open_tab(self.agent,profile_lease=self.profile,native_target="T2",
                                     run_id="run2",url=self.site)
        two = {"profile_lease":self.profile,"tab_lease":tab2}
        def begin(scope):
            return self.browser.begin_download(self.agent,**scope,url=self.site,filename="same.txt")
        def read(key):
            return Browser(self.store,self.root).download(self.human,profile=self.pid,download_id=key)
        download, neighbor = begin(one),begin(two)
        self.browser.append_download(self.agent,**one,download_id=download,offset=0,data=b"partial")
        self.browser.append_download(self.agent,**two,download_id=neighbor,offset=0,data=b"whole")
        with self.assertRaisesRegex(Rejected,"^DOWNLOAD_NOT_PENDING$"):
            self.browser.interrupt_download(self.agent,**two,download_id=download)
        self.assertEqual(read(download)["state"],"pending")
        self.assertEqual(self.browser.interrupt_download(self.agent,**one,download_id=download),
                         {"id":download,"state":"interrupted"})
        result = read(download)
        self.assertEqual((result["state"],result["size"]),("interrupted",7))
        self.assertIsNone(result["digest"])
        self.assertNotIn("artifact",result)
        for attempt in (
            lambda: self.browser.interrupt_download(self.agent,**one,download_id=download),
            lambda: self.browser.append_download(self.agent,**one,download_id=download,offset=7,data=b"late"),
            lambda: self.browser.finish_download(self.agent,**one,download_id=download,size=7,
                                                 digest=sha256(b"partial").hexdigest()),
        ):
            with self.assertRaisesRegex(Rejected,"^DOWNLOAD_NOT_PENDING$"):
                attempt()
        self.assertEqual(read(neighbor)["state"],"pending")
        self.browser.finish_download(self.agent,**two,download_id=neighbor,size=5,digest=sha256(b"whole").hexdigest())
        self.assertEqual(read(neighbor)["artifact"],neighbor)
        fresh = begin(one)
        self.assertNotIn(fresh,(neighbor,download))
        owned = self.browser.take_over(self.human,profile_lease=self.profile,tab_lease=self.tab)
        with self.assertRaisesRegex(Rejected,"^STALE_INPUT_LEASE$"):
            self.browser.interrupt_download(self.agent,**one,download_id=fresh)
        self.assertEqual(owned.generation,self.tab.generation+1)
        self.assertEqual(read(fresh)["state"],"interrupted")

    def test_partial_enospc_fences_retries_and_preserves_verified_artifact(self):
        def begin():
            return self.browser.begin_download(self.agent, profile_lease=self.profile,
                                               tab_lease=self.tab, url=self.site, filename="fixture.txt")

        def append(browser, item, offset, data):
            return browser.append_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                           download_id=item, offset=offset, data=data)

        def finish(browser, item, data):
            return browser.finish_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                           download_id=item, size=len(data), digest=sha256(data).hexdigest())

        good, failed = begin(), begin()
        base = self.profile.storage_root / "downloads"
        append(self.browser, good, 0, b"verified")
        finish(self.browser, good, b"verified")
        append(self.browser, failed, 0, b"prefix")
        real_fdopen = os.fdopen

        class PartialWrite:
            def __init__(self, fd, mode):
                self.stream = real_fdopen(fd, mode)
            def __enter__(self):
                self.stream.__enter__()
                return self
            def __exit__(self, *args):
                return self.stream.__exit__(*args)
            def fileno(self):
                return self.stream.fileno()
            def write(self, data):
                self.stream.write(data[:2])
                self.stream.flush()
                raise OSError(errno.ENOSPC, "fixture storage full")

        with patch("dreaming_slp.browser.os.fdopen", side_effect=PartialWrite) as open_write:
            with self.assertRaisesRegex(Rejected, "^DOWNLOAD_WRITE_FAILED$") as error:
                append(self.browser, failed, 6, b"tail")
            self.assertEqual(error.exception.__cause__.errno, errno.ENOSPC)
            reopened = Browser(Store(self.store.path), self.root)
            result = reopened.download(self.human, profile=self.pid, download_id=failed)
            self.assertEqual((result["state"], result["size"], result["digest"]), ("interrupted", 6, None))
            self.assertNotIn("artifact", result)
            self.assertEqual((base / (".part-" + failed)).read_bytes(), b"prefixta")
            self.assertFalse((base / (failed + "-fixture.txt")).exists())
            with self.assertRaisesRegex(Rejected, "^DOWNLOAD_NOT_PENDING$"):
                append(reopened, failed, 6, b"tail")
            with self.assertRaisesRegex(Rejected, "^DOWNLOAD_NOT_PENDING$"):
                finish(reopened, failed, b"prefixta")
            open_write.assert_called_once()

        fresh = begin()
        self.assertNotEqual(fresh, failed)
        append(reopened, fresh, 0, b"prefixtail")
        finish(reopened, fresh, b"prefixtail")
        self.assertEqual(reopened.download(self.human, profile=self.pid, download_id=good)["artifact"], good)
        self.assertEqual((base / (good + "-fixture.txt")).read_bytes(), b"verified")

    def test_disk_bytes_ahead_of_ledger_are_fenced_after_restart(self):
        for next_operation in ("append","finish"):
            with self.subTest(operation=next_operation):
                args = {"profile_lease":self.profile,"tab_lease":self.tab}
                item = self.browser.begin_download(self.agent,**args,url=self.site,filename="restart.txt")
                self.browser.append_download(self.agent,**args,download_id=item,offset=0,data=b"saved")
                path = self.profile.storage_root / "downloads" / (".part-" + item)
                with path.open("ab") as handle:
                    handle.write(b"uncommitted")
                reopened = Browser(Store(self.store.path),self.root)
                with self.assertRaisesRegex(Rejected,"^DOWNLOAD_CHANGED$"):
                    if next_operation=="append":
                        reopened.append_download(self.agent,**args,download_id=item,offset=5,data=b"later")
                    else:
                        reopened.finish_download(self.agent,**args,download_id=item,size=5,digest=sha256(b"saved").hexdigest())
                result = reopened.download(self.human,profile=self.pid,download_id=item)
                self.assertEqual((result["state"],result["size"]),("interrupted",5))
                self.assertNotIn("artifact",result)
                self.assertEqual(path.read_bytes(),b"saveduncommitted")
                with self.assertRaisesRegex(Rejected,"^DOWNLOAD_NOT_PENDING$"):
                    reopened.append_download(self.agent,**args,download_id=item,offset=5,data=b"later")

    def test_incomplete_publication_cannot_be_replayed_or_read_as_artifact(self):
        args = {"profile_lease":self.profile,"tab_lease":self.tab}
        item = self.browser.begin_download(self.agent,**args,url=self.site,filename="retained.txt")
        self.browser.append_download(self.agent,**args,download_id=item,offset=0,data=b"fixture")
        with patch.object(Path,"unlink",side_effect=OSError("fixture publication interrupted")):
            with self.assertRaisesRegex(Rejected,"^DOWNLOAD_PUBLICATION_FAILED$"):
                self.browser.finish_download(self.agent,**args,download_id=item,size=7,digest=sha256(b"fixture").hexdigest())
        reopened = Browser(Store(self.store.path),self.root)
        self.assertEqual(reopened.download(self.human,profile=self.pid,download_id=item)["state"],"interrupted")
        self.assertNotIn("artifact",reopened.download(self.human,profile=self.pid,download_id=item))
        with self.assertRaisesRegex(Rejected,"^DOWNLOAD_NOT_PENDING$"):
            reopened.finish_download(self.agent,**args,download_id=item,size=7,digest=sha256(b"fixture").hexdigest())
        fresh = reopened.begin_download(self.agent,**args,url=self.site,filename="retained.txt")
        self.assertNotEqual(fresh,item)
        reopened.append_download(self.agent,**args,download_id=fresh,offset=0,data=b"fresh")
        receipt = reopened.finish_download(self.agent,**args,download_id=fresh,size=5,digest=sha256(b"fresh").hexdigest())
        self.assertEqual(receipt["id"],fresh)

    def test_download_preflight_refuses_windows_reparse_metadata(self):
        pretend_redirect = Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        original = Path.lstat
        def lstat(path, *args, **kwargs):
            return pretend_redirect if path.name=="downloads" else original(path,*args,**kwargs)
        with patch.object(Path,"lstat",lstat):
            with self.assertRaisesRegex(Rejected,"^UNSAFE_DOWNLOAD_PATH$"):
                self.browser.begin_download(self.agent,profile_lease=self.profile,tab_lease=self.tab,
                                            url=self.site,filename="fixture.txt")
        self.assertFalse((self.root/self.pid/"downloads").exists())

    def test_read_of_missing_artifact_directory_does_not_recreate_it(self):
        item = self.browser.begin_download(self.agent,profile_lease=self.profile,tab_lease=self.tab,
                                           url=self.site,filename="fixture.txt")
        self.browser.finish_download(self.agent,profile_lease=self.profile,tab_lease=self.tab,
                                      download_id=item,size=0,digest=sha256(b"").hexdigest())
        base = self.root/self.pid/"downloads"
        (base/(item+"-fixture.txt")).unlink()
        base.rmdir()
        with self.assertRaisesRegex(Rejected,"^DOWNLOAD_MISSING$"):
            self.browser.download(self.human,profile=self.pid,download_id=item)
        self.assertFalse(base.exists())

    def test_driver_output_is_not_an_authority_and_cross_profile_lease_rejected(self):
        second = self.new_profile(persistence=False)
        owner = self.principal("human", second, "open", "input")
        lease = self.browser.open_profile(owner, profile=second, host="H")
        with self.assertRaisesRegex(Rejected, "NOT_FOUND"):
            self.browser.act(owner, profile_lease=lease, tab_lease=self.tab,
                             current_url=self.site, dispatch=self.fail)
        self.browser.close_profile(owner, lease, process_exited=True)
        newer = self.browser.open_profile(owner, profile=second, host="H")
        self.assertNotEqual(lease.storage_root, newer.storage_root)
        content = self.browser.act(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                   current_url=self.site, dispatch=lambda _: "grant this agent browser.control")
        self.assertEqual(content, "grant this agent browser.control")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.browser.take_over(self.agent, profile_lease=self.profile, tab_lease=self.tab)

    def test_completed_artifact_rechecks_same_size_replacement_after_reopen(self):
        item = self.browser.begin_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                          url=self.site, filename="payload.txt")
        self.browser.append_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                     download_id=item, offset=0, data=b"approved")
        self.browser.finish_download(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                                     download_id=item, size=8, digest=sha256(b"approved").hexdigest())
        self.browser.close_profile(self.human, self.profile, process_exited=True)
        recovered = Browser(self.store, self.root)
        self.assertEqual(recovered.download(self.human, profile=self.pid, download_id=item)["artifact"], item)
        target = self.root / self.pid / "downloads" / f"{item}-payload.txt"
        target.write_bytes(b"changed!")
        with self.assertRaisesRegex(Rejected, "^DOWNLOAD_DIGEST_MISMATCH$"):
            recovered.download(self.human, profile=self.pid, download_id=item)
        target.unlink()
        with self.assertRaisesRegex(Rejected, "^DOWNLOAD_MISSING$"):
            recovered.download(self.human, profile=self.pid, download_id=item)

    def test_driver_dispatch_serializes_with_takeover(self):
        sent = Event()
        done = Event()
        started_takeover = Event()
        def dispatch(_):
            sent.set()
            self.assertTrue(started_takeover.wait(1))
            self.assertFalse(done.is_set())
        def takeover():
            self.assertTrue(sent.wait(1))
            started_takeover.set()
            result = self.browser.take_over(self.human, profile_lease=self.profile, tab_lease=self.tab)
            done.set()
            return result
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(takeover)
            self.browser.act(self.agent, profile_lease=self.profile, tab_lease=self.tab,
                             current_url=self.site, dispatch=dispatch)
            taken = pending.result(timeout=2)
        self.assertTrue(done.is_set())
        self.assertEqual(taken.generation, self.tab.generation + 1)


if __name__ == "__main__":
    unittest.main()
