from unittest import TestCase
from unittest.mock import Mock

from scripts.probe_orca_linux_run_journal import (
    BOUNDARY, BUTTON, FIRST, HEAD_PREFIX, MATCHED, NEXT, SECOND, SELECTED, exercise, journal_labels,
)


class LinuxRunJournalFixtureTests(TestCase):
    def fixture(self, *, stale_neighbor=False, stale_first=False, failed_press=None, drop=None):
        latest = ["a",0]
        actions = []

        def read():
            selected, page = latest
            other = "b" if selected=="a" else "a"
            labels = {selected+SELECTED,other,
                      f"Trạng thái Run: OPEN · Sự kiện #{51 if selected=='a' else 1}"}
            if page == 1:
                labels.add(FIRST)
                if selected == "a" or stale_neighbor:
                    labels.update((SECOND,BOUNDARY))
            if page == 2:
                labels.update((SECOND,BOUNDARY,NEXT))
                if stale_first:
                    labels.add(FIRST)
            if drop is not None:
                labels.discard(drop)
            return labels

        def press(label):
            actions.append(label)
            if len(actions)==failed_press:
                return False
            if label==BUTTON:
                latest[1]+=1
            else:
                latest[:]=[label.removesuffix(SELECTED),0]
            return True

        return exercise("a","b",read,press,pause=Mock()),actions

    def test_two_pages_then_neighbor_and_back(self):
        verdict, actions = self.fixture()
        self.assertEqual(verdict,MATCHED)
        self.assertEqual(actions,["a"+SELECTED,BUTTON,BUTTON,"b",BUTTON,"a",BUTTON,BUTTON])

    def test_rejects_first_page_retained_or_neighbor_rows_leaking(self):
        for changes,num_actions in (({"stale_first":True},3),({"stale_neighbor":True},5)):
            with self.subTest(**changes):
                result, actions = self.fixture(**changes)
                self.assertEqual((result,len(actions)),("AT_SPI_JOURNAL_CONFLICT",num_actions))

    def test_action_is_not_retried_if_its_effect_is_uncertain(self):
        result, actions = self.fixture(failed_press=3)
        self.assertEqual(result,"AT_SPI_JOURNAL_ACTION_UNCONFIRMED")
        self.assertEqual(actions,["a"+SELECTED,BUTTON,BUTTON])


    def test_unconfirmed_read_distinguishes_scope_head_and_rows_without_text(self):
        for missing, expected in (
                ("a"+SELECTED,"INITIAL_BASE_SCOPE"),
                ("Trạng thái Run: OPEN · Sự kiện #51","INITIAL_BASE_HEAD"),
                (BOUNDARY,"INITIAL_FIRST_ROWS"), (NEXT,"INITIAL_NEXT_ROWS")):
            with self.subTest(expected=expected):
                result, _ = self.fixture(drop=missing)
                self.assertEqual(result,"AT_SPI_JOURNAL_"+expected)
                self.assertNotIn(missing,result)


    def test_reads_exact_single_node_text_when_name_is_incomplete(self):
        nodes = [("Trạng thái Run:", HEAD_PREFIX+"51"), ("", BOUNDARY),
                 (FIRST, NEXT), ("51","unrelated label")]
        labels = journal_labels(nodes,lambda node:node[0],lambda node:node[1])
        self.assertTrue({HEAD_PREFIX+"51",BOUNDARY,FIRST} <= labels)
        self.assertNotIn(NEXT,labels)
        self.assertNotIn("unrelated label",labels)
