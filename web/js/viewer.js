// One shared 3Dmol viewer per page (browsers cap WebGL contexts). Falls back to a notice when WebGL is missing.

export function webglAvailable() {
  try {
    const c = document.createElement("canvas");
    return !!(c.getContext("webgl2") || c.getContext("webgl") || c.getContext("experimental-webgl"));
  } catch (e) { return false; }
}

export class SharedViewer {
  constructor(container) {
    this.container = container;
    this.ok = webglAvailable() && typeof window.$3Dmol !== "undefined";
    this.v = null;
    this.marks = [];
    if (!this.ok) {
      container.replaceChildren();
      const n = document.createElement("div");
      n.className = "gl-notice";
      n.setAttribute("role", "status");
      n.dataset.testid = "webgl-notice";
      n.textContent = "3D view unavailable: WebGL is not supported or is disabled in this browser. The 2D structure is still shown.";
      container.append(n);
      container.dataset.webgl = "off";
      return;
    }
    container.dataset.webgl = "on";
    this.v = window.$3Dmol.createViewer(container, { backgroundColor: "#1b2026", antialias: true });
    for (const c of container.querySelectorAll("canvas[id]")) c.removeAttribute("id");  // 3Dmol names every canvas "undefined": duplicate ids with two viewers
  }
  _done() { this.v.zoomTo(); this.v.render(); this.container.dataset.shown = "1"; }
  showMolblock(molblock, highlight = []) {
    if (!this.ok) return;
    const v = this.v;
    v.removeAllModels(); v.removeAllShapes(); v.removeAllLabels();
    v.addModel(molblock, "sdf");
    this.highlight = highlight;
    this.mode = this.mode || "stick";
    this._mol();
    this._done();
  }
  setMode(mode) {
    if (!this.ok) return;
    this.mode = mode;
    if (!this.v.getModel()) return;
    this._mol();
    this.v.render();
  }
  _mol() {
    const v = this.v, hl = this.highlight || [], ball = this.mode === "ball";
    v.removeAllSurfaces();
    v.setStyle({}, { stick: { radius: ball ? 0.12 : 0.16, colorscheme: "Jmol" }, sphere: { scale: ball ? 0.32 : 0.22, colorscheme: "Jmol" } });
    if (hl.length) v.setStyle({ index: hl }, { stick: { radius: 0.2, color: "#6aa5e6" }, sphere: { scale: 0.3, color: "#6aa5e6" } });
    if (this.mode === "surface") v.addSurface(window.$3Dmol.SurfaceType.VDW, { opacity: 0.55, color: "#6aa5e6" }, {});
  }
  // Prepared receptor (PDB text), optional ligand (SDF text), search box and site residues ({chain, resi}).
  showDocking({ pdb, sdf = null, box = null, siteResidues = [] }) {
    if (!this.ok) return;
    const v = this.v;
    v.removeAllModels(); v.removeAllShapes();
    this.marks = [];
    v.addModel(pdb, "pdb");
    v.setStyle({ model: 0 }, { cartoon: { color: "#98a3ae", opacity: 0.8 } });
    for (const r of siteResidues) v.setStyle({ model: 0, chain: r.chain, resi: r.resi }, { stick: { radius: 0.18, color: "#d6b658" } });
    if (sdf) { v.addModel(sdf, "sdf"); v.setStyle({ model: 1 }, { stick: { radius: 0.2, colorscheme: "greenCarbon" } }); }
    if (box) {
      const [cx, cy, cz] = box.center, [w, h, d] = box.size;
      v.addBox({ center: { x: cx, y: cy, z: cz }, dimensions: { w, h, d }, color: "#6aa5e6", wireframe: true, alpha: 1 });
    }
    v.zoomTo(); v.render();
    this.container.dataset.shown = "1";
  }
  // Residues drawn as colored sticks over the cartoon and kept through later focus calls: [{ chain, resi, color }].
  markResidues(marks) {
    if (!this.ok) return;
    this.marks = marks;
    this._style();
    this.v.render();
  }
  _style() {
    const cartoon = { color: "#98a3ae", opacity: 0.8 };
    this.v.setStyle({ model: 0 }, { cartoon });
    this.v.setStyle({ model: 0, hetflag: true, not: { resn: ["HOH", "WAT"] } }, { stick: { radius: 0.18, colorscheme: "greenCarbon" } });
    for (const m of this.marks) this.v.setStyle({ model: 0, chain: m.chain, resi: m.resi }, { cartoon, stick: { radius: 0.14, color: m.color } });
  }
  // Residues of one chain drawn as sticks and centered; the whole chain when none of them has atoms (missing residues).
  focusResidues(chain, resis) {
    if (!this.ok) return;
    const v = this.v, sel = { model: 0, chain, resi: resis };
    this._style();
    v.setStyle(sel, { cartoon: { color: "#98a3ae", opacity: 0.8 }, stick: { radius: 0.24, color: "#ffffff" } });
    v.zoomTo(v.selectedAtoms(sel).length ? sel : { model: 0, chain });
    v.render();
  }
}
