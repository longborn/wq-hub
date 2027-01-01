import ts from 'typescript'
import {createHash} from 'node:crypto'

// Only build-time captions enter the catalogue. Never use rendered text or row keys.
const nav=['今日工作台','金字塔与运营','Alpha 中心','已提交','研究任务','提交篮子','今日推荐','任务队列']
const tabs=['全库筛选','候选池','粗筛','待终验','收藏','待复查','已停放','废弃区','已淘汰','已提交','PPA','已选','未选 PPA','退役带标签']
const variants={
 'td.kind':['uncertain','syncError','retiredSelected','basketBlocked','jobs','staleReview','handoff','blocked'],
 k:['','ACTIVE','READY','HANDOFF','BLOCKED','DONE','EXPIRED','AWAIT_SUBMIT','BUDGET'],
 n:nav,t:tabs,key:['RA','SA'],
 lbl:['本季度','上季度','前 2 季','前 3 季','去年同期','本月','VF M-2~M','VF M-3~M-1','VF M-4~M-2','VF M-5~M-3'],
 v:['全部类型','挖掘','PC 核查','官方终验','数据补全','提交','筛选'],
 label:['主推荐','备选','待复查','待补资料','已阻断','今日跳过']
}
const labels={
 'td.kind':['待核回执','同步异常','退役标签','篮子待核','终验队列','待复查候选','待接手任务','已阻塞任务'],
 k:['全部任务','进行中','待认领','待接手','已阻塞','已完成','到期未达标','待人工提交','预算用完']
}
const catalog={}
function register(id,kind,label,source=''){
 catalog[id]={kind,label,source}
}
nav.forEach(v=>register('page:'+v,'页面',v))
tabs.forEach(v=>register('tab:'+v,'分栏',v))
export default {plugins:[{
 name:'hub-usage', enforce:'pre',
 transform(code,id){
  if(!id.endsWith('.tsx')||!id.includes('/frontend/src/'))return
  const file=id.split('/').pop().split('.')[0]
  if(file==='main'){
   for(const [,name] of code.matchAll(/kind==='([^']+)'/g))register('dialog:'+name,'弹窗',name)
  }
  const tree=ts.createSourceFile(id,code,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX)
  const edits=[]
  function visit(node){
   if(ts.isJsxOpeningElement(node)||ts.isJsxSelfClosingElement(node)){
    const tag=node.tagName.getText()
    const attrs=Object.fromEntries(node.attributes.properties.filter(ts.isJsxAttribute).map(a=>[a.name.getText(),a.initializer?.getText()||'']))
    const button=tag==='button'||['"submit"','"button"','"reset"'].includes(attrs.type)
    const tracked=button||['summary','select','a'].includes(tag)||attrs.onClick||['"checkbox"','"radio"'].includes(attrs.type)
    if(tracked){
     const raw=ts.isJsxOpeningElement(node)?node.parent.getText():node.getText()
     const parts=ts.isJsxOpeningElement(node)?node.parent.children.filter(ts.isJsxText).map(n=>n.text.trim()).filter(Boolean):[]
     const title=attrs.title||attrs['aria-label']||''
     const words=[...raw.matchAll(/['"]([^'"<>\n]{1,30})['"]/g)].map(m=>m[1]).filter(w=>/[\u4e00-\u9fff]/.test(w))
     const hint=attrs.onClick?.includes('detail(')?'查看 Alpha 详情':attrs.onClick?.includes('go(7)')?'任务队列':attrs.onClick?.includes('setDataset')?'筛选数据集':''
     const caption=parts.join(' ')||hint||(/^["']/.test(title)?title.slice(1,-1):'')||words.slice(-2).join(' / ')||raw.match(/<([A-Z]\w+)/)?.[1]||({select:'选择',summary:'展开详情',tr:'打开行详情',th:'列排序',input:'勾选',button:'查看条目'}[tag]||tag)
     const signature=[file,tag,attrs.onClick,attrs.onChange,attrs.value,caption].join('|')
     const base=file+'-'+createHash('sha256').update(signature).digest('hex').slice(0,12)
     let key=base,i=1
     while(catalog[key]||catalog[key+':0'])key=base+'-'+(++i)
     const source=file+':'+(tree.getLineAndCharacterOfPosition(node.getStart()).line+1)
     const kind=button?'按钮':'控件'
     let value=JSON.stringify(key)
     if(attrs['data-variant']){
      const name=attrs['data-variant'].slice(1,-1),values=variants[name]
      values.forEach((v,j)=>register(key+':'+j,kind,labels[name]?.[j]||v,source))
      if(name==='k')register(key+':-1',kind,'其他任务状态',source)
      value='{"'+key+':"+'+JSON.stringify(values)+'.indexOf('+name+')}'
     }else register(key,kind,caption.slice(0,55),source)
     edits.push([node.tagName.end,' data-usage='+value])
    }
   }
   ts.forEachChild(node,visit)
  }
  visit(tree)
  for(const [pos,s] of edits.reverse())code=code.slice(0,pos)+s+code.slice(pos)
  return {code,map:null}
 },
 generateBundle(){this.emitFile({type:'asset',fileName:'usage.json',source:JSON.stringify(catalog)})}
}]}
