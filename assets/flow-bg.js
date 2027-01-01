// The moving background: a slow height field drawn as ASCII contour lines on one fixed canvas behind every page.
// A character goes down only where the field crosses from one band to the next, so what you see is the
// contour map, not the field itself. Ink comes from the page's own --ink, so it follows the light/dark toggle.
// External file on purpose: the live CSP is script-src 'self', so an inline script would never run.
(() => {
  const RAMP = ' .:+*#%';         // one glyph per band; denser glyphs mark higher ground
  const BANDS = 6;
  const FONT_PX = 11, ROW_PX = 14; // the cell: 11px mono, 14px line
  const FRAME_MS = 80;             // ~12 redraws a second: it drifts, it doesn't flicker
  const SPEED = 1;                 // field time per second

  const canvas = document.createElement('canvas');
  canvas.className = 'flow-bg';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.prepend(canvas);
  const ctx = canvas.getContext('2d');
  if (!ctx) return;

  // Integer hash -> [0,1). Seeded so the map is the same on every page load.
  const SEED = 0x2c1b3c6d;
  const hash = (x, y, s) => {
    let h = Math.imul(x, 0x27d4eb2d) ^ Math.imul(y, 0x165667b1) ^ s;
    h = Math.imul(h ^ (h >>> 15), 0x85ebca6b);
    h = Math.imul(h ^ (h >>> 13), 0xc2b2ae35);
    return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
  };
  // Smooth value noise.
  const noise = (x, y, s) => {
    const xi = Math.floor(x), yi = Math.floor(y), fx = x - xi, fy = y - yi;
    const u = fx * fx * (3 - 2 * fx), v = fy * fy * (3 - 2 * fy);
    const a = hash(xi, yi, s), b = hash(xi + 1, yi, s), c = hash(xi, yi + 1, s), d = hash(xi + 1, yi + 1, s);
    return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v;
  };
  // Two octaves drifting in different directions, so the lines bend and merge instead of sliding as one sheet.
  const field = (cx, cy, t) =>
    0.78 * noise(cx / 44 + 0.02 * t, cy / 22 + 0.008 * t, SEED) +
    0.22 * noise(cx / 15 - 0.034 * t, cy / 7.5 + 0.019 * t, SEED ^ 0x5bd1e995);

  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  const dark = window.matchMedia('(prefers-color-scheme: dark)');
  let cols = 0, rows = 0, cellW = 7, grid = new Float32Array(0);
  let t = 0, last = 0, raf = 0, resizeTimer = 0;
  let ink = '#000', faint = 0.14, strong = 0.26;

  const readInk = () => {
    const css = getComputedStyle(document.documentElement);
    ink = css.getPropertyValue('--ink').trim() || '#000';
    const isDark = document.documentElement.dataset.theme === 'dark' ||
      (!document.documentElement.dataset.theme && dark.matches);
    // Dark paper needs less ink to read at the same weight.
    [faint, strong] = isDark ? [0.1, 0.2] : [0.13, 0.25];
  };

  const draw = () => {
    const w = cols + 1;
    for (let r = 0; r <= rows; r++) for (let c = 0; c <= cols; c++) grid[r * w + c] = field(c, r, t);
    const dpr = canvas.width / canvas.clientWidth || 1;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, canvas.clientWidth, canvas.clientHeight);
    ctx.font = `${FONT_PX}px ${getComputedStyle(canvas).fontFamily}`;
    ctx.textBaseline = 'top';
    ctx.fillStyle = ink;
    for (let pass = 0; pass < 2; pass++) {
      ctx.globalAlpha = pass ? strong : faint;
      for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) {
        const i = r * w + c;
        const band = Math.min(BANDS - 1, Math.floor(grid[i] * BANDS));
        const edge = band !== Math.min(BANDS - 1, Math.floor(grid[i + 1] * BANDS)) ||
                     band !== Math.min(BANDS - 1, Math.floor(grid[i + w] * BANDS));
        // Upper bands in the strong ink, lower in the faint, so the map has relief.
        if (edge && (band >= BANDS / 2) === (pass === 1)) ctx.fillText(RAMP[band + 1], c * cellW, r * ROW_PX);
      }
    }
    ctx.globalAlpha = 1;
  };

  const tick = (now) => {
    raf = 0;
    if (document.hidden || reduce.matches) return;
    raf = requestAnimationFrame(tick);
    if (now - last < FRAME_MS) return;
    const dt = last ? Math.min(250, now - last) : FRAME_MS;
    last = now;
    t += (dt / 1000) * SPEED;
    draw();
  };

  const start = () => {
    if (reduce.matches) { draw(); return; } // one still frame, no motion
    if (!raf && !document.hidden) { last = 0; raf = requestAnimationFrame(tick); }
  };

  const resize = () => {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    ctx.font = `${FONT_PX}px ${getComputedStyle(canvas).fontFamily}`;
    cellW = Math.max(5, Math.round(ctx.measureText('0').width));
    cols = Math.ceil(w / cellW) + 1;
    rows = Math.ceil(h / ROW_PX) + 1;
    grid = new Float32Array((cols + 1) * (rows + 1));
    draw();
    start();
  };

  readInk();
  resize();
  window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(resize, 120); });
  document.addEventListener('visibilitychange', start);
  reduce.addEventListener('change', start);
  // The theme toggle flips data-theme on <html>; the system setting flips the media query. Re-ink on either.
  const reink = () => { readInk(); draw(); };
  dark.addEventListener('change', reink);
  new MutationObserver(reink).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  // Geist Mono swaps in after first paint; re-measure the cell once it has.
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(resize);
})();
