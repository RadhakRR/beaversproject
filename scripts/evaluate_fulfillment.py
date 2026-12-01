"""Run the official 20-row dataset in a fresh offline five-agent evaluation store."""

import argparse
from datetime import datetime,timezone
import json
from beavers_choice.evaluation.fulfillment import OUTPUT_ROOT, run_evaluation, safe_code


def main(argv=None,*,output_root=OUTPUT_ROOT):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id',default='official-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    args=parser.parse_args(argv)
    try:
        report=run_evaluation(output_root/args.run_id,run_id=args.run_id)
    except Exception as error:
        print(json.dumps(dict(execution_status='FAILED',error_code=safe_code(error),paid_calls=False)))
        return 1
    print(json.dumps(dict(execution_status=report.execution_status,assessment_status=report.assessment_status,
        run_id=report.run_id,rows=report.result_rows,completed_requests=report.completed_requests,
        cash_changing_requests=report.cash_changing_requests,evidence_integrity=report.evidence_integrity,paid_calls=False)))
    return 0 if report.assessment_status=='MET' else 2


if __name__=='__main__':raise SystemExit(main())
