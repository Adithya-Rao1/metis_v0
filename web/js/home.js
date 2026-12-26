const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const ROWS = [["CC-401", .65, [40, 25, 35], 2.1, 1.0, 3.1], ["BU226", .64, [38, 30, 32], 1.5, 0.1, 3.0], ["LY2828360", .62, [36, 32, 32], 1.9, 0.8, 3.0], ["benurestat", .62, [35, 33, 32], 2.3, 1.2, 3.4], ["AZ191", .62, [36, 31, 33], 2.2, 1.2, 3.3]];
const COLS = ["var(--accent)", "var(--violet)", "var(--teal)"];

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

const body = document.getElementById("rows");
ROWS.forEach((r, i) => {
  const tr = el("tr");
  tr.append(el("td", "", i + 1), el("td", "mono", r[0]));
  const seg = el("div", "seg");
  r[2].forEach((w, k) => { const s = document.createElement("i"); s.style.width = `${w * .7}px`; s.style.background = COLS[k]; seg.append(s); });
  const tdSeg = el("td"); tdSeg.append(seg);
  const rail = el("div", "rail"), iv = el("div", "iv"), pt = el("div", "pt");
  iv.style.left = `${r[4] / 4 * 100}%`; iv.style.width = `${(r[5] - r[4]) / 4 * 100}%`; iv.style.animationDelay = `${i * 0.1}s`;
  pt.style.left = `${r[3] / 4 * 100}%`;
  rail.append(iv, pt);
  const tdRail = el("td"); tdRail.append(rail);
  tr.append(tdSeg, el("td", "mono", r[1].toFixed(2)), el("td", "mono", `${r[3].toFixed(1)} [${r[4].toFixed(1)}, ${r[5].toFixed(1)}]`), tdRail);
  body.append(tr);
});

if (!reduce && "IntersectionObserver" in window) {
  document.documentElement.setAttribute("data-anim", "");
  const io = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }), { threshold: .12 });
  document.querySelectorAll(".rv").forEach(e => io.observe(e));
} else { document.querySelectorAll(".rv").forEach(e => e.classList.add("in")); }

(function () {
  const img = document.getElementById("spin");
  if (reduce) return;
  const N = 96, frames = [];
  for (let i = 0; i < N; i++) { const f = new Image(); f.src = "assets/hero/" + String(i).padStart(3, "0") + ".jpg"; frames.push(f); }
  let k = 0, last = 0, vis = true;
  new IntersectionObserver(es => { vis = es[0].isIntersecting; }).observe(img);
  function tick(t) {
    requestAnimationFrame(tick);
    if (!vis || t - last < 100) return;
    const nx = (k + 1) % N;
    if (!frames[nx].complete) return;
    last = t; k = nx; img.src = frames[k].src;
  }
  requestAnimationFrame(tick);
})();
