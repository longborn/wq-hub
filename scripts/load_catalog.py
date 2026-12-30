from backend.research.coverage_hub import *
if __name__=='__main__':
    with connect() as c:
        ids=[x[0] for x in c.execute("select id from alpha where stage in ('ACTIVE','ALTERNATIVE','STALE_POOL') and submitted is null")]
        missing=delta(c,ids)['missing']
    load_fields(missing)
