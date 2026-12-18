// Fetch charts as they approach the viewport. The buttons also work without the observer.
(() => {
  if (!window.IntersectionObserver) return;
  const visible = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      visible.unobserve(entry.target);
      if (entry.target.isConnected) entry.target.click();
    }
  }, {rootMargin: '160px'});
  function attach() {
    const roots = ['backtest-results', 'backtest-summary-results'].map(id => document.getElementById(id));
    if (roots.some(root => !root)) return false;
    for (const root of roots) {
      let buttons = [];
      const scan = () => {
        for (const button of buttons) visible.unobserve(button);
        buttons = root.querySelectorAll('.report-chart-trigger');
        for (const button of buttons) visible.observe(button);
      };
      new MutationObserver(scan).observe(root, {childList: true});
      scan();
    }
    return true;
  }
  if (!attach()) {
    const bootstrap = new MutationObserver(() => { if (attach()) bootstrap.disconnect(); });
    bootstrap.observe(document.documentElement, {childList: true, subtree: true});
  }
})();
