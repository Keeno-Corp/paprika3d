      const mraid = window.mraid;
      if (!mraid) {
        document.addEventListener("visibilitychange", () => update(!document.hidden));
        update(!document.hidden);
        return;
      }
      function onReady() {
        mraid.addEventListener("viewableChange", update);
        /* exposure */
        update(mraid.isViewable());
      }
      if (mraid.getState() === "loading") mraid.addEventListener("ready", onReady);
      else onReady();
