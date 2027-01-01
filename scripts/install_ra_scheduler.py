"""Install optional scheduling hooks in a compatible research runner."""
from pathlib import Path
import sys


def install(root):
    path = Path(root) / 'tools/lib/runner.py'
    raw = path.read_bytes()
    source = raw.decode('utf8')
    if 'hub_scheduler=None' in source:
        return
    changes = [
        ('max_seconds=None, allowed_keys=None, simulation_type=None):',
         'max_seconds=None, allowed_keys=None, simulation_type=None, hub_scheduler=None):'),
        ('receipt = output /', 'receipt = (hub_scheduler.folder(bound) if hub_scheduler else output) /'),
        ('            launched = False',
         """            if hub_scheduler:
                eligible = hub_scheduler.choose(eligible, rows, active_keys, paused_tasks, cap)
            launched = False"""),
        ('budget, stop, cfg, output)]', 'budget, stop, cfg, hub_scheduler.folder(row) if hub_scheduler else output)]'),
        ('if pending_retry and not budget.halt',
         'if pending_retry and (not hub_scheduler or budget.pause_until > time.time()) and not budget.halt'),
    ]
    for old,new in changes:
        if source.count(old)!=1:
            raise ValueError('Unsupported runner layout: '+old)
        source=source.replace(old,new)
    compile(source,str(path),'exec')
    with path.with_suffix('.py.pre_hub').open('xb') as backup:
        backup.write(raw)
    tmp=path.with_suffix('.py.hub_tmp')
    tmp.write_bytes(source.encode('utf8'))
    tmp.replace(path)


if __name__=='__main__':
    install(sys.argv[1])
