#!/usr/bin/env node
/**
 * Build CausalWiHAR_Figures.pptx in AUTHENTIC IEEE Transactions paper style (v2):
 *   - Pure white canvas (#FFFFFF), Times New Roman, zero drop shadows, zero pill badges
 *   - Slide 1 (Fig. 1): 100% native editable vector diagram — System Model & Setup
 *   - Slide 2 (Fig. 2): 100% native editable vector diagram — 3-Block Architecture
 *   - Slides 3–6 (Fig. 3–6): Centered 300-DPI IEEE matplotlib charts + classic captions
 */

const fs = require("fs");
const path = require("path");
const pptxgen = require("pptxgenjs");
const { applyTheme } = require("/home/chien0605/.gemini/config/skills/pptx/scripts/apply_theme.js");

const OUT_DIR = __dirname;
const OUT_PPTX = path.join(OUT_DIR, "CausalWiHAR_Figures.pptx");

// Authentic IEEE Transactions palette (hex WITHOUT '#')
const C = {
  black: "000000",
  textSub: "333333",
  white: "FFFFFF",
  blue: "1F4E79",
  bluePale: "EBF2F8",
  green: "2B6E5C",
  greenPale: "E9F4F0",
  red: "B83A2D",
  redPale: "FBECEB",
  grayBg: "F7F9FC",
  grayRow: "F2F2F2",
  grayBorder: "7F7F7F",
  grayLight: "D9D9D9",
};

const THEME = {
  name: "IEEE Transactions Style",
  headFontFace: "Times New Roman",
  bodyFontFace: "Times New Roman",
  colors: {
    dk1: C.black,
    lt1: C.white,
    dk2: C.blue,
    lt2: C.grayBg,
    accent1: C.blue,
    accent2: C.green,
    accent3: C.red,
    accent4: C.grayBorder,
    accent5: "D9822B",
    accent6: C.red,
    hlink: C.blue,
    folHlink: C.green,
  },
};

function readPngSize(filePath) {
  const buf = fs.readFileSync(filePath);
  return { w: buf.readUInt32BE(16), h: buf.readUInt32BE(20) };
}

function fitInBox(imgW, imgH, boxX, boxY, boxW, boxH) {
  const ratio = imgW / imgH;
  const boxRatio = boxW / boxH;
  let w, h;
  if (ratio > boxRatio) {
    w = boxW;
    h = boxW / ratio;
  } else {
    h = boxH;
    w = boxH * ratio;
  }
  return { x: boxX + (boxW - w) / 2, y: boxY + (boxH - h) / 2, w, h };
}

function addBox(slide, pres, x, y, w, h, fill, borderColor, borderPt = 0.85, dashType = "solid", name = "box") {
  const line = { color: borderColor, width: borderPt };
  if (dashType !== "solid") line.dashType = dashType;
  slide.addShape(pres.shapes.RECTANGLE, {
    x, y, w, h,
    fill: { color: fill },
    line,
    objectName: name,
  });
}

function addLineArrow(slide, pres, x1, y1, x2, y2, color, width = 1.0, dashType = "solid", beginArrow = false, endArrow = true) {
  const x = Math.min(x1, x2);
  const y = Math.min(y1, y2);
  const w = Math.abs(x2 - x1);
  const h = Math.abs(y2 - y1);
  const line = { color, width };
  if (dashType !== "solid") line.dashType = dashType;
  if (beginArrow) line.beginArrowType = "triangle";
  if (endArrow) line.endArrowType = "triangle";
  slide.addShape(pres.shapes.LINE, {
    x, y, w, h,
    flipH: x2 < x1,
    flipV: y2 < y1,
    line,
  });
}

function addCaption(slide, captionText) {
  slide.addText(captionText, {
    x: 0.70, y: 6.72, w: 11.93, h: 0.50,
    fontSize: 10.5,
    color: C.black,
    align: "center",
    valign: "top",
    margin: 0,
    isTextBox: true,
  });
}

function addSmallText(slide, text, x, y, w, h, opts = {}) {
  slide.addText(text, {
    x, y, w, h,
    fontSize: opts.fontSize || 9.5,
    bold: opts.bold || false,
    italic: opts.italic || false,
    color: opts.color || C.black,
    align: opts.align || "center",
    valign: opts.valign || "middle",
    margin: opts.margin !== undefined ? opts.margin : 0,
    isTextBox: true,
  });
}

// ---------------------------------------------------------------------------
// Slide 1 (Fig. 1): System Model & Experimental Setup (IEEE Transactions Style)
// ---------------------------------------------------------------------------
function buildSlide1(pres) {
  const s = pres.addSlide({ masterName: "IEEE_WHITE", sectionTitle: "System and Architecture" });

  // LEFT GROUP: (a) Room-A — Primary Environment
  addBox(s, pres, 0.70, 0.56, 7.35, 5.48, C.grayBg, C.black, 0.9, "dash", "RoomA_Boundary");
  addSmallText(s, "Wall Boundary  (Same Room & Mattress Setup)", 0.88, 0.66, 3.8, 0.24,
    { fontSize: 9.0, italic: true, color: C.textSub, align: "left" });

  // Subtle translucent 1st Fresnel zone ellipse centered on LOS axis (y = 2.48)
  s.addShape(pres.shapes.OVAL, {
    x: 2.02, y: 1.78, w: 4.70, h: 1.40,
    fill: { color: C.bluePale, transparency: 45 },
    line: { color: C.blue, width: 0.9, dashType: "dash" },
    objectName: "Fresnel_Zone",
  });
  addSmallText(s, "1st Fresnel Zone (On-LOS Sensing Region)", 2.75, 1.50, 3.25, 0.24,
    { fontSize: 9.5, italic: true, color: C.blue });

  // Direct LOS axis (TX <-> RX = 4.0 m)
  addLineArrow(s, pres, 2.06, 2.48, 6.68, 2.48, C.black, 1.35, "dash", true, true);

  // TX node: ESP32-C3 (sharp IEEE rectangle, thin black outline)
  addBox(s, pres, 0.96, 2.06, 1.10, 0.84, C.bluePale, C.black, 1.0, "solid", "TX_Node");
  s.addText([
    { text: "ESP32-C3", options: { bold: true, fontSize: 10.5, color: C.black, breakLine: true } },
    { text: "TX Node", options: { fontSize: 9.5, color: C.textSub, breakLine: true } },
    { text: "(2.4 GHz)", options: { fontSize: 8.8, italic: true, color: C.textSub } },
  ], { x: 0.96, y: 2.08, w: 1.10, h: 0.80, align: "center", valign: "middle", margin: 0, isTextBox: true });

  // RX node: ESP32-S3
  addBox(s, pres, 6.68, 2.06, 1.10, 0.84, C.bluePale, C.black, 1.0, "solid", "RX_Node");
  s.addText([
    { text: "ESP32-S3", options: { bold: true, fontSize: 10.5, color: C.black, breakLine: true } },
    { text: "RX (N16R8)", options: { fontSize: 9.2, color: C.textSub, breakLine: true } },
    { text: "(100 Hz CSI)", options: { fontSize: 8.6, italic: true, color: C.textSub } },
  ], { x: 6.68, y: 2.08, w: 1.10, h: 0.80, align: "center", valign: "middle", margin: 0, isTextBox: true });

  // Loc-A1 Mattress (On-LOS)
  addBox(s, pres, 3.06, 1.98, 2.62, 1.00, C.greenPale, C.green, 1.25, "solid", "LocA1_Mattress");
  // Pillow rectangle
  addBox(s, pres, 3.18, 2.18, 0.28, 0.60, C.white, C.green, 0.8, "solid", "Pillow_A1");
  s.addText([
    { text: "Loc-A1 (On-LOS)", options: { bold: true, fontSize: 10.8, color: C.black, breakLine: true } },
    { text: "9 sessions · On mattress", options: { fontSize: 9.2, color: C.green, breakLine: true } },
    { text: "Body intersects TX–RX axis", options: { fontSize: 8.8, italic: true, color: C.textSub } },
  ], { x: 3.50, y: 2.00, w: 2.10, h: 0.96, align: "center", valign: "middle", margin: 0, isTextBox: true });

  // TX-RX distance line label (white mask over Fresnel edge)
  addBox(s, pres, 3.55, 3.06, 1.64, 0.25, C.white, C.grayBorder, 0.5, "solid", "Dist_4m");
  addSmallText(s, "TX–RX Distance: 4.0 m", 3.55, 3.06, 1.64, 0.25, { fontSize: 9.2, color: C.black });

  // Vertical offset arrow = 1.0 m
  addLineArrow(s, pres, 4.37, 3.35, 4.37, 4.02, C.black, 1.1, "solid", true, true);
  addSmallText(s, "Offset = 1.0 m", 4.48, 3.55, 1.25, 0.26, { fontSize: 9.5, italic: true, color: C.black, align: "left" });

  // Multipath dashed bounce rays (TX -> Loc-A2 -> RX)
  addLineArrow(s, pres, 1.72, 2.90, 3.06, 4.52, C.red, 1.1, "dash", false, true);
  addLineArrow(s, pres, 5.68, 4.52, 7.02, 2.90, C.red, 1.1, "dash", false, true);
  addSmallText(s, "Multipath\nreflection", 1.56, 3.68, 1.12, 0.42, { fontSize: 8.8, italic: true, color: C.red });
  addSmallText(s, "Multipath\nreflection", 6.08, 3.68, 1.12, 0.42, { fontSize: 8.8, italic: true, color: C.red });

  // Loc-A2 Mattress (Off-LOS, 1 m)
  addBox(s, pres, 3.06, 4.02, 2.62, 1.00, C.redPale, C.red, 1.25, "dash", "LocA2_Mattress");
  addBox(s, pres, 3.18, 4.22, 0.28, 0.60, C.white, C.red, 0.8, "solid", "Pillow_A2");
  s.addText([
    { text: "Loc-A2 (Off-LOS, 1 m)", options: { bold: true, fontSize: 10.6, color: C.black, breakLine: true } },
    { text: "9 sessions · On mattress", options: { fontSize: 9.2, color: C.red, breakLine: true } },
    { text: "Clear LOS · Randomized script", options: { fontSize: 8.8, italic: true, color: C.textSub } },
  ], { x: 3.50, y: 4.04, w: 2.10, h: 0.96, align: "center", valign: "middle", margin: 0, isTextBox: true });

  // Test-A holdout strip inside Room-A
  addBox(s, pres, 0.96, 5.26, 6.82, 0.56, C.white, C.black, 0.75, "solid", "TestA_Strip");
  s.addText([
    { text: "Test-A (Holdout): ", options: { bold: true, fontSize: 9.6, color: C.black } },
    { text: "5 independent sessions collected later at Room-A (4.0 m) — strictly read-only, scored once after model freeze without hyperparameter tuning.", options: { fontSize: 9.4, color: C.textSub } },
  ], { x: 1.12, y: 5.28, w: 6.50, h: 0.52, align: "left", valign: "middle", margin: 0, isTextBox: true });

  // Subfigure label (a) BELOW box
  addSmallText(s, "(a) Room-A: Primary Evaluation Environment (18 Train + 5 Holdout)", 0.70, 6.14, 7.35, 0.28,
    { fontSize: 10.2, bold: false, color: C.black });

  // RIGHT TOP GROUP: (b) Room-B Cross-Room
  addBox(s, pres, 8.38, 0.56, 4.25, 2.48, C.grayBg, C.black, 0.9, "dash", "RoomB_Boundary");
  addBox(s, pres, 8.58, 0.74, 1.00, 0.34, C.grayRow, C.grayBorder, 0.7, "solid", "RB_Wardrobe");
  addSmallText(s, "Wardrobe", 8.58, 0.74, 1.00, 0.34, { fontSize: 8.2, color: C.textSub });
  addBox(s, pres, 11.42, 0.74, 1.00, 0.38, C.grayRow, C.grayBorder, 0.7, "solid", "RB_Desk");
  addSmallText(s, "Desk / Bed", 11.42, 0.74, 1.00, 0.38, { fontSize: 8.2, color: C.textSub });

  addBox(s, pres, 8.62, 1.44, 0.84, 0.56, C.bluePale, C.black, 0.9, "solid", "RB_TX");
  addSmallText(s, "TX (C3)", 8.62, 1.44, 0.84, 0.56, { fontSize: 9.0, bold: true });
  addLineArrow(s, pres, 9.48, 1.72, 11.54, 1.72, C.red, 1.15, "dash", true, true);
  addSmallText(s, "4.0 m", 10.16, 1.44, 0.70, 0.22, { fontSize: 8.8, color: C.red, bold: true });
  addSmallText(s, "Dense WALK & action zone", 9.52, 1.80, 1.98, 0.26, { fontSize: 8.2, italic: true, color: C.textSub });
  addBox(s, pres, 11.56, 1.44, 0.84, 0.56, C.bluePale, C.black, 0.9, "solid", "RB_RX");
  addSmallText(s, "RX (S3)", 11.56, 1.44, 0.84, 0.56, { fontSize: 9.0, bold: true });

  addSmallText(s, "Shifts simultaneously: room geometry, subject, and interior layout.\nEvaluated strictly zero-shot (trained on Room-A only).",
    8.58, 2.26, 3.85, 0.58, { fontSize: 9.0, italic: true, color: C.textSub });

  addSmallText(s, "(b) Room-B: Cross-Room Zero-Shot (13 Sessions)", 8.38, 3.12, 4.25, 0.26,
    { fontSize: 10.0, color: C.black });

  // RIGHT BOTTOM GROUP: (c) Hardware & Protocol Parameters (IEEE Booktabs Table)
  const none = { type: "none" };
  const topRule = { type: "solid", color: C.black, pt: 1.2 };
  const midRule = { type: "solid", color: C.black, pt: 0.7 };
  const thinRule = { type: "solid", color: C.grayLight, pt: 0.5 };
  const botRule = { type: "solid", color: C.black, pt: 1.2 };

  const specRows = [
    [
      { text: "Parameter", options: { bold: true, fill: { color: C.grayRow }, border: [topRule, none, midRule, none], fontSize: 9.5 } },
      { text: "Setting", options: { bold: true, fill: { color: C.grayRow }, border: [topRule, none, midRule, none], fontSize: 9.5 } },
    ],
    [
      { text: "Carrier / BW", options: { fill: { color: C.white }, border: [none, none, thinRule, none], fontSize: 9.2 } },
      { text: "2.4 GHz, 20 MHz", options: { fill: { color: C.white }, border: [none, none, thinRule, none], fontSize: 9.2 } },
    ],
    [
      { text: "Subcarriers", options: { fill: { color: C.grayRow }, border: [none, none, thinRule, none], fontSize: 9.2 } },
      { text: "52 LLTF subcarriers", options: { fill: { color: C.grayRow }, border: [none, none, thinRule, none], fontSize: 9.2 } },
    ],
    [
      { text: "CSI Rate / Link", options: { fill: { color: C.white }, border: [none, none, thinRule, none], fontSize: 9.2 } },
      { text: "100 Hz, TX–RX = 4.0 m", options: { fill: { color: C.white }, border: [none, none, thinRule, none], fontSize: 9.2 } },
    ],
    [
      { text: "Edge Device", options: { fill: { color: C.grayRow }, border: [none, none, thinRule, none], fontSize: 9.2 } },
      { text: "ESP32-S3 N16R8 @ 240 MHz", options: { fill: { color: C.grayRow }, border: [none, none, thinRule, none], fontSize: 9.2 } },
    ],
    [
      { text: "Classes (K6)", options: { bold: true, fill: { color: C.white }, border: [none, none, botRule, none], fontSize: 9.0 } },
      { text: "FALL, LIE_DOWN, DOWN,\nWALK, EMPTY, KHAC", options: { fill: { color: C.white }, border: [none, none, botRule, none], fontSize: 8.8 } },
    ],
  ];
  s.addTable(specRows, {
    x: 8.38, y: 3.60, w: 4.25, h: 2.38,
    colW: [1.45, 2.80],
    rowH: [0.34, 0.35, 0.35, 0.35, 0.35, 0.56],
    valign: "middle",
    margin: [2, 6, 2, 6],
  });

  addSmallText(s, "(c) Hardware and Sensing Protocol Parameters", 8.38, 6.14, 4.25, 0.28,
    { fontSize: 10.0, color: C.black });

  addCaption(
    s,
    "Fig. 1.  System model and multi-environment experimental setup (2.4 GHz, 20 MHz, 52 LLTF subcarriers, 100 Hz, TX–RX 4.0 m) across Room-A (Loc-A1 On-LOS, Loc-A2 Off-LOS 1 m, and independent Test-A holdout) and Room-B (zero-shot cross-room evaluation)."
  );
}

// ---------------------------------------------------------------------------
// Slide 2 (Fig. 2): 3-Block CausalWiHAR Architecture (IEEE ToN/TMC Style)
// ---------------------------------------------------------------------------
function buildSlide2(pres) {
  const s = pres.addSlide({ masterName: "IEEE_WHITE", sectionTitle: "System and Architecture" });

  // Skip connection line over top from Block 1 to Block 3
  addLineArrow(s, pres, 4.38, 0.96, 4.38, 0.66, C.black, 1.0, "dash", false, false);
  addLineArrow(s, pres, 4.38, 0.66, 9.88, 0.66, C.black, 1.0, "dash", false, false);
  addLineArrow(s, pres, 9.88, 0.66, 9.88, 0.96, C.black, 1.0, "dash", false, true);
  addBox(s, pres, 5.20, 0.51, 3.85, 0.28, C.white, C.grayBorder, 0.55, "solid", "Skip_Label");
  addSmallText(s, "p10, log(p10), EMA(EMPTY/DOWN), kin4 / phys8  (40 ch)", 5.20, 0.51, 3.85, 0.28,
    { fontSize: 8.6, italic: true, color: C.black });

  // STAGE 0: Input & SI-CSI
  addBox(s, pres, 0.62, 0.96, 2.02, 4.02, C.grayBg, C.grayBorder, 0.9, "dash", "Stage0_Input");
  addSmallText(s, "INPUT & PREPROCESSING", 0.68, 1.08, 1.90, 0.26, { fontSize: 8.8, bold: true, color: C.black });

  addBox(s, pres, 0.80, 1.50, 1.66, 0.90, C.white, C.black, 0.8, "solid", "RawCSI");
  s.addText([
    { text: "Raw WiFi CSI", options: { bold: true, fontSize: 10.0, breakLine: true } },
    { text: "52 LLTF @ 100 Hz", options: { fontSize: 8.6, color: C.textSub, breakLine: true } },
    { text: "Win: 9 s, Hop: 0.5 s", options: { fontSize: 8.4, italic: true, color: C.textSub } },
  ], { x: 0.82, y: 1.52, w: 1.62, h: 0.86, align: "center", valign: "middle", margin: 0, isTextBox: true });

  addLineArrow(s, pres, 1.63, 2.40, 1.63, 2.76, C.black, 1.0);

  addBox(s, pres, 0.80, 2.78, 1.66, 1.50, C.white, C.black, 0.8, "solid", "SICSI");
  s.addText([
    { text: "SI-CSI Tensor", options: { bold: true, fontSize: 10.0, breakLine: true } },
    { text: "34 × 36 channels", options: { fontSize: 9.0, color: C.blue, bold: true, breakLine: true } },
    { text: "env, spec, Doppler +\n10 window-normalized\nscale-invariant channels", options: { fontSize: 8.2, color: C.textSub } },
  ], { x: 0.84, y: 2.84, w: 1.58, h: 1.38, align: "center", valign: "middle", margin: 0, isTextBox: true });

  addSmallText(s, "ESP32-S3: 0.76 ms/win", 0.72, 4.52, 1.82, 0.24, { fontSize: 8.6, italic: true, color: C.textSub });

  // Arrow Stage 0 -> Block 1
  addLineArrow(s, pres, 2.64, 3.00, 3.06, 3.00, C.black, 1.25);
  addSmallText(s, "34×36", 2.61, 2.72, 0.48, 0.22, { fontSize: 8.2, italic: true });

  // BLOCK 1: CD-CNN + Causal AdaBN
  addBox(s, pres, 3.06, 0.96, 2.64, 4.02, C.bluePale, C.blue, 1.0, "dash", "Block1_CDCNN");
  addSmallText(s, "BLOCK 1: CD-CNN + Causal AdaBN", 3.12, 1.08, 2.52, 0.26, { fontSize: 8.8, bold: true, color: C.blue });
  addSmallText(s, "104.4 KB / seed (FP32)", 3.12, 1.32, 2.52, 0.20, { fontSize: 8.3, italic: true, color: C.textSub });

  const b1 = [
    ["Dilated DS-Conv1D + SE", "Multi-scale temporal extraction\nwith Squeeze-Excitation attention", C.black],
    ["Contrastive Temporal Pooling", "7 stats: bef, mid, mid_max,\naft, aft_std, aft−bef, max−aft", C.black],
    ["Causal AdaBN (Online)", "Predict first → EMA update\n32 s batch, m = 0.05, per-session", C.blue],
  ];
  b1.forEach(([t, sub, bd], idx) => {
    const yy = 1.62 + idx * 0.96;
    addBox(s, pres, 3.24, yy, 2.28, 0.76, C.white, bd, idx === 2 ? 1.0 : 0.8, "solid", `b1_${idx}`);
    s.addText([
      { text: t, options: { bold: true, fontSize: 9.2, color: idx === 2 ? C.blue : C.black, breakLine: true } },
      { text: sub, options: { fontSize: 8.0, color: C.textSub } },
    ], { x: 3.28, y: yy + 0.03, w: 2.20, h: 0.70, align: "center", valign: "middle", margin: 0, isTextBox: true });
    if (idx < 2) addLineArrow(s, pres, 4.38, yy + 0.76, 4.38, yy + 0.96, C.black, 0.9);
  });
  addSmallText(s, "Outputs 10-class probs (CL10)", 3.14, 4.52, 2.48, 0.24, { fontSize: 8.5, italic: true, color: C.textSub });

  // Arrow Block 1 -> Block 2
  addLineArrow(s, pres, 5.70, 3.00, 6.12, 3.00, C.black, 1.25);
  addSmallText(s, "p10", 5.70, 2.72, 0.42, 0.22, { fontSize: 8.3, italic: true });

  // BLOCK 2: PTCM
  addBox(s, pres, 6.12, 0.96, 2.04, 4.02, C.greenPale, C.green, 1.0, "dash", "Block2_PTCM");
  addSmallText(s, "BLOCK 2: PTCM", 6.18, 1.08, 1.92, 0.26, { fontSize: 9.0, bold: true, color: C.green });
  addSmallText(s, "0.8 KB total", 6.18, 1.32, 1.92, 0.20, { fontSize: 8.3, italic: true, color: C.textSub });

  addBox(s, pres, 6.30, 1.70, 1.68, 1.02, C.white, C.black, 0.8, "solid", "ptcm_reg");
  s.addText([
    { text: "Event Regressor", options: { bold: true, fontSize: 9.4, breakLine: true } },
    { text: "32 physical features\nfrom before–during–\nafter event context", options: { fontSize: 8.1, color: C.textSub } },
  ], { x: 6.34, y: 1.74, w: 1.60, h: 0.94, align: "center", valign: "middle", margin: 0, isTextBox: true });

  addLineArrow(s, pres, 7.14, 2.72, 7.14, 3.00, C.black, 0.9);

  addBox(s, pres, 6.30, 3.02, 1.68, 1.20, C.white, C.green, 0.95, "solid", "ptcm_state");
  s.addText([
    { text: "Causal Posture State", options: { bold: true, fontSize: 9.2, color: C.green, breakLine: true } },
    { text: "Separates:\nLIE_DOWN → DOWN\nvs. SIT_DOWN → STILL", options: { fontSize: 8.0, color: C.textSub } },
  ], { x: 6.34, y: 3.06, w: 1.60, h: 1.12, align: "center", valign: "middle", margin: 0, isTextBox: true });

  addSmallText(s, "+0.088 LIE_DOWN (CL)", 6.18, 4.52, 1.92, 0.24, { fontSize: 8.4, italic: true, color: C.green });

  // Arrow Block 2 -> Block 3
  addLineArrow(s, pres, 8.16, 3.00, 8.58, 3.00, C.black, 1.25);
  addSmallText(s, "6 ch", 8.16, 2.72, 0.42, 0.22, { fontSize: 8.2, italic: true });

  // BLOCK 3: BD-TCN
  addBox(s, pres, 8.58, 0.96, 2.60, 4.02, C.redPale, C.red, 1.0, "dash", "Block3_BDTCN");
  addSmallText(s, "BLOCK 3: BD-TCN", 8.64, 1.08, 2.48, 0.26, { fontSize: 9.0, bold: true, color: C.red });
  addSmallText(s, "51.3 KB / seed (2.17× smaller than GRU)", 8.62, 1.32, 2.52, 0.20, { fontSize: 7.9, italic: true, color: C.textSub });

  const b3 = [
    ["46 Causal Input Channels", "PTCM(6) + probs/EMA + kin4/phys8", C.black],
    ["6× Left-Padded DS-Conv1D", "d = {1, 2, 4, 8, 16, 32}\nRF = 63 s  ·  delay d = 10 s", C.red],
    ["Loss & Streaming Engine", "CE10 + 0.5·Soft-Macro-F1(K6)\nO(1) ring buffer on ESP32-S3", C.black],
  ];
  b3.forEach(([t, sub, bd], idx) => {
    const yy = 1.62 + idx * 0.96;
    addBox(s, pres, 8.76, yy, 2.24, 0.76, C.white, bd, idx === 1 ? 1.0 : 0.8, "solid", `b3_${idx}`);
    s.addText([
      { text: t, options: { bold: true, fontSize: 9.1, color: idx === 1 ? C.red : C.black, breakLine: true } },
      { text: sub, options: { fontSize: 8.0, color: C.textSub } },
    ], { x: 8.80, y: yy + 0.03, w: 2.16, h: 0.70, align: "center", valign: "middle", margin: 0, isTextBox: true });
    if (idx < 2) addLineArrow(s, pres, 9.88, yy + 0.76, 9.88, yy + 0.96, C.black, 0.9);
  });
  addSmallText(s, "D→E: 32% → 0.0–0.2%", 8.64, 4.52, 2.48, 0.24, { fontSize: 8.5, italic: true, color: C.red });

  // Arrow Block 3 -> Output
  addLineArrow(s, pres, 11.18, 3.00, 11.54, 3.00, C.black, 1.25);

  // OUTPUT COLUMN: CL10 -> K6
  addBox(s, pres, 11.54, 0.96, 1.18, 4.02, C.white, C.black, 1.0, "solid", "Output_K6");
  addSmallText(s, "CL10 → K6\nSum +\nArgmax", 11.58, 1.10, 1.10, 0.66, { fontSize: 9.0, bold: true, color: C.black });
  addLineArrow(s, pres, 11.68, 1.82, 12.58, 1.82, C.black, 0.6, "solid", false, false);

  ["FALL", "LIE_DOWN", "DOWN", "WALK", "EMPTY", "KHAC"].forEach((lbl, idx) => {
    const yy = 1.98 + idx * 0.46;
    const fill = idx === 0 ? C.redPale : idx === 1 ? C.greenPale : idx === 2 ? C.bluePale : C.grayRow;
    addBox(s, pres, 11.66, yy, 0.94, 0.34, fill, C.black, 0.65, "solid", `cls_${lbl}`);
    addSmallText(s, lbl, 11.66, yy, 0.94, 0.34, { fontSize: 8.0, bold: idx <= 2 });
  });

  // Ensemble line
  addSmallText(
    s,
    "Ensemble variants (same backbone):  CausalWiHAR-Single (K = 1)  |  CausalWiHAR-Ens3 (K = 3)  |  CausalWiHAR-Ens5 (K = 5, average CL10 probs before argmax).",
    0.62, 5.14, 12.10, 0.24,
    { fontSize: 9.1, italic: true, color: C.textSub }
  );

  // Bottom IEEE booktabs summary table
  const none = { type: "none" };
  const topR = { type: "solid", color: C.black, pt: 1.2 };
  const midR = { type: "solid", color: C.black, pt: 0.7 };
  const botR = { type: "solid", color: C.black, pt: 1.2 };
  const vSep = { type: "solid", color: C.grayLight, pt: 0.5 };

  const sumRows = [
    [
      { text: "Model Footprint (Flash)", options: { bold: true, fill: { color: C.grayRow }, align: "center", border: [topR, vSep, midR, none], fontSize: 9.8 } },
      { text: "Causality Verification", options: { bold: true, fill: { color: C.grayRow }, align: "center", border: [topR, vSep, midR, vSep], fontSize: 9.8 } },
      { text: "ESP32-S3 N16R8 Real-Time Latency", options: { bold: true, fill: { color: C.grayRow }, align: "center", border: [topR, none, midR, vSep], fontSize: 9.8 } },
    ],
    [
      { text: "Single: 156.5 KB  |  Ens5 FP32: 779.2 KB\nEns5 INT8: 252.4 KB (3.17×↓, 0 F1 loss on Test-A)", options: { align: "center", fill: { color: C.white }, border: [none, vSep, botR, none], fontSize: 9.3 } },
      { text: "max|diff| = 0.0  (PASS)\nVerified at d = 0, 6, 10 s (13,130 TCN params)", options: { align: "center", fill: { color: C.white }, border: [none, vSep, botR, vSep], fontSize: 9.3 } },
      { text: "146.9 – 198.7 ms / hop  (< 40% of 500 ms budget)\n114 s live TX↔RX soak: avg 191.3 ms, qdrop = 0", options: { align: "center", fill: { color: C.white }, border: [none, none, botR, vSep], fontSize: 9.3 } },
    ],
  ];
  s.addTable(sumRows, {
    x: 0.62, y: 5.52, w: 12.10, h: 0.94,
    colW: [4.03, 4.03, 4.04],
    rowH: [0.34, 0.60],
    valign: "middle",
    margin: [3, 6, 3, 6],
  });

  addCaption(
    s,
    "Fig. 2.  Three-block causal architecture of CausalWiHAR: SI-CSI scale-invariant features → Block 1 (CD-CNN with Causal AdaBN) → Block 2 (PTCM) → Block 3 (BD-TCN, RF = 63 s, d = 10 s) → CL10-to-K6 argmax."
  );
}

// ---------------------------------------------------------------------------
// Slides 3–6: Pure White IEEE Chart Slides (Zero Gray Frame / Zero Shadow)
// ---------------------------------------------------------------------------
function buildChartSlide(pres, pngFile, captionText) {
  const s = pres.addSlide({ masterName: "IEEE_WHITE", sectionTitle: "Experimental Results" });
  const imgPath = path.join(OUT_DIR, pngFile);
  const { w: iw, h: ih } = readPngSize(imgPath);
  const fit = fitInBox(iw, ih, 0.75, 0.45, 11.83, 6.08);
  s.addImage({
    path: imgPath,
    x: fit.x, y: fit.y, w: fit.w, h: fit.h,
    altText: captionText,
  });
  addCaption(s, captionText);
}

async function main() {
  const pres = new pptxgen();
  pres.layout = "LAYOUT_WIDE"; // 13.333" x 7.5"
  pres.title = "CausalWiHAR — IEEE Transactions Figures";
  pres.subject = "WiFi CSI Human Action and Fall Recognition on ESP32-S3";
  pres.author = "CausalWiHAR Research Team";

  pres.theme = {
    headFontFace: THEME.headFontFace,
    bodyFontFace: THEME.bodyFontFace,
  };

  pres.defineSlideMaster({
    title: "IEEE_WHITE",
    background: { color: C.white },
    margin: [0.25, 0.5, 0.25, 0.5],
  });

  pres.addSection({ title: "System and Architecture" });
  buildSlide1(pres);
  buildSlide2(pres);

  pres.addSection({ title: "Experimental Results" });
  buildChartSlide(
    pres,
    "fig3_baseline_comparison.png",
    "Fig. 3.  Macro-F1 comparison between classical (B1: RT-Fall), deep learning (B2: SenseFi ResNet1D), domain adaptation (B4a/B4b), causal recurrent (B3: CNN-GRU), and CausalWiHAR-Ens5 across LOSO Room-A, Cross-Location, Test-A holdout, and Room-B."
  );
  buildChartSlide(
    pres,
    "fig4_ablation_study.png",
    "Fig. 4.  Ablation study of CausalWiHAR modules (K = 5, d = 10 s) on (a) Cross-Location (Loc-A1 ↔ Loc-A2) and (b) LOSO Room-A (18 sessions), isolating the gains of PTCM, Causal AdaBN, and BD-TCN."
  );
  buildChartSlide(
    pres,
    "fig5_confusion_matrix_testA.png",
    "Fig. 5.  Row-normalized confusion matrix with exact window counts on the independent Test-A holdout set (5 sessions, CausalWiHAR-Ens5, d = 10 s). Macro-F1 = 0.914, FALL P = 99.3%, R = 88.7% (38/40, FA = 0.4/h), and D→E = 0.0% (0/3,502)."
  );
  buildChartSlide(
    pres,
    "fig6_esp32s3_tradeoff_latency.png",
    "Fig. 6.  Hardware deployment analysis: (a) Cross-Location Macro-F1 vs. Flash footprint (log scale) including SRAM-infeasible references (CSI-BERT2, ResNet18); (b) measured ESP32-S3 N16R8 latency per 500 ms hop (qdrop = 0)."
  );

  await pres.writeFile({ fileName: OUT_PPTX });
  await applyTheme(OUT_PPTX, THEME);
  console.log(`Wrote authentic IEEE deck: ${OUT_PPTX}`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
