/* Gate each response against the live selection, including responses that arrive after navigation. */
(() => {
  const providers = ['market', 'kalshi', 'polymarket', 'summary'];
  const connected = new Set();
  const submissions = new Map();
  const controls = {market:'market-snapshot', kalshi:'kalshi-snapshot', polymarket:'polymarket-snapshot', summary:'summary-game'};
  const startingMessage = 'Starting Quick Filtering…';
  const waitForSubmission = 30000;
  let monitor;

  function syncProgress() {
    if (!monitor) return;
    const cards = new Map([...monitor.querySelectorAll('[data-quick-job]')].map(card => [card.dataset.quickJob, card]));
    for (const bar of document.querySelectorAll('.quick-filter-progress[data-quick-job]')) {
      const card = cards.get(bar.dataset.quickJob);
      if (!card) continue;
      const value = card.querySelector('progress').value;
      const meter = bar.querySelector('progress');
      const label = bar.querySelector('.backtest-job-percent');
      const message = bar.querySelector('[role="status"]');
      const number = card.querySelector('.backtest-job-percent').textContent;
      const detail = card.querySelector('.backtest-job-message').textContent;
      if (meter.value !== value) meter.value = value;
      const width = `${value}%`;
      if (meter.style.getPropertyValue('--quick-progress') !== width) meter.style.setProperty('--quick-progress', width);
      if (label.textContent !== number) label.textContent = number;
      if (message.textContent !== detail) message.textContent = detail;
    }
  }

  function selectedValue(provider, section) {
    const props = window.dash_component_api?.getLayout?.(controls[provider])?.props;
    if (!props) return section.dataset.quickSelection;
    const selection = props.value ?? (['kalshi','polymarket'].includes(provider) ? 'live' : null);
    return selection === null ? null : String(selection);
  }

  function currentScope(provider, selection, hash) {
    const navigation = window.dash_clientside?.market_transition;
    const route = navigation?.route(hash);
    const matches = provider === 'summary' ? navigation?.destination(hash)?.page === 'market-summary' :
      route?.provider === provider && route.game;
    return matches && selection ? JSON.stringify([provider === 'summary' ? hash.split('?')[0] : hash, selection]) : null;
  }

  function submittedScope(starter, hash) {
    const scope = starter?.dataset.quickScope;
    if (!scope) return null;
    // The click captures the snapshot even if Dash is still refreshing the
    // view dropdown and its mirrored selection has yet to arrive.
    return JSON.parse(scope)[0] === hash.split('?')[0] ? scope : null;
  }

  function connect() {
    if (!monitor) {
      monitor = document.getElementById('quick-monitor-body');
      if (monitor) {
        new MutationObserver(syncProgress).observe(monitor, {childList: true, subtree: true, characterData: true,
          attributes: true, attributeFilter: ['value', 'data-quick-job']});
      }
    }
    for (const provider of providers) {
      if (connected.has(provider)) continue;
      const section = document.getElementById(`${provider}-quick-feedback`);
      if (!section) continue;
      const slots = [...document.querySelectorAll(`.quick-result-slot[data-quick-provider="${provider}"]`)];
      const starter = document.getElementById(`${provider}-starting-quick-progress`);
      const buttonId = provider === 'summary' ? 'summary-quick-run' : `${provider}-quick-filter`;
      let submission = null;

      function finishStarting() {
        if (submission?.timer == null) return;
        window.clearTimeout(submission.timer);
        submission.timer = null;
        section.removeAttribute('data-quick-starting');
      }

      const update = () => {
        const hash = window.location.hash;
        const request = provider === 'kalshi' ? submittedScope(starter, hash) : null;
        const scope = currentScope(provider, selectedValue(provider, section), hash) ?? request;
        if (submission && submission.scope !== scope) {
          finishStarting();
          submission = null;
        }
        for (const slot of slots) {
          for (const child of slot.children) {
            const sequence = child.dataset.quickSequence;
            const matches = scope !== null && child.dataset.quickScope === scope
              && (!sequence || !submission || sequence === submission.sequence);
            child.toggleAttribute('data-quick-visible', matches);
            if (submission && matches && sequence === submission.sequence) finishStarting();
          }
        }
        syncProgress();
      };

      submissions.set(buttonId, event => {
        const scope = currentScope(provider, selectedValue(provider, section), window.location.hash);
        if (!scope || !starter) return;
        if (submission?.scope === scope && submission.timer !== null && !submission.slow) {
          event.preventDefault();
          event.stopPropagation();
          return;
        }
        finishStarting();
        // Capture runs before Dash increments n_clicks and queues the submission.
        const clicks = window.dash_component_api?.getLayout?.(buttonId)?.props?.n_clicks ?? 0;
        const message = starter.querySelector('[role="status"]');
        message.textContent = startingMessage;
        submission = {scope, sequence: String(clicks + 1), slow: false};
        submission.timer = window.setTimeout(() => {
          submission.slow = true;
          message.textContent = 'Still waiting for Quick Filtering to respond…';
        }, waitForSubmission);
        section.setAttribute('data-quick-starting', '');
      });

      const observer = new MutationObserver(() => {
        observe();
        update();
      });
      function observe() {
        observer.disconnect();
        observer.observe(section, {attributes: true, attributeFilter: ['data-quick-selection']});
        for (const slot of slots) {
          observer.observe(slot, {childList: true});
          for (const child of slot.children) {
            observer.observe(child, {attributes: true, subtree: true, childList: true, characterData: true,
              attributeFilter: ['data-quick-scope', 'data-quick-sequence', 'data-quick-job', 'value']});
          }
        }
      }
      observe();
      for (const event of ['hashchange', 'popstate', '_dashprivate_pushstate']) {
        window.addEventListener(event, update);
      }
      update();
      connected.add(provider);
    }
    return connected.size === providers.length && Boolean(monitor);
  }

  document.addEventListener('click', event => {
    const button = event.target.closest?.('button');
    if (button && !button.disabled) submissions.get(button.id)?.(event);
  }, true);

  if (!connect()) {
    const bootstrap = new MutationObserver(() => { if (connect()) bootstrap.disconnect(); });
    bootstrap.observe(document.documentElement, {childList: true, subtree: true});
  }
})();
