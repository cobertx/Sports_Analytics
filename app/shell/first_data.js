// Show the first saved rows while Dash loads. Never keep them across a user selection.
(() => {
  const endpoint = document.currentScript.dataset.first;
  const router = () => window.dash_clientside?.market_transition;
  const startupReady = new Promise(resolve => {
    const observer = new MutationObserver(() => {
      const host = document.querySelector('.app-shell.startup main');
      if (host) {
        observer.disconnect();
        resolve(host.parentElement);
      }
    });
    observer.observe(document.documentElement, {childList:true, subtree:true});
  });
  const ready = {
    history: '#historical-results:not(.history-view-pending) #game-log td, #historical-results:not(.history-view-pending) #trend .js-plotly-plot',
    games: '#market-games .game-card, #market-games .market-empty',
    game: '#market-game-detail:not(.market-quotes-pending) #saved-market-sections > *, #market-page.market-screen-unavailable',
    slate: '#summary-game-cards > *',
    kalshi: '#kalshi-game-cards > *',
    polymarket: '#polymarket-game-cards > *',
    'kalshi-game': '#kalshi-game-header > *, #kalshi-page.market-screen-unavailable',
    'polymarket-game': '#polymarket-game-header > *, #polymarket-page.market-screen-unavailable',
    catalog: '#backtest-summary-table td, #backtest-summary-count:not(:empty)',
    method: '#backtest-results > *',
    report: '#backtest-summary-results > *, #backtest-summary-status:not(:empty)',
    performance: '#performance-results > *, #performance-status:not(:empty)',
    overview: '#backtesting-content > *'
  };
  let close;
  function show(initial) {
    close?.();
    const route = location.hash;
    if (route && !/^#(historical|backtesting|(?:nba|nfl|ncaaf)-)/.test(route)) return;
    const destination = router()?.destination(route);
    const sport = destination?.sport || router()?.currentSport() || 'NBA';
    // Once visited, the workspace has its own filters, data and freshness guard.
    // A default snapshot would be misleading on return.
    if (!initial && (!destination || document.getElementById(destination.page+'-page'))) return;
    if (!['NBA','NFL','NCAAF'].includes(sport)) return;
    const pane = document.createElement('section');
    pane.className = 'panel first-data';
    pane.setAttribute('aria-label', 'Saved data');
    const controller = new AbortController();
    const signal = controller.signal;
    let observer, startup;
    const clear = close = () => {
      if (close === clear) close = null;
      controller.abort();
      observer?.disconnect();
      pane.remove();
      if (!close) startup?.classList.remove('has-data');
    };
    for (const event of ['pointerdown','keydown','pagehide']) {
      window.addEventListener(event, clear, {once:true, signal});
    }
    const add = (parent, tag, text) => {
      const node = document.createElement(tag);
      if (text != null) node.textContent = text;
      parent.append(node);
      return node;
    };
    fetch(endpoint, {
      method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({route, sport}), signal
    }).then(response => response.ok ? response.json() : null).then(async data => {
      startup = await startupReady;
      if (!data?.rows?.length || signal.aborted || route !== location.hash || !ready[data.kind]) return clear();
      add(pane, 'h2', data.title);
      add(pane, 'p', data.note);
      const table = add(add(pane, 'div'), 'table');
      const head = add(add(table, 'thead'), 'tr');
      for (const column of data.columns) add(head, 'th', column).scope = 'col';
      const body = add(table, 'tbody');
      for (const values of data.rows) {
        const row = add(body, 'tr');
        for (const value of values) add(row, 'td', value ?? '—');
      }
      const update = () => {
        const selected = router()?.currentSport();
        if (route !== location.hash || document.querySelector(ready[data.kind])) return clear();
        if (selected && selected !== sport && !router()?.destination(route)?.sport) return clear();
        const host = document.getElementById('first-data-slot') || startup.querySelector('main');
        if (pane.parentNode !== host) host.prepend(pane);
      };
      observer = new MutationObserver(update);
      observer.observe(document.getElementById('react-entry-point'), {childList:true, subtree:true, attributes:true, attributeFilter:['class']});
      startup.classList.add('has-data');
      update();
    }).catch(clear);
  }
  show(true);
  window.addEventListener('hashchange', () => show(false));
})();
