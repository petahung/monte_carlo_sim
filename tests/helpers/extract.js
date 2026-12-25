"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT_DIR = path.resolve(__dirname, "..", "..");

function readRepoFile(relPath) {
  return fs.readFileSync(path.join(ROOT_DIR, relPath), "utf8");
}

function loadNdxFixture(relPath = "tests/fixtures/ndx_fixture.csv") {
  const raw = readRepoFile(relPath).trim();
  const lines = raw.split(/\r?\n/);
  const hdr = lines[0].split(",").map((s) => s.trim());
  const idx = (k) => {
    const i = hdr.indexOf(k);
    if (i < 0) throw new Error(`Missing required CSV column: ${k}`);
    return i;
  };
  const iD = idx("Date");
  const iR1 = idx("NDX_DailyReturn");
  const iR2 = idx("NDX2L_Adj_DailyReturn");
  const iR3 = idx("NDX3L_Adj_DailyReturn");
  const iRfA = idx("RF_Annual_Pct");
  const iRfD = idx("RF_Daily_Pct");
  const N = lines.length - 1;
  const dates = new Array(N);
  const r1 = new Float64Array(N);
  const r2 = new Float64Array(N);
  const r3 = new Float64Array(N);
  const rfA = new Float64Array(N);
  const rfD = new Float64Array(N);

  for (let i = 0; i < N; i++) {
    const c = lines[i + 1].split(",");
    dates[i] = c[iD].trim();
    r1[i] = parseFloat(c[iR1]) / 100;
    r2[i] = parseFloat(c[iR2]) / 100;
    r3[i] = parseFloat(c[iR3]) / 100;
    rfA[i] = parseFloat(c[iRfA]) / 100;
    rfD[i] = parseFloat(c[iRfD]) / 100;
  }

  return { raw, N, dates, r1, r2, r3, rfA, rfD };
}

function extractIndexConstants() {
  const html = readRepoFile("index.html");
  const r10Matches = [...html.matchAll(/KF_R_10\s*=\s*([0-9.]+)/g)].map((m) => Number(m[1]));
  const bias10Matches = [...html.matchAll(/KF_BIAS_10\s*=\s*(-?[0-9.]+)/g)].map((m) => Number(m[1]));
  return { html, r10Matches, bias10Matches };
}

function loadGasContext() {
  const code = readRepoFile("gas/BetaMonitor.gs");
  const ctx = {
    console,
    Math,
    Date,
    Number,
    String,
    Object,
    Array,
    Float64Array,
    isFinite,
    parseFloat,
    JSON,
  };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  return { code, ctx };
}

module.exports = {
  ROOT_DIR,
  readRepoFile,
  loadNdxFixture,
  extractIndexConstants,
  loadGasContext,
};
