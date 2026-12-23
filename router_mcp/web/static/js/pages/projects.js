// «Проекты»: who may call the router, and with what (ADR-0011).
//
// A project is the caller: it has a token and a list of models, and nothing
// outside that list answers it. This screen is where the operator creates the
// record, hands out the token and fills the list.
//
// Three rules of the screen. A token is shown once, at the moment it is
// issued, and never again — the router keeps a fingerprint, so there is
// nothing to show. The grant is a list of pairs (provider and model id), and
// every change to it is saved at once, because a list that looks changed and
// is not saved is how a project stays without its model. And the cut-over from
// the time before projects happens here: old log rows are attached to the
// project that wrote them, and the models those rows ran on are offered as the
// first grant.

import { api } from '../core/api.js';
import { el, row, clear, fill, toast } from '../core/dom.js';
import { count as groupDigits, localTime, PERIMETERS, rub } from '../core/format.js';
import { readParams, writeParams } from '../core/state.js';

const $ = (id) => document.getElementById(id);

const STATUS_WORDS = {
  active: ['работает', 'ok'],
  suspended: ['приостановлен', 'warn'],
  closed: ['закрыт', 'muted'],
};
const REQUEST_WORDS = {
  open: 'ждёт решения',
  approved: 'одобрена',
  changed: 'одобрена с изменениями',
  rejected: 'отклонена',
  withdrawn: 'отозвана проектом',
};
const SOURCE_WORDS = { app: 'приложение', client_id: 'метка клиента' };
// How many registry rows the search shows at once. More than this is a sign
// to type another letter, not a list to scroll.
const SEARCH_LIMIT = 20;

let projects = [];
let unassigned = [];
let registry = null;       // every active registry row, fetched on first use
let card = null;           // the open project's card, as the API returned it
let issued = null;         // the token just issued, until the card is reopened
let search = '';

const when = (iso) => (iso ? localTime(iso) : '—');
const pairKey = (m) => `${m.service_provider_id}\u0000${m.model_id}`;

function statusCell(project) {
  // An active project past its date is not «работает», whatever the column says.
  if (project.status === 'active' && project.problem) {
    return { text: 'срок истёк', className: 'warn', title: project.problem };
  }
  const [word, cls] = STATUS_WORDS[project.status] || [project.status, ''];
  return { text: word, className: cls };
}

// Spent this month, and out of how much when there is a limit. Red once the
// limit is spent: from then on the project's paid models answer limit_exceeded.
function spendCell(spend) {
  if (!spend) return { text: '—', className: 'num muted' };
  const limited = spend.limit_rub !== null && spend.limit_rub !== undefined;
  const text = limited
    ? `${rub(spend.spent_rub)} из ${rub(spend.limit_rub)}`
    : rub(spend.spent_rub);
  const over = limited && spend.spent_rub >= spend.limit_rub;
  return {
    text,
    className: over ? 'num err' : (spend.spent_rub ? 'num' : 'num muted'),
    title: `с ${spend.period_start} по ${spend.period_end}`
      + (over ? '; лимит израсходован, платные модели отвечают limit_exceeded' : ''),
  };
}

// --- the list ---------------------------------------------------------------
function renderList() {
  const body = document.querySelector('#projects tbody');
  clear(body);
  for (const project of projects) {
    const tr = row([
      { text: project.id, className: 'mono' },
      project.name,
      statusCell(project),
      // The console holds the whole registry; a number here would be wrong.
      { text: project.all_models ? 'все' : project.models, className: 'num' },
      { text: project.all_models ? '—' : project.tokens, className: 'num' },
      spendCell(project.spend),
      { text: when(project.last_used_at), className: project.last_used_at ? '' : 'muted' },
    ]);
    if (card && card.project.id === project.id) tr.classList.add('selected');
    tr.addEventListener('click', () => open(project.id));
    body.appendChild(tr);
  }
  $('count').textContent = `проектов: ${projects.length}`;

  $('unassigned-block').hidden = unassigned.length === 0;
  fill(document.querySelector('#unassigned tbody'), unassigned.map((source) => row([
    SOURCE_WORDS[source.field] || source.field,
    { text: source.value, className: 'mono trunc', title: source.value },
    { text: groupDigits(source.rows), className: 'num' },
    when(source.last_at),
  ])));
}

async function load() {
  const [list, sources] = await Promise.all([
    api('/projects'),
    api('/projects/unassigned-logs'),
  ]);
  projects = list.items;
  unassigned = sources.items;
  renderList();
}

async function open(projectId) {
  card = await api(`/projects/${encodeURIComponent(projectId)}`);
  issued = null;
  search = '';
  writeParams({ ...readParams(), project: projectId });
  renderList();
  renderCard();
}

// One round trip per change: the answer is the card as it now is, and the
// list beside it shows counts, so both are redrawn from the server's word.
async function change(request, done) {
  try {
    const answer = await request();
    if (answer && answer.project) card = answer;
    await load();
    renderCard();
    if (done) toast(typeof done === 'function' ? done(answer) : done);
    return answer;
  } catch (error) {
    toast(error.message, true);
    return null;
  }
}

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
  input.value = value || '';
  input.autocomplete = 'off';
  return input;
}

function recordBlock(project) {
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Сведения'));

  const name = textInput(project.name);
  const email = textInput(project.contact_email, 'email');
  const appUrl = textInput(project.app_url, 'url');
  const appName = textInput(project.app_name);
  const expires = textInput(project.expires_at, 'date');
  const status = el('select');
  for (const [value, [word]] of Object.entries(STATUS_WORDS)) {
    const option = el('option', word);
    option.value = value;
    status.appendChild(option);
  }
  status.value = project.status;

  // The built-in project has a name and an address and nothing else to set:
  // it cannot be switched off (there would be no screen left to switch it back
  // on from), and its runs go out as the router itself.
  const builtIn = project.all_models;

  const first = el('div', undefined, { className: 'row fields' });
  first.appendChild(field('Название', name));
  if (!builtIn) first.appendChild(field('Состояние', status));
  block.appendChild(first);

  const second = el('div', undefined, { className: 'row fields' });
  second.appendChild(field('Почта для связи', email,
    'На этот адрес приходят письма о заявках, токенах, лимите и конце срока.'));
  if (!builtIn) {
    second.appendChild(field('Действует до', expires,
      'Пусто: без срока. Для пробного проекта укажите последний день.'));
  }
  block.appendChild(second);

  // Where the project's data may travel. Not for the built-in project: the
  // console is the operator.
  const perimeter = el('select', undefined, { id: 'edit-perimeter' });
  for (const [value, words] of Object.entries(PERIMETERS)) {
    const option = el('option', words.border);
    option.value = value;
    perimeter.appendChild(option);
  }
  perimeter.value = project.perimeter || 'foreign';
  if (!builtIn) {
    const fence = el('div', undefined, { className: 'row' });
    fence.appendChild(field('Периметр', perimeter,
      'Как далеко могут уходить данные проекта. Подключение за этим периметром ему '
      + 'недоступно, даже если модель выдана: роутер ответит outside_perimeter.'));
    block.appendChild(fence);
  }

  // Money: how much the project may spend in a month and when to write to it.
  // As text: a limit of zero is a real limit, and the number 0 would read as
  // «не задано» to anything that tests the value for truth.
  const limit = textInput(
    project.limit_rub === null || project.limit_rub === undefined
      ? '' : String(project.limit_rub),
    'number');
  limit.min = '0';
  limit.step = 'any';
  const thresholds = textInput((project.alert_thresholds || []).join(', '));
  thresholds.placeholder = '80, 100';
  const summary = el('select');
  summary.id = 'report-every';
  for (const [value, word] of [['', 'не отправлять'], ['day', 'каждый день'],
    ['week', 'каждую неделю']]) {
    const option = el('option', word);
    option.value = value;
    summary.appendChild(option);
  }
  summary.value = project.report_every || '';
  if (!builtIn) {
    const money = el('div', undefined, { className: 'row fields' });
    money.appendChild(field('Лимит в месяц, ₽', limit,
      'Пусто: без лимита. Ноль: только локальные модели и модели по подписке. '
      + 'Месяц календарный, по времени UTC.'));
    money.appendChild(field('Пороги писем, %', thresholds,
      'Доли лимита, при которых проект получает письмо на почту для связи, '
      + 'а вы получаете оповещение. Пусто: писем нет.'));
    block.appendChild(money);
    block.appendChild(spendLine());
    const letters = el('div', undefined, { className: 'row fields' });
    letters.appendChild(field('Сводка на почту', summary,
      'Запросы, ошибки и расход по моделям за прошедший день или неделю '
      + '(с понедельника по воскресенье, UTC). Уходит на почту для связи после 06:00 UTC; '
      + 'первая придёт в течение десяти минут, за последний законченный период.'));
    block.appendChild(letters);
    block.appendChild(reportLine(project));
  }

  if (!builtIn) {
    const third = el('div', undefined, { className: 'row fields' });
    third.appendChild(field('Сайт приложения', appUrl,
      'Его роутер называет поставщику, который спрашивает, кто обращается.'));
    third.appendChild(field('Имя приложения', appName,
      'Нужно, если у приложения нет сайта. Когда заданы оба, поставщик получает оба.'));
    block.appendChild(third);
  }

  const actions = el('div', undefined, { className: 'row' });
  actions.appendChild(el('button', 'Сохранить', {
    className: 'primary',
    onClick: () => {
      const body = { name: name.value, contact_email: email.value || null };
      if (!builtIn) {
        Object.assign(body, {
          status: status.value,
          app_url: appUrl.value || null,
          app_name: appName.value || null,
          expires_at: expires.value || null,
          perimeter: perimeter.value,
          limit_rub: String(limit.value).trim() === '' ? null : Number(limit.value),
          report_every: summary.value || null,
          alert_thresholds: thresholds.value.split(/[\s,;]+/).filter(Boolean).map(Number),
        });
        if (body.alert_thresholds.some((n) => !Number.isInteger(n))) {
          toast('Пороги писем: целые проценты через запятую, например 80, 100', true);
          return;
        }
      }
      change(
        () => api(`/projects/${project.id}`, { method: 'PATCH', body }),
        'Сведения сохранены',
      );
    },
  }));
  actions.appendChild(el('a', 'записи проекта в журнале →',
    { href: `/logs?project=${encodeURIComponent(project.id)}` }));
  block.appendChild(actions);
  return block;
}

// Where the project stands in its month, in words: the sums, the thresholds it
// was already told about, and the models whose spend the limit cannot see.
function spendLine() {
  const box = el('div', undefined, { className: 'under' });
  const spend = card.spend;
  if (!spend) return box;
  const limited = spend.limit_rub !== null && spend.limit_rub !== undefined;
  let text = `С ${spend.period_start} по ${spend.period_end} потрачено ${rub(spend.spent_rub)}`;
  if (limited) {
    text += ` из ${rub(spend.limit_rub)}, осталось ${rub(spend.limit_left_rub)}.`;
    if (spend.spent_rub >= spend.limit_rub) {
      text += ' Лимит израсходован: платные модели отвечают limit_exceeded, '
        + 'локальные и по подписке работают.';
    }
  } else {
    text += '.';
  }
  box.appendChild(el('div', text,
    { className: limited && spend.spent_rub >= spend.limit_rub ? 'warn' : '' }));
  if (card.alerts?.length) {
    const told = card.alerts.map((a) => `${a.threshold}% (${when(a.sent_at)})`).join(', ');
    box.appendChild(el('div', `Письма о порогах в этом месяце: ${told}.`));
  }
  if (card.unfactored?.length) {
    const names = card.unfactored.map((m) => m.model_id).join(', ');
    box.appendChild(el('div',
      `Расход по этим моделям в лимит не попадает: ${names}. Их подключение считает `
      + 'в рублях, а множителя нет ни у модели, ни у подключения. Задайте множитель '
      + 'в карточке модели.',
      { className: 'warn' }));
  }
  return box;
}

// Why a summary that was asked for may not arrive, and what became of the last.
function reportLine(project) {
  const box = el('div', undefined, { className: 'under' });
  const report = card.report;
  if (!report) return box;
  if (project.report_every && !report.letters) {
    box.appendChild(el('div',
      'Сводка не уйдёт: почтовый сервер не настроен (NOTIFY_SMTP_HOST в .env).',
      { className: 'warn' }));
  } else if (project.report_every && !project.contact_email) {
    box.appendChild(el('div', 'Сводка не уйдёт: у проекта нет почты для связи.',
      { className: 'warn' }));
  }
  const last = report.last;
  if (last) {
    const what = `${last.every === 'week' ? 'за неделю с' : 'за'} ${last.period_start}`;
    box.appendChild(last.sent_at
      ? el('div', `Последняя сводка ${what} отправлена ${when(last.sent_at)}.`)
      : el('div', `Сводка ${what} не ушла, попыток: ${last.attempts}. ${last.error || ''}`,
        { className: 'warn' }));
  }
  return box;
}

// How a program written for OpenAI is pointed here: the address, the key and
// a call that works as it is once the token is in the environment.
function connectBlock() {
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Подключение'));
  const base = `${window.location.origin}/v1`;
  const names = card.openai_models || [];
  const embedders = card.openai_embedding_models || [];
  const painters = card.openai_image_models || [];
  const copyable = (text, id, done) => {
    block.appendChild(el('pre', text, { className: 'mono', id }));
    const tools = el('div', undefined, { className: 'row' });
    tools.appendChild(el('button', 'Копировать', {
      className: 'small',
      onClick: () => {
        navigator.clipboard?.writeText(text);
        toast(done);
      },
    }));
    block.appendChild(tools);
  };
  block.appendChild(el('div',
    'Адрес для программ, написанных под API OpenAI (base URL). Ключом служит токен проекта.',
    { className: 'under' }));
  copyable(base, 'openai-base', 'Адрес скопирован');
  if (embedders.length) {
    block.appendChild(el('div',
      `Для эмбеддингов (/embeddings), поле model: ${embedders.join(', ')}.`,
      { className: 'under', id: 'openai-embedders' }));
  }
  if (painters.length) {
    block.appendChild(el('div',
      `Для картинок (/images/generations и /images/edits), поле model: ${painters.join(', ')}.`,
      { className: 'under', id: 'openai-painters' }));
  }
  if (!names.length) {
    if (embedders.length || painters.length) return block;
    block.appendChild(el('p',
      'Проекту не выдано ни одной текстовой модели, поэтому по этому адресу ему пока '
      + 'некого вызвать.', { className: 'hint warn' }));
    return block;
  }
  block.appendChild(el('div', `Имена для поля model: ${names.join(', ')}.`,
    { className: 'under' }));
  const body = JSON.stringify({
    model: names[0], messages: [{ role: 'user', content: 'Ответь одним словом: работает?' }],
  });
  copyable([
    `curl ${base}/chat/completions \\`,
    '  -H "Authorization: Bearer $MODEL_ROUTER_TOKEN" \\',
    '  -H "Content-Type: application/json" \\',
    `  -d '${body}'`,
  ].join('\n'), 'openai-example', 'Пример скопирован');
  block.appendChild(el('div',
    'Токен в примере берётся из переменной окружения MODEL_ROUTER_TOKEN.',
    { className: 'under' }));
  return block;
}

function tokensBlock(project) {
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Токены'));

  if (issued) {
    // The only moment the token exists in clear. Its own bordered box, so it
    // cannot be taken for one more row of the table below.
    const box = el('div', undefined, { className: 'live' });
    box.appendChild(el('div', 'Новый токен. Он показан один раз.', { className: 'warn' }));
    box.appendChild(el('pre', issued.token, { className: 'mono', id: 'issued-token' }));
    const tools = el('div', undefined, { className: 'row' });
    tools.appendChild(el('button', 'Копировать', {
      onClick: () => {
        navigator.clipboard?.writeText(issued.token);
        toast('Токен скопирован');
      },
    }));
    box.appendChild(tools);
    box.appendChild(el('div',
      'Сохраните его сейчас. В роутере остаётся только отпечаток, поэтому показать '
      + 'токен ещё раз нельзя: если он потерян, выпустите новый и отзовите этот. '
      + 'Клиент передаёт его в заголовке Authorization: Bearer.',
      { className: 'under' }));
    block.appendChild(box);
  }

  if (card.tokens.length) {
    const table = el('table');
    const head = el('tr');
    for (const title of ['Начало', 'Метка', 'Выпущен', 'Последний вызов', '']) {
      head.appendChild(el('th', title));
    }
    table.appendChild(el('thead', undefined, { children: [head] }));
    const body = el('tbody');
    for (const token of card.tokens) {
      const revoked = Boolean(token.revoked_at);
      const tr = row([
        { text: `${token.prefix}…`, className: revoked ? 'mono muted' : 'mono' },
        token.label || '—',
        when(token.created_at),
        { text: when(token.last_used_at), className: token.last_used_at ? '' : 'muted' },
      ]);
      const action = el('td');
      if (revoked) {
        action.appendChild(el('span', `отозван ${when(token.revoked_at)}`,
          { className: 'muted' }));
      } else {
        action.appendChild(el('button', 'Отозвать', {
          className: 'small danger',
          onClick: () => {
            const ask = `Отозвать токен ${token.prefix}…? Клиент с этим токеном `
              + 'сразу перестанет работать, вернуть токен нельзя.';
            if (!window.confirm(ask)) return;
            change(
              () => api(`/projects/${project.id}/tokens/${token.id}`, { method: 'DELETE' })
                .then(() => api(`/projects/${project.id}`)),
              'Токен отозван',
            );
          },
        }));
      }
      tr.appendChild(action);
      body.appendChild(tr);
    }
    table.appendChild(body);
    block.appendChild(table);
  } else if (!issued) {
    block.appendChild(el('p', 'Токенов нет: проект пока не может обращаться к роутеру.',
      { className: 'hint' }));
  }

  const label = textInput('');
  label.placeholder = 'для чего этот токен, например «боевой сервер»';
  const issue = el('div', undefined, { className: 'row' });
  issue.appendChild(field('Метка нового токена', label));
  issue.appendChild(el('button', 'Выпустить токен', {
    onClick: async () => {
      try {
        const answer = await api(`/projects/${project.id}/tokens`,
          { method: 'POST', body: { label: label.value } });
        card = await api(`/projects/${project.id}`);
        issued = answer;
        await load();
        renderCard();
      } catch (error) {
        toast(error.message, true);
      }
    },
  }));
  block.appendChild(issue);
  block.appendChild(el('div',
    'У проекта может быть несколько живых токенов. Так токен меняют без перерыва: '
    + 'выпускают новый, переводят на него клиента, старый отзывают.',
    { className: 'under' }));
  return block;
}

function saveGrant(project, models, done) {
  return change(
    () => api(`/projects/${project.id}/models`, {
      method: 'PUT',
      body: {
        models: models.map((m) => ({
          service_provider_id: m.service_provider_id,
          model_id: m.model_id,
        })),
      },
    }),
    done,
  );
}

function modelState(model) {
  if (model.is_active === null) {
    return { text: 'нет в реестре', className: 'warn',
      title: 'Пара выдана, но такой строки в реестре нет: запрос к ней не пройдёт' };
  }
  if (!model.is_active) {
    return { text: 'снята', className: 'warn',
      title: model.deprecated_at ? `снята ${model.deprecated_at}` : '' };
  }
  return { text: 'доступна', className: 'ok' };
}

function modelsBlock(project) {
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Модели'));
  const granted = new Set(card.models.map(pairKey));

  if (card.models.length) {
    const table = el('table');
    const head = el('tr');
    for (const title of ['Поставщик', 'model_id', 'Задачи', 'Состояние', '']) {
      head.appendChild(el('th', title));
    }
    table.appendChild(el('thead', undefined, { children: [head] }));
    const body = el('tbody');
    for (const model of card.models) {
      // Granted and out of reach: the perimeter wins, and the row has to say so
      // before a client learns it from a 403.
      const fenced = (card.outside_providers || []).includes(model.service_provider_id);
      const tr = row([
        { text: model.service_provider_id, className: 'mono' },
        { text: model.model_id, className: 'mono trunc', title: model.display_name || '' },
        { text: (model.tasks || []).join(', ') || '—', className: 'muted' },
        fenced
          ? { text: 'за периметром, проекту недоступна', className: 'warn' }
          : modelState(model),
      ]);
      const action = el('td');
      action.appendChild(el('button', 'Убрать', {
        className: 'small',
        onClick: () => saveGrant(
          project,
          card.models.filter((m) => pairKey(m) !== pairKey(model)),
          `${model.model_id} убрана`,
        ),
      }));
      tr.appendChild(action);
      body.appendChild(tr);
    }
    table.appendChild(body);
    block.appendChild(table);
  } else {
    block.appendChild(el('p',
      'Моделей нет: любой запрос проекта получит отказ model_not_allowed.',
      { className: 'hint warn' }));
  }
  block.appendChild(el('div',
    'Запрос без названной модели роутер направит на самую дешёвую из этого списка. '
    + 'Подстановка при отказе тоже выбирает только из него.',
    { className: 'under' }));

  // What the project's own rows ran on. After the old rows are attached this
  // is the answer to «какие модели это приложение вызывало».
  const fromLog = card.log_models.filter((m) => !granted.has(pairKey(m)));
  if (fromLog.length) {
    block.appendChild(el('h4', 'Вызывались в журнале, но не выданы'));
    const table = el('table');
    const body = el('tbody');
    for (const model of fromLog) {
      const tr = row([
        { text: model.service_provider_id, className: 'mono' },
        { text: model.model_id, className: 'mono trunc' },
        { text: `${groupDigits(model.requests)} запр.`, className: 'num',
          title: `успешных ${model.ok}, последний ${when(model.last_at)}` },
      ]);
      const action = el('td');
      action.appendChild(el('button', 'Добавить', {
        className: 'small',
        onClick: () => saveGrant(project, [...card.models, model],
          `${model.model_id} выдана`),
      }));
      tr.appendChild(action);
      body.appendChild(tr);
    }
    table.appendChild(body);
    block.appendChild(table);
    block.appendChild(el('button', `Добавить все из журнала (${fromLog.length})`, {
      id: 'grant-from-log',
      onClick: () => saveGrant(project, [...card.models, ...fromLog],
        `Выдано моделей: ${fromLog.length}`),
    }));
  }

  const box = textInput(search, 'search');
  box.id = 'grant-search';
  box.placeholder = 'model_id или название';
  const results = el('div', undefined, { id: 'grant-results' });
  const draw = () => {
    clear(results);
    const needle = search.trim().toLowerCase();
    if (!needle) {
      results.appendChild(el('p', 'Начните вводить название модели.', { className: 'hint' }));
      return;
    }
    const found = (registry || []).filter((m) => !granted.has(pairKey(m))
      && (m.model_id.toLowerCase().includes(needle)
        || (m.display_name || '').toLowerCase().includes(needle)
        || m.service_provider_id.toLowerCase().includes(needle)));
    if (!found.length) {
      results.appendChild(el('p', 'В реестре ничего не нашлось.', { className: 'hint' }));
      return;
    }
    const table = el('table');
    const body = el('tbody');
    for (const model of found.slice(0, SEARCH_LIMIT)) {
      const tr = row([
        { text: model.service_provider_id, className: 'mono' },
        { text: model.model_id, className: 'mono trunc', title: model.display_name || '' },
        { text: (model.tasks || []).join(', '), className: 'muted' },
      ]);
      const action = el('td');
      action.appendChild(el('button', 'Добавить', {
        className: 'small',
        onClick: () => saveGrant(project, [...card.models, model],
          `${model.model_id} выдана`),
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
    search = box.value;
    if (registry === null) {
      // Asked once, on the first keystroke: the card opens without waiting for
      // a list most visits never use.
      registry = [];
      try {
        const answer = await api('/registry/models?state=active');
        registry = answer.items.map((m) => ({
          service_provider_id: m.service_provider,
          model_id: m.model_id,
          display_name: m.display_name,
          tasks: m.tasks,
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
  finder.appendChild(field('Поиск по реестру', box));
  block.appendChild(finder);
  block.appendChild(results);
  draw();
  return block;
}

// How the grant and the limit came to be what they are: requests of the
// project, changes made on this card, and the invitation it started with.
function historyBlock() {
  const block = el('fieldset', undefined, { className: 'block', id: 'history' });
  block.appendChild(el('legend', 'История изменений'));
  const items = card.requests || [];
  const names = (models) => models.map((m) => m.model_id).join(', ');
  const words = (change) => {
    const parts = [];
    if (change?.models_add?.length) parts.push(`добавлены ${names(change.models_add)}`);
    if (change?.models_remove?.length) parts.push(`убраны ${names(change.models_remove)}`);
    if (change && 'limit_rub' in change) {
      parts.push(change.limit_rub === null ? 'лимит снят' : `лимит ${rub(change.limit_rub)}`);
    }
    return parts.join('; ');
  };
  if (!items.length && !card.invite) {
    block.appendChild(el('p', 'Изменений ещё не было.', { className: 'hint' }));
    return block;
  }
  const table = el('table');
  const body = el('tbody');
  for (const item of items) {
    const own = item.opened_by === 'admin';
    const done = words(item.granted);
    const text = own ? done : `${REQUEST_WORDS[item.status] || item.status}${done ? `: ${done}` : ''}`;
    const tr = row([when(item.resolved_at || item.created_at)]);
    const source = el('td');
    source.appendChild(own
      ? el('span', item.resolved_by || 'администратор', { className: 'muted' })
      : el('a', `заявка №${item.id}`, { href: `/requests?request=${item.id}` }));
    tr.appendChild(source);
    tr.appendChild(el('td', text));
    body.appendChild(tr);
  }
  if (card.invite) {
    const tr = row([when(card.invite.resolved_at || card.invite.created_at)]);
    const source = el('td');
    source.appendChild(el('a', `приглашение №${card.invite.id}`,
      { href: `/invites?invite=${card.invite.id}` }));
    tr.appendChild(source);
    const first = card.invite.resolution?.models || [];
    tr.appendChild(el('td', `проект создан, моделей: ${first.length}`));
    body.appendChild(tr);
  }
  table.appendChild(body);
  block.appendChild(table);
  return block;
}

function oldRowsBlock(project) {
  if (!unassigned.length) return null;
  const block = el('fieldset', undefined, { className: 'block' });
  block.appendChild(el('legend', 'Старые записи журнала'));
  block.appendChild(el('div',
    'Записи, сделанные до появления проектов. Привяжите к проекту те, что писало его '
    + 'приложение: они попадут в его расход, а вызванные модели появятся выше.',
    { className: 'under' }));
  const table = el('table');
  const body = el('tbody');
  for (const source of unassigned) {
    const tr = row([
      SOURCE_WORDS[source.field] || source.field,
      { text: source.value, className: 'mono trunc', title: source.value },
      { text: groupDigits(source.rows), className: 'num' },
    ]);
    const action = el('td');
    action.appendChild(el('button', 'Привязать', {
      className: 'small',
      onClick: () => {
        const ask = `Привязать записи (${source.rows}) со значением «${source.value}» `
          + `к проекту ${project.id}? Отвязать их из консоли потом нельзя.`;
        if (!window.confirm(ask)) return;
        change(
          () => api(`/projects/${project.id}/assign-logs`,
            { method: 'POST', body: { field: source.field, value: source.value } }),
          (answer) => `Привязано записей: ${answer.assigned}`,
        );
      },
    }));
    tr.appendChild(action);
    body.appendChild(tr);
  }
  table.appendChild(body);
  block.appendChild(table);
  return block;
}

function renderCard() {
  const host = $('card');
  if (!card) { host.hidden = true; return; }
  host.hidden = false;
  clear(host);
  const project = card.project;

  const head = el('h2', project.name);
  head.appendChild(document.createTextNode(' '));
  head.appendChild(el('span', project.id, { className: 'mono muted' }));
  host.appendChild(head);
  if (project.problem) {
    host.appendChild(el('p', 'Сейчас проект не может обращаться к роутеру: '
      + (project.status === 'active' ? 'срок действия истёк.' : 'он не в работе.'),
      { className: 'hint warn' }));
  }

  host.appendChild(recordBlock(project));
  if (project.all_models) {
    // The built-in project: the console itself. Nothing to hand out.
    host.appendChild(el('p',
      'Встроенный проект. К нему относятся запуски из консоли, ему доступны все '
      + 'модели реестра. Токенов у него нет: программа всегда приходит как отдельный '
      + 'проект со своим списком моделей.',
      { className: 'hint' }));
  } else {
    host.appendChild(tokensBlock(project));
    host.appendChild(connectBlock());
    host.appendChild(modelsBlock(project));
  }
  if (!project.all_models) host.appendChild(historyBlock());
  const old = oldRowsBlock(project);
  if (old) host.appendChild(old);
}

// --- wiring -----------------------------------------------------------------
$('reload').addEventListener('click', () => {
  load().catch((error) => toast(error.message, true));
});

$('create').addEventListener('click', async () => {
  const body = {
    id: $('new-id').value.trim(),
    name: $('new-name').value.trim(),
    contact_email: $('new-email').value.trim() || null,
    perimeter: $('new-perimeter').value,
  };
  if (!body.id || !body.name) {
    toast('Нужны идентификатор и название', true);
    return;
  }
  try {
    card = await api('/projects', { method: 'POST', body });
    issued = null;
    search = '';
    for (const id of ['new-id', 'new-name', 'new-email']) $(id).value = '';
    $('new-perimeter').value = 'foreign';
    writeParams({ ...readParams(), project: card.project.id });
    await load();
    renderCard();
    toast(`Проект ${card.project.id} создан`);
  } catch (error) {
    toast(error.message, true);
  }
});

load()
  .then(() => {
    const wanted = readParams().project;
    if (wanted && projects.some((p) => p.id === wanted)) return open(wanted);
    return null;
  })
  .catch((error) => toast(`Не удалось загрузить проекты: ${error.message}`, true));
