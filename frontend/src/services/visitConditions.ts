import type { Plan } from './tripsV2'

export function visitStatusText(plan: Plan) {
  const conditions = plan.visit_conditions || []
  const uncertain = conditions.filter(row => row.items.some(item => item.status === 'UNKNOWN'))
  const actions = conditions.filter(row => row.items.some(item => item.status === 'ACTION_REQUIRED'))
  const parts = ['行程已生成']
  if (uncertain.length) parts.push(`${uncertain.length} 处游览点的准入条件尚未查清，见对应活动`)
  if (actions.length) parts.push(`${actions.length} 处需完成预约，见对应活动及备选`)
  if (!uncertain.length && !actions.length) parts.push('购票、预约等已知条件见对应活动；其他未核实项见校验详情')
  return `${parts.join('；')}。`
}
