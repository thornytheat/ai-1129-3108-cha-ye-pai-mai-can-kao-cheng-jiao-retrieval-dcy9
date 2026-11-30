from argparse import ArgumentParser
from enum import Enum
from pathlib import Path
import json
import sys

from .flow import replay,run_search,sample_case
from .settings import TITLE,case_records,read_json,source_records
from .revision_switch.runtime import get_revision_service
from .valuation_request.contracts import RequestError

Phase=Enum('Phase',{token:token for token in ('request','snapshot','recall','eligibility','ranking','audit')},type=str)


def cli_parser():
    common=ArgumentParser(add_help=False)
    common.add_argument('--ledger',type=Path)
    phases=ArgumentParser(add_help=False)
    phases.add_argument('--stage',choices=[member.value for member in Phase],default='audit')
    root=ArgumentParser(prog='tealots',description=TITLE)
    routes=root.add_subparsers(dest='mode',required=True)
    routes.add_parser('cases')
    sample=routes.add_parser('search',parents=[common,phases]); sample.add_argument('case',nargs='?',default='primary')
    request=routes.add_parser('inspect',parents=[common,phases]); request.add_argument('request',type=Path)
    metric=routes.add_parser('evaluate',parents=[common]); metric.add_argument('--cutoff',type=int,default=5)
    correct=routes.add_parser('correct',parents=[common]); correct.add_argument('lot_id')
    correct.add_argument('--withdrawn',action='store_true'); correct.add_argument('--published-at'); correct.add_argument('--effective-from')
    openjob=routes.add_parser('open-switch',parents=[common]); openjob.add_argument('--as-of')
    roundp=routes.add_parser('round',parents=[common]); roundp.add_argument('job_id'); roundp.add_argument('--limit',type=int); roundp.add_argument('--now')
    for action in ('interrupt','resume','complete'):
        command=routes.add_parser(action,parents=[common]); command.add_argument('job_id')
    receipts=routes.add_parser('receipts',parents=[common]); receipts.add_argument('sheet_id',nargs='?')
    return root


def compile_report(options):
    match options.mode:
        case 'cases':
            return [{field:case[field] for field in ('request','key','label')} for case in case_records()]
        case 'evaluate':
            dataset=source_records(options.ledger)
            return replay(case_records(),dataset,options.cutoff)
        case 'inspect':
            lookup=read_json(options.request)
        case 'search':
            lookup=sample_case(options.case)['request']
        case 'correct':
            service=get_revision_service()
            correction=service.register_correction(
                options.lot_id,withdrawn=options.withdrawn,
                published_at=options.published_at,effective_from=options.effective_from)
            return correction.as_dict()
        case 'open-switch':
            service=get_revision_service()
            requests=[entry['request'] for entry in case_records()]
            return service.open_switch(requests,as_of=options.as_of).as_dict()
        case 'round':
            service=get_revision_service()
            requests={service.queue_key(entry['request']):entry['request']
                      for entry in case_records()}
            job,report,issued=service.run_round(options.job_id,requests,
                                                limit=options.limit,now=options.now)
            return {'job':job.as_dict(),'round':report.as_dict(),
                    'issued_ticket_ids':sorted(record.ticket_id for record in issued.values())}
        case 'interrupt':
            return get_revision_service().interrupt(options.job_id).as_dict()
        case 'resume':
            return get_revision_service().resume(options.job_id).as_dict()
        case 'complete':
            return get_revision_service().complete(options.job_id).as_dict()
        case 'receipts':
            service=get_revision_service()
            if options.sheet_id:
                payload=service.fetch_receipt(options.sheet_id)
                if payload is None:
                    raise KeyError(options.sheet_id)
                return payload
            return service.list_receipts()
    stage=Phase(options.stage)
    business=run_search(lookup,source_records(options.ledger))
    return business.stage(stage.value)


def main(argv=None):
    options=cli_parser().parse_args(argv)
    output=sys.stdout
    try:
        data=compile_report(options)
    except RequestError as rejected:
        data={'fields':rejected.errors,'code':'REQUEST_INVALID'}
        output=sys.stderr
    except (ValueError,KeyError,OSError) as rejected:
        data={'reason':str(rejected),'code':'OPERATION_FAILED'}
        output=sys.stderr
    output.write(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    return 2 if output is sys.stderr else 0


if __name__=='__main__':
    sys.exit(main())
