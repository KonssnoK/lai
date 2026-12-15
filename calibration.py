"""Measured vision accuracy from bench/vision_bench.py reports. A model's self-rating alone is never trusted."""
import json
import re

CHECK=re.compile(r'[\w-]{1,64}')


def check_name(question,check=None):
    """The calibration key of a vision question: its check name, or a slug of its text when it has none."""
    if check and CHECK.fullmatch(check):
        return check
    slug=re.sub(r'[^a-z0-9]+','_',str(question).lower()).strip('_')[:64]
    return slug or 'unnamed'


def band(confidence):
    return 'high' if confidence>=.9 else 'medium' if confidence>=.7 else 'low'


def bands(rows):
    """Accuracy per check and confidence band, with a Wilson 95% lower bound. Same rule as bench/vision_detail.py."""
    groups={}
    for row in rows:
        c=row.get('confidence')
        groups.setdefault(row['case'],{}).setdefault('unscored' if c is None else band(c),[]).append(row)
    for by_band in groups.values():
        for name,items in by_band.items():
            n=len(items)
            accuracy=sum(r['correct'] for r in items)/n
            avg=None if name=='unscored' else sum(r['confidence'] for r in items)/n
            lower=(accuracy+1.96**2/(2*n)-1.96*((accuracy*(1-accuracy)+1.96**2/(4*n))/n)**.5)/(1+1.96**2/n)
            by_band[name]=dict(count=n,accuracy=accuracy,mean_confidence=avg,wilson_lower_95=round(max(0,lower),4),
                               manual_review=avg is None or lower<.95)
    return groups


def labels(state,project):
    """Verdicts an owner or client gave on real vision answers, one JSON object per line."""
    path=state/'vision-labels'/f'{project}.jsonl'
    rows=[]
    if path.is_file():
        for line in path.read_text('utf8').splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    return rows


def add_labels(state,project,rows):
    """Append verdicts, replacing an earlier verdict on the same task, image and check."""
    key=lambda r:(r['task'],r['image'],r['case'])
    keep={key(r):r for r in labels(state,project)}
    for r in rows:
        keep[key(r)]=r
    path=state/'vision-labels'/f'{project}.jsonl'
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(''.join(json.dumps(r)+'\n' for r in keep.values()),encoding='utf8')
    return list(keep.values())


def replay_report(items,images,device=None):
    """Accuracy per check and seconds per image of a replay job: labelled questions asked again, maybe by another model."""
    checks={}
    seconds=[]
    for item,entry in zip(items,images,strict=False):
        if entry.get('seconds') is not None:
            seconds.append(entry['seconds'])
        answers=entry.get('answers') or []
        for n,(q,truth) in enumerate(zip(item['questions'],item['expected'],strict=True)):
            said=answers[n]['answer'] if n<len(answers) else None
            row=checks.setdefault(check_name(q['q'],q.get('check')),dict(count=0,correct=0,unanswered=0))
            row['count']+=1
            row['correct']+=said==truth
            row['unanswered']+=said is None
    for row in checks.values():
        row['accuracy']=round(row['correct']/row['count'],3)
    total=sum(r['count'] for r in checks.values())
    return dict(device=device,images=len(images),questions=total,
                accuracy=round(sum(r['correct'] for r in checks.values())/total,3) if total else None,
                seconds_per_image=round(sum(seconds)/len(seconds),2) if seconds else None,checks=checks)


def latest(state):
    """Newest calibrated report per (model, project). Untagged reports use project '*'. Labelled real answers
    (vision-labels/<project>.jsonl) add their checks, replacing a bench check of the same name."""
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
    for path in (state/'vision-labels').glob('*.jsonl'):
        rows=labels(state,path.stem)
        for model in {r['model'] for r in rows}:
            key=(model,path.stem)
            base=found.get(key,dict(run='labels',time=0,checks={}))
            found[key]=dict(run=base['run']+'+labels' if base['run']!='labels' else 'labels',time=max(base['time'],path.stat().st_mtime),
                            checks={**base['checks'],**bands([r for r in rows if r['model']==model])})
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
