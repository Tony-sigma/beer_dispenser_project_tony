// Kiosk screens. The back end owns the flow and all money decisions; this file
// only decides which screen to draw for the state it is sent, plus two bits of
// pure navigation: logo -> "insert card", and beer list -> beer detail.

(() => {
  if (new URLSearchParams(location.search).has("kiosk")) {
    document.documentElement.classList.add("kiosk");
  }

  const INSERT_SCREEN_S = 20;  // "insert card" falls back to the logo after this
  const TOAST_S = 3.5;

  const TEXT = {
    insertTitle: "Inserta tu tarjeta",
    insertText: "Acércala al lector y déjala ahí mientras eliges.",
    removeTitle: "Retira tu tarjeta",
    removeText: "Después vuelve a acercarla para empezar.",
    from: (price) => `desde ${price}`,
    noBalance: "Saldo insuficiente",
    pour: "Servir",
    pourWithPrice: (price) => `Servir · ${price}`,
    pickGlass: "Elige un vaso",
    paid: (price, balance) => `Pagado ${price} · Saldo ${balance}`,
    toast: {
      card_removed: "Tarjeta retirada. Sesión finalizada.",
      session_timeout: "Sesión cerrada por inactividad.",
      insufficient_balance: "Saldo insuficiente para ese vaso.",
      card_ignored: "Espera a que termine de servir.",
      error: "No se ha podido completar. Inténtalo de nuevo.",
    },
  };

  const $ = (id) => document.getElementById(id);
  const all = (selector) => document.querySelectorAll(selector);

  // Navigation that lives only in the browser.
  const ui = {
    idleView: "home",   // "home" (logo) or "insert" (waiting for the card)
    beerId: null,       // beer opened from the list
    sizeId: null,       // glass picked on the detail screen
    sessionId: null,
    lastState: null,
    busy: false,        // a pour / continue request is on its way
    drawn: {},          // what each screen last drew, to skip needless redraws
  };
  let state = null;
  let serveGlass = null;
  let insertTimer = null;
  let toastTimer = null;

  // ---- helpers -------------------------------------------------------------

  function money(cents) {
    return formatMoney(cents, state ? state.currency.symbol : "$");
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function toast(text) {
    $("toast").textContent = text;
    $("toast").hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { $("toast").hidden = true; }, TOAST_S * 1000);
  }

  function showScreen(name) {
    for (const screen of all(".screen")) screen.classList.toggle("active", screen.id === `screen-${name}`);
  }

  // Redraw a screen only when what it shows has changed. State pushes also
  // arrive while a finger is down (every touch reports activity); rebuilding
  // the buttons under it would swallow the tap.
  function changed(screen, data) {
    const key = JSON.stringify(data);
    if (ui.drawn[screen] === key) return false;
    ui.drawn[screen] = key;
    return true;
  }

  function beerArt(beer, level) {
    if (beer.image) {
      const img = el("img", "beer-photo");
      img.src = beer.image;
      img.alt = "";
      return img;
    }
    return Glass.create({ color: beer.color, foam: beer.foam_color, level }).el;
  }

  // Shrinking bar along the bottom edge: time left before the screen moves on.
  function runTimebar(timeout) {
    const bar = $("timebar");
    if (!timeout || timeout.total_s <= 0) { bar.hidden = true; return; }
    const fill = bar.firstElementChild;
    bar.hidden = false;
    fill.style.transition = "none";
    fill.style.transform = `scaleX(${Math.min(1, timeout.remaining_s / timeout.total_s)})`;
    fill.getBoundingClientRect();  // apply the start position before animating
    fill.style.transition = `transform ${timeout.remaining_s}s linear`;
    fill.style.transform = "scaleX(0)";
  }

  // ---- screens -------------------------------------------------------------

  function drawIdle() {
    clearTimeout(insertTimer);
    if (ui.idleView === "insert") {
      insertTimer = setTimeout(() => { ui.idleView = "home"; draw(); }, INSERT_SCREEN_S * 1000);
      runTimebar({ remaining_s: INSERT_SCREEN_S, total_s: INSERT_SCREEN_S });
      if (state.mode === "button") {
        // No card reader: a Continuar button starts the session instead.
        $("start-balance").textContent = money(state.start_balance_cents);
        $("start-button").disabled = ui.busy;
        showScreen("start");
        return;
      }
      // A card left on the reader from the last session cannot start a new one.
      const stale = state.card_present;
      $("insert-title").textContent = stale ? TEXT.removeTitle : TEXT.insertTitle;
      $("insert-text").textContent = stale ? TEXT.removeText : TEXT.insertText;
      showScreen("insert");
    } else {
      runTimebar(null);
      showScreen("home");
    }
  }

  function drawUnknown() {
    $("unknown-uid").textContent = `UID ${state.card_uid}`;
    runTimebar(state.timeout);
    showScreen("unknown");
  }

  function drawTopbar() {
    for (const node of all(".js-name")) node.textContent = state.user.name;
    for (const node of all(".js-balance")) node.textContent = money(state.user.balance_cents);
  }

  function drawBeers() {
    drawTopbar();
    if (changed("beers", state.beers)) {
      const cards = state.beers.map((beer) => {
        const affordable = beer.sizes.filter((size) => size.affordable);
        const card = el("button", "beer-card" + (affordable.length ? "" : " unaffordable"));
        card.append(beerArt(beer, 1), el("div", "name", beer.name), el("div", "style", beer.style));
        const cheapest = Math.min(...beer.sizes.map((size) => size.price_cents));
        card.append(el("div", "from", affordable.length ? TEXT.from(money(cheapest)) : TEXT.noBalance));
        card.addEventListener("click", () => { ui.beerId = beer.id; ui.sizeId = null; draw(); });
        return card;
      });
      $("beer-grid").replaceChildren(...cards);
    }
    showScreen("beers");
  }

  function drawDetail(beer) {
    drawTopbar();
    // The back end says which glasses the balance covers; drop a selection it no longer allows.
    const selected = beer.sizes.find((size) => size.id === ui.sizeId && size.affordable) || null;
    ui.sizeId = selected ? selected.id : null;

    if (changed("detail", [beer, ui.sizeId])) {
      $("detail-art").replaceChildren(beerArt(beer, 1));
      $("detail-name").textContent = beer.name;
      $("detail-desc").textContent = [beer.style, beer.description].filter(Boolean).join(" · ");
      $("size-row").replaceChildren(...beer.sizes.map((size) => {
        const button = el("button", "size" + (size.id === ui.sizeId ? " selected" : ""));
        button.disabled = !size.affordable;
        button.append(
          el("div", "ml", `${size.volume_ml} ml`),
          el("div", "size-label", size.label),
          el("div", "price", size.affordable ? money(size.price_cents) : TEXT.noBalance),
        );
        button.addEventListener("click", () => { ui.sizeId = size.id; draw(); });
        return button;
      }));
    }
    const pourButton = $("pour-button");
    pourButton.disabled = !selected || ui.busy;
    pourButton.textContent = selected
      ? TEXT.pourWithPrice(money(selected.price_cents))
      : (beer.sizes.some((size) => size.affordable) ? TEXT.pickGlass : TEXT.noBalance);
    showScreen("detail");
  }

  function drawServe() {
    const pour = state.pour;
    const beer = state.beers.find((b) => b.id === pour.beer_id) || { color: "#F2A900", foam_color: "#FFF6DC" };
    const level = pour.poured_ml / pour.volume_ml;
    if (changed("serve", pour.transaction_id)) {
      serveGlass = Glass.create({ color: beer.color, foam: beer.foam_color, level });
      $("serve-art").replaceChildren(serveGlass.el);
    }
    serveGlass.setLevel(level);

    const done = state.state === "done";
    $("serve-pouring").hidden = done;
    $("serve-done").hidden = !done;
    $("serve-ml").textContent = pour.poured_ml;
    for (const node of all(".js-serve-what")) {
      node.textContent = `${pour.beer_name} · ${pour.volume_ml} ml`;
    }
    if (done) {
      $("serve-paid").textContent = TEXT.paid(money(pour.price_cents), money(state.user.balance_cents));
      $("another-button").hidden = !state.can_continue;
      $("another-button").disabled = ui.busy;
      $("another-hint").hidden = state.can_continue;
    }
    showScreen("serve");
  }

  function draw() {
    if (!state) return;
    if (state.state !== "idle") clearTimeout(insertTimer);
    if (state.state === "idle") return drawIdle();
    if (state.state === "unknown_card") return drawUnknown();
    if (state.state === "ready") {
      runTimebar(state.timeout);
      const beer = state.beers.find((b) => b.id === ui.beerId);
      return beer ? drawDetail(beer) : drawBeers();
    }
    runTimebar(state.state === "done" ? state.timeout : null);
    drawServe();
  }

  // ---- state from the back end ----------------------------------------------

  Backend.onState((next, event) => {
    const previous = ui.lastState;
    state = next;

    // New session, or "add another": start again from the beer list.
    if (next.session_id !== ui.sessionId || (event && event.name === "session_continued")) {
      ui.sessionId = next.session_id;
      ui.beerId = null;
      ui.sizeId = null;
      ui.busy = false;
    }
    if (next.state === "idle" && previous && previous !== "idle") {
      // After an unknown card, wait for another card; otherwise back to the logo.
      ui.idleView = previous === "unknown_card" ? "insert" : "home";
    }
    if (event) {
      // A message about the last session must not hang over the next one.
      if (event.name === "card_tapped") $("toast").hidden = true;
      const message = TEXT.toast[event.name];
      const expected = event.name === "card_removed" && previous !== "ready";
      if (message && !expected) toast(message);
    }
    ui.lastState = next.state;
    draw();
  });

  Backend.onConnection((online) => { $("offline").hidden = online; });

  // ---- touch handlers --------------------------------------------------------

  $("home-next").addEventListener("click", () => { ui.idleView = "insert"; draw(); });
  $("insert-back").addEventListener("click", () => { ui.idleView = "home"; draw(); });
  $("start-back").addEventListener("click", () => { ui.idleView = "home"; draw(); });
  $("detail-back").addEventListener("click", () => { ui.beerId = null; ui.sizeId = null; draw(); });
  for (const button of all(".js-exit")) button.addEventListener("click", () => Backend.cancel());

  async function request(send) {
    if (ui.busy) return;
    ui.busy = true;
    draw();
    const result = await send();
    ui.busy = false;
    // "Not enough balance" arrives as an event and has its own message.
    if (!result.ok && result.data.error !== "insufficient_balance") toast(TEXT.toast.error);
    draw();
  }

  $("pour-button").addEventListener("click", () => {
    if (ui.beerId && ui.sizeId) request(() => Backend.pour(ui.beerId, ui.sizeId));
  });
  $("another-button").addEventListener("click", () => request(() => Backend.continueSession()));
  $("start-button").addEventListener("click", () => request(() => Backend.start()));

  // Any touch counts as activity and restarts the session timeout (throttled).
  let lastActivity = 0;
  document.addEventListener("pointerdown", () => {
    const now = Date.now();
    if (now - lastActivity > 1000) { lastActivity = now; Backend.activity(); }
  });

  // No long-press menu on the touchscreen.
  document.addEventListener("contextmenu", (e) => e.preventDefault());
})();
