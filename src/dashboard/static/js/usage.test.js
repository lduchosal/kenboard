// LLM usage section of the fullscreen view (#1261): formatters and rendering
// of a ``GET /tasks/<id>/usage`` body, fetch mocked.

import { afterEach, describe, expect, it, vi } from 'vitest';
import { fmtCost, fmtTokens, fmtUsd, loadUsage, renderUsage } from './usage.js';

const totals = {
  calls: 202,
  input_tokens: 448,
  output_tokens: 227225,
  reasoning_tokens: 79795,
  cache_read_tokens: 39297599,
  cache_write_tokens: 933061,
  cache_write_1h_tokens: 933061,
};

function body(overrides = {}) {
  return {
    task_id: 7,
    entries: [{ harness: 'claude-code', session_id: 's1' }],
    totals,
    by_model: [
      {
        provider: 'anthropic',
        model: 'claude-opus-5-5',
        ...totals,
        cost: { usd: 18.8, complete: true, unpriced_models: [] },
      },
    ],
    cost: {
      usd: 18.8,
      complete: true,
      unpriced_models: [],
      pricing_url: 'https://platform.claude.com/docs/about-claude/pricing',
    },
    ...overrides,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = '';
});

describe('formatters', () => {
  it('fmtTokens', () => {
    expect(fmtTokens(999)).toBe('999');
    expect(fmtTokens(1500)).toBe('1.5k');
    expect(fmtTokens(40458333)).toBe('40.5M');
    expect(fmtTokens(2e9)).toBe('2.0G');
  });

  it('fmtUsd', () => {
    expect(fmtUsd(0.004)).toBe('<$0.01');
    expect(fmtUsd(18.8)).toBe('$18.80');
    expect(fmtUsd(1234.5)).toBe('$1,235');
  });

  it('fmtCost', () => {
    expect(fmtCost({ usd: 18.8, complete: true })).toBe('≈ $18.80');
    expect(fmtCost({ usd: 12, complete: false })).toBe('≥ $12.00');
    expect(fmtCost({ usd: null, complete: false })).toBe('—');
    expect(fmtCost(undefined)).toBe('—');
  });
});

describe('renderUsage', () => {
  it('renders the table, total and link', () => {
    const el = document.createElement('div');
    el.style.display = 'none';
    renderUsage(el, body());
    expect(el.style.display).toBe('');
    expect(el.querySelector('.usage-title').textContent).toBe('Usage LLM — ≈ $18.80');
    const cells = [...el.querySelectorAll('tbody td')].map((td) => td.textContent);
    expect(cells).toEqual([
      'claude-opus-5-5',
      '202',
      '448',
      '227.2k',
      '39.3M',
      '933.1k',
      '≈ $18.80',
    ]);
    expect(el.querySelector('tfoot td').textContent).toBe('Total');
    const link = el.querySelector('.usage-note a');
    expect(link.getAttribute('href')).toContain('pricing');
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');
    expect(el.querySelector('.usage-note').textContent).toContain('1 session(s)');
  });

  it('lists unpriced models and never injects HTML', () => {
    const el = document.createElement('div');
    const b = body();
    b.by_model[0].model = '<img src=x onerror=alert(1)>';
    b.cost = { usd: 3, complete: false, unpriced_models: ['anthropic/mystery'] };
    renderUsage(el, b);
    expect(el.querySelector('img')).toBeNull();
    expect(el.querySelector('.usage-note').textContent).toContain('sans prix : anthropic/mystery');
    expect(el.querySelector('.usage-note a').getAttribute('href')).toBe('#');
  });

  it('hides the section without usage', () => {
    const el = document.createElement('div');
    renderUsage(el, body({ entries: [] }));
    expect(el.style.display).toBe('none');
    expect(el.childNodes.length).toBe(0);
  });
});

describe('loadUsage', () => {
  it('fetches and renders', async () => {
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(new Response(JSON.stringify(body()), { status: 200 }));
    const el = document.createElement('div');
    await loadUsage(el, 7);
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/tasks/7/usage', { credentials: 'same-origin' });
    expect(el.style.display).toBe('');
  });

  it('stays hidden on error', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}', { status: 403 }));
    const el = document.createElement('div');
    await loadUsage(el, 7);
    expect(el.style.display).toBe('none');
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('down'));
    vi.spyOn(console, 'debug').mockImplementation(() => {});
    await loadUsage(el, 7);
    expect(el.style.display).toBe('none');
  });

  it('drops a late answer for another task', async () => {
    let resolve;
    vi.spyOn(globalThis, 'fetch').mockReturnValueOnce(
      new Promise((r) => {
        resolve = r;
      }),
    );
    const el = document.createElement('div');
    const first = loadUsage(el, 1);
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}', { status: 404 }));
    await loadUsage(el, 2);
    resolve(new Response(JSON.stringify(body()), { status: 200 }));
    await first;
    expect(el.style.display).toBe('none');
  });
});
