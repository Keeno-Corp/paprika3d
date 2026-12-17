(() => {
  let active = false;
  let started = false;
  let registered = false;
  let finished = false;

  window.playableAd = {
    ready(start, onVisibility = () => {}) {
      if (registered) return;
      registered = true;
      function update(visible) {
        if (active === visible) return;
        active = visible;
        if (visible && !started) {
          started = true;
          start();
        }
        onVisibility(visible);
      }
      /* visibility */
    },
    finish() {
      if (!started || finished) return;
      finished = true;
      /* finish */
    },
    install(event) {
      if (!finished || !event || !event.isTrusted) return;
      /* click */
    },
  };
})();
