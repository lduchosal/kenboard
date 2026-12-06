// @ts-check
// LLM usage section of the fullscreen task view (#1261): tokens per model and
// their cost at the model price table, as ``GET /tasks/<id>/usage`` returns
// them (the server values the tokens; nothing is priced here). Built with
// DOM nodes and ``textContent`` only: model names come from collectors.

import { API_BASE } from './api.js';

// ``40458333`` → ``40.5M`` (same rule as dashboard.pricing.fmt_tokens).
const TOKEN_UNITS = [
  { threshold: 1e9, suffix: 'G' },
  { threshold: 1e6, suffix: 'M' },
  { threshold: 1e3, suffix: 'k' },
];

export function fmtTokens(n) {
  for (const { threshold, suffix } of TOKEN_UNITS) {
    if (n >= threshold) return `${(n / threshold).toFixed(1)}${suffix}`;
  }
  return String(n);
}

// ``18.8`` → ``$18.80``; under a cent → ``<$0.01``; from $100 → no cents.
export function fmtUsd(usd) {
  if (usd < 0.01) return '<$0.01';
  if (usd >= 100) return `$${Math.round(usd).toLocaleString('en-US')}`;
  return `$${usd.toFixed(2)}`;
}

// ``{usd, complete}`` → ``≈ $18.80`` / ``≥ $12.00`` / ``—`` (no price at all).
export function fmtCost(cost) {
  if (!cost || cost.usd === null || cost.usd === undefined) return '—';
  return `${cost.complete ? '≈' : '≥'} ${fmtUsd(cost.usd)}`;
}

const COLUMNS = [
  { label: 'Modèle', get: (m) => m.model },
  { label: 'Appels', get: (m) => String(m.calls) },
  { label: 'Entrée', get: (m) => fmtTokens(m.input_tokens) },
  { label: 'Sortie', get: (m) => fmtTokens(m.output_tokens) },
  { label: 'Cache lu', get: (m) => fmtTokens(m.cache_read_tokens) },
  { label: 'Cache écrit', get: (m) => fmtTokens(m.cache_write_tokens) },
  { label: 'Coût', get: (m) => fmtCost(m.cost) },
];

function cell(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}

function row(tag, values) {
  const tr = document.createElement('tr');
  for (const v of values) tr.appendChild(cell(tag, v));
  return tr;
}

// Fill ``el`` from a usage response; hide it when the task has no usage.
export function renderUsage(el, body) {
  el.replaceChildren();
  if (!body?.entries?.length) {
    el.style.display = 'none';
    return;
  }
  const sessions = new Set(body.entries.map((e) => `${e.harness}/${e.session_id}`)).size;
  const title = cell('div', `Usage LLM — ${fmtCost(body.cost)}`);
  title.className = 'usage-title';
  title.title = 'Coût API équivalent : tarif public, hors abonnement';
  el.appendChild(title);

  const table = document.createElement('table');
  table.className = 'usage-table';
  const thead = document.createElement('thead');
  thead.appendChild(
    row(
      'th',
      COLUMNS.map((c) => c.label),
    ),
  );
  const tbody = document.createElement('tbody');
  for (const m of body.by_model)
    tbody.appendChild(
      row(
        'td',
        COLUMNS.map((c) => c.get(m)),
      ),
    );
  const total = { model: 'Total', ...body.totals, cost: body.cost };
  const tfoot = document.createElement('tfoot');
  tfoot.appendChild(
    row(
      'td',
      COLUMNS.map((c) => c.get(total)),
    ),
  );
  table.append(thead, tbody, tfoot);
  el.appendChild(table);

  const note = document.createElement('div');
  note.className = 'usage-note';
  const parts = [`${sessions} session(s)`];
  if (body.cost?.unpriced_models?.length) {
    parts.push(`sans prix : ${body.cost.unpriced_models.join(', ')}`);
  }
  note.appendChild(document.createTextNode(`${parts.join(' · ')} · `));
  const link = cell('a', 'tarifs');
  link.setAttribute('href', body.cost?.pricing_url || '#');
  link.setAttribute('target', '_blank');
  link.setAttribute('rel', 'noopener noreferrer');
  note.appendChild(link);
  el.appendChild(note);
  el.style.display = '';
}

// Fetch and render the usage of task ``id``; a failure just hides the section
// (usage is secondary: no error modal for it). A late answer for a task the
// view no longer shows is dropped.
export async function loadUsage(el, id) {
  el.style.display = 'none';
  el.replaceChildren();
  el.dataset.taskId = String(id);
  try {
    const r = await globalThis.fetch(`${API_BASE}/tasks/${id}/usage`, {
      credentials: 'same-origin',
    });
    if (!r.ok) return;
    const body = await r.json();
    if (el.dataset.taskId === String(id)) renderUsage(el, body);
  } catch (e) {
    console.debug('loadUsage failed', e);
  }
}
