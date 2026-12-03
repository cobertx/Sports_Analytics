(() => {
  'use strict';

  const pageSize = 15;
  const currency = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  const signed = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', signDisplay: 'exceptZero'});
  const results = {open: 'Open', won: 'Won', lost: 'Lost', push: 'Push', void: 'Void',
    cashed_out: 'Cashed out', settled: 'Settled', sold: 'Sold'};

  const element = (type, children, props = {}) => ({
    namespace: 'dash_html_components', type, props: {...props, children}
  });
  const money = (value, format = currency) => value == null ? '—' : format.format(value);
  const sign = value => value > 0 ? 'positive' : value < 0 ? 'negative' : 'neutral';
  function cell(children, className, label) {
    const content = Array.isArray(children) ? children : [children];
    const heading = label ? [element('Span', label, {className: 'pnl-bet-mobile-label', 'aria-hidden': 'true'})] : [];
    return element('Td', [...heading, ...content], {className, role: 'cell'});
  }

  function receipt(bet) {
    const odds = Number(bet.american_odds) > 0 ? '+' + bet.american_odds : bet.american_odds ?? '—';
    const details = [
      ['Execution timestamp', bet.execution_time],
      ['Settlement timestamp', bet.settlement_time || '—'],
      ['Market type', bet.market_type || '—'],
      ['American odds', odds],
      ['Placement fees', money(bet.placement_fees)],
      ['Settlement fees', money(bet.fees)]
    ];
    if (bet.synced) {
      details.splice(2, 2, ['Contracts', bet.contracts], ['Open contracts', bet.open_contracts],
        [bet.fill_count > 1 ? 'Average execution price' : 'Execution price', bet.price_cents + '¢ per contract']);
      if (bet.fill_count > 1) details.push(['Fills', bet.fill_count]);
    }
    if (bet.status === 'cashed_out') details.push(['Cash credited before fees', money(bet.gross_return)]);
    return element('Details', [
      element('Summary', 'Details', {className: 'pnl-bet-summary', 'aria-label': 'Details for ' + bet.description}),
      element('Dl', details.flatMap(([label, value]) => [element('Dt', label), element('Dd', value)]),
        {className: 'pnl-bet-details'}),
      bet.notes ? element('P', bet.notes, {className: 'pnl-bet-note'}) : null
    ]);
  }

  function row(bet, checked) {
    const checkbox = {
      namespace: 'dash_core_components', type: 'Checklist',
      props: {
        id: 'pnl-bet-check-' + bet.id,
        options: [{label: element('Span', 'Select ' + bet.description, {className: 'pnl-bet-sr-only'}), value: 'selected'}],
        value: checked ? ['selected'] : []
      }
    };
    const ticket = [
      element('Strong', bet.description, {className: 'pnl-bet-description'}),
      bet.legs?.length ? element('Ul', bet.legs.map((leg, index) => element('Li', leg, {key: index})),
        {className: 'pnl-bet-legs', 'aria-label': 'Parlay legs'}) : null,
      element('Span', [bet.account, bet.sport, bet.market].filter(Boolean).join(' · '), {className: 'pnl-bet-meta'}),
      receipt(bet)
    ];
    return element('Tr', [
      cell(bet.synced ? element('Span', 'API', {className: 'pnl-bet-meta', title: 'Synced from Kalshi. Account totals include all API trades.'}) : checkbox,
        'pnl-bet-select'),
      cell(element('Time', bet.execution_date, {dateTime: bet.placed_at}), 'pnl-bet-date'),
      cell(ticket, 'pnl-bet-ticket'),
      cell(element('Span', results[bet.status] || bet.status, {className: 'pnl-bet-result', 'data-result': bet.status}),
        'pnl-bet-status', 'Result'),
      cell(money(bet.stake), 'pnl-bet-numeric', 'Stake'),
      cell(bet.status === 'cashed_out' ? [money(bet.return_amount), element('Small', 'Cash-out profit',
        {className: 'pnl-bet-meta'})] : money(bet.return_amount), 'pnl-bet-numeric', 'Return'),
      cell(element('Strong', money(bet.pnl, signed), {'data-sign': sign(bet.pnl)}), 'pnl-bet-numeric', 'Net P&L')
    ], {key: bet.id, role: 'row', 'data-bet-id': bet.id, className: checked ? 'pnl-bet-selected' : ''});
  }

  function render(data, search, status, order, previousClicks, nextClicks, account, view, event, clearClicks, busy,
                  currentPage, previousSelection) {
    const excluded = view === 'excluded';
    const rows = (data || []).filter(bet => Boolean(bet.portfolio_excluded) === excluded &&
      (account === '__all__' || bet.account_key === account));
    const trigger = window.dash_clientside.callback_context.triggered_id;
    const eligible = new Set(rows.filter(bet => !bet.synced).map(bet => bet.id));
    const selectionInScope = previousSelection?.account === account && previousSelection?.view === view;
    const selected = new Set(selectionInScope ? (previousSelection.ids || []).filter(id => eligible.has(id)) : []);
    if (trigger === 'pnl-bets-clear') selected.clear();
    if (trigger === 'pnl-bets-selection-event' && eligible.has(event?.id)) {
      if (event.checked) selected.add(event.id);
      else selected.delete(event.id);
    }
    const query = (search || '').trim().toLowerCase();
    const matches = rows.filter(bet => {
      if (status && status !== 'all' && status !== bet.status) return false;
      const content = [bet.description, bet.account, bet.sport, bet.market, bet.market_type, bet.execution_date,
        results[bet.status], bet.american_odds, money(bet.stake), money(bet.return_amount), money(bet.pnl, signed),
        ...(bet.legs || []), bet.notes].join(' ').toLowerCase();
      return content.includes(query);
    });
    const newest = (a, b) => b.placed_at.localeCompare(a.placed_at);
    const sortKeys = {profit: 'pnl', loss: 'pnl', stake: 'stake', return: 'return_amount'};
    const key = sortKeys[order];
    matches.sort((a, b) => {
      if (order === 'oldest') return newest(b, a);
      if (!key) return newest(a, b);
      if (a[key] == null || b[key] == null) return Number(a[key] == null) - Number(b[key] == null) || newest(a, b);
      return (order === 'loss' ? a[key] - b[key] : b[key] - a[key]) || newest(a, b);
    });
    const lastPage = Math.max(0, Math.ceil(matches.length / pageSize) - 1);
    let page = currentPage || 0;
    if (trigger === 'pnl-bets-prev') page -= 1;
    else if (trigger === 'pnl-bets-next') page += 1;
    else if (!selectionInScope || ['pnl-bets-search', 'pnl-bets-status', 'pnl-bets-sort'].includes(trigger)) page = 0;
    page = Math.max(0, Math.min(page, lastPage));
    const offset = page * pageSize;
    const count = matches.length ? `${offset + 1}–${Math.min(offset + pageSize, matches.length)} of ${matches.length} bets` : '';
    const empty = matches.length ? '' : rows.length ? 'No bets match these filters.' :
      data ? (excluded ? 'No excluded bets for this account.' : 'No portfolio bets for this account.') : 'Loading bet history…';
    const disabled = busy || selected.size === 0;
    return [matches.slice(offset, offset + pageSize).map(bet => row(bet, selected.has(bet.id))), empty, count,
      page, page === 0, page === lastPage, {account, view, ids: [...selected]}, `${selected.size} selected`,
      excluded ? 'Restore selected' : 'Exclude selected', disabled, disabled];
  }

  window.dash_clientside = Object.assign({}, window.dash_clientside, {pnl_bets: {render}});
  let sequence = 0;
  document.addEventListener('change', event => {
    const checkbox = event.target;
    if (!checkbox.matches?.('#pnl-bets .pnl-bet-select input[type="checkbox"]')) return;
    const id = checkbox.closest('[data-bet-id]').dataset.betId;
    window.dash_clientside.set_props('pnl-bets-selection-event', {data: {id, checked: checkbox.checked, sequence: ++sequence}});
  });
})();
