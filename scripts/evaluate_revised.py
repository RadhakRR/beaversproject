"""Supplemental revised input; never substitute its results for official evaluation."""
from datetime import datetime, timezone
from pathlib import Path
import json
from beavers_choice.evaluation.fulfillment import run_evaluation
if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    run_id = 'user-revised-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    report = run_evaluation(root/'data/evaluation/fulfillment'/run_id,
        source=root/'data/inputs/user_revised_quote_requests_sample.csv', official=False, run_id=run_id)
    print(json.dumps(report.model_dump(mode='json')))
    raise SystemExit(0 if report.assessment_status == 'MET' else 2)
