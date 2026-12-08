import unittest
from unittest.mock import Mock

from scripts.probe_orca_owned_window import minimize_exact_window


class OwnedWindowTests(unittest.TestCase):
    def test_only_exact_unambiguous_window_is_minimized(self):
        minimize = Mock(return_value=True)
        iconic = Mock(side_effect=[False, False, True, True])
        self.assertTrue(minimize_exact_window(18, lambda: [101,102], {101:41,102:18}.get,
                                              iconic,minimize,pause=lambda _:None))
        minimize.assert_called_once_with(102)
        minimize.reset_mock()
        self.assertFalse(minimize_exact_window(18,lambda:[101,102],lambda _:18,lambda _:False,minimize))
        minimize.assert_not_called()

    def test_replaced_window_does_not_authorize_an_action(self):
        owner = Mock(side_effect=[18,41])
        minimize = Mock(return_value=True)
        self.assertFalse(minimize_exact_window(18,lambda:[101],owner,lambda _:False,minimize))
        minimize.assert_not_called()
