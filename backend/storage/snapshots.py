"""Incremental content-addressed SQLite + original files. Restore only to an empty path."""
from backend.storage.storehub import *
from tempfile import TemporaryDirectory
import shutil,threading
guard=threading.Lock()

def add(blob,out):
    name=sha(blob)
    p=out/name[:2]/name
    if not p.exists():
        p.parent.mkdir(exist_ok=True,parents=True)
        tmp=p.with_suffix('.tmp')
        tmp.write_bytes(blob)
        tmp.replace(p)
    return name

def check(db):
    c=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)
    try:
        if c.execute('pragma quick_check').fetchone()[0]!='ok':raise ValueError('数据库损坏')
        return c.execute('select count(*) from alpha').fetchone()[0]
    finally:c.close()

def snapshot():
    folder=DATA/'backups'
    folder.mkdir(parents=True,exist_ok=True)
    out=folder/'chunks'
    with guard,TemporaryDirectory(dir=folder) as temp:
        db=Path(temp)/'snapshot.sqlite'
        conn=sqlite3.connect(db)
        try:
            with connect() as c:c.backup(conn,pages=512)
            conn.execute('pragma journal_mode=delete')
        finally:conn.close()
        manifest=dict(account=ACCOUNT,at=now(),count=check(db),db=[],objects={})
        with db.open('rb') as f:
            while chunk:=f.read(1024*1024):manifest['db'].append(add(chunk,out))
        last=sorted(folder.glob('*.manifest'))
        prev=read(last[-1]).get('objects',{}) if last else {}
        for src in (DATA/'objects').glob('*/*.gz'):
            if not re.fullmatch('[a-f0-9]{64}',src.stem):continue
            digest=prev.get(src.stem)
            if not digest or not (out/digest[:2]/digest).is_file():
                raw=src.read_bytes()
                if sha(gzip.decompress(raw))!=src.stem:raise ValueError('源文件校验失败')
                digest=add(raw,out)
            manifest['objects'][src.stem]=digest
        target=folder/datetime.now().strftime('%Y%m%d-%H%M%S-%f.manifest')
        tmp=Path(temp)/'manifest'
        tmp.write_text(js(manifest),encoding='utf8')
        tmp.replace(target)
        with connect() as c:
            event(c,'增量备份',target.name,{'rows':manifest['count'],'objects':len(manifest['objects'])})
            put(c,'savedBackup',dict(name=target.name,at=manifest['at'],count=manifest['count'],files=len(manifest['objects'])))
            put(c,'lastBackup',now()[:10])
        return target

def restore(manifest_path,destination):
    manifest=read(manifest_path)
    if manifest.get('account')!=ACCOUNT:raise ValueError('账户不匹配')
    def block(h):
        if not re.fullmatch('[a-f0-9]{64}',h):raise ValueError('块标识异常')
        raw=(manifest_path.parent/'chunks'/h[:2]/h).read_bytes()
        if sha(raw)!=h:raise ValueError('备份校验失败 '+h)
        return raw
    destination.mkdir(parents=True,exist_ok=False)
    db=destination/(ACCOUNT+'.sqlite')
    with db.open('xb') as f:
        for h in manifest['db']:f.write(block(h))
    if check(db)!=manifest['count']:raise ValueError('记录数量不一致')
    for src,h in manifest['objects'].items():
        raw=block(h)
        if sha(gzip.decompress(raw))!=src:raise ValueError('原始文件校验失败')
        file=destination/'objects'/src[:2]/(src+'.gz')
        file.parent.mkdir(parents=True,exist_ok=True)
        file.write_bytes(raw)
    conn=sqlite3.connect(db)
    try:
        with conn:
            if conn.execute("select 1 from sqlite_master where name='intents'").fetchone():
                conn.execute("update intents set state='EXPIRED' where state='PREVIEW'")
                conn.execute("update intents set state='UNCERTAIN' where state='DISPATCHING'")
            put(conn,'historyEnabled',False)
            put(conn,'autoBudget',0)
            put(conn,'limits',{})
            put(conn,'poolChange',now())
            put(conn,'reading',{})
            event(conn,'隔离恢复',manifest_path.name)
    finally:conn.close()
    return check(db)

if __name__=='__main__':
    if len(sys.argv)==1:print(snapshot())
    elif len(sys.argv)==3:print(restore(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve()))
    else:raise SystemExit('python -m backend.storage.snapshots [MANIFEST NEW_DIRECTORY]')
