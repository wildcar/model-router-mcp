// «Обзор»: the state of the service in five seconds, and what to go and fix.
//
// Everything comes from one call to /api/v1/health/summary, so the tiles cannot
// disagree with each other the way four separate requests would. The rule that
// shapes the screen (§14): on an empty installation this shows a list of steps,
// not a wall of zeroes — three empty tables teach an operator nothing.

import { taskIcons } from '../core/tasks.js';
import { api, query } from '../core/api.js';
import { el, row, clear, fill, toast } from '../core/dom.js';
import { localTime, money } from '../core/format.js';

const $ = (id) => document.getElementById(id);

function megabytes(bytes) {
  return `${Math.round((bytes || 0) / (1024 * 1024))} МБ`;
}

function duration(seconds) {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return days ? `${days} д ${hours} ч` : `${hours} ч ${minutes} мин`;
}

function firstRunSteps(summary) {
  const missing = summary.providers.filter((p) => !p.configured && p.env_var);
  const steps = [];
  if (missing.length === summary.providers.length) {
    steps.push([
      'Задайте ключ хотя бы одного поставщика в .env и перезапустите сервис',
      `не задано: ${missing.map((p) => p.env_var).join(' · ')}`,
      null,
    ]);
  }
  if (!summary.models_active) {
    steps.push(['Синхронизируйте каталоги', 'модели приедут от поставщиков',
      ['/connections', 'Открыть подключения']]);
  }
  steps.push(['Сделайте первый прогон', 'консоль покажет план, стоимость и шаги',
    ['/', 'Открыть прогон']]);
  return steps;
}

function days(value) {
  return value > 0 ? `${value} дн.` : 'бессрочно';
}

async function renderRetention() {
  const state = await api('/retention');
  $('retention-policy').textContent =
    `Журнал: ${days(state.log_retention_days)} · файлы ответов: `
    + `${days(state.blob_retention_days)}. Меняется в .env `
    + '(LOG_RETENTION_DAYS, BLOB_RETENTION_DAYS).';
  fill($('retention'), [
    ['Записей в журнале', String(state.total_logs)],
    ['Будет удалено записей', String(state.logs_to_delete)],
    ['Будет удалено файлов', String(state.blobs_to_delete)],
    // Files nothing points at: a run that stored a file and then failed leaves
    // one, and until now nothing ever collected them.
    ['Файлов без записи', String(state.orphan_blobs)],
  ].map(([key, value]) => {
    const tr = el('tr');
    tr.appendChild(el('th', key));
    tr.appendChild(el('td', value, { className: 'num' }));
    return tr;
  }));
  $('purge').disabled =
    !(state.logs_to_delete || state.blobs_to_delete || state.orphan_blobs);
}

// Why a failure sent nothing, in the operator's words. The keys are what
// Notifier._note writes into `recent`.
const OUTCOMES = {
  sent: 'отправлено',
  muted_code: 'код в тишине',
  muted_app: 'приложение в тишине',
  muted_user: 'метка в тишине',
  no_channels: 'каналы не настроены',
  throttled: 'повтор, в окне тишины',
  failed: 'канал не ответил',
};

function kv(pairs) {
  return pairs.map(([key, value]) => {
    const tr = el('tr');
    tr.appendChild(el('th', key));
    tr.appendChild(el('td', value));
    return tr;
  });
}

async function renderNotifications() {
  const state = await api('/notifications');
  const channels = state.channels.map((c) => `${c.name} (${c.detail})`).join(', ');
  $('notify-state').textContent = state.enabled
    ? `Включены: ${channels}. Одна и та же ошибка — не чаще раза в `
      + `${Math.round(state.cooldown_seconds / 60)} мин.`
    : 'Выключены: ни один канал не настроен. Ошибки остаются только в журнале.';
  const recent = state.recent.slice(0, 5).map((r) =>
    `${r.log_id ? `#${r.log_id} ` : ''}${r.model_id && !r.log_id ? `${r.model_id} ` : ''}`
    + `${r.code} — ${OUTCOMES[r.outcome] || r.outcome}`
    + (r.detail ? ` (${r.detail})` : ''));
  fill($('notify'), kv([
    ['Не шлются коды', state.muted_codes.join(', ') || 'все коды шлются'],
    ['Не шлются приложения', state.muted_apps.join(', ') || '—'],
    ['Не шлются метки', state.muted_users.join(', ') || '—'],
    ['С запуска', `отправлено ${state.counts.sent} · в тишине ${state.counts.muted}`
      + ` · повторов ${state.counts.throttled} · не доставлено ${state.counts.failed}`],
    ['Последние', recent.join('\n') || 'ошибок с запуска не было'],
  ]));
  $('notify-test').disabled = !state.enabled;
}

async function sendTestNotification() {
  const result = await api('/notifications/test', { method: 'POST' });
  const detail = result.results
    .map((r) => `${r.channel}: ${r.status === 'ok' ? 'доставлено' : r.detail}`).join('; ');
  toast(result.ok ? `Пробное ушло — ${detail}` : `Не везде дошло — ${detail}`, !result.ok);
  await renderNotifications();
}

// --- «Версия и обновление» -------------------------------------------------
// The server answers in codes (SPEC, «Update from the console (53)»); the
// sentences are here.

const UPDATE_OFF = {
  disabled: 'Обновление из консоли выключено в .env (SELF_UPDATE=off).',
  git_missing: 'Обновление из консоли недоступно: на хосте нет git.',
  not_a_checkout: 'Обновление из консоли недоступно: программа установлена не из клона репозитория.',
  needs_unit: 'Обновление из консоли недоступно: служба работает под systemd. '
    + 'Нужны единицы обновления (их ставит deploy/install.sh) и SELF_UPDATE=request в .env.',
  read_only: 'Обновление из консоли недоступно: служба не может писать в каталог программы.',
  no_supervisor: 'Обновление из консоли недоступно: служба запущена не системным супервизором, '
    + 'и перезапустить её после обновления будет некому. Если супервизор есть, задайте SELF_UPDATE=direct.',
  data_read_only: 'Обновление из консоли недоступно: служба не может писать в каталог данных.',
};

const UPDATE_STEPS = {
  fetch: 'Коммиты получены из репозитория',
  merge: 'Код переведён на новый коммит',
  deps: 'Зависимости переустановлены',
  weights: 'Веса локальных моделей проверены',
  import_check: 'Новый код проверен запуском',
  restart: 'Прежний процесс остановлен',
  health: 'Ожидание ответа службы',
  put_back: 'Возвращён прежний код',
  done: 'Служба отвечает на новом коде',
  settled: 'Служба запустилась на новом коде; исполнитель до конца не дошёл',
};

const UPDATE_ERRORS = {
  git_missing: 'на хосте нет git',
  not_a_checkout: 'каталог программы не клон репозитория',
  fetch_failed: 'репозиторий не ответил',
  git_failed: 'git вернул ошибку',
  git_timeout: 'git не ответил вовремя',
  target_moved: 'в ветке появились новые коммиты, проверьте обновления ещё раз',
  dirty: 'в каталоге программы есть правки, которых нет в коммитах',
  diverged: 'в каталоге программы есть коммиты, которых нет в репозитории',
  other_branch: 'каталог программы стоит на другой ветке',
  nothing_to_do: 'обновлять нечего',
  no_installer: 'изменились зависимости, а в окружении нет ни pip, ни uv',
  deps_failed: 'зависимости не установились',
  import_failed: 'новый код не запускается',
  no_health: 'после перезапуска служба не ответила',
  interrupted: 'исполнитель обновления остановился, не закончив; служба работает на прежнем коде',
  interrupted_on_new_code: 'исполнитель обновления остановился, когда новый код уже лежал на диске; '
    + 'служба работает на прежнем, перезапуск запустит новый без проверки',
  runner_error: 'исполнитель обновления сам завершился с ошибкой, прежний код возвращён',
  bad_data_dir: 'каталог обновления в данных службы подменён или недоступен',
  bad_request: 'заявка на обновление составлена неверно',
  bad_settings: 'настройки обновления в .env заданы неверно',
};

const UPDATE_OUTCOMES = {
  ok: 'успешно',
  failed: 'не удалось',
  rolled_back: 'служба не ответила на новом коде, возвращён прежний',
  running: 'идёт',
  restarting: 'служба перезапускается',
};

const errorText = (error) => (error ? UPDATE_ERRORS[error.code] || error.code : '');
const commitLine = (c) => (c ? `${c.short} · ${c.subject}` : 'неизвестно');

const stuckText = (state) => (state.mode === 'request'
  ? 'Заявку никто не забрал: единица обновления на хосте не установлена или не запущена.'
  : 'Заявку никто не забрал: исполнитель обновления не запустился.');

function updateHeadline(state) {
  if (state.mode === 'off') return UPDATE_OFF[state.reason] || 'Обновление из консоли недоступно.';
  if (state.busy) {
    const steps = state.update?.steps || [];
    const last = steps[steps.length - 1];
    return `Идёт обновление. ${last ? `${UPDATE_STEPS[last.code] || last.code}.` : 'Заявка принята.'}`;
  }
  if (state.pending?.stuck) return stuckText(state);
  if (state.restart_needed) {
    return 'Код на диске не тот, на котором работает служба. Сначала нужен перезапуск службы.';
  }
  const check = state.check;
  if (!check) return 'Проверки обновлений ещё не было.';
  if (check.status !== 'ok') return `Проверка не удалась: ${errorText(check.error)}.`;
  const when = localTime(check.at);
  if (!check.behind) return `Обновлений нет. Проверено ${when}.`;
  const blocked = state.blockers.map((code) => UPDATE_ERRORS[code] || code).join('; ');
  return `Новых коммитов: ${check.behind}. Проверено ${when}.`
    + (blocked ? ` Обновить отсюда нельзя: ${blocked}.` : '');
}

function renderUpdate(state) {
  $('update-state').textContent = updateHeadline(state);
  const facts = [
    ['Работает', state.running
      ? `${commitLine(state.running)} (коммит от ${localTime(state.running.at)})`
      : 'коммит неизвестен'],
    ['Запущена', localTime(state.started_at)],
  ];
  if (state.mode !== 'off') facts.push(['Откуда', `origin, ветка ${state.branch}`]);
  if (state.restart_needed) {
    facts.push(['На диске', `${commitLine(state.disk)}: служба его ещё не запустила, нужен перезапуск`]);
  }
  const update = state.update;
  if (update) {
    const from = (update.from || '').slice(0, 7) || '?';
    const outcome = UPDATE_OUTCOMES[update.status] || update.status;
    facts.push(['Последнее обновление',
      `${from} → ${(update.to || '').slice(0, 7)}, ${localTime(update.finished_at || update.started_at)}: `
      + `${outcome}${update.requested_by ? ` (запустил ${update.requested_by})` : ''}`]);
    if (update.backup) facts.push(['Копия базы перед ним', update.backup]);
  }
  fill($('update-facts'), kv(facts));

  const check = state.check;
  const commits = (check && check.status === 'ok' && check.commits) || [];
  $('update-commits').hidden = commits.length === 0;
  fill($('update-commits'), commits.map((c) => el('li', commitLine(c))));

  const notes = [];
  if (commits.length && check.behind > commits.length) {
    notes.push(`Показаны последние ${commits.length} из ${check.behind}.`);
  }
  if (check?.deps_changed) notes.push('Меняются зависимости: обновление переустановит пакет.');
  if (check?.weights_changed) notes.push('Меняется список весов локальных моделей: они будут докачаны.');
  $('update-notes').hidden = notes.length === 0;
  $('update-notes').textContent = notes.join(' ');

  // The steps are shown while an update goes and after one that did not end
  // well; a clean one is a line in the table above.
  const showSteps = Boolean(update) && update.status !== 'ok';
  $('update-steps').hidden = !showSteps;
  fill($('update-steps'), showSteps ? (update.steps || []).map((step) => el('li',
    `${UPDATE_STEPS[step.code] || step.code}${step.detail ? ` (${step.detail})` : ''}`)) : []);
  const failure = update && update.status !== 'ok' ? update.error : check?.status === 'failed' ? check.error : null;
  $('update-error').hidden = !failure;
  $('update-error').textContent = failure
    ? `${errorText(failure)}${failure.detail ? `\n${failure.detail}` : ''}` : '';

  $('update-check').disabled = state.mode === 'off' || state.busy;
  $('update-apply').hidden = !state.can_update;
  $('update-hint').textContent = state.can_update
    ? 'Служба перезапустится; если новый код не ответит, вернётся прежний.' : '';
}

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Through the restart the service does not answer at all, so a failed read is
// expected here and is not an error to show.
// `requestId` is the request this page sent (or found under way): the outcome
// shown must be that request's, not an earlier update's that happens to be in
// the state.
async function watchUpdate(requestId) {
  const deadline = Date.now() + 8 * 60 * 1000;
  while (Date.now() < deadline) {
    await pause(2000);
    let state = null;
    try { state = await api('/update'); } catch (_) { /* restarting */ }
    if (!state) {
      $('update-state').textContent = 'Служба перезапускается…';
      continue;
    }
    renderUpdate(state);
    if (state.update?.request_id !== requestId) {
      if (state.pending?.stuck || !state.pending) {
        toast(state.pending ? stuckText(state) : 'Заявка на обновление пропала, проверьте ещё раз', true);
        return;
      }
      continue;
    }
    if (state.busy) continue;
    if (state.update?.status === 'ok') {
      toast('Служба обновлена. Страница перезагрузится.');
      // New page modules come with the new process; the ones in this tab are old.
      await pause(1500);
      if (typeof location.reload === 'function') location.reload();
    } else if (state.update) {
      toast(`Обновление не прошло: ${errorText(state.update.error)}`, true);
    }
    return;
  }
  toast('Обновление не закончилось за восемь минут, посмотрите журнал службы', true);
}

async function checkUpdates() {
  $('update-check').disabled = true;
  $('update-state').textContent = 'Спрашиваю репозиторий…';
  try {
    renderUpdate(await api('/update/check', { method: 'POST' }));
  } finally {
    $('update-check').disabled = false;
  }
}

async function applyUpdate() {
  const state = await api('/update');
  if (!state.can_update) { renderUpdate(state); return; }
  const { head, remote, behind } = state.check;
  if (!confirm(
    `Обновить службу с ${head.short} до ${remote.short} (коммитов: ${behind}) и перезапустить её?`
    + (state.active_runs ? ` Сейчас идёт прогонов: ${state.active_runs}, они прервутся.` : '')
    + ' Консоль несколько секунд не будет отвечать.')) return;
  const started = await api('/update', { method: 'POST', body: { to: remote.commit } });
  renderUpdate(started);
  await watchUpdate(started.pending?.id ?? started.update?.request_id);
}

async function bootUpdate() {
  const state = await api('/update');
  renderUpdate(state);
  // Opened while an update goes: follow that one.
  if (state.busy) await watchUpdate(state.pending?.id ?? state.update?.request_id);
}

async function purge() {
  const state = await api('/retention');
  const total = state.logs_to_delete + state.blobs_to_delete + state.orphan_blobs;
  if (!confirm(
    `Удалить ${state.logs_to_delete} записей журнала и `
    + `${state.blobs_to_delete + state.orphan_blobs} файлов? Отменить нельзя.`)) return;
  const result = await api('/retention/purge', { method: 'POST' });
  toast(`Удалено: ${result.deleted_logs} записей, ${result.deleted_blobs} файлов`);
  if (!total) return;
  await renderRetention();
}

async function boot() {
  const summary = await api('/health/summary');
  const caps = await api('/capabilities');
  const errors = await api(`/logs${query({ status: 'error', limit: 10 })}`);

  $('service-state').textContent = 'работает';
  $('service-detail').textContent =
    `${summary.version} · ${duration(summary.uptime_seconds)} · база ${megabytes(summary.db_bytes)}`
    + ` · файлы ${megabytes(summary.blob_bytes)}`;

  $('providers-count').textContent =
    `${summary.providers_usable}/${summary.providers_total}`;
  const broken = summary.providers.filter((p) => p.enabled && !p.configured);
  $('providers-detail').textContent = broken.length
    ? `не настроены: ${broken.map((p) => p.id).join(', ')}`
    : 'все включённые поставщики настроены';

  $('models-count').textContent = String(summary.models_active);
  $('models-detail').textContent =
    `${summary.models_unpriced} без цены · ${summary.models_unverified} с неподтверждённой`
    + (summary.catalog_last_seen_at
      ? ` · сверка ${localTime(summary.catalog_last_seen_at)}`
      : '');

  const day = summary.last_24h;
  $('requests-count').textContent = String(day.requests);
  // The headline figure says "не менее" whenever the selection holds requests
  // nobody can price — the same rule as the spend tab.
  $('requests-detail').textContent =
    `${day.is_lower_bound ? 'не менее ' : ''}$${money(day.total_usd)}`
    + (day.errors ? ` · ${day.errors} с ошибкой` : '')
    + (day.unpriced_requests ? ` · ${day.unpriced_requests} без методики цены` : '');

  fill($('work'), summary.work.map((item) => {
    const li = el('li');
    li.appendChild(el('a', item.text, { href: item.href }));
    return li;
  }));
  $('work-empty').hidden = summary.work.length > 0;

  const body = document.querySelector('#errors tbody');
  clear(body);
  $('no-errors').hidden = errors.items.length > 0;
  for (const entry of errors.items) {
    body.appendChild(row([
      localTime(entry.created_at),
      entry.external_user_id,
      caps.labels.channels[entry.channel]?.label || entry.channel,
      entry.task ? { node: taskIcons([entry.task]) } : entry.modality,
      { text: entry.error_message || '—', className: 'trunc', title: entry.error_message || '' },
      el('a', `#${entry.id}`, { href: `/logs?log=${entry.id}` }),
    ]));
  }

  await renderRetention();
  await renderNotifications();
  // Not awaited: while an update goes this keeps polling, and the rest of the
  // page should not wait for it.
  bootUpdate().catch((error) => toast(`Версия: ${error.message}`, true));

  // Nothing configured and nothing logged means this is a fresh install.
  if (!summary.models_active || (!summary.providers_usable && !day.requests)) {
    $('first-run').hidden = false;
    fill($('steps'), firstRunSteps(summary).map(([title, detail, link]) => {
      const item = el('li');
      item.appendChild(el('b', title));
      item.appendChild(el('div', detail, { className: 'muted mono' }));
      if (link) item.appendChild(el('a', link[1], { href: link[0] }));
      return item;
    }));
  }
}

$('purge').addEventListener('click',
  () => purge().catch((error) => toast(error.message, true)));
$('notify-test').addEventListener('click',
  () => sendTestNotification().catch((error) => toast(error.message, true)));
$('update-check').addEventListener('click',
  () => checkUpdates().catch((error) => toast(error.message, true)));
$('update-apply').addEventListener('click',
  () => applyUpdate().catch((error) => toast(error.message, true)));

boot().catch((error) => toast(`Не удалось собрать обзор: ${error.message}`, true));
