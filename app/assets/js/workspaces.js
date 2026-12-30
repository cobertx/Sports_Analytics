// The router owns visibility. Defer the first React mount of expensive hidden
// controls, then retain their state on back/forward and subsequent visits.
window.sports_workspace = {
  HistoryGraph(props) {
    if (!props.figure) return null;
    if (props.figure.layout?.meta?.game_details) {
      return React.createElement(window.MarketHistoryChart, props);
    }
    return React.createElement(window.dash_core_components.Graph, props);
  },
  GameGrid({children, className}) {
    const ref = React.useRef(null);
    const [active, mount] = React.useState(!window.IntersectionObserver);
    React.useLayoutEffect(() => {
      if (active) return;
      const observer = new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting)) mount(true);
      }, {rootMargin:'500px'});
      observer.observe(ref.current);
      return () => observer.disconnect();
    }, [active]);
    const count = React.Children.count(children);
    const style = active ? {} : {'--game-rows':Math.ceil(count/2), '--game-count':count};
    return React.createElement('div', {ref, className:className+(active?'':' games-below-fold'), style},
      active ? children : null);
  },
  RouteHash({setProps}) {
    // A delayed render must never push an earlier selection back into the URL.
    React.useLayoutEffect(() => {
      let last;
      const read = () => {
        if (last !== location.hash) {
          last = location.hash;
          setProps({hash:last});
        }
      };
      read();
      const events = ['hashchange','pageshow','_dashprivate_pushstate'];
      for (const event of events) window.addEventListener(event, read);
      return () => events.forEach(event => window.removeEventListener(event, read));
    }, []);
    return null;
  },
  FirstVisit({id, children}) {
    const page = id.slice('visit-'.length, -'-page'.length);
    const name = page === 'odds-api' ? 'odds' : page;
    const [mounted, setMounted] = React.useState(() => {
      const route = window.dash_clientside.market_transition.destination(location.hash);
      return (route?.page || 'historical') === name;
    });
    React.useLayoutEffect(() => {
      if (mounted) {
        window.dispatchEvent(new Event('sports-workspace-mounted'));
        return;
      }
      const shell = document.getElementById('app-shell');
      const active = {
        market:'market-screen-market', kalshi:'market-screen-kalshi',
        polymarket:'market-screen-polymarket', 'market-summary':'market-screen-summary',
        'filtered-results':'market-screen-filtered'
      }[name] || 'workspace-screen-' + name;
      const check = () => {
        if (shell.classList.contains(active)) setMounted(true);
      };
      const observer = new MutationObserver(check);
      observer.observe(shell, {attributes:true, attributeFilter:['class']});
      check();
      return () => observer.disconnect();
    }, [mounted, name]);
    return mounted ? children : null;
  }
};
