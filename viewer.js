(() => {
  const buttonList = document.querySelectorAll('#view-tools button');
  function show(panel) {
    document.body.dataset.panel=panel;
    for(const button of buttonList) button.setAttribute('aria-expanded',String(button.getAttribute('aria-controls')===panel));
  }
  for(const button of buttonList) button.onclick=()=>{
    const panel=button.getAttribute('aria-controls');
    show(document.body.dataset.panel===panel?'':panel);
  };
  show(window.innerWidth>510?'left':'');
})();
