// PLACEHOLDER renderer: draws whatever state the back end pushes, as plain
// text and buttons. It exists to exercise the flow, not as a screen design.

(() => {
  if (new URLSearchParams(location.search).has("kiosk")) {
    document.documentElement.classList.add("kiosk");
  }

  const $ = (id) => document.getElementById(id);
  const money = Backend.formatMoney;

  const NOTICES = {
    card_removed: "Card removed. Session ended.",
    session_timeout: "Session timed out.",
    session_cancelled: "Cancelled.",
    insufficient_balance: "Not enough balance for that size.",
    card_ignored: "Pour in progress. Please wait.",
  };

  let noticeTimer = null;
  function notice(text) {
    $("notice").textContent = text;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { $("notice").textContent = ""; }, 4000);
  }

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function render(state, event) {
    if (event && NOTICES[event.name]) notice(NOTICES[event.name]);

    $("state-name").textContent = `state: ${state.state}` + (state.mode === "mock" ? "  (mock reader)" : "");
    $("timeout").textContent = state.timeout ? `${Math.ceil(state.timeout.remaining_s)} s` : "";
    $("cancel").hidden = state.state !== "ready";

    const message = $("message");
    const sizes = $("sizes");
    message.replaceChildren();
    sizes.replaceChildren();

    if (state.state === "idle") {
      message.append(el("div", state.card_present ? "Remove your card" : "Tap your card"));
    } else if (state.state === "unknown_card") {
      message.append(el("div", "Unknown card"), el("small", `UID ${state.card_uid}`));
    } else if (state.state === "ready") {
      message.append(
        el("div", `Hello ${state.user.name}`),
        el("div", `Balance ${money(state.user.balance_cents)}`),
      );
      for (const size of state.pour_sizes) {
        const button = el("button", null, size.affordable ? "" : "unaffordable");
        button.append(
          el("div", `${size.label} · ${size.volume_ml} ml`),
          el("div", money(size.price_cents)),
        );
        // Always sends the request: the back end decides, and answers 402 if
        // the balance is too low.
        button.addEventListener("click", async () => {
          const result = await Backend.pour(size.id);
          if (!result.ok && result.data.error !== "insufficient_balance") {
            notice(result.data.message || "Could not start the pour.");
          }
        });
        sizes.append(button);
      }
    } else if (state.state === "pouring" || state.state === "done") {
      const pour = state.pour;
      const bar = el("progress");
      bar.max = pour.volume_ml;
      bar.value = pour.poured_ml;
      message.append(
        el("div", state.state === "done" ? "Done. Enjoy!" : `Pouring ${pour.label}…`),
        bar,
        el("small", `${pour.poured_ml} / ${pour.volume_ml} ml · paid ${money(pour.price_cents)}`
          + ` · balance ${money(state.user.balance_cents)}`),
      );
    }
  }

  Backend.onState(render);
  Backend.onConnection((online) => {
    if (!online) $("state-name").textContent = "connection lost, reconnecting…";
  });

  $("cancel").addEventListener("click", () => Backend.cancel());

  // Any touch counts as activity and restarts the session timeout (throttled).
  let lastActivity = 0;
  document.addEventListener("pointerdown", () => {
    const now = Date.now();
    if (now - lastActivity > 1000) { lastActivity = now; Backend.activity(); }
  });

  // The server sends the remaining time only when the state changes; count
  // down locally in between. Display only: the server enforces the timeout.
  setInterval(() => {
    const state = Backend.state;
    if (!state || !state.timeout) return;
    state.timeout.remaining_s = Math.max(0, state.timeout.remaining_s - 1);
    $("timeout").textContent = `${Math.ceil(state.timeout.remaining_s)} s`;
  }, 1000);
})();
