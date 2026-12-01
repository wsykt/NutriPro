import contextlib
import io
import json
import unittest
from unittest.mock import patch
import pipeline_v32 as pipeline
from services.article_claims import PROFILE

class ArticleCoreLookupTest(unittest.TestCase):
 def setUp(self):self.config=json.loads(PROFILE.read_text(encoding='utf-8'))
 def test_exact_pmid_query_not_fuzzy_title_match(self):
  rows=[{'pmid':c['source_pmid'],'title':'Protein and exercise','abstractText':'Offline abstract fixture context. '*8+' '.join(c['source_fragments'])} for c in self.config['claims']]
  with patch.object(pipeline,'_fetch_json',return_value=({'resultList':{'result':rows}},None)) as fetch:
   records,report=pipeline.supplement_core_evidence([],'增肌蛋白质','健身人群')
  self.assertIn('EXT_ID:28642676',fetch.call_args.args[1]['query'])
  self.assertIn('SRC:MED',fetch.call_args.args[1]['query'])
  self.assertEqual(2,report['added']);self.assertEqual(2,len(records))
 def test_short_title_like_content_stays_unusable(self):
  row={'pmid':'28642676','title':'Protein exercise','abstractText':'Short metadata only.'}
  with patch.object(pipeline,'_fetch_json',return_value=({'resultList':{'result':[row]}},None)):
   records,report=pipeline.supplement_core_evidence([],'增肌蛋白质','健身人群')
  self.assertEqual([],records);self.assertEqual('no_usable_content',report['status'])
 def test_no_request_if_fragments_already_present(self):
  rows=[{'pmid':c['source_pmid'],'content':' '.join(c['source_fragments'])} for c in self.config['claims']]
  with patch.object(pipeline,'_fetch_json',side_effect=AssertionError('no repeated source fetch')):
   records,report=pipeline.supplement_core_evidence(rows,'增肌蛋白质','健身人群')
  self.assertEqual('not_needed',report['status'])
 def test_unrequested_identity_never_injected(self):
  item={'pmid':'999','title':'Protein study','abstractText':'Scientific abstract. '*20}
  with patch.object(pipeline,'_fetch_json',return_value=({'resultList':{'result':[item]}},None)):
   records,report=pipeline.supplement_core_evidence([],'增肌蛋白质','健身人群')
  self.assertEqual([],records);self.assertEqual('no_usable_content',report['status'])
 def test_network_failure_is_explicit_without_invented_content(self):
  with patch.object(pipeline,'_fetch_json',return_value=(None,'timeout')):
   records,report=pipeline.supplement_core_evidence([],'增肌蛋白质','健身人群')
  self.assertEqual([],records);self.assertEqual('unavailable',report['status'])

if __name__=='__main__':unittest.main()
