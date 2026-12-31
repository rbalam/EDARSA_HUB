#!/usr/bin/env node
// Security guard: blocks the build if demo/test credentials are shown in the UI.
const fs = require("fs");
const path = require("path");

const SRC = path.resolve(__dirname, "..", "src");
const GLOBAL_FORBIDDEN = ["Credenciales de prueba", "CONFIGURAR_PASSWORD_SEGURA"];
const LOGIN_FILES = ["pages/Login.js"];
const LOGIN_FORBIDDEN = ["admin@inventario.com"];

const walk = dir => fs.readdirSync(dir, { withFileTypes: true }).flatMap(e => {
  const full = path.join(dir, e.name);
  if (e.isDirectory()) return e.name === "node_modules" ? [] : walk(full);
  return /\.(jsx?|tsx?)$/.test(e.name) ? [full] : [];
});

const errors = [];
for (const file of walk(SRC)) {
  const text = fs.readFileSync(file, "utf8");
  const rel = path.relative(SRC, file).split(path.sep).join("/");
  for (const token of GLOBAL_FORBIDDEN) if (text.includes(token)) errors.push(`${rel}: ${token}`);
  if (LOGIN_FILES.includes(rel)) for (const token of LOGIN_FORBIDDEN) if (text.includes(token)) errors.push(`${rel}: ${token}`);
}

if (errors.length) {
  console.error("DEMO_CREDENTIALS_GUARD=FAIL");
  errors.forEach(e => console.error(`ERROR=DEMO_CREDENTIALS_IN_UI:${e}`));
  process.exit(1);
}
console.log("DEMO_CREDENTIALS_GUARD=PASS");
