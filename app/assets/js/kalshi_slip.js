// Event delegation also covers quote ladders added by Show more.
(() => {
  let sequence=0;
  document.addEventListener('click',event=>{
    const button=event.target.closest?.('[data-kalshi-pick],[data-remove-kalshi]');
    if(!button || !button.closest('#kalshi-page') || !window.dash_clientside?.set_props)return;
    const action=button.dataset.kalshiPick ? {pick:JSON.parse(button.dataset.kalshiPick)} :
      {remove:button.dataset.removeKalshi};
    window.dash_clientside.set_props('kalshi-slip-event',{data:{...action,sequence:++sequence}});
  });
})();
