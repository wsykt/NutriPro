import types
import unittest
from unittest.mock import patch
from evolution.collector import collect_from_stores

class CollectorBoundaryTest(unittest.TestCase):
    def modules(self,fail=False):
        feedback=types.ModuleType('feedback.store');flywheel=types.ModuleType('flywheel.store')
        def badcases(**kwargs):
            if fail:raise RuntimeError('private patient details must not be logged')
            return [{'func_type':'qa','question':'feedback','answer':'a'}]
        feedback.feedback_store=types.SimpleNamespace(badcases=badcases)
        flywheel.sample_store=types.SimpleNamespace(bad_samples=lambda **kw:[{'func_type':'diet','question':'flywheel','answer':'a'}])
        return {'feedback.store':feedback,'flywheel.store':flywheel}
    def test_actual_exported_sample_store_is_used(self):
        with patch.dict('sys.modules',self.modules()):
            result=collect_from_stores()
        self.assertEqual({'qa','diet'},set(result))
    def test_failure_does_not_hide_other_store_or_log_content(self):
        with patch.dict('sys.modules',self.modules(True)),self.assertLogs('evolution.collector',level='WARNING') as logs:
            result=collect_from_stores()
        self.assertIn('diet',result);self.assertNotIn('qa',result)
        self.assertIn('RuntimeError',' '.join(logs.output));self.assertNotIn('private patient',' '.join(logs.output))
