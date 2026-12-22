// PREVIEW ONLY. A stand-in for frontend/js/backend.js that also plays the role
// of the Python back end (backend/app/dispenser.py), so the kiosk screens can
// be tried in a browser with no server. The real kiosk never loads this file:
// on the Pi, balances and payments live only in the Python back end.
//
// It exposes the same `Backend` object as backend.js, and takes card taps from
// the preview page around it through window.postMessage.

const Backend = (() => {
  const cfg = window.DEMO_CONFIG;
  const stateListeners = new Set();
  const connectionListeners = new Set();

  let mode = cfg.mode;   // "mock" (simulated cards) or "button" (no cards); the preview page can switch it
  let users = {};        // card UID -> {name, balance_cents}
  let delivered = null;  // last state handed to the screens
  let sessionCounter = 0;

  const flow = {
    state: "idle",
    sessionId: null,
    cardUid: null,     // card this session belongs to
    presentUid: null,  // card on the reader right now
    pour: null,
  };
  let timer = null;
  let deadline = 0;
  let timerTotal = 0;
  let pourTimer = null;

  function resetUsers() {
    users = {};
    for (const card of cfg.demo_cards) users[card.uid] = { name: card.name, balance_cents: card.balance_cents };
  }

  // ---- state for the screens (same shape as dispenser.py snapshot()) ---------

  function canContinue() {
    if (mode === "button") return true;
    return flow.presentUid === flow.cardUid || !cfg.end_on_card_removal;
  }

  function snapshot() {
    const user = flow.sessionId ? users[flow.cardUid] : null;
    const balance = user ? user.balance_cents : null;
    return {
      state: flow.state,
      mode,
      session_id: flow.sessionId,
      card_present: flow.presentUid !== null,
      card_uid: flow.cardUid,
      user: user ? { name: user.name, balance_cents: balance } : null,
      beers: cfg.beers.map((beer) => ({
        id: beer.id,
        name: beer.name,
        style: beer.style,
        description: beer.description,
        color: beer.color,
        foam_color: beer.foam_color,
        image: beer.image,
        sizes: cfg.sizes.map((size) => ({
          id: size.id,
          label: size.label,
          volume_ml: size.volume_ml,
          price_cents: beer.prices_cents[size.id],
          affordable: balance !== null && balance >= beer.prices_cents[size.id],
        })),
      })),
      pour: flow.pour ? { ...flow.pour } : null,
      can_continue: flow.state === "done" && canContinue(),
      start_balance_cents: mode === "button" ? cfg.button_balance_cents : null,
      timeout: timer === null ? null : {
        remaining_s: Math.max(0, Math.round((deadline - performance.now()) / 100) / 10),
        total_s: timerTotal,
      },
      currency: cfg.currency,
    };
  }

  function publish(eventName, detail) {
    const state = snapshot();
    const event = eventName ? { name: eventName, ...detail } : null;
    // Delivered a moment later, like a WebSocket message would be.
    setTimeout(() => {
      delivered = state;
      stateListeners.forEach((fn) => fn(state, event));
    }, 0);
    window.parent.postMessage({
      type: "demo-status",
      mode,
      state: flow.state,
      present_uid: flow.presentUid,
      users: Object.entries(users).map(([uid, user]) => ({ uid, ...user })),
      currency: cfg.currency,
    }, "*");
  }

  // ---- timers ----------------------------------------------------------------

  function disarm() {
    clearTimeout(timer);
    timer = null;
  }

  function arm(seconds, callback) {
    disarm();
    timerTotal = seconds;
    deadline = performance.now() + seconds * 1000;
    timer = setTimeout(callback, seconds * 1000);
  }

  function clearSession() {
    disarm();
    flow.sessionId = null;
    flow.cardUid = null;
    flow.pour = null;
  }

  function toIdle(eventName) {
    clearSession();
    flow.state = "idle";
    publish(eventName);
  }

  function endSessionIf(state, eventName) {
    if (flow.state === state) toIdle(eventName);
  }

  function armSessionTimeout() {
    arm(cfg.session_timeout_s, () => endSessionIf("ready", "session_timeout"));
  }

  // ---- the card reader ---------------------------------------------------------

  function cardTapped(uid) {
    if (mode === "button") return;  // no reader in this mode
    if (flow.presentUid !== null) cardRemoved();
    flow.presentUid = uid;
    if (flow.state === "pouring") { publish("card_ignored"); return; }

    let autoRegistered = false;
    if (!users[uid] && cfg.auto_register_cards) {
      users[uid] = { name: `Test user ${uid.slice(-4)}`, balance_cents: cfg.auto_register_balance_cents };
      autoRegistered = true;
    }
    clearSession();
    flow.cardUid = uid;
    if (!users[uid]) {
      flow.state = "unknown_card";
      arm(cfg.unknown_card_display_s, () => endSessionIf("unknown_card", "session_ended"));
      publish("unknown_card");
      return;
    }
    flow.state = "ready";
    flow.sessionId = `demo-${++sessionCounter}`;
    armSessionTimeout();
    publish("card_tapped", { auto_registered: autoRegistered });
  }

  function cardRemoved() {
    if (flow.presentUid === null) return;
    flow.presentUid = null;
    if (flow.state === "unknown_card" || (flow.state === "ready" && cfg.end_on_card_removal)) {
      toIdle("card_removed");
    } else {
      publish(null);
    }
  }

  // ---- requests from the screens -------------------------------------------------

  const ok = (data) => Promise.resolve({ ok: true, status: 200, data });
  const refuse = (status, error, extra) => Promise.resolve({ ok: false, status, data: { error, ...extra } });

  function requestPour(sessionId, beerId, sizeId) {
    if (flow.state !== "ready" || sessionId !== flow.sessionId) return refuse(409, "no_active_session");
    const beer = cfg.beers.find((b) => b.id === beerId);
    if (!beer) return refuse(404, "unknown_beer");
    const size = cfg.sizes.find((s) => s.id === sizeId);
    if (!size) return refuse(404, "unknown_size");
    const price = beer.prices_cents[size.id];
    const user = users[flow.cardUid];

    if (user.balance_cents < price) {
      armSessionTimeout();
      const detail = { beer_id: beer.id, size_id: size.id, price_cents: price, balance_cents: user.balance_cents };
      publish("insufficient_balance", detail);
      return refuse(402, "insufficient_balance", detail);
    }
    user.balance_cents -= price;

    disarm();
    flow.state = "pouring";
    const pour = {
      transaction_id: Date.now(),
      beer_id: beer.id,
      beer_name: beer.name,
      size_id: size.id,
      size_label: size.label,
      volume_ml: size.volume_ml,
      price_cents: price,
      poured_ml: 0,
    };
    flow.pour = pour;
    const started = performance.now();
    pourTimer = setInterval(() => {
      const fraction = (performance.now() - started) / (cfg.pour_duration_s * 1000);
      pour.poured_ml = Math.min(pour.volume_ml, Math.round(fraction * pour.volume_ml));
      if (pour.poured_ml < pour.volume_ml) { publish(null); return; }
      clearInterval(pourTimer);
      flow.state = "done";
      arm(cfg.done_display_s, () => endSessionIf("done", "session_ended"));
      publish("pour_complete");
    }, 100);
    publish("pour_started");
    return ok(snapshot());
  }

  // Button mode: the Continuar button takes the place of a card tap.
  function startWithoutCard() {
    if (mode !== "button") return refuse(404, "not_found");
    if (flow.state === "pouring") return refuse(409, "busy");
    const uid = cfg.button_user_uid;
    if (!users[uid]) users[uid] = { name: cfg.button_user_name, balance_cents: 0 };
    users[uid].balance_cents = Math.max(users[uid].balance_cents, cfg.button_balance_cents);
    clearSession();
    flow.cardUid = uid;
    flow.state = "ready";
    flow.sessionId = `demo-${++sessionCounter}`;
    armSessionTimeout();
    publish("session_started");
    return ok(snapshot());
  }

  function setMode(next) {
    if (next !== "mock" && next !== "button") return;
    mode = next;
    clearInterval(pourTimer);
    clearSession();
    flow.state = "idle";
    flow.presentUid = null;
    publish("session_ended");
  }

  function continueSession(sessionId) {
    if (flow.state !== "done" || sessionId !== flow.sessionId) return refuse(409, "no_active_session");
    if (!canContinue()) return refuse(409, "card_removed");
    flow.state = "ready";
    flow.pour = null;
    armSessionTimeout();
    publish("session_continued");
    return ok(snapshot());
  }

  function cancel(sessionId) {
    if (flow.state !== "ready" || sessionId !== flow.sessionId) return refuse(409, "no_active_session");
    toIdle("session_cancelled");
    return ok(snapshot());
  }

  // ---- controls from the preview page ----------------------------------------------

  window.addEventListener("message", (e) => {
    if (e.source !== window.parent || !e.data) return;
    if (e.data.type === "demo-tap") cardTapped(String(e.data.uid));
    if (e.data.type === "demo-remove") cardRemoved();
    if (e.data.type === "demo-reset") { resetUsers(); publish(null); }
    if (e.data.type === "demo-mode") setMode(e.data.mode);
    if (e.data.type === "demo-hello") publish(null);  // the preview page asks for the current status
  });

  resetUsers();
  delivered = snapshot();
  publish(null);

  const currentSession = () => (delivered ? delivered.session_id : null);

  return {
    get state() { return delivered; },
    onState(fn) { stateListeners.add(fn); if (delivered) fn(delivered, null); },
    onConnection(fn) { connectionListeners.add(fn); fn(true); },
    start() { return startWithoutCard(); },
    pour(beerId, sizeId) { return requestPour(currentSession(), beerId, sizeId); },
    continueSession() { return continueSession(currentSession()); },
    cancel() { return cancel(currentSession()); },
    activity() {
      if (flow.state === "ready") { armSessionTimeout(); publish(null); }
    },
  };
})();
