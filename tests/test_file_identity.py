from types import SimpleNamespace
import unittest

from dreaming_slp.file_identity import same_path_and_handle


class FileIdentityTests(unittest.TestCase):
    def test_windows_distinct_change_time_views_still_match_same_file(self):
        base = dict(st_dev=1, st_ino=123, st_mode=33188, st_nlink=1, st_size=4,
                    st_mtime_ns=18, st_ctime_ns=17, st_birthtime_ns=17, st_file_attributes=32)
        path = SimpleNamespace(**base)
        handle = {**base, "st_ctime_ns":19}
        self.assertTrue(same_path_and_handle(path, SimpleNamespace(**handle)))
        for key in ("st_dev","st_ino","st_mode","st_nlink","st_size","st_mtime_ns","st_birthtime_ns"):
            with self.subTest(key=key):
                self.assertFalse(same_path_and_handle(path, SimpleNamespace(**{**handle,key:base[key]+1})))

    def test_posix_comparison_still_rejects_changed_ctime(self):
        base = dict(st_dev=1, st_ino=123, st_mode=33188, st_nlink=1, st_size=4,
                    st_mtime_ns=18, st_ctime_ns=17)
        self.assertFalse(same_path_and_handle(SimpleNamespace(**base),
                                             SimpleNamespace(**{**base, "st_ctime_ns":19})))
