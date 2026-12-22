// The one place that turns cents into text: formatMoney(50000, "$") -> "$500.00".
// Used by the kiosk, the test bench and the browser preview.

function formatMoney(cents, symbol) {
  const [whole, decimals] = (Math.abs(cents) / 100).toFixed(2).split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${cents < 0 ? "-" : ""}${symbol}${grouped}.${decimals}`;
}
