// «Помесячная оплата» on «Расход»: providers paid by the month and what each
// project took of it (ADR-0011, wave G).
//
// The open month is an estimate that moves with every request, a closed one is
// a figure somebody may have been told. The two are never drawn alike.

import { api, query } from '../core/api.js';
import { el, row, clear, fill, toast } from '../core/dom.js';
import { count, rub } from '../core/format.js';

const $ = (id) => document.getElementById(id);
const UNITS = {
  tokens: { head: 'Токенов', by: 'по токенам' },
  seconds: { head: 'Секунд', by: 'по времени работы' },
  requests: { head: 'Запросов', by: 'по числу запросов' },
};
const SIGNS = { USD: '$', RUB: '₽' };

let data = null;
let editing = null; // the payment on the form, null for a new one

function price(item) {
  return `${Number(item.monthly_cost).toLocaleString('ru-RU')} ${SIGNS[item.currency] || item.currency}`;
}

function option(value, text) {
  const node = el('option', text);
  node.value = value;
  return node;
}

function failed(error) {
  toast(`Ошибка: ${error.message}`, true);
}

async function openForm(payment) {
  const { items } = await api('/registry/providers');
  fill($('r-provider'), items.map((p) => option(p.id, p.display_name || p.id)));
  editing = payment;
  $('r-provider').value = payment?.provider_id || items[0]?.id || '';
  $('r-name').value = payment?.name || '';
  $('r-cost').value = payment?.monthly_cost ?? '';
  $('r-currency').value = payment?.currency || 'USD';
  $('r-basis').value = payment?.basis || 'tokens';
  $('r-share').value = payment ? Math.round(payment.router_share * 1e4) / 100 : 100;
  $('r-first').value = payment?.first_month || data.months[0];
  $('r-last').value = payment?.last_month || '';
  $('r-form').hidden = false;
}

async function save() {
  const body = {
    provider_id: $('r-provider').value,
    name: $('r-name').value,
    monthly_cost: $('r-cost').value === '' ? null : Number($('r-cost').value),
    currency: $('r-currency').value,
    basis: $('r-basis').value,
    router_share: Number($('r-share').value) / 100,
    first_month: $('r-first').value.trim(),
    last_month: $('r-last').value.trim() || null,
  };
  if (editing) await api(`/rent/payments/${editing.id}`, { method: 'PATCH', body });
  else await api('/rent/payments', { method: 'POST', body });
  $('r-form').hidden = true;
  toast('Сохранено');
  await load(data.month);
}

async function closeAgain(item) {
  data = await api(`/rent/payments/${item.id}/months/${data.month}/close`, { method: 'POST' });
  render();
  toast('Месяц пересчитан');
}

async function remove(payment) {
  await api(`/rent/payments/${payment.id}`, { method: 'DELETE' });
  toast('Платёж удалён');
  await load(data.month);
}

function button(text, action) {
  return el('button', text, {
    className: 'small', onClick: () => Promise.resolve(action()).catch(failed),
  });
}

function itemBlock(item) {
  const block = el('fieldset', undefined, { className: 'block' });
  const unit = UNITS[item.basis] || { head: item.basis, by: item.basis };
  block.appendChild(el('legend', `${item.name} · ${item.provider_id}`));

  const share = item.router_share < 1
    ? `, доля роутера ${Math.round(item.router_share * 1e4) / 100}%` : '';
  const rate = item.fx_rate ? ` по курсу ${item.fx_rate} на ${item.fx_date}` : '';
  const sum = item.amount_rub === null
    ? 'в рублях неизвестно: нет курса доллара' : `${rub(item.amount_rub)}${rate}`;
  block.appendChild(el('div', `${price(item)} в месяц${share}: ${sum}. Делится ${unit.by}.`));
  block.appendChild(el('div', item.closed_at
    ? `Месяц закрыт ${item.closed_at.slice(0, 10)}, суммы окончательные.`
    : 'Месяц не закрыт: это оценка, она меняется с каждым запросом.', { className: 'under' }));

  if (item.projects.length) {
    const table = el('table');
    const head = el('thead');
    head.appendChild(row(['Проект', 'Запросов', unit.head, 'Доля', '₽'].map((text, i) => (
      el('th', text, { className: i ? 'num' : '' })))));
    const body = el('tbody');
    for (const part of item.projects) {
      body.appendChild(row([
        { text: part.name || 'без проекта', title: part.project_id },
        { text: count(part.requests), className: 'num' },
        { text: count(Math.round(part.units)), className: 'num' },
        { text: `${(part.share * 100).toFixed(1)}%`, className: 'num' },
        { text: rub(part.amount_rub), className: 'num' },
      ]));
    }
    table.appendChild(head);
    table.appendChild(body);
    block.appendChild(table);
  }
  if (item.unallocated_rub) {
    block.appendChild(el('div',
      `Не распределено: ${rub(item.unallocated_rub)}. В этом месяце делить не на кого.`,
      { className: 'under' }));
  }
  if (item.requests_without_units) {
    block.appendChild(el('div',
      `Запросов, которые так не измерить: ${item.requests_without_units}. У картинок нет `
      + 'токенов, на них ничего не приходится. Поделите по времени или по числу запросов.',
      { className: 'hint warn' }));
  }

  const payment = data.payments.find((p) => p.id === item.id);
  const tools = el('div', undefined, { className: 'row' });
  if (payment) {
    tools.appendChild(button('Изменить', () => openForm(payment)));
    if (!data.current) tools.appendChild(button('Пересчитать месяц', () => closeAgain(item)));
    else tools.appendChild(button('Удалить', () => remove(payment)));
  }
  block.appendChild(tools);
  return block;
}

function render() {
  fill($('r-month'), data.months.map((m) => option(m, m)));
  $('r-month').value = data.month;
  const host = $('r-items');
  clear(host);
  for (const item of data.items) host.appendChild(itemBlock(item));
  if (data.items.length > 1) {
    const total = data.by_project
      .map((p) => `${p.name || 'без проекта'}: ${rub(p.amount_rub)}`).join(', ');
    if (total) host.appendChild(el('div', `Всего по проектам: ${total}.`));
  }
  if (!data.items.length) {
    host.appendChild(el('p', 'В этом месяце помесячных платежей нет.', { className: 'muted' }));
  }
}

async function load(month) {
  data = await api(`/rent${query({ month })}`);
  render();
}

export function startRent() {
  $('r-month').addEventListener('change', () => load($('r-month').value).catch(failed));
  $('r-new').addEventListener('click', () => openForm(null).catch(failed));
  $('r-cancel').addEventListener('click', () => { $('r-form').hidden = true; });
  $('r-form').addEventListener('submit', (event) => {
    event.preventDefault();
    save().catch(failed);
  });
  load().catch(failed);
}
