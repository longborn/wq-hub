"""Stdio MCP bridge. No platform mutations or personal write privileges."""
from pathlib import Path
import httpx
from mcp.server.fastmcp import FastMCP

hub=FastMCP('WQ Hub')
base='http://127.0.0.1:8765/api/'
def call(path,data=None,**params):
    token=(Path(__file__).parent/'data/agent.key').read_text()
    r=httpx.request('GET' if data is None else 'POST',base+path,json=data,params=params,headers={'x-agent-key':token},trust_env=False,timeout=35)
    if not r.is_success:raise ValueError(r.text[:300])
    return r.json()

@hub.tool()
def research_reference(region:str,delay:int,dataset_ids:list[str],methods:list[str]|None=None):
    """对 BRAIN 已筛选的 1–10 个数据集查历史 OS/IS。methods 填当前平台允许的中性化；省略仅看历史。仅用于相近方案的对照，以平台实测为主。"""
    return call('research-reference',locals())

@hub.tool()
def alpha_search(q:str='',tab:str='全库筛选',region:str='',route:str='',grade:str='',page:int=0,ra_band:str='',sort:str='推荐'):
    """通过 ID 或表达式查询；视图可选 全库筛选、候选池、粗筛、待终验、已提交、PPA。ra_band 可选 pass（达到 RA 验收线）、below（低分保留）、pending（待核），sort=raScore 按总分排序。"""
    return call('alphas',q=q,tab=tab,route=route,region=region,grade=grade,page=page,ra_band=ra_band,sort=sort)

@hub.tool()
def alpha_read(alpha_id:str):
    """读取单个 Alpha 的详情与研究来源。"""
    return call('detail/'+alpha_id)

@hub.tool()
def simulation_lookup(expression:str,settings:dict):
    """按原始表达式和完整设置查询历史。"""
    return call('lookup',dict(expression=expression,settings=settings))

@hub.tool()
def account_summary():
    """资源、榜单、候选、队列及来源时效。"""
    d=call('home')
    return {k:d.get(k) for k in ['account','poolAt','localAt','stats','quota','ranks','pending','themes','jobs']}

@hub.tool()
def result_report(alpha_id:str,route:str,expression:str,settings:dict,metrics:dict,session:str,tool:str,model:str,project:str,task_id:str,reason:str,recommendation:bool=False,batch:str|None=None):
    """上报结果。自动验收任务的 session 须等于认领人，batch 填已获许可的批次编号。收到 progress.stop 后停止派发。"""
    return call('report',locals())

@hub.tool()
def check_enqueue(ids:list[str],mode:str='check'):
    """只读终验队列，mode 为 check 或 pnl。"""
    return call('checks',dict(ids=ids,mode=mode))

@hub.tool()
def tasks_list():
    """读取 Hub 任务与外部项目只读镜像。"""
    return call('home')['tasks']

@hub.tool()
def task_read(task_id:str):
    """读取任务。含 acceptance 时按 task_requirements 绑定每批，stop=true 即停止派发，由 Hub 自动验收。"""
    return call('task/'+task_id)

@hub.tool()
def task_create(title:str,actor:str,body:dict):
    """新建研究任务，body 含 request 及用户明确的授权范围。"""
    return call('task',dict(action='create',**locals()))

@hub.tool()
def task_update(id:str,actor:str,rev:int,action:str,body:dict,released:bool=False):
    """claim/progress/handoff，普通任务可 finish。认领后读取 task_requirements。交接需确认 runner 已退出并设 released，提供 request progress attempts findings failures next_steps artifacts budget unresolved user_amendments。"""
    return call('task',locals())

@hub.tool()
def task_requirements(task_id:str):
    """读取任务的固定验收条件和当前负责人。RA 总分须达到 operatorPolicy.minScore，低分保留在候选池，按 qualified 判断进度。"""
    d=task_read(task_id)
    result=dict(owner=d['owner'],state=d['state'],acceptance=d['body'].get('acceptance'),request=d['body'].get('request'))
    if result['acceptance']:
        result.update(operatorPolicy=d['progress'].get('operatorPolicy'),feedback=d['progress'].get('feedback'),binding=dict(hub_task_id=task_id,hub_actor=d['owner']),stop=d['progress']['stop'],
            dispatch='已加入并发调度的 RA 任务用 python -m backend.tasks.ra_enqueue 批次文件 入队（route=RA），由共享执行器派发。本机 REGULAR 批次文件顶层或 SA requests[].metadata 写入 binding 两个字段，runner 自动登记和回传。其他执行器每批先调用 task_next_batch，仅 allowed=true 时派发，用 result_report 回传同批编号。stop=true 时停止新批次，收齐在途回执，交由本人提交。')
    return result

@hub.tool()
def task_progress(task_id:str):
    """实时验收。feedback.due 时用 task_update progress 上报 mining_review。stop=true 停止新批次，已派发批次继续收取结果。"""
    return call('task/'+task_id+'/acceptance')

@hub.tool()
def task_validate(task_id:str):
    """让 Hub 以官方回执重算任务，返回达标 ID、差额与停止信号。"""
    return task_progress(task_id)

@hub.tool()
def task_candidates(task_id:str):
    """获取本任务的达标候选、未通过原因及等待中的回执。"""
    return call('task/'+task_id+'/acceptance',details=True)

@hub.tool()
def task_next_batch(task_id:str,actor:str,batch:str,n:int):
    """外部执行器每批启动前申请许可。仅 allowed=true 可派发该批，编号唯一。本机托管 runner 自行申请。"""
    return call('task-dispatch',dict(action='reserve',**locals()))

@hub.tool()
def pyramid_status(region:str,delay:int,category:str):
    """查询当季指定金字塔的有效提交数量、点亮状态及缺口。"""
    data=call('pyramids')
    cell=next((v for row in data['rows'] if not row['pinned'] and row['category'].upper()==category.upper()
               for v in row['cells'] if v['region']==region.upper() and v['delay']==delay),{})
    return dict(cell=cell,threshold=data['threshold'],gap=max(0,data['threshold']-cell.get('effective',0)),at=data['at'])

if __name__=='__main__':hub.run()
