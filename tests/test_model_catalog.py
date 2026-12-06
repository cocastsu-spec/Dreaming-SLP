from copy import deepcopy
import unittest

from dreaming_slp.model_catalog import assert_model_effort, picker_models
from dreaming_slp.store import Rejected


ROW = {"id":"visible-a","model":"fixture-model-a","hidden":False,"defaultReasoningEffort":"low",
       "description":"private upstream metadata","supportedReasoningEfforts":[
           {"reasoningEffort":"low","description":"not exported"},{"reasoningEffort":"high"}]}


class ModelCatalogTests(unittest.TestCase):
    def test_projection_and_exact_effort_match_no_default_fallback(self):
        options = picker_models({"data":[ROW],"nextCursor":None})
        self.assertEqual(options,[{"id":"visible-a","model":"fixture-model-a",
                                   "efforts":["low","high"],"defaultEffort":"low"}])
        assert_model_effort(options,model="fixture-model-a",effort="high")
        for model, effort in (("fixture-model-b","low"),("fixture-model-a","max"),
                              ("fixture-model-a",""),("visible-a","high")):
            with self.subTest(model=model,effort=effort):
                with self.assertRaisesRegex(Rejected,"MODEL_EFFORT_UNSUPPORTED"):
                    assert_model_effort(options,model=model,effort=effort)

    def test_invalid_or_partial_catalog_never_confirms_picker(self):
        for bad in ({"data":[ROW],"nextCursor":"another page"}, {"data":[ROW,ROW]}, {"data":[]},
                    {"data":[{**ROW,"hidden":True}]}, {"data":[{**ROW,"model":"raw identifier\n"}]},
                    {"data":[{**ROW,"defaultReasoningEffort":"unknown"}]}):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(Rejected,"MODEL_CATALOG_UNCONFIRMED"):
                    picker_models(bad)
        row = deepcopy(ROW)
        row["supportedReasoningEfforts"].append({"reasoningEffort":"low"})
        with self.assertRaisesRegex(Rejected,"MODEL_CATALOG_UNCONFIRMED"):
            picker_models({"data":[row]})
