// «Приглашения»: how a project that does not exist yet asks to (ADR-0011, §7a).
//
// The administrator issues a one-time link. Whoever holds it fills in an
// application, asks questions in a thread and, once approved, collects the
// project's token at the same link. This screen is the administrator's half:
// issue, offer models, read and edit the application, answer, decide.
//
// Three rules of the screen. The link is shown once, at the moment it is
// issued, like a token: the router keeps a fingerprint. The token is never
// shown here at all: it goes to the holder of the link and to nobody else.
// And every call this screen makes is a plain `/api/v1/invites` request, so
// an agent signed in to the console can do the same work without the screen.

import { api } from '../core/api.js';
import { el, row, clear, toast } from '../core/dom.js';
import { localTime, PERIMETERS } from '../core/format.js';
import { readParams, writeParams } from '../core/state.js';

const $ = (id) => document.getElementById(id);

const STATE_WORDS = {
  open: ['заполняется', 'muted'],
  submitted: ['ждёт решения', 'warn'],
  approved: ['одобрено, токен не забран', 'ok'],
  claimed: ['токен забран', 'ok'],
  rejected: ['отклонено', 'muted'],
  revoked: ['отозвано', 'muted'],
  expired: ['срок истёк', 'warn'],
};
const AUTHOR_WORDS = { applicant: 'заявитель', admin: 'администратор' };
const SEARCH_LIMIT = 20;

let invites = [];
let card = null;           // the open invitation, as the API returned it
let link = null;           // the link just issued, until the card is reopened
let registry = null;       // every active registry row, fetched on first use
// The application as the administrator is editing it: what was typed and the
// models picked, so a redraw after adding a model loses nothing.
let draft = null;

const when = (iso) => (iso ? localTime(iso) : '—');
const pairKey = (m) => `${m.provider}\u0000${m.model_id}`;
const pairOf = (m) => ({ provider: m.provider, model_id: m.model_id });
const editable = () => card && ['open', 'submitted'].includes(card.invite.status);

function stateCell(invite) {
  const [word, cls] = STATE_WORDS[invite.state] || [invite.state, ''];
  // Somebody is waiting for an answer: said in the same cell, so the list can
  // be read top to bottom for what needs doing.
  const text = invite.waiting && invite.state !== 'submitted' ? `${word}, есть вопрос` : word;
  return { text, className: invite.waiting ? 'warn' : cls };
}

// --- the list ---------------------------------------------------------------
function renderList() {
  const body = document.querySelector('#invites tbody');
  clear(body);
  for (const invite of invites) {
    const tr = row([
      { text: invite.id, className: 'num' },
      invite.note || '—',
      { text: invite.project_id || invite.name || '—', className: invite.project_id ? 'mono' : '' },
      stateCell(invite),
      when(invite.expires_at),
      invite.last_message_at
        ? `${AUTHOR_WORDS[invite.last_author] || invite.last_author}, ${when(invite.last_message_at)}`
        : { text: '—', className: 'muted' },
    ]);
    if (card && card.invite.id === invite.id) tr.classList.add('selected');
    tr.addEventListener('click', () => open(invite.id));
    body.appendChild(tr);
  }
  const waiting = invites.filter((invite) => invite.waiting).length;
  $('count').textContent = `приглашений: ${invites.length}`
    + (waiting ? `, ждут ответа: ${waiting}` : '');
  $('empty').hidden = invites.length > 0;
}

async function load() {
  invites = (await api('/invites')).items;
  renderList();
}

async function open(inviteId) {
  card = await api(`/invites/${inviteId}`);
  link = null;
  draft = null;
  writeParams({ ...readParams(), invite: inviteId });
  renderList();
  renderCard();
}

// One round trip per change: the answer is the card as it now is.
async function change(request, done) {
  try {
    const answer = await request();
    if (answer && answer.invite) card = answer;
    if (answer && answer.code) link = answer;
    await load();
    renderCard();
    if (done) toast(done);
    return answer;
  } catch (error) {
    toast(problem(error), true);
    return null;
  }
}

// The service names a bad field in English, for programs. Here it is named
// the way the form names it.
function problem(error) {
  const name = error.hint && error.hint.field;
  const spec = name && card ? card.fields.find((f) => f.name === name) : null;
  return spec ? `Поле «${spec.label}»: ${error.message}` : error.message;
}

const patch = (body, done) => change(
  () => api(`/invites/${card.invite.id}`, { method: 'PATCH', body }), done,
);

// --- the card ---------------------------------------------------------------
function field(label, input, hint) {
  const wrap = el('label', label, { className: 'grow' });
  wrap.appendChild(input);
  if (hint) wrap.appendChild(el('span', hint, { className: 'under' }));
  return wrap;
}

function textInput(value, type = 'text') {
  const input = el('input');
  input.type = type;
  input.value = value === undefined || value === null ? '' : value;
  input.autocomplete = 'off';
  return input;
}

function linkBlock() {
  // The only moment the link exists in clear.
  const url = `${window.location.origin}${link.path}`;
  const box = el('div', undefined, { className: 'live' });
  box.appendChild(el('div', 'Ссылка-приглашение. Она показана один раз.', { className: 'warn' }));
  box.appendChild(el('pre', url, { className: 'mono', id: 'issued-link' }));
  const tools = el('div', undefined, { className: 'row' });
  tools.appendChild(el('button', 'Копировать', {
    onClick: () => {
      navigator.clipboard?.writeText(url);
      toast('Ссылка скопирована');
    },
  }));
  box.appendChild(tools);
  box.appendChild(el('div',
    'Отдайте её тому, кого приглашаете. По ней открывается страница заявки, а агент '
    + 'читает то же самое в JSON. В роутере остаётся только отпечаток: если ссылка '
    + 'потеряна или попала не туда, выпустите новую, старая перестанет работать. '
    + 'Если роутер стоит во внутренней сети, предупредите: открывать ссылку надо из '
    + 'неё и мимо прокси, агенту для этого добавляют адрес в NO_PROXY.',
    { className: 'under' }));
  return box;
}

function inviteBlock(invite) {
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Приглашение'));
  if (link) block.appendChild(linkBlock());

  const facts = [
    `ссылка ${invite.prefix}…`,
    `создано ${when(invite.created_at)}${invite.created_by ? `, ${invite.created_by}` : ''}`,
    `действует до ${when(invite.expires_at)}`,
  ];
  if (invite.submitted_at) facts.push(`заявка подана ${when(invite.submitted_at)}`);
  if (invite.resolved_at) facts.push(`решение ${when(invite.resolved_at)}`);
  if (invite.claimed_at) facts.push(`токен забран ${when(invite.claimed_at)}`);
  block.appendChild(el('p', facts.join(' · '), { className: 'hint' }));

  const note = textInput(invite.note);
  note.maxLength = 500;
  const days = textInput(7, 'number');
  days.min = 1;
  days.max = 90;
  const live = ['open', 'submitted', 'approved'].includes(invite.status);
  const fields = el('div', undefined, { className: 'row fields' });
  fields.appendChild(field('Кому, для себя', note));
  if (live) fields.appendChild(field('Продлить, дней от сегодня', days));
  block.appendChild(fields);

  const actions = el('div', undefined, { className: 'row' });
  actions.appendChild(el('button', 'Сохранить заметку', {
    onClick: () => patch({ note: note.value }, 'Заметка сохранена'),
  }));
  if (live) {
    actions.appendChild(el('button', 'Продлить', {
      onClick: () => patch({ days: Number(days.value) }, 'Срок продлён'),
    }));
    actions.appendChild(el('button', 'Новая ссылка', {
      id: 'new-link',
      onClick: () => {
        if (!window.confirm('Выпустить новую ссылку? Прежняя сразу перестанет работать.')) return;
        change(() => api(`/invites/${invite.id}/link`, { method: 'POST' }), 'Ссылка выпущена');
      },
    }));
    actions.appendChild(el('button', 'Отозвать', {
      className: 'danger',
      onClick: () => {
        const ask = 'Отозвать приглашение? Ссылка перестанет открываться. '
          + (invite.status === 'approved'
            ? 'Проект, созданный одобрением, останется: токен ему тогда выдаётся на его карточке.'
            : 'Заявка и переписка останутся здесь.');
        if (!window.confirm(ask)) return;
        change(() => api(`/invites/${invite.id}`, { method: 'DELETE' }), 'Приглашение отозвано');
      },
    }));
  }
  block.appendChild(actions);
  return block;
}

async function loadRegistry() {
  if (registry !== null) return true;
  registry = [];
  try {
    const answer = await api('/registry/models?state=active');
    registry = answer.items.map((m) => ({
      provider: m.service_provider,
      model_id: m.model_id,
      display_name: m.display_name,
      tasks: m.tasks,
    }));
    return true;
  } catch (error) {
    registry = null;
    toast(error.message, true);
    return false;
  }
}

// A list of models with a search to add to it. Used twice: what the
// invitation offers, and what the application asks for.
function modelPicker(id, models, { locked, onChange, emptyWords }) {
  const host = el('div', undefined, { id });
  const chips = el('div', undefined, { className: 'chips' });
  for (const model of models) {
    const chip = el('span', `${model.provider} / ${model.model_id}`, {
      className: model.is_active === false ? 'chip mono warn' : 'chip mono',
      title: model.is_active === false ? 'Строки больше нет в реестре или она снята' : '',
    });
    if (!locked) {
      chip.appendChild(el('button', '×', {
        className: 'chip-x',
        title: 'Убрать',
        onClick: () => onChange(models.filter((m) => pairKey(m) !== pairKey(model))),
      }));
    }
    chips.appendChild(chip);
  }
  if (models.length) host.appendChild(chips);
  else host.appendChild(el('p', emptyWords, { className: 'hint' }));
  if (locked) return host;

  const taken = new Set(models.map(pairKey));
  const box = textInput('', 'search');
  box.placeholder = 'model_id или название';
  const results = el('div');
  const draw = () => {
    clear(results);
    const needle = box.value.trim().toLowerCase();
    if (!needle) return;
    const found = (registry || []).filter((m) => !taken.has(pairKey(m))
      && (m.model_id.toLowerCase().includes(needle)
        || (m.display_name || '').toLowerCase().includes(needle)
        || m.provider.toLowerCase().includes(needle)));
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
      const action = el('td');
      action.appendChild(el('button', 'Добавить', {
        className: 'small',
        onClick: () => onChange([...models, model]),
      }));
      tr.appendChild(action);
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
    if (await loadRegistry()) draw();
  });
  const finder = el('div', undefined, { className: 'row fields' });
  finder.appendChild(field('Добавить из реестра', box));
  host.appendChild(finder);
  host.appendChild(results);
  return host;
}

function offeredBlock() {
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Что предложить'));
  block.appendChild(modelPicker('offered', card.offered, {
    locked: !editable(),
    emptyWords: 'Список пуст: заявитель опишет задачу словами, модели подберёте вы.',
    onChange: (models) => patch({ offered: models.map(pairOf) }, 'Список предложенных моделей сохранён'),
  }));
  block.appendChild(el('div',
    'Эти модели заявитель увидит по ссылке и сможет отметить нужные. Кроме них он '
    + 'об установке не узнаёт ничего.',
    { className: 'under' }));
  return block;
}

function applicationBlock(invite) {
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Заявка'));
  const locked = !editable();
  if (draft === null) draft = { ...card.application, models: [...(card.application.models || [])] };

  if (!locked && card.missing.length) {
    const labels = Object.fromEntries(card.fields.map((f) => [f.name, f.label]));
    block.appendChild(el('p',
      `Заявителю осталось заполнить: ${card.missing.map((n) => labels[n] || n).join(', ')}.`,
      { className: 'hint', id: 'missing' }));
  }

  const inputs = {};
  const fields = el('div', undefined, { className: 'row fields' });
  for (const spec of card.fields) {
    if (spec.name === 'models') continue;
    const value = draft[spec.name];
    let input;
    if (spec.name === 'perimeter') {
      input = el('select');
      for (const [val, words] of [['', 'не отвечено'],
        ...Object.entries(PERIMETERS).map(([key, p]) => [key, p.border])]) {
        const option = el('option', words);
        option.value = val;
        input.appendChild(option);
      }
      input.value = value || '';
    } else if (spec.name === 'tasks') {
      input = textInput((value || []).join(', '));
      input.placeholder = 'text-to-text, image-to-text';
    } else if (spec.name === 'purpose') {
      input = el('textarea');
      input.rows = 3;
      input.value = value || '';
    } else {
      input = textInput(value, spec.name === 'expires_at' ? 'date' : 'text');
    }
    input.disabled = locked;
    input.dataset.field = spec.name;
    input.addEventListener('input', () => { draft[spec.name] = readInput(spec.name, input); });
    input.addEventListener('change', () => { draft[spec.name] = readInput(spec.name, input); });
    inputs[spec.name] = input;
    fields.appendChild(field(spec.label, input,
      spec.name === 'project_id' ? 'Латиница, цифры и дефис. Поменять потом нельзя.' : ''));
  }
  block.appendChild(fields);

  block.appendChild(el('h4', locked ? 'Модели' : 'Модели, которые получит проект'));
  block.appendChild(modelPicker('asked', draft.models, {
    locked,
    emptyWords: locked ? 'Моделей нет.' : 'Заявитель моделей не выбрал. Добавьте сами или '
      + 'одобрите без моделей и выдайте их позже на карточке проекта.',
    onChange: (models) => { draft.models = models; renderCard(); },
  }));

  if (invite.status === 'approved' || invite.status === 'claimed') {
    const made = el('p', 'Проект создан: ', { className: 'hint' });
    made.appendChild(el('a', invite.project_id,
      { href: `/projects?project=${encodeURIComponent(invite.project_id)}`, className: 'mono' }));
    made.appendChild(document.createTextNode(invite.status === 'claimed'
      ? '. Токен забран по ссылке.' : '. Токен ждёт, пока его заберут по ссылке.'));
    block.appendChild(made);
  }
  if (locked) return block;

  const body = () => {
    const out = {};
    for (const spec of card.fields) {
      if (spec.name === 'models') continue;
      out[spec.name] = readInput(spec.name, inputs[spec.name]);
    }
    out.models = draft.models.map(pairOf);
    return out;
  };
  const message = el('textarea');
  message.rows = 2;
  message.id = 'decision-message';
  message.placeholder = 'необязательно: слово заявителю вместе с решением';
  block.appendChild(field('Сообщение к решению', message));
  // The administrator's alone: the applicant neither sees nor sets it. Typed
  // here so the project has its limit before a token can be collected.
  const limit = el('input');
  limit.type = 'number';
  limit.min = '0';
  limit.step = 'any';
  limit.id = 'decision-limit';
  limit.placeholder = 'без лимита';
  block.appendChild(field('Лимит в месяц при одобрении, ₽', limit,
    'Сколько рублей проект может потратить за календарный месяц. Пусто: без лимита, '
    + 'его можно задать позже в карточке проекта.'));

  const actions = el('div', undefined, { className: 'row' });
  actions.appendChild(el('button', 'Сохранить заявку', {
    onClick: () => { const application = body(); draft = null; patch({ application }, 'Заявка сохранена'); },
  }));
  actions.appendChild(el('button', 'Одобрить', {
    id: 'approve',
    className: 'primary',
    onClick: () => {
      const application = body();
      if (!application.project_id) {
        toast('Задайте идентификатор проекта', true);
        return;
      }
      const ask = `Создать проект ${application.project_id} и выдать ему моделей: `
        + `${application.models.length}? Токен заявитель заберёт по ссылке сам.`;
      if (!window.confirm(ask)) return;
      change(async () => {
        const typed = String(limit.value).trim();
        const answer = await api(`/invites/${invite.id}/approve`, {
          method: 'POST',
          body: {
            application,
            message: message.value || null,
            ...(typed === '' ? {} : { limit_rub: Number(typed) }),
          },
        });
        draft = null;
        return answer;
      }, `Проект ${application.project_id} создан`);
    },
  }));
  actions.appendChild(el('button', 'Отклонить', {
    className: 'danger',
    onClick: () => {
      if (!window.confirm('Отклонить заявку? Заявитель увидит это по ссылке вместе с сообщением.')) return;
      change(async () => {
        const answer = await api(`/invites/${invite.id}/reject`,
          { method: 'POST', body: { message: message.value || null } });
        draft = null;
        return answer;
      }, 'Заявка отклонена');
    },
  }));
  block.appendChild(actions);
  return block;
}

function readInput(name, input) {
  if (name === 'tasks') {
    const tasks = input.value.split(',').map((t) => t.trim()).filter(Boolean);
    return tasks.length ? tasks : null;
  }
  return input.value.trim() || null;
}

function threadBlock(invite) {
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Переписка'));
  if (card.messages.length) {
    const list = el('div', undefined, { id: 'thread' });
    for (const message of card.messages) {
      const who = message.author === 'admin'
        ? (message.author_name || 'администратор') : 'заявитель';
      const item = el('div', undefined, { className: message.author === 'admin' ? 'thread-item own' : 'thread-item' });
      item.appendChild(el('div', `${who} · ${when(message.created_at)}`, { className: 'under' }));
      // The applicant's words are data: set as text, never as markup.
      item.appendChild(el('p', message.text, { className: 'thread-text' }));
      list.appendChild(item);
    }
    block.appendChild(list);
  } else {
    block.appendChild(el('p', 'Сообщений нет.', { className: 'hint' }));
  }
  if (invite.status === 'revoked') return block;

  const reply = el('textarea');
  reply.rows = 3;
  reply.id = 'reply';
  reply.placeholder = 'ответ заявителю; он увидит его по ссылке';
  block.appendChild(field('Ответ', reply));
  const actions = el('div', undefined, { className: 'row' });
  actions.appendChild(el('button', 'Ответить', {
    onClick: () => {
      if (!reply.value.trim()) {
        toast('Напишите ответ', true);
        return;
      }
      change(() => api(`/invites/${invite.id}/messages`,
        { method: 'POST', body: { text: reply.value } }), 'Ответ отправлен');
    },
  }));
  block.appendChild(actions);
  const { server, to } = card.letters || {};
  block.appendChild(el('div', server && to
    ? `Заявитель прочитает ответ по ссылке и получит письмом на ${to}. О решении роутер `
      + 'напишет туда же. Самой ссылки и токена в письмах нет.'
    : `Заявитель прочитает ответ, когда снова откроет ссылку. Письма не будет: ${server
      ? 'почта в заявке не указана' : 'почтовый сервер не настроен'}.`,
  { className: 'under', id: 'letters' }));
  return block;
}

function renderCard() {
  const host = $('card');
  clear(host);
  if (!card) {
    host.hidden = true;
    return;
  }
  host.hidden = false;
  const invite = card.invite;
  const [word] = STATE_WORDS[invite.state] || [invite.state];
  host.appendChild(el('h2', `Приглашение №${invite.id}: ${word}`));
  host.appendChild(inviteBlock(invite));
  if (editable()) host.appendChild(offeredBlock());
  host.appendChild(applicationBlock(invite));
  host.appendChild(threadBlock(invite));
}

// --- wiring -----------------------------------------------------------------
$('reload').addEventListener('click', () => {
  load()
    .then(() => (card ? open(card.invite.id) : null))
    .catch((error) => toast(error.message, true));
});

$('create').addEventListener('click', async () => {
  const body = { note: $('new-note').value.trim(), days: Number($('new-days').value) || 7 };
  try {
    const answer = await api('/invites', { method: 'POST', body });
    card = answer;
    link = answer;
    draft = null;
    $('new-note').value = '';
    writeParams({ ...readParams(), invite: card.invite.id });
    await load();
    renderCard();
    toast(`Приглашение №${card.invite.id} создано`);
  } catch (error) {
    toast(error.message, true);
  }
});

load()
  .then(() => {
    const wanted = Number(readParams().invite);
    if (wanted && invites.some((invite) => invite.id === wanted)) return open(wanted);
    return null;
  })
  .catch((error) => toast(`Не удалось загрузить приглашения: ${error.message}`, true));
