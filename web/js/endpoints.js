// Plain-language names for the published ADMET endpoints. Only wording lives here; every number on a card comes from GET /models.
// An endpoint with no entry falls back to its code and a generic line, so a newly published model still appears.
const INFO = {
  logd: ["LogD (lipophilicity)", "Octanol-water distribution coefficient at pH 7.4.", "Judging permeability, promiscuity and clearance risk."],
  ksol: ["Kinetic solubility", "How much compound stays dissolved when a DMSO stock is diluted into aqueous buffer.", "Flagging compounds that may crash out in assays or limit absorption."],
  mppb: ["Mouse plasma protein binding", "Extent to which a compound binds mouse plasma proteins.", "Estimating free drug available in mouse efficacy and PK studies."],
  cyp1a2: ["CYP1A2 inhibition", "Chance that a compound inhibits CYP1A2.", "Screening for drug-drug interaction risk."],
  cyp2c9: ["CYP2C9 inhibition", "Chance that a compound inhibits CYP2C9.", "Screening for drug-drug interaction risk."],
  cyp2d6: ["CYP2D6 inhibition", "Chance that a compound inhibits CYP2D6.", "Screening for drug-drug interaction risk."],
  cyp3a4: ["CYP3A4 inhibition", "Chance that a compound inhibits CYP3A4, the main drug-metabolising enzyme.", "Screening for drug-drug interaction risk."],
  caco2_papp: ["Caco-2 permeability", "Apparent permeability across a Caco-2 cell monolayer.", "Estimating intestinal absorption."],
  caco2_efflux: ["Caco-2 efflux ratio", "Basolateral-to-apical over apical-to-basolateral permeability.", "Spotting P-gp and other efflux substrates."],
  caco2: ["Caco-2 permeability", "Permeability across a Caco-2 cell monolayer.", "Estimating intestinal absorption."],
  pampa: ["PAMPA permeability", "Passive permeability across an artificial membrane.", "Ranking compounds by passive absorption."],
  hlm_clint: ["Human liver microsome clearance", "Intrinsic clearance in human liver microsomes.", "Judging metabolic stability."],
  mlm_clint: ["Mouse liver microsome clearance", "Intrinsic clearance in mouse liver microsomes.", "Judging metabolic stability before mouse studies."],
  clearance_microsome: ["Microsomal clearance", "Intrinsic clearance in liver microsomes.", "Judging metabolic stability."],
  clearance_hepatocyte: ["Hepatocyte clearance", "Intrinsic clearance in hepatocytes.", "Judging metabolic stability."],
  half_life: ["Half-life", "Time for the plasma concentration to halve.", "Estimating dosing frequency."],
  herg: ["hERG inhibition", "Chance that a compound blocks the hERG potassium channel.", "Screening for cardiac (QT) liability."],
  herg_karim: ["hERG inhibition", "Chance that a compound blocks the hERG potassium channel.", "Screening for cardiac (QT) liability."],
  ames: ["Ames mutagenicity", "Chance that a compound is mutagenic in the Ames test.", "Screening for genotoxicity."],
  dili: ["Drug-induced liver injury", "Chance that a compound causes liver injury.", "Screening for hepatotoxicity."],
  ld50: ["Acute toxicity (LD50)", "Dose that is lethal to half of treated animals.", "Screening for acute toxicity."],
  solubility: ["Aqueous solubility", "Equilibrium solubility in water.", "Flagging compounds with low solubility."],
  kinetic_solubility: ["Kinetic solubility", "Solubility after dilution from a DMSO stock into buffer.", "Flagging compounds that may crash out in assays."],
};

export function describeEndpoint(m) {
  const key = String(m.endpoint).replace(/_oadmet$/, "");
  const hit = INFO[key];
  if (hit) return { title: hit[0], blurb: hit[1], use: hit[2] };
  return { title: m.endpoint, blurb: m.kind === "classification" ? "Predicts a calibrated probability." : "Predicts a numeric value with an interval.", use: "" };
}
