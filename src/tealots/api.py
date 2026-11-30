from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .flow import replay, run_search, sample_case, sample_run
from .settings import TITLE, ROLE, FORM, SCENARIO, case_records, source_records
from .revision_switch.runtime import get_revision_service
from .valuation_request.contracts import RequestError
from .valuation_request.service import FIELD_RULES, describe_request, parse


class CorrectionBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    lot_id: str=Field(min_length=1,max_length=64)
    facts: dict[str,Any]|None=None
    withdrawn: bool=False
    revision: int|None=Field(default=None,ge=1)
    published_at: str|None=None
    effective_from: str|None=None
    title: str|None=Field(default=None,max_length=640)
    index_text: str|None=Field(default=None,max_length=640)
    group: str|None=Field(default=None,max_length=640)


class SwitchBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    requests: list[dict[str,Any]]=Field(min_length=1,max_length=5000)
    as_of: str|None=None


class TicketBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    request: dict[str,Any]
    acceptance_at: str|None=None


class RoundBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    requests_by_id: dict[str,dict[str,Any]]=Field(default_factory=dict)
    limit: int|None=Field(default=None,ge=1,le=5000)
    now: str|None=None


class SearchBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    text: str=Field(default='',max_length=640)
    as_of: str=Field(description='带时区的业务查询时点')
    comparable_profile: dict[str,Any]=Field(alias="criteria")
    top_k: int=Field(default=8,ge=1,le=30,strict=True)


app=FastAPI(title=TITLE,description=f'{ROLE}依据{FORM}开展检索和候选复核。{SCENARIO}。',version='1.0.0',redoc_url=None)
Stage=Literal['request','snapshot','recall','eligibility','ranking','audit']


@app.exception_handler(RequestError)
async def invalid_query(request:Request,error:RequestError):
    return JSONResponse(status_code=422,content={'code':'REQUEST_INVALID','fields':error.errors})


@app.get('/healthz')
def ready():
    return {'status':'ok','service':TITLE,'records_loaded':len(source_records())}


@app.get('/api/v1/schema')
def query_schema():
    return {'title':TITLE,'form':FORM,'fields':[{'name':name,'type':kind,'label':label} for name,(kind,label) in FIELD_RULES.items()]}


@app.get('/api/v1/cases')
def cases():
    return [{'key':row['key'],'label':row['label'],'request':row['request']} for row in case_records()]


@app.get('/api/v1/cases/{key}/result')
def case_result(key:str,stage:Stage='audit'):
    try:
        return sample_run(key).stage(stage)
    except KeyError as error:
        raise HTTPException(404,detail='查询样例不存在') from error


@app.post('/api/v1/valuation_request')
def understand(body:SearchBody):
    return describe_request(parse(body.model_dump(by_alias=True)))


@app.post('/api/v1/hammer_register')
def catalog_preview(body:SearchBody):
    from .hammer_register.service import snapshot,snapshot_receipt
    request=parse(body.model_dump(by_alias=True))
    return snapshot_receipt(snapshot(source_records(),request.as_of))


@app.post('/api/v1/terroir_similarity')
def candidates(body:SearchBody):
    return run_search(body.model_dump(by_alias=True),source_records()).stage('recall')


@app.post('/api/v1/comparable_gate')
def eligibility(body:SearchBody):
    return run_search(body.model_dump(by_alias=True),source_records()).stage('eligibility')


@app.post('/api/v1/weighted_estimate')
def ranking(body:SearchBody):
    return run_search(body.model_dump(by_alias=True),source_records()).stage('ranking')


@app.post('/api/v1/valuation_review')
@app.post('/api/v1/search')
def search(body:SearchBody):
    return run_search(body.model_dump(by_alias=True),source_records()).receipt()


@app.get('/api/v1/evaluate')
def evaluate(cutoff:int=Query(5,ge=1,le=30)):
    return replay(case_records(),source_records(),cutoff)


# ---- 成交更正与换版 ------------------------------------------------------

@app.post('/api/v1/revision_switch/corrections')
def register_correction(body:CorrectionBody):
    service=get_revision_service()
    try:
        correction=service.register_correction(
            body.lot_id,body.facts,withdrawn=body.withdrawn,revision=body.revision,
            published_at=body.published_at,effective_from=body.effective_from,
            title=body.title,index_text=body.index_text,group=body.group)
    except KeyError as error:
        raise HTTPException(404,detail=str(error).strip('\"')) from error
    except ValueError as error:
        raise HTTPException(422,detail=str(error)) from error
    return correction.as_dict()


@app.post('/api/v1/revision_switch/jobs')
def open_switch(body:SwitchBody):
    service=get_revision_service()
    try:
        job=service.open_switch(body.requests,as_of=body.as_of)
    except ValueError as error:
        raise HTTPException(422,detail=str(error)) from error
    return job.as_dict()


@app.get('/api/v1/revision_switch/jobs/{job_id}')
def get_switch_job(job_id:str):
    job=get_revision_service().journal.get_job(job_id)
    if job is None:
        raise HTTPException(404,detail='换版作业不存在')
    return job.as_dict()


@app.post('/api/v1/revision_switch/jobs/{job_id}/rounds')
def run_round(job_id:str,body:RoundBody):
    service=get_revision_service()
    try:
        job,report,issued=service.run_round(job_id,body.requests_by_id,
                                            limit=body.limit,now=body.now)
    except KeyError as error:
        raise HTTPException(404,detail=str(error).strip('\"')) from error
    except ValueError as error:
        raise HTTPException(422,detail=str(error)) from error
    return {'job':job.as_dict(),'round':report.as_dict(),
            'issued_ticket_ids':sorted(record.ticket_id for record in issued.values())}


@app.post('/api/v1/revision_switch/jobs/{job_id}/interrupt')
def interrupt_switch(job_id:str):
    try:
        return get_revision_service().interrupt(job_id).as_dict()
    except KeyError as error:
        raise HTTPException(404,detail=str(error).strip('\"')) from error
    except ValueError as error:
        raise HTTPException(422,detail=str(error)) from error


@app.post('/api/v1/revision_switch/jobs/{job_id}/resume')
def resume_switch(job_id:str):
    try:
        return get_revision_service().resume(job_id).as_dict()
    except KeyError as error:
        raise HTTPException(404,detail=str(error).strip('\"')) from error
    except ValueError as error:
        raise HTTPException(422,detail=str(error)) from error


@app.post('/api/v1/revision_switch/jobs/{job_id}/complete')
def complete_switch(job_id:str):
    try:
        return get_revision_service().complete(job_id).as_dict()
    except KeyError as error:
        raise HTTPException(404,detail=str(error).strip('\"')) from error
    except ValueError as error:
        raise HTTPException(422,detail=str(error)) from error


@app.post('/api/v1/revision_switch/receipts')
def issue_revision_receipt(body:TicketBody):
    service=get_revision_service()
    try:
        record=service.issue_receipt(body.request,acceptance_at=body.acceptance_at)
    except RequestError as error:
        return JSONResponse(status_code=422,
                            content={'code':'REQUEST_INVALID','fields':error.errors})
    return record.as_dict()


@app.get('/api/v1/revision_switch/receipts')
def list_revision_receipts():
    return get_revision_service().list_receipts()


@app.get('/api/v1/revision_switch/receipts/{sheet_id}')
def get_revision_receipt(sheet_id:str):
    payload=get_revision_service().fetch_receipt(sheet_id)
    if payload is None:
        raise HTTPException(404,detail='回执不存在')
    return payload
