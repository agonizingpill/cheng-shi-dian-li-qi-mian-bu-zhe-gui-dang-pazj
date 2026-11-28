import {workspace} from '../workspace.js';
import {el} from '../dom.js';

const page = {
  title: '更正单与巡查判定',
  module: '巡查更正',
  caption: '更正单',
  detail: '原复查单被领取后遇到晚到记录，会停领留档并向原保管员发更正单，逐段说明拆分后各段是否需要复查。',
  path: '/patrol_reviews/corrections',
  columns: [
    {name:'code', label:'更正单号'},
    {name:'ticket_code', label:'原复查单'},
    {name:'holder', label:'原保管员'},
    {name:'flag', label:'旗面'},
    {name:'inserted_sample', label:'晚到记录'},
    {name:'left_sample', label:'原前次'},
    {name:'right_sample', label:'原后次'},
    {name:'note', label:'逐段说明'},
  ],
  layout: 'split',
  view: 'grid',
  actions: [
    {
      name: 'recompute_one',
      label: '复算单面旗',
      path: '/patrol_reviews/recompute',
      fields: [{name:'flag', label:'旗面号', kind:'text', initial:'FLAG-B2'}],
      help: '只复算一面旗，便于排查。',
      roles: ['operator', 'reviewer'],
      after: 'recompute-preview',
      success: '复算完成',
    },
  ],
};

export const {title} = page;
export const key = 'patrol_corrections';

page.formatters = {
  note: value => el('div', {class:'note'}, value || '—'),
  left_required: value => value ? '需要复查' : '无需复查',
  right_required: value => value ? '需要复查' : '无需复查',
};

export async function render(root, role) {
  await workspace(root, role, page);
}
