import json
from pathlib import Path
import unittest
from services.article_materials import source_excerpt

class MedicalSelectionTest(unittest.TestCase):
 def test_numbered_dose_and_population_condition_kept_together(self):
  text='Editorial scope. '+''.join(str(i)+') '+('Protein 1.9-3.2 g/kg applies to lean trained individuals in an energy deficit. ' if i==7 else 'Background context. '*12) for i in range(1,16))
  excerpt,report=source_excerpt({'content':text},1000)
  self.assertIn('1.9-3.2',excerpt);self.assertIn('lean trained individuals',excerpt);self.assertIn('energy deficit',excerpt)
  self.assertIn(7,report['statement_numbers_selected']);self.assertTrue(report['statement_numbers_omitted']);self.assertIn('不能据此推断',excerpt)
 def test_budget_never_silently_discards_dose_condition(self):
  text='1) Background. 2) Protein 1.9-3.2 g/kg '+('condition '*100)+'3) End.'
  with self.assertRaisesRegex(ValueError,'dose_conditions'):source_excerpt({'content':text},100)
 def test_fragment_gap_is_explicit(self):
  text='Start sentence. '+('A very long sentence '+('x'*700)+'. ')*4+'Short middle. '+'Long sentence '+('y'*700)+'. Tail sentence.'
  excerpt,report=source_excerpt({'content':text},150)
  self.assertIn('Tail sentence.',excerpt);self.assertIn(' […] ',excerpt);self.assertTrue(report['omission_marker_inserted'])
 def test_numerical_conditions_not_selected_by_title_only(self):
  excerpt,report=source_excerpt({'title':'Protein title','content':'1) General facts. 2) More facts. 3) Closing.'},1000)
  self.assertEqual('full_abstract',report['mode'])

if __name__=='__main__':unittest.main()
