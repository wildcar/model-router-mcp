// «Подключения»: providers on one tab, MCP on the other.
//
// Two rules from §12. A provider's state is four things — enabled × configured
// — and it gets four different words, plus a live probe, because `configured`
// only says a key exists and a revoked key looks identical to a good one. And
// the sync report stays on screen until the next action rather than flashing
// past in a toast: it is the answer to "что изменилось".

import { api, ApiError } from '../core/api.js';
import { closeDialog, el, openDialog, row, clear, fill, toast } from '../core/dom.js';
import { PERIMETERS } from '../core/format.js';
import { readParams, writeParams } from '../core/state.js';
import { taskIcons } from '../core/tasks.js';
import { jsonView } from '../components/json-view.js';

const $ = (id) => document.getElementById(id);
let caps = null;
let summary = null;

// The connection being edited in the form's window, or null while the
// form adds a new one.
let editing = null;

const PROBE_WORDS = {
  ok: ['проверен', 'ok'],
  unauthorized: ['ключ отозван', 'err'],
  unavailable: ['поставщик не ответил', 'warn'],
  not_configured: ['ключа нет', 'err'],
  no_probe: ['проверить нечем', 'muted'],
};

function stateWord(provider) {
  if (!provider.enabled) return ['выключен', 'muted', ''];
  if (!provider.configured) {
    return ['включён, но не настроен', 'err',
      'Диспетчер откажет: у адаптера нет ключа или бинарника'];
  }
  // Key present, and still unable to do what it was added for. Its own word,
  // because «рабочий» here is how an operator finds out only from the first
  // failed request that files never had a way to reach the provider.
  if (provider.warnings?.length) {
    return ['настроен наполовину', 'warn', provider.warnings.join('\n')];
  }
  return ['рабочий', 'ok', ''];
}

function stateCell(provider) {
  const [word, className, title] = stateWord(provider);
  const cell = el('td');
  cell.appendChild(el('span', word, { className, title }));
  const probe = (summary?.providers || []).find((p) => p.id === provider.id)?.probe;
  if (probe) {
    const [said, cls] = PROBE_WORDS[probe.status] || [probe.status, ''];
    const age = probe.age_seconds < 60
      ? 'только что'
      : `${Math.round(probe.age_seconds / 60)} мин назад`;
    const line = el('span', undefined, { className: 'sub', title: probe.detail });
    line.appendChild(el('span', `${said}, ${age}`, { className: cls }));
    cell.appendChild(line);
  }
  return cell;
}

function keyCell(provider) {
  const cell = el('td', undefined, { className: 'nowrap' });
  cell.appendChild(el('button', 'Проверить', {
    className: 'small',
    title: 'Спросить поставщика, принимает ли он ключ',
    onClick: () => probeOne(provider.id),
  }));
  if (provider.env_var) {
    cell.appendChild(el('span', provider.env_var, { className: 'sub mono' }));
  }
  return cell;
}

function nameCell(provider) {
  const cell = el('td');
  cell.appendChild(el('span', provider.id, { className: 'mono nowrap' }));
  const under = el('span', undefined, { className: 'sub' });
  if (provider.display_name && provider.display_name !== provider.id) {
    under.appendChild(el('span', `${provider.display_name} `));
  }
  if (provider.pricing_url) {
    const link = el('a', 'прайс', { href: provider.pricing_url });
    link.target = '_blank';
    link.rel = 'noreferrer';
    under.appendChild(link);
  }
  cell.appendChild(under);
  return cell;
}

// What a run through this provider is counted in. Dollars with no factor is
// every built-in provider, so that case stays quiet.
function moneyCell(provider) {
  const rouble = provider.currency === 'RUB';
  const factor = provider.cost_factor;
  const parts = [rouble ? 'рубли' : 'доллары'];
  if (factor !== null && factor !== undefined) {
    parts.push(`множитель ${Number(factor).toLocaleString('ru-RU')}`);
  }
  const caps = provider.caps_price;
  if (caps !== null && caps !== undefined) {
    parts.push(`${Number(caps).toLocaleString('ru-RU')} за млн caps`);
  }
  return {
    text: parts.join(', '),
    className: rouble || parts.length > 1 ? '' : 'muted',
    title: rouble
      ? 'Ставки моделей этого поставщика записаны в рублях'
      : 'Ставки моделей этого поставщика записаны в долларах',
  };
}

// The cap and what is behind it right now. A provider nobody capped and
// nobody is calling has nothing to say.
function loadCell(provider) {
  const load = provider.load || { in_flight: 0, waiting: 0 };
  const parts = [];
  if (provider.max_concurrency) parts.push(`не больше ${provider.max_concurrency}`);
  if (load.in_flight) parts.push(`сейчас ${load.in_flight}`);
  if (load.waiting) parts.push(`ждут ${load.waiting}`);
  if (provider.load_probe === 'vllm') parts.push('проба vLLM');
  if (provider.priority !== null && provider.priority !== undefined) {
    parts.push(`приоритет ${provider.priority}`);
  }
  return {
    text: parts.join(', ') || '—',
    className: load.waiting ? 'warn' : (parts.length ? '' : 'muted'),
  };
}

// --- the dollar in roubles --------------------------------------------------
function renderFx(fx) {
  const current = fx.current;
  $('fx-current').textContent = current
    ? `${Number(current.usd_rub).toLocaleString('ru-RU', { minimumFractionDigits: 4 })} ₽`
    : 'курса нет';
  const notes = [];
  if (current) {
    notes.push(`на ${current.date}`);
    notes.push(current.source === 'manual' ? 'задан вручную' : 'Банк России');
    if (fx.stale) notes.push(`ему ${fx.age_days} дн., пора обновить`);
  } else {
    notes.push('расход в рублях не считается, лимиты проектов не работают');
  }
  if (fx.source === 'off') notes.push('запросы к банку выключены (FX_SOURCE=off)');
  if (fx.last_error) notes.push(`последнее чтение не удалось: ${fx.last_error}`);
  $('fx-note').textContent = notes.join(' · ');
  $('fx-note').className = !current || fx.stale || fx.last_error ? 'hint warn' : 'hint';
  $('fx-refresh').disabled = fx.source === 'off';
}

async function loadFx() {
  renderFx(await api('/fx'));
}

$('fx-refresh').addEventListener('click', async () => {
  const button = $('fx-refresh');
  button.disabled = true;
  try {
    const fx = await api('/fx/refresh', { method: 'POST' });
    renderFx(fx);
    toast(fx.error ? fx.error : 'Курс обновлён', Boolean(fx.error));
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
});

$('fx-set').addEventListener('click', async () => {
  const value = Number($('fx-value').value);
  if (!value) {
    toast('Введите курс: сколько рублей стоит доллар', true);
    return;
  }
  try {
    const body = { usd_rub: value };
    if ($('fx-date').value) body.date = $('fx-date').value;
    renderFx(await api('/fx', { method: 'PUT', body }));
    $('fx-value').value = '';
    toast('Курс задан');
  } catch (error) {
    toast(error.message, true);
  }
});

async function probeOne(providerId) {
  try {
    const result = await api(`/providers/${providerId}/probe?force=true`, { method: 'POST' });
    toast(`${providerId}: ${result.detail}`, result.status !== 'ok');
    await load();
  } catch (error) {
    toast(error.message, true);
  }
}

async function load() {
  caps = await api('/capabilities');
  summary = await api('/health/summary');
  const modelsBy = Object.fromEntries(
    summary.providers.map((p) => [p.id, p.models]));
  const body = document.querySelector('#providers tbody');
  clear(body);
  // What works first: on an installation with nine providers switched off, the
  // ones in use should not have to be looked for between them.
  const ordered = [...caps.providers].sort((a, b) => Number(b.enabled) - Number(a.enabled));
  for (const provider of ordered) {
    const tr = el('tr', undefined, { className: provider.enabled ? '' : 'off' });

    const toggleCell = el('td');
    const toggle = el('input');
    toggle.type = 'checkbox';
    toggle.checked = provider.enabled;
    toggle.title = provider.enabled ? 'Выключить' : 'Включить';
    toggle.setAttribute('aria-label', `${provider.id}: включён`);
    toggle.addEventListener('change', async () => {
      try {
        await api(`/registry/providers/${provider.id}`,
          { method: 'PATCH', body: { enabled: toggle.checked } });
        toast(toggle.checked ? `${provider.id} включён` : `${provider.id} выключен`);
        load();
      } catch (error) {
        toggle.checked = !toggle.checked;
        toast(error.message, true);
      }
    });
    toggleCell.appendChild(toggle);
    tr.appendChild(toggleCell);

    const perimeter = PERIMETERS[provider.perimeter];
    const cells = row([
      nameCell(provider),
      stateCell(provider),
      {
        text: perimeter?.label || provider.perimeter || '—',
        className: provider.perimeter === 'internal' ? 'ok' : 'muted',
        title: perimeter?.help || '',
      },
      { node: taskIcons(provider.tasks || provider.modalities) },
      { text: modelsBy[provider.id] ?? 0, className: 'num' },
      moneyCell(provider),
      loadCell(provider),
      keyCell(provider),
    ]);
    for (const cell of [...cells.children]) tr.appendChild(cell);

    // Only a connection made here can be changed here: a built-in provider is
    // described by the code and the settings.
    const actions = el('td', undefined, { className: 'nowrap' });
    if (provider.editable) {
      actions.appendChild(el('button', 'Изменить', {
        className: 'small', onClick: () => startEdit(provider),
      }));
      actions.appendChild(document.createTextNode(' '));
      actions.appendChild(el('button', 'Удалить', {
        className: 'small', onClick: () => removeRow(provider),
      }));
    }
    tr.appendChild(actions);
    body.appendChild(tr);
  }
}

// --- connections that are rows ------------------------------------------------
function envName(id) {
  const slug = id.trim().toUpperCase().replace(/[^A-Z0-9]/g, '_');
  return slug ? `PROVIDER_${slug}_API_KEY` : 'PROVIDER_<ID>_API_KEY';
}

function resetForm() {
  editing = null;
  for (const id of ['row-id', 'row-name', 'row-url']) $(id).value = '';
  $('row-id').readOnly = false;
  $('row-perimeter').value = 'internal';
  $('row-scope').value = '';
  $('row-currency').value = 'USD';
  $('row-factor').value = '';
  $('row-caps').value = '';
  for (const id of ['row-cap', 'row-wait', 'row-priority']) $(id).value = '';
  $('row-probe').value = 'none';
  $('row-legend').textContent = 'Новое подключение';
  $('row-save').textContent = 'Добавить';
  $('row-env').textContent = envName('');
}

function startEdit(provider) {
  editing = provider.id;
  $('row-id').value = provider.id;
  $('row-id').readOnly = true;   // it is in the log and in the variable's name
  $('row-name').value = provider.display_name || '';
  $('row-url').value = provider.base_url || '';
  $('row-perimeter').value = provider.perimeter || 'foreign';
  $('row-scope').value = provider.catalog_scope || '';
  $('row-currency').value = provider.currency || 'USD';
  $('row-factor').value = provider.cost_factor ?? '';
  $('row-caps').value = provider.caps_price ?? '';
  $('row-cap').value = provider.max_concurrency ?? '';
  $('row-wait').value = provider.queue_timeout_s ?? '';
  $('row-probe').value = provider.load_probe || 'none';
  $('row-priority').value = provider.priority ?? '';
  $('row-legend').textContent = `Подключение ${provider.id}`;
  $('row-save').textContent = 'Сохранить';
  $('row-env').textContent = envName(provider.id);
  openDialog($('row-dialog'));
}

function syncWords(sync) {
  if (!sync) return '';
  if (sync.skipped === 'not configured') return 'Ключа пока нет, список моделей не читался.';
  if (sync.skipped) return `Список моделей прочитать не удалось: ${sync.skipped}.`;
  if (sync.offered) return `Сервер отвечает, моделей в каталоге: ${sync.offered}. В реестр они добавляются по одной.`;
  return `Сервер отвечает, моделей в реестре: ${sync.seen}.`;
}

// An emptied field takes the setting off: null is a value here, and zero is
// one too (a priority, or no waiting at all).
const numberOrNull = (id) => {
  const typed = String($(id).value).trim();
  return typed === '' ? null : Number(typed);
};

async function saveRow() {
  const body = {
    display_name: $('row-name').value.trim(),
    base_url: $('row-url').value.trim(),
    perimeter: $('row-perimeter').value,
    currency: $('row-currency').value,
    cost_factor: numberOrNull('row-factor'),
    caps_price: numberOrNull('row-caps'),
    max_concurrency: numberOrNull('row-cap'),
    queue_timeout_s: numberOrNull('row-wait'),
    load_probe: $('row-probe').value || 'none',
    priority: numberOrNull('row-priority'),
  };
  if ($('row-scope').value) body.catalog_scope = $('row-scope').value;
  const id = $('row-id').value.trim();
  if (!id || !body.display_name || !body.base_url) {
    toast('Нужны идентификатор, название и адрес', true);
    return;
  }
  try {
    const card = editing
      ? await api(`/registry/providers/${editing}`, { method: 'PATCH', body })
      : await api('/registry/providers', { method: 'POST', body: { id, ...body } });
    const lines = [editing ? `Подключение ${card.id} сохранено.` : `Подключение ${card.id} добавлено.`];
    if (!card.configured) lines.push(`Не настроено: задайте ${card.env_var} в .env и перезапустите службу.`);
    lines.push(syncWords(card.sync));
    toast(lines.filter(Boolean).join(' '), !card.configured);
    closeDialog($('row-dialog'));
    resetForm();
    await load();
  } catch (error) {
    toast(error.message, true);
  }
}

async function removeRow(provider) {
  const sure = window.confirm(
    `Удалить подключение ${provider.id}? Вместе с ним уйдут его модели из реестра `
    + 'и из выдачи проектов. Записи журнала останутся.');
  if (!sure) return;
  try {
    await api(`/registry/providers/${provider.id}`, { method: 'DELETE' });
    if (editing === provider.id) resetForm();
    toast(`Подключение ${provider.id} удалено`);
    await load();
  } catch (error) {
    toast(error.message, true);
  }
}

$('row-save').addEventListener('click', saveRow);
$('row-new').addEventListener('click', () => { resetForm(); openDialog($('row-dialog')); });
$('row-cancel').addEventListener('click', () => closeDialog($('row-dialog')));
$('row-id').addEventListener('input', () => {
  $('row-env').textContent = envName($('row-id').value);
});

// What changed, by provider, right under the button. Three kinds of answer and
// three weights: a server that did not reply comes first, the ones that were
// read are a small table, and the ones with nothing to read are one line.
const SKIPPED = {
  'not configured': 'Без ключа',
  'no catalog endpoint': 'Без списка моделей',
};

function renderReports(reports) {
  const host = $('reports');
  clear(host);
  host.hidden = false;
  const read = reports.filter((r) => !r.skipped);
  const failed = reports.filter((r) => r.skipped && !SKIPPED[r.skipped]);

  const head = el('div', undefined, { className: 'report-head' });
  head.appendChild(el('b', `Каталогов прочитано: ${read.length}`
    + (failed.length ? `, не ответили: ${failed.length}` : '')));
  head.appendChild(el('span', undefined, { className: 'spacer' }));
  head.appendChild(el('button', 'Скрыть', {
    className: 'small', onClick: () => { host.hidden = true; },
  }));
  host.appendChild(head);

  for (const report of failed) {
    const line = el('p', undefined, { className: 'err' });
    line.appendChild(el('span', report.provider_id, { className: 'mono' }));
    line.appendChild(el('span', `: ${report.skipped.replace(/^(fetch|sync) failed: /, '')}`));
    host.appendChild(line);
  }

  if (read.length) {
    const table = el('table');
    table.appendChild(el('thead', undefined, { children: [row([
      el('th', 'Поставщик'),
      ...['Моделей', 'Добавлено', 'Обновлено', 'Снято']
        .map((word) => el('th', word, { className: 'num' })),
      el('th'),
    ])] }));
    table.appendChild(el('tbody', undefined, { children: read.map((report) => {
      const note = el('span', undefined, { className: 'muted' });
      if (report.kept_retired) {
        note.appendChild(el('span', `снятых вручную не тронуто: ${report.kept_retired} `));
      }
      if (report.deprecated) {
        note.appendChild(el('a', 'снятые модели →', { href: '/models?state=retired' }));
      }
      return row([
        { text: report.provider_id, className: 'mono' },
        { text: report.seen, className: 'num' },
        { text: report.added, className: report.added ? 'num ok' : 'num muted' },
        { text: report.updated, className: 'num' },
        { text: report.deprecated, className: report.deprecated ? 'num warn' : 'num muted' },
        note,
      ]);
    }) }));
    host.appendChild(table);
  }

  for (const [reason, words] of Object.entries(SKIPPED)) {
    const ids = reports.filter((r) => r.skipped === reason).map((r) => r.provider_id);
    if (ids.length) {
      host.appendChild(el('p', `${words}: ${ids.join(', ')}`, { className: 'muted' }));
    }
  }
}

// --- MCP tab ------------------------------------------------------------
async function loadMcp() {
  const mcp = await api('/mcp/summary');
  $('mcp-endpoint').textContent = `${window.location.origin}${mcp.endpoint}`;
  $('mcp-auth').textContent = 'нужен токен проекта · режим без сохранения состояния';

  const body = document.querySelector('#tools tbody');
  clear(body);
  for (const tool of mcp.tools) {
    const tr = row([
      { text: tool.name, className: 'mono' },
      { text: tool.calls, className: 'num' },
      { text: tool.errors, className: tool.errors ? 'num err' : 'num' },
      { text: tool.p50_ms === null ? '—' : `${tool.p50_ms} мс`, className: 'num' },
    ]);
    const schemaCell = el('td');
    const details = el('details');
    details.appendChild(el('summary', 'схема'));
    // Showing the schema next to the matching /api handle is the point of the
    // tab: a divergence between the two is visible at a glance.
    details.appendChild(jsonView(el('div'), tool.input_schema));
    if (tool.description) {
      details.appendChild(el('p', tool.description, { className: 'hint' }));
    }
    schemaCell.appendChild(details);
    tr.appendChild(schemaCell);
    body.appendChild(tr);
  }

  const retired = $('retired-tools');
  clear(retired);
  if (mcp.retired_tools_called.length) {
    retired.appendChild(el('p',
      'Клиенты вызывали инструменты, которых в этой сборке уже нет:',
      { className: 'hint warn' }));
    for (const item of mcp.retired_tools_called) {
      retired.appendChild(el('div', `${item.tool}: ${item.calls} вызовов`,
        { className: 'mono muted' }));
    }
  }

  fill(document.querySelector('#clients tbody'), mcp.clients.map((client) => row([
    { text: client.client, className: 'mono' },
    { text: client.calls, className: 'num' },
    { text: client.errors, className: client.errors ? 'num err' : 'num' },
    client.last_call_at,
  ])));

  const snippet = {
    mcpServers: {
      'model-router': {
        url: `${window.location.origin}/mcp`,
        headers: { Authorization: 'Bearer <токен проекта>' },
      },
    },
  };
  $('mcp-snippet').textContent = JSON.stringify(snippet, null, 2);
}

function showTab(name) {
  const isMcp = name === 'mcp';
  $('pane-mcp').hidden = !isMcp;
  $('pane-providers').hidden = isMcp;
  $('tab-mcp').classList.toggle('active', isMcp);
  $('tab-providers').classList.toggle('active', !isMcp);
  writeParams({ ...readParams(), tab: isMcp ? 'mcp' : undefined });
  if (isMcp) loadMcp().catch((e) => toast(`Ошибка: ${e.message}`, true));
}

$('tab-providers').addEventListener('click', () => showTab('providers'));
$('tab-mcp').addEventListener('click', () => showTab('mcp'));

$('sync').addEventListener('click', async () => {
  const button = $('sync');
  const caption = button.textContent;
  button.disabled = true;
  button.textContent = 'Синхронизирую…';
  try {
    const answer = await api('/registry/refresh', { method: 'POST', body: {} });
    renderReports(answer.providers);
    await load();
  } catch (error) {
    toast(error instanceof ApiError ? error.message : String(error), true);
  } finally {
    button.textContent = caption;
    button.disabled = false;
  }
});

$('probe-all').addEventListener('click', async () => {
  const button = $('probe-all');
  const caption = button.textContent;
  button.disabled = true;
  button.textContent = 'Проверяю…';
  try {
    for (const provider of caps.providers) {
      await api(`/providers/${provider.id}/probe?force=true`, { method: 'POST' });
    }
    await load();
    toast('Ключи проверены');
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.textContent = caption;
    button.disabled = false;
  }
});

$('mcp-probe').addEventListener('click', async () => {
  try {
    const result = await api('/mcp/probe', { method: 'POST' });
    $('mcp-probe-result').textContent =
      `${result.status}, ${result.latency_ms} мс, ${result.detail}`;
  } catch (error) {
    $('mcp-probe-result').textContent = error.message;
  }
});

$('copy-snippet').addEventListener('click', () => {
  navigator.clipboard?.writeText($('mcp-snippet').textContent);
  toast('Фрагмент скопирован');
});

loadFx().catch((error) => toast(`Не удалось прочитать курс: ${error.message}`, true));

load()
  .then(() => { if (readParams().tab === 'mcp') showTab('mcp'); })
  .catch((error) => toast(`Не удалось загрузить поставщиков: ${error.message}`, true));
