import {awaitCompute, request} from './api.js';
import {el, display} from './dom.js';
import {COMPUTE_STATES, evidence} from './store.js';
import {status} from './widgets.js';

const fallback = field => field.kind === 'token' ? evidence.get() : field.initial;
function recomputeSummary(run) {
  const scopes = Array.isArray(run) ? run : (run.results || [run]);
  const parts = scopes.map(scope => {
    const dispatched = scope.dispatched?.length ?? 0;
    const split = scope.split?.length ?? 0;
    const suffix = scope.insufficient_reference ? '（同面料参照不足，未派单）' : '';
    return scope.flag + '：新派 ' + dispatched + ' 张，拆分 ' + split + ' 张' + suffix;
  });
  const token = !Array.isArray(run) && run.token ? ' · 作业号 ' + run.token : '';
  return '复算完成' + token + ' · ' + parts.join('；');
}
function input(field) {
  if (field.kind === 'bool') return el('select', {name:field.name},
    el('option',{value:'true', selected:fallback(field) === true ? '' : undefined},'是'),
    el('option',{value:'false', selected:fallback(field) === false ? '' : undefined},'否'));
  if (field.kind === 'json') return el('textarea', {name:field.name, required:''}, JSON.stringify(fallback(field), null, 2));
  const type = field.kind === 'datetime' ? 'datetime-local' : ['int','float'].includes(field.kind) ? 'number' : 'text';
  const value = field.kind === 'datetime' && fallback(field) ? new Date(fallback(field)).toISOString().slice(0,16) : fallback(field);
  return el('input',{name:field.name, required:field.optional ? undefined : '', type,
    step:field.kind === 'float' ? 'any' : undefined, value:value ?? ''});
}
function parse(form, fields) {
  const data = new FormData(form);
  return Object.fromEntries(fields.map(field => {
    const raw = data.get(field.name);
    if (field.optional && (raw === '' || raw === null)) return [field.name, null];
    if (field.kind === 'datetime') return [field.name, new Date(raw).toISOString()];
    const convert = ['int','float'].includes(field.kind) ? Number :
      ['bool','json'].includes(field.kind) ? JSON.parse : String;
    return [field.name, convert(raw)];
  }));
}
export function actionForm(action, refresh) {
  const notice = status('');
  const button = el('button', {type:'submit'}, action.label);
  const form = el('form', {class:'action', id:action.name},
    el('h3',{},action.label), el('p',{},action.help),
    el('div',{class:'fields'},action.fields.map(field => el('label',{},
      el('span',{},field.label), input(field)))),
    button, notice);
  form.addEventListener('submit',async event => {
    event.preventDefault();
    button.disabled = true;
    notice.className = 'status';
    try {
      const data = await request(action.path, parse(form, action.fields));
      if (action.after === 'recompute-preview' && data && !data.error) {
        notice.textContent = recomputeSummary(data);
      } else if (data.token && data.status === 'queued') {
        evidence.save(data.token);
        const result = await awaitCompute(data.token, current => {
          notice.textContent = COMPUTE_STATES[current.status] || current.status;
        });
        if (result.status === 'rejected') throw new Error(result.detail);
        notice.textContent = '任务 ' + data.token + ' · ' + display(result.result);
      } else {
        notice.textContent = action.success + ' · ' + display(data.code ?? data.status);
      }
      notice.classList.add('ok');
      await refresh();
    } catch (error) {
      notice.textContent = error.message;
      notice.classList.add('error');
    } finally { button.disabled = false; }
  });
  return form;
}
