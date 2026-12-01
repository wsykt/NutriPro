"""Execute real route functions via AST; do not initialize application model singletons."""
import ast
import asyncio
import json
from pathlib import Path
import types
import unittest
from unittest.mock import MagicMock,patch
from starlette.requests import Request
from utils.response_utils import success_response,error_response

def functions():
 source=Path(__file__).resolve().parents[2]/'routers/chat.py'
 names={'_generate_mother_draft_v32','article_mother_draft'}
 nodes=[]
 for node in ast.parse(source.read_text(encoding='utf-8')).body:
  if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in names:
   node.decorator_list=[];nodes.append(node)
 # 路由体在任务服务改造后用 asyncio.get_running_loop() 卸载阻塞监督循环；
 # 本测试只拼函数体，不导入 routers.chat，因此必须显式注入 asyncio。
 # article_mother_draft 的真实签名是 (data, request: Request)，注解在
 # def 执行时求值，所以 Request 也必须进 scope，否则 exec 阶段就 NameError。
 scope={'json':json,'asyncio':asyncio,'Request':Request,
        'success_response':success_response,'error_response':error_response}
 exec(compile(ast.Module(body=nodes,type_ignores=[]),str(source),'exec'),scope)
 return scope

def request_with_trace(trace_id='test-trace'):
 # 按真实 ASGI 作用域构造 Request：路由要从请求头读 Java 透传的 X-Trace-Id。
 return Request({'type':'http','method':'POST',
                 'path':'/api/v1/articles/mother-draft',
                 'headers':[(b'x-trace-id',trace_id.encode())] if trace_id else [],
                 'query_string':b'','http_version':'1.1','scheme':'http',
                 'server':('testserver',80),'client':('testclient',12345),
                 'root_path':''})

def task_service(result=None,error=None):
 """A generation-task service double: the route only sees run_mother_draft's outcome."""
 service=MagicMock()
 if error is None:
  service.run_mother_draft=MagicMock(return_value={'task_id':'task-fixture','status':'succeeded','replayed':False,'recovered':False,'result':result})
 else:
  service.run_mother_draft=MagicMock(side_effect=error)
 return service

def call_route(scope,service,data,trace_id='test-trace'):
 with patch('services.generation_tasks.get_generation_task_service',return_value=service):
  return asyncio.run(scope['article_mother_draft'](data,request_with_trace(trace_id)))

class ArticleMaterialReportsTest(unittest.TestCase):
 def test_success_reports_survive_wrapper_and_http(self):
  scope=functions()
  report={'local':{'status':'failed'},'degraded':True}
  result={'article':'待审母稿','retrieval_report':report,'article_topic_report':{'configured':True},'evidence_pack_report':{'sources':1},'claim_ledger':{'configured':True},'claim_review':{'requires_review':True},'medical_interpretation_review':{'requires_review':True,'clinical_review_complete':False},'paragraph_claim_report':{'article_sha256':'fixture-hash'}}
  module=types.ModuleType('pipeline_v32');module.run_pipeline=lambda *a,**k:result
  with patch.dict('sys.modules',{'pipeline_v32':module}):wrapped=scope['_generate_mother_draft_v32']('增肌蛋白质','健身人群','健身人群',[])
  self.assertEqual(report,wrapped['retrieval_report'])
  service=task_service(wrapped)
  response=call_route(scope,service,{'topic':'增肌蛋白质','group':'健身人群'})
  # 请求头里的 traceId 必须真的传到任务底账，而不是被请求对象吞掉。
  self.assertEqual('test-trace',service.run_mother_draft.call_args.kwargs['trace_id'])
  self.assertEqual(report,response['data']['retrieval_report'])
  self.assertTrue(response['data']['claim_ledger']['configured'])
  self.assertTrue(response['data']['claim_review']['requires_review'])
  self.assertEqual('fixture-hash',response['data']['paragraph_claim_report']['article_sha256'])
  self.assertTrue(response['data']['medical_interpretation_review']['requires_review'])
  self.assertFalse(response['data']['medical_interpretation_review']['clinical_review_complete'])
 def test_no_duplicate_literal_report_fields(self):
  source=Path(__file__).resolve().parents[2]/'routers/chat.py'
  for node in ast.parse(source.read_text(encoding='utf-8')).body:
   if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in ('_generate_mother_draft_v32','article_mother_draft'):
    for item in ast.walk(node):
     if isinstance(item,ast.Dict):
      keys=[k.value for k in item.keys if isinstance(k,ast.Constant) and isinstance(k.value,str)]
      self.assertEqual(len(keys),len(set(keys)))
 def test_failure_reports_survive_502_response(self):
  from services.generation_tasks import GenerationFailed
  scope=functions();error=ValueError('article_evidence_unavailable_before_model_call')
  error.retrieval_report={'local':{'status':'failed'}}
  module=types.ModuleType('pipeline_v32')
  def fail(*a,**k):raise error
  module.run_pipeline=fail
  with patch.dict('sys.modules',{'pipeline_v32':module}):wrapped=scope['_generate_mother_draft_v32']('topic','group','persona',[])
  failure=GenerationFailed(wrapped['error'],'MOTHER_DRAFT_PIPELINE_ERROR',{'retrieval_report':wrapped['retrieval_report']})
  response=call_route(scope,task_service(error=failure),{'topic':'topic','group':'普通人'})
  payload=json.loads(response.body)
  self.assertEqual(502,response.status_code);self.assertEqual('MOTHER_DRAFT_PIPELINE_ERROR',payload['detail'])
  self.assertEqual('failed',payload['retrieval_report']['local']['status'])

 def test_checkpoint_id_survives_success_and_failure_without_local_path(self):
  from services.generation_tasks import GenerationFailed
  scope=functions();module=types.ModuleType('pipeline_v32')
  module.run_pipeline=lambda *a,**k:{'article':'待审母稿','checkpoint_id':'run-fixture','input_sha256':'hash'}
  with patch.dict('sys.modules',{'pipeline_v32':module}):wrapped=scope['_generate_mother_draft_v32']('topic','group','persona',[])
  response=call_route(scope,task_service(wrapped),{'topic':'topic','group':'普通人'})
  self.assertEqual('run-fixture',response['data']['checkpoint_id'])
  self.assertEqual('hash',response['data']['input_sha256'])
  error=RuntimeError('validation failed');error.checkpoint_id='run-fixture';error.checkpoint_path='/private/run-fixture'
  def fail(*a,**k):raise error
  module.run_pipeline=fail
  with patch.dict('sys.modules',{'pipeline_v32':module}):wrapped=scope['_generate_mother_draft_v32']('topic','group','persona',[])
  failure=GenerationFailed(wrapped['error'],'MOTHER_DRAFT_PIPELINE_ERROR',{'checkpoint_id':wrapped['checkpoint_id']})
  response=call_route(scope,task_service(error=failure),{'topic':'topic','group':'普通人'});body=json.loads(response.body)
  self.assertEqual('run-fixture',body['checkpoint_id'])
  self.assertNotIn('/private',response.body.decode())
 def test_runner_failure_reports_checkpoint_id_not_local_path(self):
  """任务子进程（真实执行路径）同样不能把本地路径当 checkpoint_id 暴露。"""
  from tasks import mother_draft_runner
  for expose_id in (True,False):
   def fail(*a,**k):
    error=RuntimeError('validation failed');error.checkpoint_path='/private/run-fixture'
    if expose_id:error.checkpoint_id='run-fixture'
    raise error
   module=types.ModuleType('pipeline_v32');module.run_pipeline=fail
   with patch.dict('sys.modules',{'pipeline_v32':module}):
    payload=mother_draft_runner.generate({'topic':'topic','group':'group','persona':'persona','keywords':[]})
   self.assertEqual('run-fixture',payload['checkpoint_id'])
   self.assertNotIn('/private',json.dumps(payload))
 def test_malformed_inputs_rejected_before_worker(self):
  for data in [{'topic':5},{'topic':'t','group':[]},{'topic':'t','persona':{}},{'topic':'t','keywords':[3]},{'topic':'t','keywords':{'x':1}}]:
   scope=functions();service=task_service({})
   response=call_route(scope,service,data)
   self.assertEqual(400,response.status_code);service.run_mother_draft.assert_not_called()

if __name__=='__main__':unittest.main()
