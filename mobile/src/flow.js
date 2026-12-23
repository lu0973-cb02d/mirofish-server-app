// 把服务器上的项目/模拟/报告状态翻译成手机上的五步进度
export const STAGES = ['图谱', '环境', '推演', '报告', '互动']

export function stageOf(p, record) {
  // p 来自 /studio-api/records 的 projects[] 项，record 是 simulations[] 里对应的那一项
  const st = p.status, sim = p.simulation_status, run = p.simulation_run_status, rep = p.report_status
  const marks = ['', '', '', '', '']
  if (st === 'failed') { marks[0] = 'x'; return { marks, label: '图谱失败', cls: 'bad', step: 0 } }
  if (st !== 'graph_completed') { marks[0] = 'r'; return { marks, label: st === 'graph_building' ? '构建图谱中' : '待构建图谱', cls: st === 'graph_building' ? 'run' : 'idle', step: 0 } }
  marks[0] = 'd'
  if (!p.simulation_id) return { marks, label: '待准备环境', cls: 'idle', step: 1 }
  if (!run || run === 'idle' || sim === 'preparing') {   // 重新准备时，上一次推演的结果不再作数
    if (sim === 'failed') { marks[1] = 'x'; return { marks, label: '准备失败', cls: 'bad', step: 1 } }
    if (sim === 'preparing') { marks[1] = 'r'; return { marks, label: '准备环境中', cls: 'run', step: 1 } }
    if (sim !== 'ready') return { marks, label: '待准备环境', cls: 'idle', step: 1 }
    marks[1] = 'd'; return { marks, label: '待开始推演', cls: 'idle', step: 2 }
  }
  marks[1] = 'd'
  if (['starting', 'running', 'paused', 'stopping'].includes(run)) { marks[2] = 'r'; return { marks, label: run === 'stopping' ? '正在整理图谱' : '推演中', cls: 'run', step: 2 } }
  if (run === 'failed') { marks[2] = 'x'; return { marks, label: '推演失败', cls: 'bad', step: 2 } }
  marks[2] = 'd'
  if (!p.report_id) return { marks, label: run === 'stopped' && record?.error ? '提前结束，待生成报告' : '待生成报告', cls: 'idle', step: 3 }
  if (rep === 'failed') { marks[3] = 'x'; return { marks, label: '报告失败', cls: 'bad', step: 3 } }
  if (rep !== 'completed') { marks[3] = 'r'; return { marks, label: '生成报告中', cls: 'run', step: 3 } }
  marks[3] = 'd'; marks[4] = 'd'
  return { marks, label: '报告已完成', cls: 'ok', step: 4 }
}

export const ACTION_LABEL = {
  CREATE_POST: '发帖', CREATE_COMMENT: '评论', LIKE_POST: '点赞', DISLIKE_POST: '踩', REPOST: '转发', QUOTE_POST: '引用',
  LIKE_COMMENT: '赞评论', DISLIKE_COMMENT: '踩评论', FOLLOW: '关注', MUTE: '屏蔽', SEARCH_POSTS: '搜索', SEARCH_USER: '找人',
  TREND: '看热搜', REFRESH: '刷新', DO_NOTHING: '旁观'
}

export function initial(name) { return String(name || '?').trim().slice(0, 1).toUpperCase() }
