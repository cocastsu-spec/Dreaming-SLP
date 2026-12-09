import unittest

from scripts import probe_orca_folder_file_view as probe


def fixture(i, committed=False):
    count = "2  CHUA COMMIT: 0" if committed else "0  CHUA COMMIT: 2"
    return f"{probe.OBJECTIVES[i]}\nDA COMMIT: {count}\nSHAREDFILE.md\n{probe.MARKERS[i]}.md\n"


class InstalledFileViewPixelTests(unittest.TestCase):
    def test_requires_positive_scope_shared_row_count_and_own_row(self):
        for i in range(2):
            with self.subTest(i=i):
                text = fixture(i)
                self.assertTrue(probe.pixel_matches(text, i))
                self.assertFalse(probe.pixel_matches(text, 1 - i))
                for token in (probe.OBJECTIVES[i], "SHAREDFILE.md", "COMMIT: 2", probe.MARKERS[i]):
                    self.assertFalse(probe.pixel_matches(text.replace(token, ""), i))
                self.assertFalse(probe.pixel_matches(text.replace("\nSHAREDFILE.md\n", "\nSHAREDFILE.md "), i))
                self.assertFalse(probe.pixel_matches(text + probe.MARKERS[1-i] + ".md\n", i))
                self.assertFalse(probe.pixel_matches(text + probe.MARKERS[i] + ".md\n", i))
                self.assertFalse(probe.pixel_matches(text, i, committed=True))
                self.assertTrue(probe.pixel_matches(fixture(i, True), i, committed=True))
                self.assertFalse(probe.pixel_matches(fixture(i, True), i))
