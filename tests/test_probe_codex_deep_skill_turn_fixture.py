from unittest import TestCase

from scripts import probe_codex_deep_skill_turn_fixture as proof


class DeepSkillTurnFixtureTest(TestCase):
    def test_fixture_model_input_accepts_only_the_selected_skill_body(self):
        model_input = lambda text: [{"role":"user","content":[{"type":"input_text","text":text}]}]
        self.assertTrue(proof.selected_input(model_input(proof.DEEP_MARKER)))
        self.assertFalse(proof.selected_input(model_input(proof.OTHER_MARKER)))
        self.assertFalse(proof.selected_input(model_input(proof.DEEP_MARKER+" "+proof.OTHER_MARKER)))
        self.assertFalse(proof.selected_input(model_input(proof.FIXTURE_INPUTS[0])))
        self.assertFalse(proof.selected_input({"text":proof.DEEP_MARKER}))
