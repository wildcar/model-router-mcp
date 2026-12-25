// Load every page module against the stub DOM and the real API fixtures.
//
// What this catches, cheaply and without a browser: a mistyped element id, a
// handler bound to a node the template does not have, a page reading a field
// the API does not send, and any assignment to innerHTML. Playwright arrives in
// wave 2 for the things a stub cannot see — layout, focus, real clicks.
//
// Usage: node tests/js/run-pages.mjs

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

import { taskIcons } from '../../router_mcp/web/static/js/core/tasks.js';
import { installGlobals, makeDocument, parseFixture } from './dom-stub.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const web = join(here, '..', '..', 'router_mcp', 'web');

const fixture = (name) =>
  JSON.parse(readFileSync(join(here, 'fixtures', `${name}.json`), 'utf8'));

// One invitation as the administrator's API returns it: an application that
// was sent, with a question from the applicant nobody answered yet.
const inviteCard = {
  invite: { id: 7, prefix: 'mri_Ab12Cd', status: 'submitted', state: 'submitted',
    waiting: true, note: 'Иванов, отдел продаж', name: 'Сводки продаж',
    contact_email: 'ivanov@example.org', project_id: 'sales-digest',
    created_at: '2026-12-01T10:00:00+00:00', created_by: 'admin',
    expires_at: '2026-12-08T10:00:00+00:00', submitted_at: '2026-12-01T11:00:00+00:00',
    resolved_at: null, resolved_by: null, claimed_at: null, messages: 1,
    last_author: 'applicant', last_message_at: '2026-12-01T11:05:00+00:00' },
  fields: [
    { name: 'name', label: 'Название проекта', type: 'string', required: true, source: 'person', about: '', max_chars: 200 },
    { name: 'project_id', label: 'Идентификатор', type: 'string', required: false, source: 'either', about: '', max_chars: 40 },
    { name: 'contact_email', label: 'Почта для связи', type: 'string', required: true, source: 'person', about: '', max_chars: 200 },
    { name: 'purpose', label: 'Назначение', type: 'string', required: true, source: 'person', about: '', max_chars: 4000 },
    { name: 'tasks', label: 'Задачи', type: 'list of strings', required: false, source: 'either', about: '', max_chars: 200 },
    { name: 'models', label: 'Модели', type: 'list', required: false, source: 'either', about: '', max_chars: 200 },
    { name: 'perimeter', label: 'Куда могут уходить данные', type: 'string', required: true, source: 'person', about: '', max_chars: 200 },
  ],
  application: { name: 'Сводки продаж', project_id: 'sales-digest',
    contact_email: 'ivanov@example.org', purpose: 'Короткие сводки по письмам клиентов',
    tasks: ['text-to-text'], perimeter: 'national',
    models: [{ provider: 'deepseek', model_id: 'deepseek-chat' }] },
  missing: [],
  offered: [
    { provider: 'deepseek', model_id: 'deepseek-chat', display_name: 'DeepSeek Chat',
      tasks: ['text-to-text'], perimeter: 'foreign', is_active: true },
  ],
  resolution: null,
  messages: [
    { id: 1, author: 'applicant', author_name: null,
      text: 'Есть ли модель для <b>картинок</b>?', created_at: '2026-12-01T11:05:00+00:00' },
  ],
};

// A project asks for two models by name; one of them the registry never had.
const requestCard = {
  request: { id: 12, project_id: 'posinus', kind: 'models', status: 'open', opened_by: 'project',
    waiting: true, asked: { models_add: [{ provider: 'deepseek', model_id: 'deepseek-chat' },
      { provider: 'openrouter', model_id: 'made/up' }],
    models_remove: [{ provider: 'openrouter', model_id: 'old/one' }] },
    granted: null, created_at: '2026-12-23T10:00:00+00:00', resolved_at: null, resolved_by: null,
    messages: 1, last_author: 'project', last_message_at: '2026-12-23T10:00:00+00:00' },
  project: { id: 'posinus', name: 'Posinus', contact_email: 'owner@example.org',
    perimeter: 'foreign', problem: null },
  now: { models: [{ provider: 'openrouter', model_id: 'old/one' }], limit_rub: 5000 },
  models_add: [
    { provider: 'deepseek', model_id: 'deepseek-chat', display_name: 'DeepSeek Chat',
      tasks: ['text-to-text'], in_registry: true, fenced: false },
    { provider: 'openrouter', model_id: 'made/up', display_name: null, tasks: [],
      in_registry: false, fenced: false },
  ],
  models_remove: [{ provider: 'openrouter', model_id: 'old/one', display_name: null, tasks: [],
    in_registry: true, fenced: false }],
  messages: [{ id: 1, author: 'project', author_name: null, text: 'Для <b>сводок</b>',
    created_at: '2026-12-23T10:00:00+00:00' }],
  letters: { server: true, to: 'owner@example.org' },
};
const decidedCard = { ...requestCard,
  request: { ...requestCard.request, status: 'changed', waiting: false, resolved_by: 'admin',
    resolved_at: '2026-12-23T11:00:00+00:00',
    granted: { models_add: [{ provider: 'deepseek', model_id: 'deepseek-chat' }] } } };

const projectCard = {
  requests: [
    { id: 12, project_id: 'posinus', kind: 'models', status: 'open', opened_by: 'project',
      asked: {}, granted: null, created_at: '2026-12-23T10:00:00+00:00', resolved_at: null },
    { id: 9, project_id: 'posinus', kind: 'limit', status: 'approved', opened_by: 'admin',
      asked: { limit_rub: 5000 }, granted: { limit_rub: 5000 }, resolved_by: 'admin',
      created_at: '2026-12-10T10:00:00+00:00', resolved_at: '2026-12-10T10:00:00+00:00' },
  ],
  invite: { id: 7, created_at: '2026-12-01T10:00:00+00:00', resolved_at: '2026-12-02T10:00:00+00:00',
    resolved_by: 'admin', resolution: { models: [{ provider: 'a', model_id: 'b' }] } },
  project: { id: 'posinus', name: 'Posinus', status: 'active', all_models: false,
    problem: null, contact_email: 'owner@example.org', expires_at: null,
    app_url: 'https://example.org', app_name: null,
    limit_rub: 5000, alert_thresholds: [80, 100], report_every: 'day',
    created_at: '2026-11-26T10:00:00+00:00' },
  // Wave D: the month against the limit, the thresholds already told about,
  // and a granted model whose spend the limit cannot see.
  spend: { limit_rub: 5000, spent_rub: 4100.5, limit_left_rub: 899.5,
    period_start: '2026-12-01', period_end: '2026-12-31' },
  alerts: [{ threshold: 80, limit_rub: 5000, spent_rub: 4010,
    sent_at: '2026-12-01T18:00:00+00:00' }],
  unfactored: [{ service_provider_id: 'bothub', model_id: 'gpt-4.1-nano' }],
  report: { letters: true, last: { every: 'day', period_start: '2026-12-01', attempts: 2,
    attempted_at: '2026-12-02T06:05:00+00:00', sent_at: null, error: 'SMTPException: no' } },
  openai_models: ['deepseek-chat'],
  openai_embedding_models: ['bge-m3'],
  openai_image_models: ['gpt-image-2'],
  tokens: [
    { id: 1, project_id: 'posinus', prefix: 'mrp_Ab12Cd', label: 'первый',
      created_at: '2026-11-26T10:05:00+00:00', last_used_at: '2026-11-26T12:00:00+00:00',
      revoked_at: null },
  ],
  models: [
    { service_provider_id: 'deepseek', model_id: 'deepseek-chat', display_name: 'DeepSeek Chat',
      tasks: ['text-to-text'], is_active: true, deprecated_at: null,
      granted_at: '2026-11-26T10:06:00+00:00', granted_by: 'admin' },
    { service_provider_id: 'openrouter', model_id: 'gone/model', display_name: null,
      tasks: [], is_active: null, deprecated_at: null,
      granted_at: '2026-11-26T10:06:00+00:00', granted_by: 'admin' },
  ],
  log_models: [
    { service_provider_id: 'deepseek', model_id: 'deepseek-chat', requests: 900, ok: 890,
      last_at: '2026-11-26T12:00:00+00:00' },
    { service_provider_id: 'openrouter', model_id: 'google/gemini-flash', requests: 40,
      ok: 40, last_at: '2026-11-20T12:00:00+00:00' },
  ],
};

const fxState = {
  source: 'cbr',
  current: { date: '2026-12-02', usd_rub: 78.2345, source: 'cbr',
    fetched_at: '2026-12-02T06:00:00+00:00' },
  age_days: 0, stale: false, last_error: null, last_error_at: null,
  rates: [{ date: '2026-12-02', usd_rub: 78.2345, source: 'cbr',
    fetched_at: '2026-12-02T06:00:00+00:00' }],
};

// «Версия и обновление»: two commits ahead, one of them touching the
// dependencies, and an earlier update that was rolled back.
const updateState = {
  mode: 'direct', reason: null, branch: 'main',
  running: { commit: 'a'.repeat(40), short: 'aaaaaaa', subject: 'docs: the running one',
    at: '2026-12-02T07:00:00+00:00' },
  disk: { commit: 'a'.repeat(40), short: 'aaaaaaa', subject: 'docs: the running one' },
  started_at: '2026-12-02T07:10:00+00:00',
  check: { status: 'ok', at: '2026-12-03T06:00:00+00:00', request_id: 'c1', behind: 2, ahead: 0,
    head: { commit: 'a'.repeat(40), short: 'aaaaaaa', subject: 'docs: the running one' },
    remote: { commit: 'c'.repeat(40), short: 'ccccccc', subject: 'feat: the newest' },
    commits: [
      { commit: 'c'.repeat(40), short: 'ccccccc', subject: 'feat: the newest',
        at: '2026-12-03T05:00:00+00:00' },
      { commit: 'b'.repeat(40), short: 'bbbbbbb', subject: 'fix: the one before',
        at: '2026-12-03T04:00:00+00:00' },
    ],
    deps_changed: true, weights_changed: false, blockers: [] },
  update: { status: 'rolled_back', from: '9'.repeat(40), to: 'a'.repeat(40),
    requested_by: 'admin', started_at: '2026-12-01T10:00:00+00:00',
    finished_at: '2026-12-01T10:03:00+00:00', backup: '/data/router.db.before-update-9999999',
    steps: [{ code: 'fetch', at: '', detail: '' }, { code: 'put_back', at: '', detail: '' }],
    warnings: [], error: { code: 'no_health', detail: '120 s' } },
  pending: null, busy: false, restart_needed: false, can_update: true, blockers: [],
  active_runs: 3,
};

const ROUTES = {
  '/api/v1/update': updateState,
  'POST /api/v1/update/check': updateState,
  // Accepted, not yet picked up; the next read finds no trace of the request,
  // which the page has to say and not take the old outcome for its own.
  'POST /api/v1/update': { ...updateState, busy: true,
    pending: { id: 'r2', action: 'apply', at: '', waiting_seconds: 0, stuck: false } },
  '/api/v1/capabilities': fixture('capabilities'),
  '/api/v1/registry/tree': fixture('tree'),
  '/api/v1/registry/models': fixture('models'),
  '/api/v1/logs': fixture('logs'),
  // One route serves all three fields: the stub matches on the path alone.
  '/api/v1/logs/suggest': { items: ['web-tester', 'bot-77'], total: 2,
    next_cursor: null, facets: {} },
  '/api/v1/logs/1': fixture('log-detail'),
  '/api/v1/logs/2': fixture('log-detail'),
  '/api/v1/logs/4821': fixture('run-ok'),
  // The entry window's ▲ ▼: row 1 is the newest, so «up» has nowhere to go.
  '/api/v1/logs/1/neighbors': { newer_id: null, older_id: 2 },
  '/api/v1/logs/2/neighbors': { newer_id: 1, older_id: 3 },
  '/api/v1/logs/images': fixture('images'),
  '/api/v1/usage': fixture('usage'),
  '/api/v1/rent': {
    month: '2026-12', current: true, months: ['2026-12', '2026-11'],
    payments: [{ id: 3, provider_id: 'codex-oauth', name: 'ChatGPT', monthly_cost: 20,
      currency: 'USD', basis: 'tokens', router_share: 0.5, first_month: '2026-11', last_month: null }],
    items: [{ id: 3, provider_id: 'codex-oauth', name: 'ChatGPT', monthly_cost: 20,
      currency: 'USD', basis: 'tokens', router_share: 0.5, fx_rate: 80, fx_date: '2026-12-23',
      amount_rub: 800, unallocated_rub: 0, closed_at: null, requests_without_units: 2,
      projects: [{ project_id: 'posinus', name: 'Posinus', requests: 5, units: 300, share: 0.75, amount_rub: 600 },
        { project_id: '', name: '', requests: 1, units: 100, share: 0.25, amount_rub: 200 }] }],
    by_project: [], bases: ['tokens', 'seconds', 'requests'] },
  'PATCH /api/v1/rent/payments/3': { id: 3 },
  'GET /api/v1/registry/providers': { items: [{ id: 'codex-oauth', display_name: 'Codex' }] },
  '/api/v1/health/summary': fixture('health-summary'),
  '/api/v1/retention': { log_retention_days: 90, blob_retention_days: 30,
    log_cutoff: '2026-04-27T00:00:00+00:00', blob_cutoff: '2026-06-26T00:00:00+00:00',
    logs_to_delete: 12, blobs_to_delete: 4, orphan_blobs: 1, total_logs: 8213 },
  'POST /api/v1/retention/purge': { deleted_logs: 12, deleted_blobs: 5,
    logs_to_delete: 12, blobs_to_delete: 4, orphan_blobs: 1, total_logs: 8213,
    log_retention_days: 90, blob_retention_days: 30 },
  '/api/v1/notifications': { enabled: true,
    channels: [{ name: 'telegram', targets: 1, detail: 'чатов: 1' }],
    muted_codes: ['content_filter', 'response_truncated'], muted_apps: [], muted_users: [],
    cooldown_seconds: 600, counts: { sent: 2, muted: 5, throttled: 1, failed: 0 },
    recent: [{ at: '2026-09-12T10:00:00+00:00', log_id: 4821, code: 'content_filter',
      provider: 'replicate', model_id: 'x/y', outcome: 'muted_code', detail: null }] },
  'POST /api/v1/notifications/test': { ok: true,
    results: [{ channel: 'telegram', status: 'ok', detail: null }] },
  '/api/v1/mcp/summary': fixture('mcp-summary'),
  'POST /api/v1/providers/openrouter/probe': { provider_id: 'openrouter', status: 'ok',
    detail: 'Каталог ответил, моделей 345', latency_ms: 210, age_seconds: 3 },
  'POST /api/v1/mcp/probe': { status: 'ok', detail: 'инструментов 7', tools: 7, latency_ms: 4 },
  'POST /api/v1/registry/models/bulk': { action: 'deprecate', changed: [], count: 0 },
  'POST /api/v1/plan': fixture('plan'),
  // A run is accepted, then polled. The stub answers the poll with a finished
  // run so the page module walks the whole path in one turn.
  'POST /api/v1/runs': { run_id: 'r-1', status: 'running', steps: [], result: null,
    error: null, log_id: null },
  '/api/v1/runs/r-1': { run_id: 'r-1', status: 'ok', log_id: 4821,
    steps: fixture('run-ok').steps, result: fixture('run-ok'), error: null },
  // The live catalog: asked on demand, stored only for what is adopted.
  '/api/v1/registry/catalog/codex-oauth': {
    provider_id: 'codex-oauth', scope: 'full', has_catalog: true, total: 3, known: 1,
    items: [
      { model_id: 'gpt-5.4', display_name: 'GPT-5.4', tasks: ['text-to-text'],
        capabilities: ['vision', 'effort:high'], context_length: 272000,
        prompt_price: 0, completion_price: 0, price_source_kind: 'unknown',
        known: true, active: true, confirmed_at: '2026-07-20T10:00:00+00:00' },
      { model_id: 'gpt-5.6-sol', display_name: 'GPT-5.6-Sol', tasks: ['text-to-text'],
        capabilities: ['effort:ultra'], context_length: 272000,
        prompt_price: 0, completion_price: 0, price_source_kind: 'unknown',
        known: false, active: false, confirmed_at: null },
      { model_id: 'gpt-5.6-luna', display_name: 'GPT-5.6-Luna', tasks: ['text-to-text'],
        capabilities: [], context_length: 272000,
        prompt_price: 0, completion_price: 0, price_source_kind: 'unknown',
        known: false, active: false, confirmed_at: null },
    ],
  },
  'POST /api/v1/registry/catalog/codex-oauth/adopt': {
    provider_id: 'codex-oauth', adopted: ['gpt-5.6-sol'], count: 1 },
  'POST /api/v1/registry/catalog/codex-oauth/prune': {
    provider_id: 'codex-oauth', dry_run: true, retired: ['gpt-5.4-mini'],
    deleted: ['gpt-5.2-relic'], kept_confirmed: 2, kept_curated: 1, kept_in_log: 0 },
  // «Проекты»: the list, one card, and the three writes the card makes.
  '/api/v1/projects': { total: 2, next_cursor: null, facets: {}, items: [
    { id: 'console', name: 'Консоль', status: 'active', all_models: true, models: 0,
      tokens: 0, last_used_at: null, problem: null, contact_email: null,
      expires_at: null, app_url: null, app_name: null, created_at: '2026-11-26T10:00:00+00:00' },
    { id: 'posinus', name: 'Posinus', status: 'active', all_models: false, models: 1,
      tokens: 1, last_used_at: '2026-11-26T12:00:00+00:00', problem: null,
      contact_email: 'owner@example.org', expires_at: null,
      app_url: 'https://example.org', app_name: null,
      limit_rub: 5000, alert_thresholds: [80, 100],
      spend: { limit_rub: 5000, spent_rub: 4100.5, limit_left_rub: 899.5,
        period_start: '2026-12-01', period_end: '2026-12-31' },
      created_at: '2026-11-26T10:00:00+00:00' },
  ] },
  // The dollar in roubles, as «Подключения» shows it.
  '/api/v1/fx': fxState,
  'PUT /api/v1/fx': { ...fxState,
    current: { date: '2026-12-02', usd_rub: 80, source: 'manual', fetched_at: null } },
  'POST /api/v1/fx/refresh': { ...fxState, error: null },
  '/api/v1/projects/unassigned-logs': { total: 1, next_cursor: null, facets: {}, items: [
    { field: 'client_id', value: 'agentish', rows: 4210, last_at: '2026-11-25T09:00:00+00:00' },
  ] },
  '/api/v1/projects/posinus': projectCard,
  'PATCH /api/v1/projects/posinus': projectCard,
  'PUT /api/v1/projects/posinus/models': projectCard,
  'POST /api/v1/projects/posinus/assign-logs': { assigned: 4210, ...projectCard },
  'POST /api/v1/projects/posinus/tokens': { id: 2, project_id: 'posinus',
    prefix: 'mrp_Zx81Qa', label: 'боевой сервер', created_at: '2026-11-26T13:00:00+00:00',
    last_used_at: null, revoked_at: null, token: 'mrp_Zx81Qa-the-only-time-it-is-shown' },
  '/api/v1/requests': { total: 1, next_cursor: null, facets: {}, waiting: 1,
    items: [requestCard.request] },
  '/api/v1/requests/12': requestCard,
  'POST /api/v1/requests/12/messages': requestCard,
  'POST /api/v1/requests/12/approve': decidedCard,
  // «Приглашения»: the list, one card and the writes the card makes.
  '/api/v1/invites': { total: 2, next_cursor: null, facets: {}, waiting: 1, items: [
    inviteCard.invite,
    { ...inviteCard.invite, id: 6, state: 'claimed', status: 'claimed', waiting: false,
      note: 'Петрова', project_id: 'archive', last_author: 'admin' },
  ] },
  'POST /api/v1/invites': { ...inviteCard, code: 'mri_Qw12Er-the-only-time',
    path: '/invite/mri_Qw12Er-the-only-time' },
  '/api/v1/invites/7': inviteCard,
  'PATCH /api/v1/invites/7': inviteCard,
  'POST /api/v1/invites/7/messages': inviteCard,
  'POST /api/v1/invites/7/approve': { ...inviteCard,
    invite: { ...inviteCard.invite, status: 'approved', state: 'approved', waiting: false } },
  'POST /api/v1/registry/providers': { id: 'vllm-9', configured: true,
    sync: { seen: 1, added: 1 } },
  'POST /api/v1/registry/refresh': { providers: [
    { provider_id: 'openrouter', seen: 345, added: 2, updated: 14, deprecated: 1, skipped: null },
    { provider_id: 'deepseek', seen: 0, added: 0, updated: 0, deprecated: 0, skipped: 'not configured' },
  ] },
};

// The page's markup, minus Jinja: the template body is what the module drives.
function template(name) {
  const raw = readFileSync(join(web, 'templates', `${name}.html`), 'utf8');
  const start = raw.indexOf('{% block content %}');
  const end = raw.lastIndexOf('{% endblock %}');
  return raw.slice(start, end)
    // Comments go first: now that the parser keeps inter-tag text, a Jinja
    // comment left in place would surface as visible page text.
    .replace(/\{#[\s\S]*?#\}/g, '')
    .replace(/\{[%{][^}]*[%}]\}/g, '');
}

const failures = [];
const notes = [];

/** Let the module's promise chain run to completion. */
async function settle(turns = 30) {
  for (let i = 0; i < turns; i += 1) await new Promise((r) => setImmediate(r));
}

function check(name, condition, detail = '') {
  if (condition) notes.push(`  ok   ${name}`);
  else failures.push(`  FAIL ${name}${detail ? ` — ${detail}` : ''}`);
}

async function runPage(page, templateName, assertions) {
  const doc = makeDocument();
  parseFixture(template(templateName), doc);
  const calls = installGlobals(doc, ROUTES);
  const errors = [];
  process.on('unhandledRejection', (reason) => errors.push(String(reason)));
  try {
    // Cache-bust so each page gets a fresh module instance.
    await import(`${join(web, 'static', 'js', 'pages', `${page}.js`)}?t=${Date.now()}`);
  } catch (error) {
    failures.push(`  FAIL ${page} threw on load — ${error.message}`);
    return;
  }
  await settle();
  if (errors.length) failures.push(`  FAIL ${page} rejected — ${errors[0]}`);
  console.log(`\n${page}: ${calls.length} запросов к API`);
  // Assertions may click something that loads asynchronously, so they get
  // `settle` and may be async themselves.
  await assertions(doc, calls, settle);
  console.log(notes.splice(0).join('\n'));
}

// Task icons: one group per result, so what a model reads and what it gives are
// never mixed into a pair it does not support.
{
  const doc = makeDocument();
  installGlobals(doc, {});
  const groups = taskIcons(['text-to-image', 'image-to-text', 'text-to-text']).querySelectorAll('.task')
    .map((g) => g.querySelectorAll('.kind').map((k) => k.className.split('kind-')[1]).join(' '));
  check('значки: задачи сгруппированы по результату',
    groups.join(' | ') === 'text image text | text image', groups.join(' | '));
  check('значки: без задач стоит прочерк', taskIcons([]).textContent === '—');
  check('значки: незнакомая задача не роняет страницу',
    taskIcons(['smell-to-text']).textContent.includes('smell-to-text'));
}

const text = (doc, id) => doc.getElementById(id)?.textContent ?? '';
const rowsOf = (doc, id) => doc.querySelector(`#${id} tbody`)?.children.length ?? 0;

await runPage('overview', 'overview', (doc) => {
  check('обзор: плитка поставщиков заполнена', /\d+\/\d+/.test(text(doc, 'providers-count')),
    text(doc, 'providers-count'));
  check('обзор: плитка реестра заполнена', text(doc, 'models-count') !== '—');
  check('обзор: uptime и размеры показаны', text(doc, 'service-detail').includes('МБ'),
    text(doc, 'service-detail'));
  // A fresh install must get steps, and a running one a work list — never a
  // wall of zeroes (§14).
  const hasWork = doc.getElementById('work').children.length > 0
    || doc.getElementById('work-empty').hidden === false;
  check('обзор: список работы или явное «ничего не требует внимания»', hasWork);
  check('обзор: ошибки перечислены или названы отсутствующими',
    rowsOf(doc, 'errors') > 0 || doc.getElementById('no-errors')?.hidden === false);
  // Retention: the policy in words, and what a purge would take with it.
  check('обзор: политика хранения названа',
    text(doc, 'retention-policy').includes('90 дн.'), text(doc, 'retention-policy'));
  check('обзор: показано, что будет удалено',
    doc.getElementById('retention').children.length === 4);
  check('обзор: файлы без записи посчитаны отдельно',
    doc.querySelector('#retention').textContent.includes('Файлов без записи'));
  // Notifications: the channels in words, the muted codes, the last outcomes.
  check('обзор: каналы оповещений названы',
    text(doc, 'notify-state').includes('telegram'), text(doc, 'notify-state'));
  check('обзор: коды в тишине перечислены',
    doc.querySelector('#notify').textContent.includes('content_filter'));
  check('обзор: судьба последних ошибок показана',
    doc.querySelector('#notify').textContent.includes('код в тишине'));
});

await runPage('overview', 'overview', async (doc, calls, settleNow) => {
  await settleNow();
  const facts = doc.getElementById('update-facts').textContent;
  check('обновление: работающий коммит назван', facts.includes('aaaaaaa · docs: the running one'),
    facts.slice(0, 120));
  check('обновление: число новых коммитов в заголовке',
    text(doc, 'update-state').includes('Новых коммитов: 2'), text(doc, 'update-state'));
  check('обновление: входящие коммиты перечислены',
    doc.getElementById('update-commits').children.length === 2
    && doc.getElementById('update-commits').textContent.includes('feat: the newest'));
  check('обновление: смена зависимостей названа',
    text(doc, 'update-notes').includes('зависимости'), text(doc, 'update-notes'));
  check('обновление: прошлый откат виден словами и шагами',
    facts.includes('возвращён прежний') && facts.includes('запустил admin')
    && doc.getElementById('update-steps').children.length === 2
    && text(doc, 'update-error').includes('служба не ответила'), text(doc, 'update-error'));
  check('обновление: копия базы названа', facts.includes('before-update-9999999'));
  check('обновление: кнопка обновления показана', doc.getElementById('update-apply').hidden === false);

  doc.getElementById('update-check').dispatch('click');
  await settleNow();
  check('обновление: проверка уходит на сервер',
    calls.some((c) => c.method === 'POST' && c.url.endsWith('/update/check')));

  doc.getElementById('update-apply').dispatch('click');
  await settleNow();
  const sent = calls.find((c) => c.method === 'POST' && c.url.endsWith('/api/v1/update'));
  check('обновление: уходит полный коммит из проверки',
    sent && JSON.parse(sent.body).to === 'c'.repeat(40), sent && sent.body);
  check('обновление: чужой прошлый исход не выдан за свой',
    !text(doc, 'toast').includes('Служба обновлена'), text(doc, 'toast'));
});

await runPage('logs', 'logs', async (doc, _calls, settleNow) => {
  check('журнал: строки отрисованы', rowsOf(doc, 'logs') > 0);
  check('журнал: подпись часового пояса на месте', text(doc, 'tz').includes('UTC'));
  check('журнал: счётчик показан', text(doc, 'count').includes('показано'));
  // The error row opens under its entry — the whole point of §13.
  const body = doc.querySelector('#logs tbody');
  check('журнал: текст ошибки виден', body.textContent.includes('UnknownModel'),
    body.textContent.slice(0, 80));

  // Provider before model, tokens split into their four kinds.
  const header = doc.querySelector('#logs thead').textContent;
  check('журнал: колонка поставщика перед моделью',
    header.includes('Поставщик') && header.indexOf('Поставщик') < header.indexOf('Модель'));
  check('журнал: токены разбиты на четыре колонки',
    ['Промпт', 'Кэш', 'Ответ', 'Рассужд.'].every((t) => header.includes(t)), header);
  // children: [error row, its error line, ok row] — the ok row carries the JSON request.
  const okRow = body.children[2];
  check('журнал: поставщик показан в строке', okRow.textContent.includes('openrouter'),
    okRow.textContent.slice(0, 120));
  check('журнал: в ячейке запроса текст, не JSON',
    okRow.textContent.includes('сколько будет 2+2') && !okRow.textContent.includes('"role"'),
    okRow.textContent.slice(-80));
  const requestCell = okRow.children[okRow.children.length - 1];
  check('журнал: JSON запроса остался в тултипе',
    String(requestCell.title || '').includes('"role"'));
  // Row 3 carries a history cut mid-message at the 4000-character column
  // limit: broken JSON must still surface as words, not punctuation.
  const cutRow = body.children[3];
  check('журнал: обрезанный JSON тоже отдаёт слова',
    cutRow.textContent.includes('Заголовок: почем') && !cutRow.textContent.includes('"role"'),
    cutRow.textContent.slice(-80));
  // ru-RU groups digits with a non-breaking space: 1200 renders as «1 200».
  const okDigits = okRow.textContent.replace(/ /g, ' ');
  check('журнал: счётчики токенов по своим колонкам, с разрядами',
    okDigits.includes('1 200') && okDigits.includes('900')
      && okDigits.includes('340') && okDigits.includes('64'), okDigits.slice(0, 160));

  // Opening an entry has to answer «что спросили», not only «что ответили»:
  // before the «Запрос» tab the request was nowhere on this screen. It opens
  // in a window over the table now, with the neighbours a click away.
  body.children[0].dispatch('click');
  await settleNow();
  const detail = doc.getElementById('detail');
  check('журнал: окно записи открывается', detail.getAttribute('open') !== null);
  check('журнал: номер записи в заголовке окна', detail.textContent.includes('Запись #1'));
  const arrows = detail.querySelectorAll('.nav-btn');
  check('журнал: кнопки вверх и вниз рядом с номером', arrows.length === 2
    && arrows[0].textContent === '▲' && arrows[1].textContent === '▼');
  check('журнал: у самой новой записи «вверх» выключена', arrows[0].disabled === true);
  check('журнал: миниатюра картинки ответа в окне',
    detail.querySelectorAll('.thumb img').length === 1
      && detail.querySelector('.thumb img').src === '/blobs/f00d.png/thumb',
    detail.querySelector('.thumb img')?.src);
  check('журнал: миниатюра подписана стороной', detail.textContent.includes('ответ'));
  const tabNames = detail.querySelectorAll('.tab').map((t) => t.textContent);
  check('журнал: закладка Запрос на месте', tabNames.includes('Запрос'), tabNames.join(' · '));
  detail.querySelectorAll('.tab').find((t) => t.textContent === 'Запрос').dispatch('click');
  await settleNow();
  const pane = detail.querySelector('.tab-pane');
  check('журнал: в запросе виден текст и как спросили',
    pane.textContent.includes('привет') && pane.textContent.includes('Запрошенная модель'),
    pane.textContent.slice(0, 120));
  detail.querySelectorAll('.tab').find((t) => t.textContent === 'JSON').dispatch('click');
  await settleNow();
  check('журнал: в JSON есть и запрос, и ответ',
    detail.querySelector('.tab-pane').textContent.includes('JSON (запрос)')
      && detail.querySelector('.tab-pane').textContent.includes('JSON (ответ /api)'));
  // «Вниз» asks for the older row and its own neighbours, under the same filters.
  arrows[1].dispatch('click');
  await settleNow();
  check('журнал: «вниз» открывает следующую запись',
    _calls.some((c) => c.url === '/api/v1/logs/2')
      && _calls.some((c) => c.url.startsWith('/api/v1/logs/2/neighbors')),
    _calls.map((c) => c.url).slice(-3).join(' '));
  // The money left this screen: no tab, no spend table.
  check('журнал: закладки «Расход» больше нет',
    doc.getElementById('tab-spend') === null && doc.getElementById('spend') === null);
});

await runPage('spend', 'spend', async (doc, calls, settleNow) => {
  const totals = text(doc, 's-totals');
  check('расход: подтверждённые и неподтверждённые ставки разведены',
    totals.includes('подтверждённые ставки') && totals.includes('неподтверждённые ставки'),
    totals.slice(0, 120));
  check('расход: условная стоимость подписки названа отдельно',
    totals.includes('не списывалась'));
  check('расход: итог 12.00, без условных 0.84',
    totals.includes('12.000000'), totals.slice(0, 200));
  check('расход: строки сгруппированы', rowsOf(doc, 'spend') > 0);
  const spendHeader = doc.querySelector('#spend thead').textContent;
  check('расход: итог токенов остался и колонки разбиты',
    spendHeader.includes('Токенов')
      && ['Промпт', 'Кэш', 'Ответ', 'Рассужд.'].every((t) => spendHeader.includes(t)),
    spendHeader);
  check('расход: ссылка на выгрузку ведёт на CSV',
    (doc.getElementById('s-export').attributes.href || '').includes('/usage/export'));
  const rent = text(doc, 'r-items').replace(/\s/g, ' ');
  check('аренда: сумма, доля роутера и оценка названы',
    rent.includes('800,00 ₽') && rent.includes('доля роутера 50%') && rent.includes('это оценка'), rent);
  check('аренда: проект и запросы без проекта',
    rent.includes('Posinus') && rent.includes('600,00 ₽') && rent.includes('без проекта'), rent);
  check('аренда: предупреждает о запросах без токенов', rent.includes('Запросов без токенов: 2'), rent);
  doc.getElementById('r-items').querySelectorAll('button')
    .find((b) => b.textContent === 'Изменить').dispatch('click');
  await settleNow();
  check('аренда: форма заполнена', doc.getElementById('r-form').hidden === false
    && String(doc.getElementById('r-cost').value) === '20'
    && String(doc.getElementById('r-share').value) === '50');
  doc.getElementById('r-last').value = '2026-12';
  doc.getElementById('r-form').dispatch('submit', { preventDefault() {} });
  await settleNow();
  const saved = calls.find((c) => c.method === 'PATCH' && c.url.endsWith('/rent/payments/3'));
  check('аренда: доля уходит дробью, месяц строкой',
    Boolean(saved) && JSON.stringify(saved).includes('0.5') && JSON.stringify(saved).includes('2026-12'),
    JSON.stringify(saved));
});

await runPage('images', 'images', async (doc, calls, settleNow) => {
  const cards = doc.querySelectorAll('.shot');
  // Two entries, four pictures: one card per picture, not per row.
  check('картинки: карточка на каждую картинку', cards.length === 4, String(cards.length));
  check('картинки: сначала самая новая запись',
    cards[0].textContent.includes('#4821') && cards[3].textContent.includes('#4810'));
  const first = cards[0];
  check('картинки: номер ведёт на запись журнала',
    first.querySelectorAll('a').some((a) => a.attributes.href === '/logs?log=4821'));
  check('картинки: текст запроса под картинкой',
    first.textContent.includes('рыжий кот'), first.textContent.slice(0, 80));
  check('картинки: картинка грузится миниатюрой и открывается полной',
    first.querySelector('img').src === '/blobs/cafe.png/thumb'
      && first.querySelector('.shot-pic').attributes.href === '/blobs/cafe.png');
  check('картинки: сторона и роль подписаны',
    cards[1].textContent.includes('запрос · person') && cards[3].textContent.includes('ответ'));
  check('картинки: запись без текста так и названа', cards[1].textContent.includes('без текста'));
  check('картинки: счётчик картинок и записей',
    text(doc, 'count').includes('4 картинок из 2 записей'), text(doc, 'count'));
  check('картинки: конец списка назван', text(doc, 'count').includes('это всё'));
  // The journal's filter row, minus the money checkboxes and the group.
  for (const id of ['f-user', 'f-provider', 'f-model', 'f-app', 'f-status', 'f-task',
                    'f-channel', 'f-date', 'f-day-prev', 'reload']) {
    check(`картинки: фильтр ${id} на месте`, doc.getElementById(id) !== null);
  }
  check('картинки: без денежных флажков и группы тарификации',
    doc.getElementById('f-unverified') === null && doc.getElementById('f-fallback') === null
      && doc.getElementById('f-modality') === null);
  check('картинки: список задач из глоссария', doc.getElementById('f-task').children.length > 1);
  check('картинки: поставщики из журнала', doc.getElementById('f-provider').children.length > 1);
  const before = calls.length;
  doc.getElementById('f-status').value = 'error';
  doc.getElementById('f-status').dispatch('change');
  await settleNow();
  const asked = calls.slice(before).find((c) => c.url.startsWith('/api/v1/logs/images'));
  check('картинки: смена фильтра перезапрашивает ленту с ним',
    asked !== undefined && asked.url.includes('status=error') && !asked.url.includes('cursor='),
    asked?.url);
  check('картинки: лента перерисована с начала', doc.querySelectorAll('.shot').length === 4);
});

await runPage('models', 'models', async (doc, calls, settleNow) => {
  check('модели: таблица заполнена', rowsOf(doc, 'models') > 0);
  check('модели: счётчик показан', text(doc, 'count') !== '');
  // Facet counts come back with the rows, so the sidebar cannot disagree.
  check('модели: фасеты со счётчиками построены',
    doc.getElementById('facet-groups').children.length > 0);
  // Tasks are drawn, and their identifiers stay in the node for the API's sake.
  const drawn = doc.querySelector('#models tbody').querySelector('.tasks');
  check('модели: задачи показаны значками', drawn.querySelectorAll('.kind').length > 0
    && drawn.textContent.length > 0, drawn.textContent);
  // Opening a row must build the price card with the unit inside the field.
  doc.querySelector('#models tbody').children[0].dispatch('click');
  const card = doc.getElementById('card');
  check('модели: карточка открывается', card.hidden === false);
  check('модели: единица внутри поля', card.textContent.includes('$/1M'));
  check('модели: прежнее значение показано', card.textContent.includes('было'));
  check('модели: карточка говорит, подтверждена ли модель ответом',
    card.textContent.includes('Подтверждена ответом'));
  // Roles belong to models that take a second image, and nowhere else: on a chat
  // row six empty fields would teach the operator to scroll past the card.
  check('модели: у текстовой модели ролей вложений нет',
    doc.getElementById('edit-role-image') === null);
  const vton = [...doc.querySelectorAll('#models tbody tr')].find(
    (tr) => tr.textContent.includes('idm-vton'));
  vton.dispatch('click');
  check('модели: роли вложений показаны у image-to-image',
    doc.getElementById('edit-role-image') !== null);
  check('модели: сохранённая привязка подставлена в поле',
    doc.getElementById('edit-role-garment').value === 'garm_img',
    doc.getElementById('edit-role-garment').value);
  check('модели: свои параметры модели подставлены строкой',
    doc.getElementById('edit-extra-params').value === 'category, garment_des',
    doc.getElementById('edit-extra-params').value);
  // Peak hours: the table shows the base rate, so the row that has a second
  // rate has to say so — an unmarked number reads as the whole price list.
  const peak = [...doc.querySelectorAll('#models tbody tr')].find(
    (tr) => tr.textContent.includes('deepseek-v4-flash'));
  check('модели: строка с пиковым тарифом помечена в таблице',
    peak.textContent.includes('×2'), peak.textContent);
  peak.dispatch('click');
  check('модели: окна пика подставлены в поле',
    doc.getElementById('edit-peak-windows').value === '01:00-04:00, 06:00-10:00',
    doc.getElementById('edit-peak-windows').value);
  check('модели: множитель подставлен',
    doc.getElementById('edit-peak-multiplier').value === 2);
  doc.querySelector('#models tbody').children[0].dispatch('click');
  check('модели: у обычной строки поле пика пустое',
    doc.getElementById('edit-peak-windows').value === '');

  // «Спросить поставщика»: the live list, and adopting from it.
  const ask = doc.getElementById('ask-provider');
  check('модели: поставщики предложены для опроса', ask.children.length > 1);
  ask.value = 'codex-oauth';
  doc.getElementById('ask').dispatch('click');
  await settleNow();
  const offer = doc.getElementById('offer');
  check('каталог: живой список запрошен, ничего не сохранено',
    calls.some((c) => c.url.includes('/registry/catalog/codex-oauth') && c.method === 'GET'));
  check('каталог: модель вне реестра помечена',
    offer.textContent.includes('нет в реестре'), offer.textContent.slice(0, 200));
  check('каталог: подтверждённая модель названа подтверждённой',
    offer.textContent.includes('подтверждена 2026-07-20'));
  const adopt = doc.getElementById('adopt');
  check('каталог: без выбора добавлять нечего', adopt.disabled === true);
  const box = offer.querySelector('tbody').children[1].querySelector('input');
  box.checked = true;
  box.dispatch('change');
  check('каталог: кнопка считает выбранные',
    adopt.textContent.includes('(1)'), adopt.textContent);
});

await runPage('connections', 'connections', async (doc, _calls, settleNow) => {
  check('подключения: поставщики перечислены', rowsOf(doc, 'providers') > 0);
  const body = doc.querySelector('#providers tbody');
  check('подключения: имя переменной окружения показано',
    body.textContent.includes('_API_KEY') || body.textContent.includes('_COMMAND'));
  check('подключения: значение ключа не показано', !body.textContent.includes('sk-'));
  check('подключения: колонка пробы ключа есть', body.textContent.includes('Проверить'));
  // Key present and still unable to do the job: its own word, because «рабочий»
  // here is how an operator learns from a failed run instead of from the screen.
  check('подключения: поставщик без публичной выдачи назван настроенным наполовину',
    body.textContent.includes('настроен наполовину'));
  // Wave D: what each provider is counted in, and the rate roubles come from.
  check('подключения: валюта расчёта названа', body.textContent.includes('доллары'));
  check('подключения: курс доллара показан с датой и источником',
    text(doc, 'fx-current').includes('78,2345')
    && text(doc, 'fx-note').includes('2026-12-02')
    && text(doc, 'fx-note').includes('Банк России'));
  // Wave F: the cap, and an emptied field that takes a setting off.
  const field = (id) => doc.getElementById(id);
  field('row-id').value = 'vllm-9';
  field('row-name').value = 'Сервер';
  field('row-url').value = 'http://10.0.0.5:8000/v1';
  field('row-cap').value = '2';
  field('row-wait').value = '0';
  field('row-probe').value = 'vllm';
  field('row-save').dispatch('click');
  await settleNow();
  const made = _calls.find((c) => c.method === 'POST' && c.url.endsWith('/registry/providers'));
  const row = made ? JSON.parse(made.body) : {};
  check('подключения: предел, ожидание и проба уходят, пустой приоритет снят',
    row.max_concurrency === 2 && row.queue_timeout_s === 0 && row.load_probe === 'vllm'
    && row.priority === null, JSON.stringify(row));
  check('подключения: загрузка и очередь видны в таблице',
    body.textContent.includes('не больше 2') && body.textContent.includes('ждут 3'));
  // The sync report opens above the table: under it nobody saw it arrive.
  field('sync').dispatch('click');
  await settleNow();
  const pane = field('pane-providers').querySelector('.card');
  const order = pane.children.map((n) => n.id || n.className);
  check('подключения: отчёт синхронизации стоит над таблицей',
    order.indexOf('reports') < order.indexOf('table-wrap') && order.includes('reports'),
    order.join(' '));
  check('подключения: в отчёте прочитанные отдельно от пропущенных',
    field('reports').hidden === false
    && text(doc, 'reports').includes('Каталогов прочитано: 1')
    && text(doc, 'reports').includes('Без ключа: deepseek'), text(doc, 'reports'));
  check('подключения: кнопка вернула свою подпись', field('sync').disabled === false
    && text(doc, 'sync') === 'Синхронизировать каталоги', text(doc, 'sync'));
  doc.getElementById('fx-value').value = '80';
  doc.getElementById('fx-set').dispatch('click');
  await settleNow();
  const typed = _calls.find((c) => c.method === 'PUT' && c.url.endsWith('/fx'));
  check('подключения: курс вручную уходит числом',
    Boolean(typed) && JSON.parse(typed.body).usd_rub === 80
    && text(doc, 'fx-note').includes('задан вручную'));

  doc.getElementById('tab-mcp').dispatch('click');
  await settleNow();
  check('MCP: вкладка открывается', doc.getElementById('pane-mcp').hidden === false);
  check('MCP: инструменты перечислены', rowsOf(doc, 'tools') > 0);
  const tools = doc.querySelector('#tools tbody').textContent;
  check('MCP: статистика вызовов из журнала подтянута', tools.includes('chat'));
  check('MCP: клиенты перечислены', rowsOf(doc, 'clients') > 0);
  check('MCP: фрагмент конфигурации собран',
    text(doc, 'mcp-snippet').includes('mcpServers'));
  doc.getElementById('mcp-probe').dispatch('click');
  await settleNow();
  check('MCP: самопроба отвечает', text(doc, 'mcp-probe-result').includes('ok'));
});

await runPage('projects', 'projects', async (doc, calls, settleNow) => {
  check('проекты: список заполнен', rowsOf(doc, 'projects') === 2);
  const list = doc.querySelector('#projects tbody');
  check('проекты: у консоли модели не считаются штуками', list.textContent.includes('все'));
  check('проекты: записи без проекта показаны',
    doc.getElementById('unassigned-block').hidden === false
    && doc.querySelector('#unassigned tbody').textContent.includes('agentish'));
  check('проекты: карточка закрыта, пока проект не выбран',
    doc.getElementById('card').hidden === true);

  list.children[1].dispatch('click');
  await settleNow();
  const card = doc.getElementById('card');
  check('проекты: карточка открывается по строке', card.hidden === false);
  check('проекты: токен показан началом, целиком его нет',
    card.textContent.includes('mrp_Ab12Cd') && !card.textContent.includes('the-only-time'));
  check('проекты: пара без строки реестра названа', card.textContent.includes('нет в реестре'));
  check('проекты: невыданная модель из журнала предложена',
    card.textContent.includes('google/gemini-flash'));
  check('проекты: старые записи предложено привязать', card.textContent.includes('Привязать'));
  // Wave D: the month against the limit, in the list and on the card.
  // Thousands are grouped with a non-breaking space; compare without caring which.
  const spendText = list.children[1].textContent.replace(/\s/g, ' ');
  check('проекты: расход и лимит показаны в списке',
    spendText.includes('4 100,50') && spendText.includes('5 000,00'), spendText);
  check('проекты: в карточке сказано, сколько потрачено и сколько осталось',
    card.textContent.includes('потрачено') && card.textContent.includes('899,50'));
  check('проекты: отправленное письмо о пороге названо', card.textContent.includes('80%'));
  check('проекты: модель без множителя названа',
    card.textContent.includes('gpt-4.1-nano') && card.textContent.includes('в лимит не попадает'));
  card.querySelectorAll('button').find((b) => b.textContent === 'Сохранить')
    .dispatch('click');
  await settleNow();
  const saved = calls.find((c) => c.method === 'PATCH' && c.url.endsWith('/projects/posinus'));
  const savedBody = saved ? JSON.parse(saved.body) : {};
  check('проекты: лимит и пороги уходят числами',
    savedBody.limit_rub === 5000
    && JSON.stringify(savedBody.alert_thresholds) === '[80,100]',
    JSON.stringify(savedBody));

  check('проекты: история называет заявку, правку и приглашение',
    ['заявка №12', 'лимит', 'приглашение №7'].every((w) => text(doc, 'history').includes(w)),
    text(doc, 'history'));
  check('проекты: частота сводки уходит как задана', savedBody.report_every === 'day');
  check('проекты: неудачная сводка названа',
    card.textContent.includes('не ушла') && card.textContent.includes('SMTPException'));
  check('проекты: адрес /v1 и пример с выданной моделью',
    text(doc, 'openai-base').endsWith('/v1')
    && text(doc, 'openai-example').includes('"model":"deepseek-chat"')
    && text(doc, 'openai-example').includes('$MODEL_ROUTER_TOKEN'));

  // Issuing a token is the one moment it exists in clear.
  card.querySelectorAll('button').find((b) => b.textContent === 'Выпустить токен')
    .dispatch('click');
  await settleNow();
  check('проекты: новый токен показан целиком и один раз',
    text(doc, 'issued-token') === 'mrp_Zx81Qa-the-only-time-it-is-shown');
  check('проекты: сказано, что токен больше не покажут',
    doc.getElementById('card').textContent.includes('показан один раз'));

  // The grant is saved as explicit pairs, the whole list at once.
  doc.getElementById('grant-from-log').dispatch('click');
  await settleNow();
  const put = calls.find((c) => c.method === 'PUT');
  const sent = put ? JSON.parse(put.body).models : [];
  check('проекты: выдача уходит парами поставщик и модель',
    sent.some((m) => m.service_provider_id === 'openrouter'
      && m.model_id === 'google/gemini-flash')
    && sent.some((m) => m.model_id === 'deepseek-chat'),
    JSON.stringify(sent));
  // Still on screen after another action on the same card: an operator who
  // adds a model before copying the token must not find it gone.
  check('проекты: токен остаётся, пока карточка открыта',
    text(doc, 'issued-token') === 'mrp_Zx81Qa-the-only-time-it-is-shown');
  list.children[1].dispatch('click');
  await settleNow();
  // Read off the card itself: the stub's id index keeps a removed node.
  check('проекты: после повторного открытия карточки токена нет',
    !doc.getElementById('card').textContent.includes('the-only-time'));

  const box = doc.getElementById('grant-search');
  box.value = 'deepseek';
  box.dispatch('input');
  await settleNow();
  check('проекты: поиск по реестру отвечает',
    doc.getElementById('grant-results').textContent.length > 0);
});

await runPage('invites', 'invites', async (doc, calls, settleNow) => {
  check('приглашения: список заполнен', rowsOf(doc, 'invites') === 2);
  check('приглашения: сказано, сколько ждут ответа', text(doc, 'count').includes('ждут ответа: 1'));
  check('приглашения: карточка закрыта, пока строка не выбрана',
    doc.getElementById('card').hidden === true);

  const list = doc.querySelector('#invites tbody');
  list.children[0].dispatch('click');
  await settleNow();
  const card = doc.getElementById('card');
  check('приглашения: карточка открывается по строке', card.hidden === false);
  check('приглашения: ссылка показана началом, целиком её нет',
    card.textContent.includes('mri_Ab12Cd') && !card.textContent.includes('the-only-time'));
  check('приглашения: слова заявителя выведены текстом',
    card.textContent.includes('<b>картинок</b>'));
  check('приглашения: модель из заявки показана',
    doc.getElementById('asked').textContent.includes('deepseek-chat'));

  doc.getElementById('reply').value = 'Да, добавлю в список';
  card.querySelectorAll('button').find((b) => b.textContent === 'Ответить').dispatch('click');
  await settleNow();
  const reply = calls.find((c) => c.method === 'POST' && c.url.endsWith('/invites/7/messages'));
  check('приглашения: ответ уходит текстом', reply && JSON.parse(reply.body).text === 'Да, добавлю в список');

  doc.getElementById('approve').dispatch('click');
  await settleNow();
  const approve = calls.find((c) => c.method === 'POST' && c.url.endsWith('/invites/7/approve'));
  const sent = approve ? JSON.parse(approve.body).application : {};
  check('приглашения: одобрение несёт заявку целиком, с моделями парами',
    sent.project_id === 'sales-digest' && sent.perimeter === 'national'
    && (sent.models || []).some((m) => m.provider === 'deepseek' && m.model_id === 'deepseek-chat'),
    JSON.stringify(sent));
  check('приглашения: токена на экране администратора нет',
    !doc.getElementById('card').textContent.includes('mrp_'));

  // Issuing is the one moment the link exists in clear.
  doc.getElementById('new-note').value = 'Сидоров';
  doc.getElementById('create').dispatch('click');
  await settleNow();
  check('приглашения: новая ссылка показана целиком и один раз',
    text(doc, 'issued-link').endsWith('/invite/mri_Qw12Er-the-only-time'));
  check('приглашения: сказано, что ссылку больше не покажут',
    doc.getElementById('card').textContent.includes('показана один раз'));
  list.children[0].dispatch('click');
  await settleNow();
  check('приглашения: после повторного открытия карточки ссылки нет',
    !doc.getElementById('card').textContent.includes('the-only-time'));
});

await runPage('requests', 'requests', async (doc, calls, settleNow) => {
  check('заявки: очередь заполнена', rowsOf(doc, 'requests') === 1);
  check('заявки: сказано, сколько ждут', text(doc, 'count').includes('ждут вашего ответа: 1'));
  doc.querySelector('#requests tbody').children[0].dispatch('click');
  await settleNow();
  const card = doc.getElementById('card');
  check('заявки: карточка открыта', card.hidden === false);
  check('заявки: видно, что есть сейчас', text(doc, 'now').includes('моделей: 1'));
  check('заявки: имя не из реестра отмечено', text(doc, 'add').includes('нет в реестре'));
  check('заявки: слова проекта выведены текстом', card.textContent.includes('<b>сводок</b>'));
  check('заявки: сказано, куда уйдёт письмо', text(doc, 'letters').includes('owner@example.org'));

  doc.getElementById('reject').dispatch('click');
  await settleNow();
  check('заявки: отказ без причины не уходит', !calls.some((c) => c.url.endsWith('/reject')));

  // The made-up name is crossed out before approving.
  doc.getElementById('add').children[1].querySelector('button').dispatch('click');
  doc.getElementById('approve').dispatch('click');
  await settleNow();
  const sent = calls.find((c) => c.method === 'POST' && c.url.endsWith('/requests/12/approve'));
  const body = sent ? JSON.parse(sent.body) : {};
  check('заявки: одобрение несёт правленый список',
    JSON.stringify(body.models_add) === '[{"provider":"deepseek","model_id":"deepseek-chat"}]'
    && body.models_remove?.length === 1 && !('limit_rub' in body), JSON.stringify(body));
  check('заявки: после решения показано, что сделано',
    doc.getElementById('card').textContent.includes('Добавлены: deepseek / deepseek-chat'));
});

await runPage('run', 'run', async (doc, calls, settleNow) => {
  // Tasks arrive grouped by billing group, so the children are <optgroup>s.
  const taskSelect = doc.getElementById('task');
  check('прогон: задачи загружены', taskSelect.children.length > 1);
  check('прогон: задача без настроенного поставщика помечена',
    taskSelect.textContent.includes('поставщик не настроен'));
  check('прогон: параметры построены по матрице',
    doc.getElementById('params').children.length > 0);
  check('прогон: у параметра есть видимое пояснение',
    doc.getElementById('params').textContent.length > 20);
  // The regression: an <option> without a value takes its label as its value, so
  // «— по умолчанию —» travelled to the Codex backend as reasoning.effort and
  // came back HTTP 400. A placeholder must select to the empty string.
  const selects = doc.getElementById('params').querySelectorAll('select');
  check('прогон: у пустого варианта пустое значение',
    selects.length > 0 && selects.every((s) => s.children[0].value === ''),
    selects.map((s) => s.children[0].value).join('|'));
  check('прогон: подпись «по умолчанию» не уезжает в запрос',
    !JSON.stringify(calls.filter((c) => c.body).map((c) => c.body))
      .includes('по умолчанию'));
  // A boolean parameter is a checkbox: unchecked means «не задавать», so the
  // flag must stay out of the call, never travel as "on"/"false".
  doc.getElementById('auto-provider').value = 'openrouter';
  doc.getElementById('auto-provider').dispatch('change');
  await settleNow();
  const webSearch = doc.getElementById('param-web_search');
  check('прогон: web_search рисуется чекбоксом',
    !!webSearch && webSearch.type === 'checkbox');
  doc.getElementById('auto-provider').value = '';
  doc.getElementById('auto-provider').dispatch('change');
  await settleNow();
  check('прогон: настройки сервера показаны именами переменных',
    text(doc, 'server-settings').includes('HTTP_TIMEOUT_SECONDS'));
  check('прогон: варианты фолбэка человеческими словами',
    doc.getElementById('fallback').textContent.includes('подставить'));
  check('прогон: план запрошен без отправки',
    calls.some((c) => c.url.includes('/plan') && c.method === 'POST'));
  check('прогон: ни одного вызова модели при загрузке',
    !calls.some((c) => c.method === 'POST' && /\/(chat|image|tts|cli|runs)$/.test(c.url)));

  // The regression from the screenshot: pick a model whose family has one
  // variant («базовая»), and model_id must fill itself — it used to stay empty
  // until the variant was clicked by hand, so «выбрана gpt-5.6-sol» left the
  // form as a bare provider hint and a different model answered.
  doc.getElementById('mode-pick').dispatch('click');
  await settleNow();
  doc.getElementById('sel-provider').value = 'deepseek';
  doc.getElementById('sel-provider').dispatch('change');
  doc.getElementById('sel-vendor').value = 'deepseek';
  doc.getElementById('sel-vendor').dispatch('change');
  doc.getElementById('sel-family').value = 'deepseek-v4-flash';
  doc.getElementById('sel-family').dispatch('change');
  await settleNow();
  check('выбор: единственный вариант семьи заполняет model_id сам',
    doc.getElementById('model-id').value === 'deepseek-v4-flash',
    `model-id="${doc.getElementById('model-id').value}"`);
  // A knob only this model has, allowed on its registry row: the pair-level
  // matrix cannot carry it, so the form takes it from the picker.
  check('прогон: свой параметр закреплённой модели показан полем',
    doc.getElementById('params').textContent.includes('logprobs'),
    doc.getElementById('params').textContent.slice(0, 200));
  // And walking away from the pick does not silently pin the old id.
  doc.getElementById('sel-family').value = '';
  doc.getElementById('sel-family').dispatch('change');
  await settleNow();
  check('выбор: уход с выбора очищает подставленный id',
    doc.getElementById('model-id').value === '',
    `model-id="${doc.getElementById('model-id').value}"`);

  // Roles: a list of files can only order them, and order does not say which
  // photograph is the garment. One row per file, and only where it matters.
  doc.getElementById('task').value = 'image-to-image';
  doc.getElementById('task').dispatch('change');
  await settleNow();
  const picker = doc.getElementById('attachments');
  picker.files = [{ name: 'person.jpg', type: 'image/jpeg' }];
  picker.dispatch('change');
  check('роли: одному файлу роль не нужна',
    doc.getElementById('file-roles').hidden === true);
  picker.files = [
    { name: 'person.jpg', type: 'image/jpeg' },
    { name: 'dress.jpg', type: 'image/jpeg' },
  ];
  picker.dispatch('change');
  const rolesHost = doc.getElementById('file-roles');
  check('роли: на каждый файл своя строка', rolesHost.hidden === false
    && !!doc.getElementById('file-role-0') && !!doc.getElementById('file-role-1'));
  check('роли: имя файла показано', rolesHost.textContent.includes('dress.jpg'));
  check('роли: первый файл угадан как основное изображение',
    doc.getElementById('file-role-0').value === 'image',
    doc.getElementById('file-role-0').value);
  check('роли: предложены словами из глоссария',
    rolesHost.textContent.includes('Одежда'), rolesHost.textContent.slice(0, 200));
  picker.files = [];
  picker.dispatch('change');
  doc.getElementById('task').value = 'text-to-text';
  doc.getElementById('task').dispatch('change');
  await settleNow();

  doc.getElementById('show-plan').dispatch('click');
  await settleNow();
  // A clean plan for a request whose file cannot be delivered is a confident
  // wrong answer, and «сработает ли» is the question this screen answers.
  check('план: предупреждение о недоставляемых файлах показано',
    text(doc, 'plan').includes('PUBLIC_BLOB_BASE_URL'),
    text(doc, 'plan').slice(0, 200));

  // Multi-model mode: chips in, one run per chip, one table row per run.
  doc.getElementById('mode-multi').dispatch('click');
  await settleNow();
  check('мультипрогон: список моделей заполнен',
    doc.getElementById('multi-pick').children.length > 1);
  const pick = doc.getElementById('multi-pick');
  pick.value = pick.children[1].value;
  doc.getElementById('multi-add').dispatch('click');
  check('мультипрогон: чип добавлен', doc.getElementById('chips').children.length === 1);
  check('мультипрогон: кнопка считает прогоны',
    doc.getElementById('send').textContent.includes('Запустить 1'),
    doc.getElementById('send').textContent);

  doc.getElementById('send').dispatch('click');
  await settleNow();
  check('мультипрогон: прогон отправлен через реестр',
    calls.some((c) => c.method === 'POST' && c.url.endsWith('/runs')));
  check('мультипрогон: ключ идемпотентности приложен',
    calls.some((c) => c.method === 'POST' && c.url.endsWith('/runs')
      && JSON.parse(c.body).client_request_id));
  check('мультипрогон: состояние опрошено',
    calls.some((c) => c.url.includes('/runs/r-1')));
  const table = doc.querySelector('#multi tbody');
  check('мультипрогон: строка результата заполнена',
    table.children.length === 1 && table.textContent.includes('8.42 с')
      && table.textContent.includes('0.000412'),
    table.textContent.slice(0, 120));
});

// The inspector and the timeline are exercised through a run with retries.
{
  const doc = makeDocument();
  installGlobals(doc, ROUTES);
  const { inspector } = await import(`${join(web, 'static', 'js', 'components', 'inspector.js')}?t=${Date.now()}`);
  const host = doc.createElement('div');
  const run = fixture('run-ok');
  const caps = fixture('capabilities');
  inspector(host, run, { labels: caps.labels });
  const dump = host.textContent;
  console.log('\ninspector:');
  check('инспектор: пять вкладок', host.querySelectorAll('.tab').length === 5,
    host.querySelectorAll('.tab').map((t) => t.textContent).join(' · '));
  check('инспектор: подмена названа', dump.includes('запрошена deepseek-v4-pro'));
  check('инспектор: игнорируемый параметр назван', dump.includes('tools'));
  check('инспектор: скрипт в ответе остался текстом', dump.includes('<script>alert(1)</script>'));

  // Switch to Шаги and check the second level of the timeline is there.
  const stepsTab = host.querySelectorAll('button').find((b) => b.dataset.tab === 'steps');
  stepsTab.dispatch('click');
  const steps = host.textContent;
  check('таймлайн: повторы видны', steps.includes('провайдер просил 5 с'), steps.slice(0, 200));
  check('таймлайн: обе попытки видны',
    steps.includes('deepseek-v4-pro') && steps.includes('deepseek-chat'));

  const rawTab = host.querySelectorAll('button').find((b) => b.dataset.tab === 'raw');
  rawTab.dispatch('click');
  check('сырьё: причина остановки расшифрована',
    host.textContent.includes('обрыв по лимиту токенов'));
  check('сырьё: id запроса у провайдера показан', host.textContent.includes('req-77f0'));

  // The request side: the history with its roles, the knobs, and the policy in
  // the same words the «Прогон» select uses.
  host.querySelectorAll('.tab').find((b) => b.dataset.tab === 'request').dispatch('click');
  const asked = host.textContent;
  check('запрос: роли и текст сообщений видны',
    asked.includes('system') && asked.includes('Отвечай по-русски'), asked.slice(0, 160));
  check('запрос: параметры перечислены',
    asked.includes('temperature') && asked.includes('max_tokens'));
  check('запрос: запрошенная модель отделена от отработавшей',
    asked.includes('deepseek-v4-pro'));
  check('запрос: политика подмены человеческими словами',
    asked.includes('подставить'), asked.slice(0, 400));
  check('запрос: ключ идемпотентности показан', asked.includes('web-9f31'));
  console.log(notes.splice(0).join('\n'));
}

if (failures.length) {
  console.error(`\n${failures.length} проверок не прошло:\n${failures.join('\n')}`);
  process.exit(1);
}
console.log('\nвсе проверки прошли');
