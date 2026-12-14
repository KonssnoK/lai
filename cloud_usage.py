"""Import paired Codex exec JSONL telemetry without storing prompts or responses."""
import argparse
import json
from pathlib import Path

import store


def totals(lines):
    turns = 0
    tokens = 0
    cached = 0
    for line in lines:
        if not line.strip():
            continue
        event = json.loads(line)
        if event.get('type') in ('error','turn.failed'):
            raise ValueError('Incomplete run')
        if event.get('type') != 'turn.completed':
            continue
        usage=event['usage']
        source=usage['input_tokens']
        generated=usage['output_tokens']
        hits=usage.get('cached_input_tokens',0)
        if any(type(n) is not int or n<0 for n in (source,generated,hits)) or hits>source:
            raise ValueError('Invalid token counts')
        turns+=1
        tokens+=source+generated
        cached+=hits
    if not turns or not tokens:
        raise ValueError('Missing completed Codex turns')
    return dict(turns=turns,tokens=tokens,cached=cached)


def record(uid,baseline,hybrid):
    if baseline.samefile(hybrid):
        raise ValueError('Supply two different runs')
    task=store.read(store.folder(uid)/'task.json')
    if not task:
        raise ValueError('Unknown task')
    if task['status']!='passed' or not task['validation'] or not task['tokens']:
        raise ValueError('Use a checked local agent result')
    data={}
    for label,path in [('baseline',baseline),('hybrid',hybrid)]:
        with path.open(encoding='utf-8-sig') as f:
            data[label]=totals(f)
    data['local_tokens']=task['tokens']
    data['saved_tokens']=data['baseline']['tokens']-data['hybrid']['tokens']
    store.write(store.folder(uid)/'paired.json',data)
    return data


def aggregate(state):
    pairs=[json.loads(p.read_text('utf8')) for p in state.glob('*/paired.json')]
    if not pairs:
        return None
    baseline=sum(p['baseline']['tokens'] for p in pairs)
    hybrid=sum(p['hybrid']['tokens'] for p in pairs)
    result=dict(pairs=len(pairs),baseline_tokens=baseline,hybrid_tokens=hybrid,
                saved_tokens=baseline-hybrid,saved_fraction=round(1-hybrid/baseline,4),
                successes_per_1000_cloud_tokens=round(len(pairs)*1000/hybrid,4))
    for arm in ('baseline','hybrid'):
        if all(p[arm].get('seconds',0)>0 for p in pairs):
            elapsed=sum(p[arm]['seconds'] for p in pairs)
            result[arm+'_throughput']=dict(seconds=round(elapsed,3),
                validated_per_minute=round(60*len(pairs)/elapsed,3),
                total_tokens_per_second=round(sum(p[arm]['tokens'] for p in pairs)/elapsed,2),
                output_tokens_per_second=round(sum(p[arm]['output_tokens'] for p in pairs)/elapsed,2))
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task_id')
    parser.add_argument('baseline',type=Path)
    parser.add_argument('hybrid',type=Path)
    parser.add_argument('--matched-passing-runs',action='store_true',required=True,
                        help='Confirm identical tasks and passing acceptance tests in both arms')
    args=parser.parse_args()
    print(json.dumps(record(args.task_id,args.baseline,args.hybrid),indent=2))
