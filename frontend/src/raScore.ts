export function raLabel(a) {
  if (a.route!=='RA') return '—'
  if (a.raScore==null) return a.raScoreReason||'待核'
  const value=a.raScore.toFixed(2)
  return !a.raScorePass && +value>=a.raMin ? '<'+a.raMin : value
}

export function raSummary(a) {
  if (a.route!=='RA') return ''
  const p=a.raScoreParts
  const result=p ? (a.raScorePass?'过线':'低分保留')+' · Sharpe '+p.sharpe.toFixed(2)+' · Fitness '+p.fitness.toFixed(2)+' · PC '+p.pc.toFixed(2)+' · 稳定性 '+p.stability.toFixed(2)+' · 风险 '+p.risk.toFixed(2)+' · 加分 '+p.bonus+' · 算子扣 '+a.operatorPenalty : '待核'
  return 'RA '+raLabel(a)+' / 验收线 '+a.raMin+' · '+result
}
