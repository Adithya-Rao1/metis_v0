// Display names and one-line descriptions for the published ADMET endpoints; every number on a card comes from GET /models.
// An endpoint with no entry falls back to its code, so a newly published model still appears.
const INFO = {
  logd: ["LogD (lipophilicity)", "Octanol-water distribution coefficient at pH 7.4"],
  ksol: ["Kinetic solubility", "Kinetic solubility in aqueous buffer"],
  mppb: ["Mouse plasma protein binding", "Fraction bound to mouse plasma protein"],
  cyp1a2: ["CYP1A2 inhibition", "Inhibition probability"],
  cyp2c9: ["CYP2C9 inhibition", "Inhibition probability"],
  cyp2d6: ["CYP2D6 inhibition", "Inhibition probability"],
  cyp3a4: ["CYP3A4 inhibition", "Inhibition probability"],
  caco2_papp: ["Caco-2 permeability", "Apparent permeability across Caco-2 monolayer"],
  caco2_efflux: ["Caco-2 efflux ratio", "Basolateral-to-apical over apical-to-basolateral permeability"],
  caco2: ["Caco-2 permeability", "Permeability across Caco-2 monolayer"],
  pampa: ["PAMPA permeability", "Passive permeability across artificial membrane"],
  hlm_clint: ["Human liver microsome clearance", "Intrinsic clearance in human liver microsomes"],
  mlm_clint: ["Mouse liver microsome clearance", "Intrinsic clearance in mouse liver microsomes"],
  clearance_microsome: ["Microsomal clearance", "Intrinsic clearance in liver microsomes"],
  clearance_hepatocyte: ["Hepatocyte clearance", "Intrinsic clearance in hepatocytes"],
  half_life: ["Half-life", "Time for plasma concentration to halve"],
  herg: ["hERG inhibition", "Channel block probability"],
  herg_karim: ["hERG inhibition", "Channel block probability"],
  ames: ["Ames mutagenicity", "Mutagenicity probability"],
  dili: ["Drug-induced liver injury", "Liver injury probability"],
  ld50: ["Acute toxicity (LD50)", "Dose lethal to half of treated animals"],
  solubility: ["Aqueous solubility", "Equilibrium solubility in water"],
  kinetic_solubility: ["Kinetic solubility", "Kinetic solubility in aqueous buffer"],
};

export function describeEndpoint(m) {
  const key = String(m.endpoint).replace(/_oadmet$/, "");
  const hit = INFO[key];
  if (hit) return { title: hit[0], blurb: hit[1] };
  return { title: m.endpoint, blurb: m.kind === "classification" ? "Calibrated probability" : "Numeric value with interval" };
}
