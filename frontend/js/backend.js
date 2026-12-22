// Thin client for the back end. Screens should talk to the server only
// through this object; it holds no pay logic of its own.
//
//   Backend.onState((state, event) => { ... })   every state push; `event` is
//                                                {name, ...} or null
//   Backend.onConnection(online => { ... })      WebSocket up / down
//   Backend.start()                              button mode: start without a card
//   Backend.pour(beerId, sizeId)                 pay and pour
//   Backend.continueSession()                    "add another" on the end screen
//   Backend.cancel()                             end the session
//       -> all four resolve to {ok, status, data}
//   Backend.activity()                           restart the inactivity timeout
//
// State shape (see backend/app/dispenser.py, snapshot()):
//   state: "idle" | "unknown_card" | "ready" | "pouring" | "done"
//   user: {name, balance_cents} | null
//   beers: [{id, name, style, description, color, foam_color, image,
//            sizes: [{id, label, volume_ml, price_cents, affordable}]}]
//   pour: {beer_id, beer_name, size_id, size_label, volume_ml, price_cents,
//          poured_ml} | null
//   can_continue: true on the end screen while "add another" is allowed
//   timeout: {remaining_s, total_s} | null
//   card_present, card_uid, session_id, currency: {symbol, code}
//   mode: "mock" | "real" | "button"; in button mode start_balance_cents is
//         the balance a session starts with
//
// card_tapped carries auto_registered: true when the card was new and the
// testing setting cards.auto_register created a user for it.
// Event names: card_tapped, unknown_card, card_removed, card_ignored,
//   insufficient_balance, pour_started, pour_complete, session_continued,
//   session_started, session_timeout, session_cancelled, session_ended.

const Backend = (() => {
  const stateListeners = new Set();
  const connectionListeners = new Set();
  let socket = null;
  let state = null;

  function connect() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    socket = new WebSocket(`${scheme}://${location.host}/ws`);
    socket.onopen = () => connectionListeners.forEach((fn) => fn(true));
    socket.onmessage = (e) => {
      const message = JSON.parse(e.data);
      if (message.type !== "state") return;
      state = message.state;
      stateListeners.forEach((fn) => fn(state, message.event));
    };
    socket.onclose = () => {
      connectionListeners.forEach((fn) => fn(false));
      setTimeout(connect, 1000); // the server pushes the full state on reconnect
    };
  }

  async function post(path, body) {
    try {
      const response = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      const data = await response.json().catch(() => ({}));
      return { ok: response.ok, status: response.status, data };
    } catch (err) {
      return { ok: false, status: 0, data: { error: "offline", message: "Server not reachable." } };
    }
  }

  connect();

  return {
    get state() { return state; },
    onState(fn) { stateListeners.add(fn); if (state) fn(state, null); },
    onConnection(fn) { connectionListeners.add(fn); },
    start() { return post("/api/session/start"); },
    pour(beerId, sizeId) {
      return post("/api/pour", { session_id: state && state.session_id, beer_id: beerId, size_id: sizeId });
    },
    continueSession() { return post("/api/session/continue", { session_id: state && state.session_id }); },
    cancel() { return post("/api/session/cancel", { session_id: state && state.session_id }); },
    activity() {
      if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "activity" }));
    },
    post,
  };
})();
