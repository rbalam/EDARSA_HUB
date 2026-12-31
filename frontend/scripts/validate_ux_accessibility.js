#!/usr/bin/env node
/**
 * EDARSAHUB BOS — Canonical Frontend UX, Usability & Accessibility (WCAG/JSX-A11y) Verifier (G6).
 *
 * Read-only verifier: executes enterprise & executive navigation guards, ESLint jsx-a11y
 * rules across core BOS operational pages, and deterministic UX/usability structural invariants.
 * Emits structured JSON to stdout and exits 0 iff every check passes fail-closed.
 */
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { pathToFileURL } = require('url');

const FRONTEND_ROOT = path.resolve(__dirname, '..');

const CORE_UX_PAGES = [
  'src/pages/CentroControl.jsx',
  'src/pages/WorkerConsole.jsx',
  'src/pages/IAAsistente.jsx',
  'src/pages/Login.js',
  'src/pages/Layout.js',
  'src/pages/Dashboard.js',
  'src/pages/TableroEjecutivo.js',
];

function resolveNodeModulesDir() {
  const candidates = [
    path.join(FRONTEND_ROOT, 'node_modules'),
    process.env.EDARSAHUB_FRONTEND_NODE_MODULES,
    '/app/frontend/node_modules',
  ].filter(Boolean);
  for (const dir of candidates) {
    if (fs.existsSync(path.join(dir, 'eslint')) && fs.existsSync(path.join(dir, 'eslint-plugin-jsx-a11y'))) {
      return dir;
    }
  }
  return null;
}

function runNavScript(scriptName) {
  const fullPath = path.join(__dirname, scriptName);
  if (!fs.existsSync(fullPath)) {
    return { script: scriptName, status: 'FAIL', error: 'SCRIPT_MISSING' };
  }
  try {
    const out = execFileSync(process.execPath, [fullPath], {
      cwd: FRONTEND_ROOT,
      encoding: 'utf8',
      timeout: 15000,
    });
    const passed = out.includes('=PASS');
    return {
      script: scriptName,
      status: passed ? 'PASS' : 'FAIL',
      summary_lines: out.trim().split('\n').slice(0, 8),
    };
  } catch (err) {
    return {
      script: scriptName,
      status: 'FAIL',
      error: String(err && err.message ? err.message : err).slice(0, 400),
    };
  }
}

function auditPageUxContracts(relPath) {
  const fullPath = path.join(FRONTEND_ROOT, relPath);
  if (!fs.existsSync(fullPath)) {
    return { page: relPath, status: 'FAIL', issues: ['PAGE_MISSING'] };
  }
  const src = fs.readFileSync(fullPath, 'utf8');
  const issues = [];

  const hasSemanticStructure = /<(main|header|nav|section|aside|form|h1|h2|h3|table|button)\b/i.test(src);
  if (!hasSemanticStructure) {
    issues.push('MISSING_SEMANTIC_HTML_ELEMENTS');
  }

  const hasResponsiveClasses = /\b(sm|md|lg|xl):/.test(src);
  if (!hasResponsiveClasses) {
    issues.push('MISSING_RESPONSIVE_BREAKPOINTS');
  }

  const hasFeedbackState = /(loading|cargando|error|toast|alert|empty|sin\s+)/i.test(src);
  if (!hasFeedbackState) {
    issues.push('MISSING_LOADING_OR_ERROR_FEEDBACK_STATE');
  }

  const hasHardcodedLocalhost = /https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?/i.test(src);
  if (hasHardcodedLocalhost) {
    issues.push('HARDCODED_LOCALHOST_URL_FOUND');
  }

  return {
    page: relPath,
    status: issues.length === 0 ? 'PASS' : 'FAIL',
    issues,
  };
}

async function runJsxA11yAudit(nodeModulesDir) {
  if (!nodeModulesDir) {
    return {
      status: 'FAIL',
      error: 'ESLINT_OR_JSX_A11Y_NOT_FOUND',
      files_checked: 0,
      a11y_error_count: 1,
      a11y_warning_count: 0,
      violations: [],
    };
  }

  const eslintPkg = require(path.join(nodeModulesDir, 'eslint'));
  const { ESLint } = eslintPkg;
  const jsxA11yMod = await import(pathToFileURL(path.join(nodeModulesDir, 'eslint-plugin-jsx-a11y', 'lib', 'index.js')).href);
  const jsxA11y = jsxA11yMod.default || jsxA11yMod;
  const reactHooks = require(path.join(nodeModulesDir, 'eslint-plugin-react-hooks'));
  const reactPlugin = require(path.join(nodeModulesDir, 'eslint-plugin-react'));

  const eslint = new ESLint({
    cwd: FRONTEND_ROOT,
    overrideConfigFile: true,
    overrideConfig: [
      {
        files: ['**/*.{js,jsx}'],
        plugins: {
          'jsx-a11y': jsxA11y,
          'react-hooks': reactHooks,
          react: reactPlugin,
        },
        languageOptions: {
          ecmaVersion: 2022,
          sourceType: 'module',
          parserOptions: { ecmaFeatures: { jsx: true } },
        },
        rules: {
          'jsx-a11y/alt-text': 'error',
          'jsx-a11y/aria-props': 'error',
          'jsx-a11y/aria-proptypes': 'error',
          'jsx-a11y/aria-role': 'error',
          'jsx-a11y/aria-unsupported-elements': 'error',
          'jsx-a11y/role-has-required-aria-props': 'error',
          'jsx-a11y/role-supports-aria-props': 'error',
          'jsx-a11y/iframe-has-title': 'error',
          'jsx-a11y/heading-has-content': 'error',
          'jsx-a11y/no-access-key': 'error',
          'jsx-a11y/tabindex-no-positive': 'error',
          'react-hooks/rules-of-hooks': 'error',
          'react/jsx-key': 'error',
        },
        settings: { react: { version: 'detect' } },
      },
    ],
  });

  const existingTargets = CORE_UX_PAGES.filter((p) => fs.existsSync(path.join(FRONTEND_ROOT, p)));
  if (existingTargets.length !== CORE_UX_PAGES.length) {
    return {
      status: 'FAIL',
      error: 'CORE_UX_PAGES_MISSING',
      files_checked: existingTargets.length,
      a11y_error_count: CORE_UX_PAGES.length - existingTargets.length,
      a11y_warning_count: 0,
      violations: [],
    };
  }

  const results = await eslint.lintFiles(existingTargets);
  let errorCount = 0;
  let warningCount = 0;
  const violations = [];
  for (const res of results) {
    errorCount += res.errorCount;
    warningCount += res.warningCount;
    for (const msg of res.messages) {
      if (msg.severity >= 2) {
        violations.push({
          file: path.relative(FRONTEND_ROOT, res.filePath),
          line: msg.line,
          rule: msg.ruleId,
          message: msg.message,
        });
      }
    }
  }

  return {
    status: errorCount === 0 ? 'PASS' : 'FAIL',
    files_checked: results.length,
    rules_enforced: 13,
    a11y_error_count: errorCount,
    a11y_warning_count: warningCount,
    violations: violations.slice(0, 25),
  };
}

(async () => {
  const enterpriseNav = runNavScript('validate_enterprise_navigation.js');
  const executiveNav = runNavScript('validate_executive_navigation.js');
  const uxContracts = CORE_UX_PAGES.map(auditPageUxContracts);
  const uxContractsPassed = uxContracts.every((c) => c.status === 'PASS');
  const nodeModulesDir = resolveNodeModulesDir();
  const a11yAudit = await runJsxA11yAudit(nodeModulesDir);

  const overallPass =
    enterpriseNav.status === 'PASS' &&
    executiveNav.status === 'PASS' &&
    uxContractsPassed &&
    a11yAudit.status === 'PASS';

  const report = {
    schema: 'edarsahub.ux-accessibility-certification.v1',
    audited_at_utc: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'),
    status: overallPass ? 'PASS' : 'FAIL',
    production_touched: false,
    navigation_guards: {
      enterprise: enterpriseNav,
      executive: executiveNav,
    },
    jsx_a11y_audit: a11yAudit,
    ux_structural_contracts: {
      status: uxContractsPassed ? 'PASS' : 'FAIL',
      pages_checked: uxContracts.length,
      pages_passed: uxContracts.filter((c) => c.status === 'PASS').length,
      details: uxContracts,
    },
  };

  process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
  process.exit(overallPass ? 0 : 1);
})().catch((err) => {
  process.stdout.write(
    `${JSON.stringify({
      schema: 'edarsahub.ux-accessibility-certification.v1',
      status: 'FAIL',
      error: String(err && err.message ? err.message : err),
      production_touched: false,
    })}\n`
  );
  process.exit(1);
});
