import {workspace} from '../workspace.js';
import {el} from '../dom.js';

const page = {
  title: '巡查复查与更正',
  module: '巡查复查单',
  caption: '巡查复查单',
  detail: '签认样条按实测时间串成巡查序列，用同面料其他旗的历史变化学出正常范围；相邻两次超界派复查单。晚到记录插入后原单停领并拆段复算。',
  path: '/patrol_reviews/tickets',
  columns: [
    {name:'code', label:'复查单号'},
    {name:'flag', label:'旗面'},
    {name:'left_sample', label:'前次样条'},
    {name:'right_sample', label:'后次样条'},
    {name:'left_at', label:'前次实测'},
    {name:'right_at', label:'后次实测'},
    {name:'status', label:'状态'},
    {name:'origin', label:'来源'},
    {name:'parent_code', label:'原单'},
    {name:'claimed_by', label:'领取人'},
    {name:'score', label:'超界倍数'},
  ],
  layout: 'stack',
  view: 'table',
  actions: [
    {
      name: 'claim_ticket',
      label: '领取复查单',
      path: '/patrol_reviews/claim-ticket',
      fields: [{name:'ticket', label:'复查单号', kind:'text', initial:'RV-'}],
      help: '领取后若因晚到记录被拆分，原单留档，并向你发一张更正单。',
      roles: ['reviewer'],
      success: '已领取',
    },
    {
      name: 'recompute',
      label: '复算巡查并按最新相邻派单',
      path: '/patrol_reviews/recompute',
      fields: [
        {name:'flag', label:'旗面号（留空则全部）', kind:'text', initial:'', optional:true},
        {name:'token', label:'续跑作业号（可选）', kind:'text', initial:'', optional:true},
      ],
      help: '可重复执行；中断后用同一作业号续跑，不会新增待办。',
      roles: ['operator', 'reviewer'],
      after: 'recompute-preview',
      success: '复算完成',
    },
  ],
};

export const {title} = page;
export const key = 'patrol_reviews';

const TICKET_STATES = {pending:'待领取', claimed:'已领取', suspended:'已停领',
  archived:'已留档', cancelled:'已撤换'};
const ORIGINS = {patrol:'巡查发现', split:'拆分复算'};
const stamp = value => value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '—';

page.formatters = {
  status: value => TICKET_STATES[value] || value,
  origin: value => ORIGINS[value] || value,
  left_at: stamp,
  right_at: stamp,
  score: value => typeof value === 'number' ? value.toFixed(2) + '×' : '—',
};

export async function render(root, role) {
  await workspace(root, role, page);
}
