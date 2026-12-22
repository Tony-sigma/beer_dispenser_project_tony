// A drawn beer glass (inline SVG) that can be tinted and filled to any level.
//
//   const glass = Glass.create({ color: "#F2A900", foam: "#FFF6DC", level: 1 });
//   parent.append(glass.el);
//   glass.setLevel(0.5);          // 0 = empty, 1 = full; animates smoothly

const Glass = (() => {
  const NS = "http://www.w3.org/2000/svg";
  // Inside of the glass, in the 200x260 viewBox.
  const INNER = "M43 28 H157 L139.5 231 Q139 237 133 237 H67 Q61 237 60.5 231 Z";
  const OUTER = "M34 20 H166 L146 237 Q145 247 135 247 H65 Q55 247 54 237 Z";
  const FULL_Y = 60;    // top of the foam when full
  const EMPTY_Y = 270;  // liquid pushed completely below the glass
  let nextId = 0;

  function node(tag, attrs, parent) {
    const el = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attrs || {})) el.setAttribute(key, value);
    if (parent) parent.append(el);
    return el;
  }

  function create({ color, foam, level = 1 }) {
    const id = `glass-clip-${nextId++}`;
    const svg = node("svg", { viewBox: "0 0 200 260", class: "glass", "aria-hidden": "true" });

    const defs = node("defs", {}, svg);
    node("path", { d: INNER }, node("clipPath", { id }, defs));
    // Lighter towards the top, darker at the bottom, whatever the beer colour.
    const shade = node("linearGradient", {
      id: `${id}-shade`, gradientUnits: "userSpaceOnUse", x1: 0, y1: 20, x2: 0, y2: 230,
    }, defs);
    node("stop", { offset: 0, "stop-color": "#fff", "stop-opacity": 0.2 }, shade);
    node("stop", { offset: 0.45, "stop-color": "#fff", "stop-opacity": 0 }, shade);
    node("stop", { offset: 1, "stop-color": "#000", "stop-opacity": 0.16 }, shade);

    // Soft shadow on the table.
    node("ellipse", { cx: 100, cy: 249, rx: 58, ry: 7, fill: "rgba(40, 25, 10, 0.13)" }, svg);
    // The glass itself.
    node("path", { d: OUTER, fill: "rgba(255, 255, 255, 0.55)" }, svg);

    // Liquid: one group that slides up as the glass fills.
    const clipped = node("g", { "clip-path": `url(#${id})` }, svg);
    const liquid = node("g", { class: "glass-liquid" }, clipped);
    node("rect", { x: 30, y: 20, width: 140, height: 240, fill: color }, liquid);
    node("rect", { x: 30, y: 20, width: 140, height: 240, fill: `url(#${id}-shade)` }, liquid);
    for (const [cx, cy, r] of [[78, 150, 3], [118, 118, 2.2], [96, 84, 2.6], [128, 176, 2], [70, 100, 1.8]]) {
      node("circle", { cx, cy, r, fill: "rgba(255, 255, 255, 0.35)" }, liquid);
    }
    // Foam head with a bumpy top edge.
    node("path", {
      d: "M30 24 V6 Q42 -6 54 3 Q66 -8 80 2 Q94 -9 108 2 Q122 -8 136 3 Q150 -6 170 6 V24 Z",
      fill: foam,
    }, liquid);
    node("rect", { x: 30, y: 18, width: 140, height: 5, fill: "rgba(0, 0, 0, 0.06)" }, liquid);

    // Glass outline and highlights, drawn over the liquid.
    node("path", {
      d: OUTER, fill: "none", stroke: "rgba(60, 45, 30, 0.45)", "stroke-width": 4, "stroke-linejoin": "round",
    }, svg);
    node("path", {
      d: "M54 42 L66 214", stroke: "rgba(255, 255, 255, 0.5)", "stroke-width": 7, "stroke-linecap": "round",
    }, svg);
    node("path", {
      d: "M150 44 L141 150", stroke: "rgba(255, 255, 255, 0.22)", "stroke-width": 4, "stroke-linecap": "round",
    }, svg);

    function setLevel(value) {
      const clamped = Math.max(0, Math.min(1, value));
      const y = EMPTY_Y - clamped * (EMPTY_Y - FULL_Y);
      liquid.style.transform = `translateY(${y - 20}px)`;
    }
    setLevel(level);
    return { el: svg, setLevel };
  }

  return { create };
})();
