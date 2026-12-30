"""Check the staged public snapshot. Never display a matched value."""
import argparse
import json
import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = {
    '.gitignore', 'AGENTS.md', 'README.md', 'bridge.py', 'serve.py', 'start.ps1',
    'WQ Hub.cmd', 'index.html', 'tsconfig.json', 'package.json', 'package-lock.json',
    'requirements.txt',
}
EXTENSIONS = {
    'backend': {'.py'}, 'scripts': {'.py'}, 'tests': {'.py'},
    'frontend': {'.ts', '.tsx', '.css'}, 'docs': {'.md'},
}
PATTERNS = {
    'personal path': r'(?i)\b[a-z]:[\\/](?!/)|/u[s]ers/(?!self\b)|/h[o]me/|/mnt/[a-z]/',
    'email': r'[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}',
    'credential': r'(?i)-{5}BEGIN [\w ]*PRIVATE KEY|gh[pousr]_[\w-]{16,}|git[h]ub_pat_[\w]+|sk-[\w-]{18,}|AKIA[A-Z0-9]{16}|Bearer\s+[\w.-]{16,}|https?://[^/\s]+:[^/\s]+@',
    'secret literal': r"""(?i)\b(password|secret|token|api[_-]?key|sessionid|cookie|access_token)['"]?\s*[:=]\s*['"][^'"\n]{6,}['"]""",
    'account or task': r'\b(?:[A-Z]{2}\d{5}|T-[0-9a-fA-F]{8})\b',
}


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def private_values(folder):
    ids, keys = set(), set()
    if not folder:
        return ids, keys
    databases = list(folder.glob('*.sqlite'))
    if not databases:
        raise SystemExit('Expected local Hub databases in the specified directory.')
    for file in databases:
        ids.add(file.stem)
        with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro', uri=True)) as db:
            for table, field in [('alpha','id'),('task','id'),('task_batch_slot','batch'),('intents','ref')]:
                if db.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone():
                    ids.update(x for x, in db.execute(f'select {field} from {table}') if x)
    for file in folder.glob('*.key'):
        keys.add(file.read_text('utf-8-sig').strip())
    config = folder/'description-ai.json'
    if config.exists():
        settings=json.loads(config.read_text('utf-8-sig'))
        keys.update(settings.get(k) for k in ('key','api_key','token'))
    return ids, {x for x in keys if x}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-data', type=Path, help='Local Hub data directory for read-only checks')
    args = parser.parse_args()
    ids, keys = private_values(args.private_data)
    files = git('ls-files','--stage','-z').decode().strip('\0').split('\0')
    errors = []
    for entry in files:
        meta, name = entry.split('\t',1)
        mode, oid, stage = meta.split()
        path = PurePosixPath(name)
        allowed = name in ROOT_FILES or path.suffix in EXTENSIONS.get(path.parts[0],set())
        if (not allowed or mode not in ('100644','100755') or stage!='0'
                or {'internal','private','data','logs','vendor','node_modules'} & set(path.parts)):
            errors.append((name,'path or mode'))
            continue
        text = git('cat-file','blob',oid).decode('utf-8')
        for reason, pattern in PATTERNS.items():
            if re.search(pattern,text):
                errors.append((name,reason))
        tokens = set(re.findall(r'[a-zA-Z0-9_-]+',text)) | set(re.findall(r'[a-zA-Z0-9]+',text))
        if ids.intersection(tokens) or any(k in text for k in keys):
            errors.append((name,'local identifier or key'))
    for reason in sorted({item[1] for item in errors}):
        print(f'BLOCKED: {reason}: {sum(why == reason for _, why in errors)}')
    print(f'{len(files)} staged files, {len(ids)} local identifiers, {len(errors)} findings')
    if errors:
        raise SystemExit(1)


if __name__=='__main__':
    main()
