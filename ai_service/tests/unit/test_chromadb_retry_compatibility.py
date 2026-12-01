"""Preserve original errors when installed Chroma has no ChromaDBError class."""
import sys
import types
import unittest
from unittest.mock import patch
from utils.retry_utils import chromadb_retry

class ChromaRetryCompatibilityTest(unittest.TestCase):
 def setUp(self):
  package=types.ModuleType('chromadb');package.__path__=[]
  errors=types.ModuleType('chromadb.errors');package.errors=errors
  self.modules=patch.dict(sys.modules,{'chromadb':package,'chromadb.errors':errors})
  self.modules.start();self.addCleanup(self.modules.stop)
 def test_non_lock_error_preserved_without_chroma_base_class(self):
  original=RuntimeError('Error loading hnsw index')
  @chromadb_retry
  def operation():raise original
  with self.assertRaises(RuntimeError) as caught:operation()
  self.assertIs(original,caught.exception)
 def test_lock_can_recover(self):
  calls=[]
  @chromadb_retry(max_retries=2)
  def operation():
   calls.append(1)
   if len(calls)<3:raise RuntimeError('database locked')
   return 'recovered'
  with patch('utils.retry_utils.time.sleep') as sleep:
   self.assertEqual('recovered',operation());self.assertEqual(2,sleep.call_count)
 def test_exhaustion_raises_original(self):
  original=RuntimeError('database locked');calls=[]
  @chromadb_retry(max_retries=1)
  def operation():calls.append(1);raise original
  with patch('utils.retry_utils.time.sleep'),self.assertRaises(RuntimeError) as caught:operation()
  self.assertIs(caught.exception,original);self.assertEqual(2,len(calls))
 def test_success_not_retried(self):
  @chromadb_retry
  def operation():return 42
  self.assertEqual(42,operation())

if __name__=='__main__':unittest.main()
