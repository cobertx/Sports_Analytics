// The selected game is local to this figure. Moving between bars never asks
// Dash to recompute the chart or the game log.
window.MarketHistoryChart = (function() {
  function GameCard({details, game, side, pinned, dismiss}) {
    const h = React.createElement;
    const card = React.useRef(null);
    React.useLayoutEffect(() => {
      // A narrow plot docks the card below it. Keep taps readable without
      // moving the page on pointer hover or scrolling past the selected game.
      if (!pinned) return;
      const node = card.current;
      node.scrollTop = 0;
      if (getComputedStyle(node).position === 'relative') {
        node.scrollIntoView({block:'nearest', inline:'nearest', behavior:'instant'});
      }
    }, [game, pinned]);
    const {player, metric, stat, rule, opposing, spread} = details;
    const {team, opponent, score, value, result, report} = game;
    const margin = stat === 'scoring_margin';
    const club = opposing ? opponent : team;
    const subject = player ? player + ' · ' + team :
      stat === 'game_total' ? 'Game total' : spread ? club + ' ' + spread : club;
    const number = margin && value > 0 ? '+' + value : String(value);
    const final = score && team + ' ' + (score[0] === score[1] ? 'T' : score[0] > score[1] ? 'W' : 'L') +
      ' ' + score[0] + '–' + score[1];
    const groups = report?.groups || [];
    const gap = rule && Math.abs(value - details.line);
    const distance = !rule ? '' : gap < 1e-9 ? 'Exactly on the line' :
      Number(gap.toFixed(3)) + (value > details.line ? ' above line' : ' below line');
    function namesLabel(names) {
      if (!names.length) return 'None matched';
      if (pinned || names.length <= 2) return names.join(', ');
      return names.slice(0,2).join(', ') + ' +' + (names.length-2);
    }
    return h('div', {className:'history-game-card', ref:card, 'data-side':side, 'data-pinned':pinned,
      role:'status', 'aria-atomic':true},
      h('div', {className:'game-card-date'}, game.date,
        game.h2h && h('strong', null, 'Head-to-head'),
        pinned && h('button', {type:'button', onClick:dismiss, 'aria-label':'Close pinned game'}, 'Close ×')),
      h('div', {className:'game-card-matchup'}, h('strong', null, game.matchup), final && h('span', null, final)),
      h('div', {className:'game-card-stat'},
        h('div', null, h('strong', null, subject),
          h('div', null, metric)),
        h('b', null, number),
        result && h('span', {'data-result':result}, result)),
      rule && h('div', {className:'game-card-rule'},
        h('b', null, margin ? 'Margin ' + rule : rule), h('span', null, distance)),
      game.facts.length > 0 && !player && h('div', {className:'game-card-team'}, team + ' team stats'),
      game.facts.length > 0 && h('div', {className:'game-card-facts'}, game.facts.map(([key,stat]) =>
        h('div', {key}, h('span', null, key), h('b', null, stat)))),
      game.averages.length > 0 && h('div', {className:'game-card-form'},
        h('span', null, 'Averages'), game.averages.map(([span,avg]) =>
          h('span', {key:span}, span+'G ', h('b', null, avg.toFixed(1))))),
      game.outside ? h('div', {className:'game-card-context'}, 'Outside the pregame sample') :
        h('div', {className:'game-card-context'},
          game.focus && h('div', {className:'game-card-focus'},
            h('strong', null, game.focus[0]), ' · ', game.focus[1]),
          report ? h(React.Fragment, null,
            h('div', {className:'game-card-report'}, h('b', null, 'Pregame · Listed out'), h('span', null, report.at)),
            groups.map(([key,names]) => h('div', {className:'game-card-outs',key},
              h('span', null, key),
              h('span', {'data-out':names.length > 0}, namesLabel(names))))) :
            h('span', null, player ? 'Same-position injury info unavailable' : 'Pregame report unavailable'))
    );
  }

  return function MarketHistoryChart(props) {
    const h = React.createElement;
    const details = props.figure.layout.meta.game_details;
    const [active, select] = React.useState(null);
    const root = React.useRef(null);
    const last = details.rows.length - 1;
    const keyboardGame = active?.pinned && !Number.isFinite(active.x) ? active.index + 1 : null;
    React.useLayoutEffect(() => select(null), [details]);
    const chart = React.useMemo(() => {
      // Keep Plotly hit-testing (including zero bars and stacked components),
      // but render a single game card for all traces at that x position.
      const figure = {...props.figure,
        data:props.figure.data.map(trace => ({...trace, hoverinfo:'none', hovertemplate:null}))};
      // Keyboard selection has no pointer coordinates. Use the game's
      // data coordinate so the marker follows the current plot scale.
      if (keyboardGame !== null) {
        const marker = {type:'line', x0:keyboardGame, x1:keyboardGame, yref:'paper', y0:0, y1:1,
          line:{color:'#e7edf6', width:1, dash:'dot'}};
        figure.layout = {...figure.layout, shapes:[...(figure.layout.shapes || []), marker]};
      }
      function setProps(changes) {
        const {hoverData, clickData, ...rest} = changes;
        const point = (clickData || hoverData)?.points?.[0];
        if (point && Number.isInteger(point.x) && point.x > 0 && point.x <= details.rows.length) {
          const index = point.x - 1;
          const x = point.bbox && (point.bbox.x0 + point.bbox.x1) / 2;
          const y = point.bbox?.y0;
          const width = root.current?.clientWidth;
          const side = (width && Number.isFinite(x) ? x / width : point.x / details.rows.length) > .5 ? 'left' : 'right';
          if (clickData) root.current?.focus({preventScroll:true});
          select(old => {
            if (clickData) return old?.pinned && old.index === index ? null : {index, side, x, y, pinned:true};
            if (old?.pinned || (old?.index === index && old.side === side)) return old;
            return {index, side, x, y, pinned:false};
          });
        } else if (hoverData === null) {
          select(old => old?.pinned ? old : null);
        }
        if (rest.relayoutData) select(null);
        if (Object.keys(rest).length) props.setProps(rest);
      }
      return h(window.dash_core_components.Graph, {...props, figure, setProps, clear_on_unhover:true});
    }, [props, keyboardGame]);
    function dismiss() {
      root.current.focus({preventScroll:true});
      select(null);
    }
    function browse(event) {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const index = active?.index ?? last;
      const keys = {ArrowLeft:Math.max(0,index-1), ArrowRight:Math.min(last,index+1), Home:0, End:last};
      if (event.key === 'Escape' && active) dismiss();
      else if (event.target !== event.currentTarget) return;
      else if (Object.hasOwn(keys, event.key)) {
        const next = keys[event.key];
        select({index:next, side:next > last/2 ? 'left' : 'right', pinned:true});
      } else return;
      event.preventDefault();
    }
    return h('div', {className:'history-game-chart', ref:root, tabIndex:0, role:'group',
      'aria-label':'Game history. Use left and right arrows to inspect games and Escape to close.',
      onKeyDown:browse,
      onBlur:event => {if (!event.currentTarget.contains(event.relatedTarget)) select(null);},
      onPointerLeave:() => select(old => old?.pinned ? old : null)},
      chart,
      Number.isFinite(active?.x) && Number.isFinite(active.y) && h('div', {
        className:'history-game-cursor', 'aria-hidden':true, style:{left:active.x,
          top:props.figure.layout.margin.t, height:Math.max(0,active.y-props.figure.layout.margin.t)}}),
      active && details.rows[active.index] && h(GameCard, {...active, details, dismiss, game:details.rows[active.index]}));
  };
})();
