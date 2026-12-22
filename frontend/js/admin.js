// Test bench: simulated card taps (mock mode), card registration, top-ups.
// A testing tool, not part of the kiosk screen.

(() => {
  const $ = (id) => document.getElementById(id);
  let currency = "";

  const money = (cents) => formatMoney(cents, currency);

  function toCents(text) {
    const value = Number(String(text).replace(",", "."));
    return Number.isFinite(value) ? Math.round(value * 100) : NaN;
  }

  function status(text, ok) {
    $("status").textContent = text;
    $("status").className = ok ? "ok" : "";
  }

  function cell(text, className) {
    const td = document.createElement("td");
    td.textContent = text;
    if (className) td.className = className;
    return td;
  }

  async function call(path, body) {
    const result = await Backend.post(path, body);
    if (!result.ok) status(result.data.message || `Request failed (${result.status}).`, false);
    return result;
  }

  // Banner at the top: which reader is running, and loudly if it is not working.
  function showReader(reader) {
    const banner = $("reader-banner");
    if (!reader) { banner.hidden = true; return; }
    banner.hidden = false;
    banner.className = reader.level;
    const titles = {
      ok: "Card reader working",
      info: "Card reader",
      warning: "Card reader: check this",
      error: "CARD READER NOT WORKING",
    };
    $("reader-title").textContent = titles[reader.level] || "Card reader";
    const parts = [reader.summary];
    if (reader.error) parts.push(`Error: ${reader.error}`);
    if (reader.hint) parts.push(reader.hint);
    if (reader.level === "error") parts.push("The app keeps retrying every few seconds.");
    if (reader.last_uid) {
      parts.push(`Last card read: ${reader.last_uid} at ${new Date(reader.last_seen).toLocaleTimeString()}.`);
    } else if (reader.kind !== "mock" && reader.kind !== "none" && reader.state === "ready") {
      parts.push("No card read yet since the app started.");
    }
    $("reader-detail").replaceChildren(...parts.map((text) => {
      const line = document.createElement("div");
      line.textContent = text;
      return line;
    }));
  }

  async function refresh() {
    const response = await fetch("/api/admin/overview");
    if (!response.ok) return;
    const data = await response.json();
    currency = data.currency.symbol;
    $("mode").textContent = data.mode === "button" ? "· button mode, no card reader" : `· ${data.mode} reader`;
    $("mock-panel").hidden = data.mode !== "mock";
    showReader(data.reader);
    $("last-seen").textContent = data.last_seen_uid || "none";
    $("use-last").hidden = !data.last_seen_uid;

    const tapButtons = [];
    const rows = [];
    for (const user of data.users) {
      for (const uid of user.cards) {
        const tapButton = document.createElement("button");
        tapButton.textContent = `Tap ${user.name}'s card`;
        tapButton.addEventListener("click", () => call("/api/mock/tap", { uid }));
        tapButtons.push(tapButton);

        const tr = document.createElement("tr");
        const uidCell = cell("");
        const code = document.createElement("code");
        code.textContent = uid;
        uidCell.append(code);

        const amount = document.createElement("input");
        amount.className = "amount";
        amount.placeholder = "50.00";
        amount.inputMode = "decimal";
        const add = document.createElement("button");
        add.textContent = "Add";
        add.addEventListener("click", async () => {
          const cents = toCents(amount.value);
          if (!(cents > 0)) return status("Enter an amount greater than 0.", false);
          const result = await call("/api/admin/topup", { uid, amount_cents: cents });
          if (result.ok) status(`Added ${money(cents)} to ${user.name}.`, true);
          refresh();
        });
        const topUpCell = cell("");
        topUpCell.append(amount, " ", add);

        tr.append(cell(user.name), uidCell, cell(money(user.balance_cents), "num"), topUpCell);
        rows.push(tr);
      }
    }
    // Rebuilding the table would wipe an amount someone is typing.
    const typing = document.activeElement && document.activeElement.matches("#users input");
    if (!typing) $("users").replaceChildren(...rows);
    $("tap-buttons").replaceChildren(...tapButtons);

    $("transactions").replaceChildren(...data.transactions.map((t) => {
      const tr = document.createElement("tr");
      const time = new Date(t.created_at).toLocaleTimeString();
      const type = t.kind === "pour" ? `pour (${t.beer_id || "?"}, ${t.volume_ml} ml)` : "top-up";
      tr.append(cell(time), cell(t.user_name), cell(type),
        cell(money(t.amount_cents), "num"), cell(money(t.balance_after_cents), "num"));
      return tr;
    }));
  }

  $("tap-custom").addEventListener("click", () => call("/api/mock/tap", { uid: $("tap-uid").value }));
  $("remove").addEventListener("click", () => call("/api/mock/remove"));
  $("use-last").addEventListener("click", () => { $("reg-uid").value = $("last-seen").textContent; });

  $("register").addEventListener("click", async () => {
    const balance = $("reg-balance").value.trim() === "" ? 0 : toCents($("reg-balance").value);
    if (!(balance >= 0)) return status("Balance must be a number, 0 or more.", false);
    const name = $("reg-name").value.trim();
    if (!name) return status("Enter a name.", false);
    const result = await call("/api/admin/cards", {
      uid: $("reg-uid").value, name, balance_cents: balance,
    });
    if (result.ok) {
      status(`Registered ${name}.`, true);
      $("reg-uid").value = $("reg-name").value = $("reg-balance").value = "";
    }
    refresh();
  });

  // A state push with an event (tap, pour paid, ...) may have changed balances
  // or the last seen card, so reload the tables. Pushes without an event are
  // mostly pour progress ticks and are skipped.
  Backend.onState((state, event) => { if (event) refresh(); });
  refresh();
  // The reader can fail or recover without any card event, so also poll.
  setInterval(refresh, 5000);
})();
