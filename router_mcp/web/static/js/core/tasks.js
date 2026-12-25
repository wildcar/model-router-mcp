// Tasks as pictures: what a model takes, an arrow, what it gives.
//
// Tasks that end in the same thing share one group, so «text-to-text,
// image-to-text» is one line [T][img] → [T]. Grouping by the result and not
// merging everything keeps the fact that matters: a model that reads pictures
// and draws from text does not necessarily edit a picture.
//
// The identifiers stay in the node as hidden text and in the tooltip: they are
// what the API takes, what a screen reader says and what a copied row holds.

import { el } from './dom.js';

const KINDS = {
  text: 'текст',
  image: 'картинка',
  speech: 'речь',
  audio: 'звук',
  video: 'видео',
  embeddings: 'вектор',
  decisions: 'решение',
  cli: 'командная строка',
};
const ORDER = Object.keys(KINDS);

function kindIcon(kind) {
  return el('span', undefined, { className: `kind kind-${KINDS[kind] ? kind : 'other'}` });
}

export function taskIcons(tasks) {
  const host = el('span', undefined, { className: 'tasks' });
  if (!tasks?.length) {
    host.textContent = '—';
    return host;
  }
  const groups = new Map();      // what comes out -> [{ from, id }]
  for (const id of tasks) {
    const [from, to] = id.split('-to-');
    const out = to || from;
    if (!groups.has(out)) groups.set(out, []);
    groups.get(out).push({ from: to ? from : null, id });
  }
  const rank = (kind) => (ORDER.includes(kind) ? ORDER.indexOf(kind) : ORDER.length);
  for (const out of [...groups.keys()].sort((a, b) => rank(a) - rank(b))) {
    const members = groups.get(out).sort((a, b) => rank(a.from) - rank(b.from));
    const sources = members.map((m) => m.from).filter(Boolean);
    const ids = members.map((m) => m.id).join(', ');
    const word = (kind) => KINDS[kind] || kind;
    const group = el('span', undefined, {
      className: 'task',
      title: `${sources.length ? `${sources.map(word).join(', ')} → ` : ''}${word(out)}\n${ids}`,
    });
    for (const kind of sources) group.appendChild(kindIcon(kind));
    if (sources.length) group.appendChild(el('span', undefined, { className: 'task-arrow' }));
    group.appendChild(kindIcon(out));
    group.appendChild(el('span', `${ids} `, { className: 'vh' }));
    host.appendChild(group);
  }
  return host;
}
