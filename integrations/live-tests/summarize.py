#!/usr/bin/env python3
"""Print a metrics row for a live MCP run (result.json written by mcp.py)."""
import json, statistics, sys
door, path = sys.argv[1:3]
rows = json.load(open(path))
acts = [r for r in rows if r['tool'] in ('click', 'type', 'key', 'invoke', 'scroll', 'drag')]
ack = [r for r in acts if isinstance(r['data'], dict) and r['data'].get('delivery') == 'acknowledged']
ver = [r for r in acts if isinstance(r['data'], dict) and r['data'].get('status') == 'verified']
shots = [r['ms'] for r in rows if r['tool'] == 'screenshot' and not r['is_error']]
errors = [r for r in rows if r['is_error']]
mean = lambda v: round(statistics.mean(v)) if v else '-'
print('| door | actions | acknowledged | UIA verified | mean action ms | mean screenshot ms | errors |')
print('|---|---|---|---|---|---|---|')
print(f"| {door} | {len(acts)} | {len(ack)} | {len(ver)} | {mean([r['ms'] for r in acts])} | {mean(shots)} | {len(errors)} |")
for r in errors:
    print('  error:', r['tool'], json.dumps(r['data'], ensure_ascii=False)[:160])
sys.exit(1 if errors or len(ack) != len(acts) else 0)
