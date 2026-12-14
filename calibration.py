"""Measured vision accuracy from bench/vision_bench.py reports. A model's self-rating alone is never trusted."""
import json
import re

CHECK=re.compile(r'[\w-]{1,64}')


def band(confidence):
    return 'high' if confidence>=.9 else 'medium' if confidence>=.7 else 'low'


def latest(state):
    """Newest calibrated report per (model, project). Untagged reports use project '*'."""
    found={}
    for path in (state/'vision-bench').glob('*/*/result.json'):
        try:
            report=json.loads(path.read_text('utf8'))
            key=(report['model'],report.get('project') or '*')
            calibration=report['calibration']
            when=path.stat().st_mtime
        except (OSError,ValueError,KeyError,TypeError):
            continue
        if isinstance(calibration,dict) and (key not in found or when>found[key]['time']):
            found[key]=dict(run=path.parent.parent.name,time=when,checks=calibration)
    return found


def summary(state):
    """Per model and project: each check's measured accuracy by self-reported confidence band."""
    out={}
    for (model,project),report in latest(state).items():
        checks={check:{name:{k:b[k] for k in ('count','accuracy','wilson_lower_95','manual_review')}
                       for name,b in bands.items()}
                for check,bands in report['checks'].items()}
        out.setdefault(model,{})[project]=dict(run=report['run'],time=round(report['time']),checks=checks)
    return out


def trust(state,model,project,check,confidence):
    """Calibrated only if this model's latest report for the project (or an untagged one) measured this
    check in the verdict's confidence band without flagging manual review."""
    if not check:
        return dict(trust='unverified',reason='No vision_check named for this task')
    reports=latest(state)
    for scope in (project,'*'):
        report=reports.get((model,scope))
        bands=report and report['checks'].get(check)
        if not bands:
            continue
        measured=bands.get(band(confidence))
        if not measured:
            return dict(trust='unverified',reason=f'No {band(confidence)}-confidence samples for {check}')
        basis=dict(run=report['run'],project=scope,check=check,band=band(confidence),
                   count=measured['count'],accuracy=measured['accuracy'],wilson_lower_95=measured['wilson_lower_95'])
        if measured['manual_review']:
            return dict(trust='unverified',reason='Measured accuracy too low or too few samples',basis=basis)
        return dict(trust='calibrated',basis=basis)
    return dict(trust='unverified',reason=f'No calibration for {check} with {model}')
