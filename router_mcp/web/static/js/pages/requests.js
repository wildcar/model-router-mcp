// «Заявки»: what projects ask for with their tokens (ADR-0011, wave E).
//
// A request opens as now against asked. The operator may edit either before
// approving: the list and the number on the card are what will be applied, and
// the project sees the difference. Every call here is a plain
// `/api/v1/requests` request, so an agent signed in to the console can work
// the queue without the screen.
//
// Words a project typed are data: they are set as text, never as markup.

import { api } from '../core/api.js';
import { el, row, clear, toast } from '../core/dom.js';
import { localTime, rub } from '../core/format.js';
import { readParams, writeParams } from '../core/state.js';

const $ = (id) => document.getElementById(id);

const KIND_WORDS = { models: 'модели', limit: 'лимит', message: 'вопрос' };
const STATUS_WORDS = {
  open: ['ждёт решения', 'warn'],
  approved: ['одобрена', 'ok'],
  changed: ['одобрена с изменениями', 'ok'],
  rejected: ['отклонена', 'muted'],
  withdrawn: ['отозвана проектом', 'muted'],
};
const AUTHOR_WORDS = { project: 'проект', admin: 'администратор' };
const SEARCH_LIMIT = 20;

let requests = [];
let card = null;       // the open request, as the API returned it
let add = [];          // models the approval will grant, as edited here
let remove = [];       // models it will take away
let limit = '';        // the limit field as typed; '' is no limit
// The decision's words, kept over a redraw that adding a model causes.
let words = '';
let registry = null;   // every active registry row, fetched on first use

const when = (iso) => (iso ? localTime(iso) : '—');
const pairKey = (m) => `${m.provider}\u0000${m.model_id}`;
const pairOf = (m) => ({ provider: m.provider, model_id: m.model_id });
const names = (models) => models.map((m) => `${m.provider} / ${m.model_id}`).join(', ');
const limitWords = (value) => (value === null || value === undefined
  ? 'без лимита' : `${rub(value)} в месяц`);

function stateCell(request) {
  const [word, cls] = STATUS_WORDS[request.status] || [request.status, ''];
  if (request.status === 'open' && !request.waiting) {
    return { text: 'ждёт ответа проекта', className: 'muted' };
  }
  if (request.opened_by === 'admin') return { text: 'изменено администратором', className: 'muted' };
  return { text: word, className: cls };
}

function subject(request) {
  const asked = request.asked || {};
  const parts = [];
  if (asked.models_add?.length) parts.push(`добавить: ${asked.models_add.length}`);
  if (asked.models_remove?.length) parts.push(`убрать: ${asked.models_remove.length}`);
  if ('limit_rub' in asked) parts.push(limitWords(asked.limit_rub));
  const kind = KIND_WORDS[request.kind] || request.kind;
  return parts.length ? `${kind}, ${parts.join(', ')}` : kind;
}

// --- the queue --------------------------------------------------------------
function renderList(waiting) {
  const body = document.querySelector('#requests tbody');
  clear(body);
  for (const request of requests) {
    const tr = row([
      { text: request.id, className: 'num' },
      { text: request.project_id, className: 'mono' },
      subject(request),
      stateCell(request),
      when(request.created_at),
      request.last_message_at
        ? `${AUTHOR_WORDS[request.last_author] || request.last_author}, ${when(request.last_message_at)}`
        : { text: '—', className: 'muted' },
    ]);
    if (card && card.request.id === request.id) tr.classList.add('selected');
    tr.addEventListener('click', () => {
      open(request.id).catch((error) => toast(error.message, true));
    });
    body.appendChild(tr);
  }
  $('count').textContent = `заявок: ${requests.length}`
    + (waiting ? `, ждут вашего ответа: ${waiting}` : '');
  const counter = $('nav-requests');
  if (counter) counter.textContent = waiting ? ` ${waiting}` : '';
  $('empty').hidden = requests.length > 0;
  $('empty').textContent = $('filter').value === 'open'
    ? 'Открытых заявок нет.' : 'Заявок пока не было.';
}

async function load() {
  const status = $('filter').value;
  const answer = await api(status ? `/requests?status=${status}` : '/requests');
  requests = answer.items;
  renderList(answer.waiting);
}

function show(answer) {
  card = answer;
  add = [...card.models_add];
  remove = [...card.models_remove];
  const asked = card.request.asked || {};
  limit = asked.limit_rub === null || asked.limit_rub === undefined ? '' : String(asked.limit_rub);
  words = '';
}

async function open(requestId) {
  show(await api(`/requests/${requestId}`));
  writeParams({ ...readParams(), request: requestId });
  await load();
  renderCard();
}

async function change(path, body, done) {
  try {
    show(await api(`/requests/${card.request.id}/${path}`, { method: 'POST', body }));
    await load();
    renderCard();
    toast(done);
  } catch (error) {
    toast(error.message, true);
  }
}

// --- the card ---------------------------------------------------------------
function field(label, input, hint) {
  const wrap = el('label', label, { className: 'grow' });
  wrap.appendChild(input);
  if (hint) wrap.appendChild(el('span', hint, { className: 'under' }));
  return wrap;
}

// A list of models with a cross on each. A name the registry does not have is
// marked: approval refuses it, so it is seen before the button is pressed.
function chips(id, models, locked, onRemove) {
  const host = el('div', undefined, { id, className: 'chips' });
  for (const model of models) {
    const missing = model.in_registry === false;
    const chip = el('span', `${model.provider} / ${model.model_id}`
      + (missing ? ', нет в реестре' : '')
      + (model.fenced ? ', за периметром' : ''), {
      className: missing || model.fenced ? 'chip mono warn' : 'chip mono',
      title: model.fenced
        ? 'Проект работает только внутри периметра: роутер откажет ему в этой модели' : '',
    });
    if (!locked) {
      chip.appendChild(el('button', '×', {
        className: 'chip-x', title: 'Убрать из списка', onClick: () => onRemove(model),
      }));
    }
    host.appendChild(chip);
  }
  return host;
}

function modelSearch() {
  const host = el('div');
  const taken = new Set([...add, ...card.now.models].map(pairKey));
  const box = el('input', undefined, { id: 'model-search' });
  box.type = 'search';
  box.autocomplete = 'off';
  box.placeholder = 'model_id или название';
  const results = el('div', undefined, { id: 'model-results' });
  const draw = () => {
    clear(results);
    const needle = box.value.trim().toLowerCase();
    if (!needle) return;
    const found = (registry || []).filter((m) => !taken.has(pairKey(m))
      && [m.model_id, m.display_name || '', m.provider]
        .some((text) => text.toLowerCase().includes(needle)));
    if (!found.length) {
      results.appendChild(el('p', 'В реестре ничего не нашлось.', { className: 'hint' }));
      return;
    }
    const table = el('table');
    const body = el('tbody');
    for (const model of found.slice(0, SEARCH_LIMIT)) {
      const tr = row([
        { text: model.provider, className: 'mono' },
        { text: model.model_id, className: 'mono trunc', title: model.display_name || '' },
        { text: (model.tasks || []).join(', '), className: 'muted' },
      ]);
      const cell = el('td');
      cell.appendChild(el('button', 'Добавить', {
        className: 'small',
        onClick: () => { add = [...add, model]; renderCard(); },
      }));
      tr.appendChild(cell);
      body.appendChild(tr);
    }
    table.appendChild(body);
    results.appendChild(table);
    if (found.length > SEARCH_LIMIT) {
      results.appendChild(el('p',
        `Показаны первые ${SEARCH_LIMIT} из ${found.length}. Уточните запрос.`,
        { className: 'hint' }));
    }
  };
  box.addEventListener('input', async () => {
    if (registry === null) {
      registry = [];
      try {
        const answer = await api('/registry/models?state=active');
        registry = answer.items.map((m) => ({
          provider: m.service_provider, model_id: m.model_id,
          display_name: m.display_name, tasks: m.tasks,
        }));
      } catch (error) {
        registry = null;
        toast(error.message, true);
        return;
      }
    }
    draw();
  });
  const finder = el('div', undefined, { className: 'row fields' });
  finder.appendChild(field('Добавить из реестра', box));
  host.appendChild(finder);
  host.appendChild(results);
  return host;
}

function changeBlock(request) {
  const block = el('fieldset', undefined, { className: 'block' });
  const locked = request.status !== 'open';
  block.appendChild(el('legend', 'Что меняется'));
  const now = card.now;
  block.appendChild(el('p',
    `Сейчас у проекта моделей: ${now.models.length}, лимит: ${limitWords(now.limit_rub)}.`,
    { className: 'hint', id: 'now', title: names(now.models) }));

  const money = 'limit_rub' in (request.asked || {});
  if (request.kind === 'message' && !locked) {
    block.appendChild(el('p',
      'Проект задал вопрос. Ответьте в переписке. Если решение в том, чтобы выдать '
      + 'модель, добавьте её здесь и одобрите заявку.', { className: 'hint' }));
  }
  if (add.length || (!locked && request.kind !== 'limit')) {
    block.appendChild(el('h4', locked ? 'Просил добавить' : 'Добавить'));
    block.appendChild(chips('add', add, locked,
      (model) => { add = add.filter((m) => pairKey(m) !== pairKey(model)); renderCard(); }));
    if (!locked) block.appendChild(modelSearch());
  }
  if (remove.length) {
    block.appendChild(el('h4', locked ? 'Просил убрать' : 'Убрать'));
    block.appendChild(chips('remove', remove, locked,
      (model) => { remove = remove.filter((m) => pairKey(m) !== pairKey(model)); renderCard(); }));
  }
  if (money && locked) {
    block.appendChild(el('p', `Просил лимит: ${limitWords(request.asked.limit_rub)}.`));
  } else if (money) {
    const input = el('input', undefined, { id: 'limit' });
    input.type = 'number';
    input.min = '0';
    input.step = 'any';
    input.value = limit;
    input.placeholder = 'без лимита';
    input.addEventListener('input', () => { limit = input.value; });
    const line = el('div', undefined, { className: 'row fields' });
    line.appendChild(field('Новый лимит в месяц, ₽', input,
      'Здесь то, о чём просит проект. Пусто: без лимита.'));
    block.appendChild(line);
  }
  if (locked) block.appendChild(outcome(request));
  return block;
}

// What came of it, which may differ from what was asked.
function outcome(request) {
  const box = el('div', undefined, { id: 'outcome' });
  const granted = request.granted;
  if (request.status === 'rejected' || request.status === 'withdrawn' || !granted) {
    if (request.status !== 'open') {
      box.appendChild(el('p', 'У проекта ничего не изменилось.', { className: 'hint' }));
    }
    return box;
  }
  box.appendChild(el('h4', 'Сделано'));
  if (granted.models_add?.length) box.appendChild(el('p', `Добавлены: ${names(granted.models_add)}`));
  if (granted.models_remove?.length) box.appendChild(el('p', `Убраны: ${names(granted.models_remove)}`));
  if ('limit_rub' in granted) box.appendChild(el('p', `Лимит: ${limitWords(granted.limit_rub)}`));
  return box;
}

function threadBlock(request) {
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Переписка'));
  if (card.messages.length) {
    const list = el('div', undefined, { id: 'thread' });
    for (const message of card.messages) {
      const own = message.author === 'admin';
      const who = own ? (message.author_name || 'администратор') : 'проект';
      const item = el('div', undefined, { className: own ? 'thread-item own' : 'thread-item' });
      item.appendChild(el('div', `${who} · ${when(message.created_at)}`, { className: 'under' }));
      item.appendChild(el('p', message.text, { className: 'thread-text' }));
      list.appendChild(item);
    }
    block.appendChild(list);
  } else {
    block.appendChild(el('p', 'Сообщений нет.', { className: 'hint' }));
  }
  if (request.status !== 'open') return block;

  const text = el('textarea', undefined, { id: 'reply' });
  text.rows = 3;
  text.value = words;
  text.addEventListener('input', () => { words = text.value; });
  block.appendChild(field('Сообщение проекту', text,
    'Его можно отправить отдельно, как вопрос, или вместе с решением. Для отказа оно '
    + 'обязательно.'));
  const { server, to } = card.letters;
  block.appendChild(el('div', server && to
    ? `Проект прочитает его в заявке и получит письмом на ${to}.`
    : `Проект прочитает его в заявке. Письма не будет: ${server
      ? 'у проекта нет почты для связи' : 'почтовый сервер не настроен'}.`,
  { className: server && to ? 'under' : 'under warn', id: 'letters' }));

  const actions = el('div', undefined, { className: 'row' });
  actions.appendChild(el('button', 'Одобрить', {
    id: 'approve', className: 'primary', onClick: () => approve(request),
  }));
  actions.appendChild(el('button', 'Отправить сообщение', {
    id: 'send',
    onClick: () => {
      if (!words.trim()) { toast('Напишите сообщение', true); return; }
      change('messages', { text: words }, 'Сообщение отправлено');
    },
  }));
  actions.appendChild(el('button', 'Отклонить', {
    id: 'reject',
    className: 'danger',
    onClick: () => {
      if (!words.trim()) { toast('Напишите причину отказа', true); return; }
      if (!window.confirm(`Отклонить заявку №${request.id}?`)) return;
      change('reject', { message: words }, 'Заявка отклонена');
    },
  }));
  block.appendChild(actions);
  return block;
}

function approve(request) {
  const body = { message: words.trim() || null };
  if (request.kind !== 'limit') {
    body.models_add = add.map(pairOf);
    body.models_remove = remove.map(pairOf);
  }
  if ('limit_rub' in (request.asked || {})) {
    body.limit_rub = String(limit).trim() === '' ? null : Number(limit);
  }
  const what = [];
  if (add.length) what.push(`добавить моделей: ${add.length}`);
  if (remove.length) what.push(`убрать: ${remove.length}`);
  if ('limit_rub' in body) what.push(`лимит: ${limitWords(body.limit_rub)}`);
  const ask = what.length
    ? `Одобрить заявку №${request.id}? Проекту ${request.project_id}: ${what.join(', ')}.`
    : `Закрыть заявку №${request.id} без изменений?`;
  if (!window.confirm(ask)) return;
  change('approve', body, 'Заявка одобрена');
}

function renderCard() {
  const host = $('card');
  clear(host);
  host.hidden = !card;
  if (!card) return;
  const { request, project } = card;
  host.appendChild(el('h2', `Заявка №${request.id}: ${stateCell(request).text}`));
  const facts = el('p', `${KIND_WORDS[request.kind] || request.kind} · создана ${when(request.created_at)}`
    + (request.resolved_at
      ? ` · закрыта ${when(request.resolved_at)}${request.resolved_by ? `, ${request.resolved_by}` : ''}` : '')
    + ' · проект ', { className: 'hint' });
  facts.appendChild(el('a', project.name,
    { href: `/projects?project=${encodeURIComponent(project.id)}` }));
  host.appendChild(facts);
  if (project.problem) {
    host.appendChild(el('p', 'Проект сейчас не может обращаться к роутеру: он не в работе '
      + 'или его срок истёк.', { className: 'hint warn' }));
  }
  host.appendChild(changeBlock(request));
  host.appendChild(threadBlock(request));
}

// --- wiring -----------------------------------------------------------------
$('reload').addEventListener('click', () => {
  load()
    .then(() => (card ? open(card.request.id) : null))
    .catch((error) => toast(error.message, true));
});
$('filter').addEventListener('change', () => {
  load().catch((error) => toast(error.message, true));
});

load()
  .then(() => {
    // A link from a notice or a project card may name a closed request, which
    // the open queue does not list.
    const wanted = Number(readParams().request);
    return wanted ? open(wanted) : null;
  })
  .catch((error) => toast(`Не удалось загрузить заявки: ${error.message}`, true));
