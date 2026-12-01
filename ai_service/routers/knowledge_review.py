"""Internal-token protected by main.py; Java additionally requires the ADMIN role."""
import logging
from jsonschema.exceptions import ValidationError, SchemaError
from fastapi import APIRouter, Depends, HTTPException, Query
from services.knowledge_review_catalog import KnowledgeReviewCatalog

router=APIRouter()
logger=logging.getLogger(__name__)


def get_catalog():return KnowledgeReviewCatalog()


def safe_read(action):
    try:return {'code':200,'data':action()}
    except HTTPException:raise
    except (OSError,ValueError,KeyError,TypeError,ValidationError,SchemaError) as exc:
        logger.error('Knowledge review catalog validation failed: %s',type(exc).__name__)
        raise HTTPException(status_code=503,detail='待审知识资料暂不可用，请检查部署文件与校验结果') from exc


@router.get('/api/v1/knowledge/review-batches')
def browse(page:int=Query(0,ge=0),size:int=Query(12,ge=1,le=50),q:str=Query('',max_length=80),
           status:str=Query('',pattern='^(|pending_review|approved|rejected|retired)$'),
           kind:str=Query('',max_length=40),document_class:str=Query('',pattern='^(|national_food_guidance|group_standard|action_report|unclassified)$'),catalog:KnowledgeReviewCatalog=Depends(get_catalog)):
    return safe_read(lambda:catalog.browse(page,size,q,status,kind,document_class))


@router.get('/api/v1/knowledge/review-batches/{entry_id}')
def detail(entry_id:str,catalog:KnowledgeReviewCatalog=Depends(get_catalog)):
    def read():
        entry=catalog.detail(entry_id)
        if entry is None:raise HTTPException(status_code=404,detail='待审知识条目不存在')
        return entry
    return safe_read(read)
