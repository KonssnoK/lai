"""Summarize local repository trials. Never export replies, prompts or local paths."""
import argparse
import csv
import json
import re
import sys

import lai
import store


def rates(path):
    """Token-weighted rates across slot timings. Concurrent intervals can overlap."""
    data=path.read_text('utf8',errors='replace') if path.is_file() else ''
    hits=re.findall(r'\|\s+(prompt )?eval time\s*=\s*([\d.]+) ms\s*/\s*(\d+) tokens',data)
    def rate(prompt):
        samples=[(float(ms),int(n)) for label,ms,n in hits if bool(label)==prompt]
        elapsed=sum(ms for ms,_ in samples)
        return round(sum(n for _,n in samples)*1000/elapsed,2) if elapsed else None
    return dict(prompt_tps=rate(True),generation_tps=rate(False))


def report(rows, state):
    for row in rows:
        if 'error' in row:
            continue
        folder=state/row['run']
        trace_bytes=summary_bytes=generated=0
        for case in row['cases']:
            task=folder/lai.folder(case['id']).name
            trace=task/'trace.jsonl'
            trace_bytes+=trace.stat().st_size if trace.exists() else 0
            if trace.exists():
                for event in map(json.loads,trace.read_text('utf8').splitlines()):
                    if isinstance(event,dict):
                        generated+=event.get('usage',{}).get('completion_tokens',0)
            summary=lai.summarize(lai.read(task/'task.json'))
            summary_bytes+=len(json.dumps(summary,separators=(',',':'),ensure_ascii=False).encode())
        yield dict(revision=row['revision'],model=row['model'],device=row['device'],slots=row['slots'],
                   passed=row['passed'],total=len(row['cases']),load_seconds=row['load_s'],
                   work_seconds=row['seconds'],passes_per_second=row['successes_per_second'],
                   warm_per_minute=round(60*row['passed']/row['seconds'],2),
                   cold_per_minute=round(60*row['passed']/(row['seconds']+row['load_s']),2),
                   total_tps=round(row['tokens']/row['seconds'],2),output_tps=round(generated/row['seconds'],2),
                   **rates(folder/f"{row['model']}-{row['slots']}.log"),
                   tokens=row['tokens'],trace_bytes=trace_bytes,result_bytes=summary_bytes)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--latest',action='store_true',help='Only the last run ID')
    args=parser.parse_args()
    base=store.S/'repo-bench'
    rows=list(map(json.loads,(base/'results.jsonl').read_text('utf8').splitlines()))
    if args.latest:
        rows=[r for r in rows if r['run']==rows[-1]['run']]
    data=list(report(rows,base))
    if data:
        writer=csv.DictWriter(sys.stdout,fieldnames=data[0].keys(),lineterminator='\n')
        writer.writeheader()
        writer.writerows(data)
