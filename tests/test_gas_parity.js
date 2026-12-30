/**
 * Offline cross-platform scoring parity & GAS guardrail verifier.
 *
 * Usage:
 *   node tests/test_gas_parity.js [--fixture tests/scoring_parity_cases.json] [--public-html <path>]
 *
 * Outputs a JSON report to stdout containing:
 *   - staticChecks: GAS guardrail assertions (no .map(, no backticks, minimal OAuth scope)
 *   - engines:
 *       - gas_code_gs: { STANDARD: {...}, STRICT: {...} }
 *       - gas_index_html: { STANDARD: {...}, STRICT: {...} }
 *       - public_docs_html (optional, when --public-html is provided)
 */

'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..');

function parseArgs(argv) {
  const opts = {
    fixture: path.join(__dirname, 'scoring_parity_cases.json'),
    publicHtml: null,
  };
  for (let i = 2; i < argv.length; i += 1) {
    if (argv[i] === '--fixture' && argv[i + 1]) {
      opts.fixture = path.resolve(argv[i + 1]);
      i += 1;
    } else if (argv[i] === '--public-html' && argv[i + 1]) {
      opts.publicHtml = path.resolve(argv[i + 1]);
      i += 1;
    }
  }
  return opts;
}

function buildMockSheet(headers, rows) {
  const grid = [headers.slice()];
  for (let i = 0; i < rows.length; i += 1) {
    const r = rows[i];
    const line = [];
    for (let c = 0; c < headers.length; c += 1) {
      const val = r[headers[c]];
      line.push(val === undefined || val === null ? '' : val);
    }
    grid.push(line);
  }
  return {
    _grid: grid,
    getDataRange() {
      return {
        getValues() {
          return grid.map((row) => row.slice());
        },
      };
    },
    getRange(startRow, startCol, numRows, numCols) {
      return {
        setValues(vals) {
          for (let r = 0; r < numRows; r += 1) {
            const targetRow = grid[startRow - 1 + r];
            if (!targetRow) continue;
            for (let c = 0; c < numCols; c += 1) {
              targetRow[startCol - 1 + c] = vals[r][c];
            }
          }
        },
      };
    },
  };
}

function runCodeGsCases(fixture) {
  const codePath = path.join(ROOT, 'gas', 'Code.gs');
  const codeText = fs.readFileSync(codePath, 'utf8');

  const brandHeaders = [
    'Brand_ID', 'Brand_Name', 'Search_Keywords', 'Category', 'Parent_Group',
    'Affiliates', 'Language', 'Status', 'Current_Score', 'Food_Safety_Count',
    'Red_Flag_Status', 'Red_Flag_Reason', 'Last_Updated', 'Owner_Changed_Year',
    'Key_Partners',
  ];
  const eventHeaders = [
    'Event_ID', 'Brand_ID', 'Event_Year', 'Category', 'Is_Food_Safety',
    'What_Happened', 'Response_Attitude', 'Score_Delta', 'Source_Media',
    'Source_URL', 'Recorded_At',
  ];

  const results = {};
  const modes = ['STANDARD', 'STRICT'];

  for (let m = 0; m < modes.length; m += 1) {
    const mode = modes[m];
    const propsStore = {};
    const brandsWs = buildMockSheet(brandHeaders, fixture.brands);
    const eventsWs = buildMockSheet(eventHeaders, fixture.events);
    const mockBook = {
      getSheetByName(name) {
        if (name === 'Brands') return brandsWs;
        if (name === 'Events') return eventsWs;
        return null;
      },
    };

    const sandbox = {
      console,
      Math,
      Date,
      Object,
      Array,
      String,
      Number,
      Boolean,
      RegExp,
      JSON,
      parseFloat,
      parseInt,
      isNaN,
      Utilities: {
        formatDate(d, tz, fmt) {
          if (fmt === 'yyyy') return String(fixture.current_year);
          return String(fixture.current_year) + '-06-01';
        },
      },
      PropertiesService: {
        getScriptProperties() {
          return {
            getProperty(k) { return propsStore[k] || null; },
            setProperty(k, v) { propsStore[k] = String(v); },
          };
        },
      },
      SpreadsheetApp: {
        getActiveSpreadsheet() { return mockBook; },
      },
      HtmlService: {},
    };

    vm.createContext(sandbox);
    vm.runInContext(codeText, sandbox, { filename: 'gas/Code.gs' });
    // Pin reference year to fixture.current_year for deterministic parity
    sandbox._getCurrentYearTaipei = function () { return fixture.current_year; };

    const weightsCopy = Object.assign({}, fixture.weights);
    sandbox._recalculateBrandsInternal(mockBook, weightsCopy, null, mode);

    const modeOut = {};
    for (let i = 1; i < brandsWs._grid.length; i += 1) {
      const row = brandsWs._grid[i];
      const bid = String(row[0]);
      modeOut[bid] = {
        final_score: Number(row[8]),
        fs_total: Number(row[9]),
        red_flag: String(row[10]),
        red_reason: String(row[11]),
      };
    }
    results[mode] = modeOut;
  }

  return results;
}

function extractInlineScript(htmlPath) {
  const html = fs.readFileSync(htmlPath, 'utf8');
  const matches = html.match(/<script>([\s\S]*?)<\/script>/g);
  if (!matches || matches.length === 0) {
    throw new Error('No <script> block found in ' + htmlPath);
  }
  const scripts = [];
  for (let i = 0; i < matches.length; i += 1) {
    scripts.push(matches[i].replace(/^<script>/, '').replace(/<\/script>$/, ''));
  }
  return scripts.join('\n');
}

function runHtmlUiCases(htmlPath, fixture) {
  const scriptCode = extractInlineScript(htmlPath);
  const storage = {};
  const dummyEl = () => ({
    style: {},
    classList: { add() {}, remove() {}, toggle() {} },
    innerHTML: '',
    textContent: '',
    value: '',
    checked: false,
    disabled: false,
    addEventListener() {},
    setAttribute() {},
    querySelectorAll() { return []; },
    querySelector() { return null; },
  });

  const pinnedYear = Number(fixture.current_year);
  const RealDate = Date;
  function PinnedDate(...args) {
    if (args.length === 0) {
      return new RealDate(Date.UTC(pinnedYear, 5, 1, 0, 0, 0));
    }
    return new RealDate(...args);
  }
  PinnedDate.now = () => Date.UTC(pinnedYear, 5, 1, 0, 0, 0);
  PinnedDate.UTC = RealDate.UTC;
  PinnedDate.parse = RealDate.parse;
  PinnedDate.prototype = RealDate.prototype;

  const sandbox = {
    console,
    Math,
    Date: PinnedDate,
    Object,
    Array,
    String,
    Number,
    Boolean,
    RegExp,
    JSON,
    parseFloat,
    parseInt,
    isNaN,
    setTimeout,
    clearTimeout,
    fetch() {
      return Promise.resolve({ ok: false, json: () => Promise.resolve([]) });
    },
    window: {
      onload: null,
      confirm() { return true; },
      localStorage: {
        getItem(k) { return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; },
        setItem(k, v) { storage[k] = String(v); },
        removeItem(k) { delete storage[k]; },
      },
    },
    localStorage: {
      getItem(k) { return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; },
      setItem(k, v) { storage[k] = String(v); },
      removeItem(k) { delete storage[k]; },
    },
    document: {
      getElementById() { return dummyEl(); },
      querySelector() { return dummyEl(); },
      querySelectorAll() { return []; },
      createElement() { return dummyEl(); },
      addEventListener() {},
    },
    google: {
      script: {
        run: {
          withSuccessHandler() { return this; },
          withFailureHandler() { return this; },
        },
      },
    },
  };

  vm.createContext(sandbox);
  vm.runInContext(scriptCode, sandbox, { filename: path.basename(htmlPath) });

  const isGasUi = typeof sandbox.computeEffectiveState === 'function';
  const isPublicUi = typeof sandbox.computeState === 'function';
  if (!isGasUi && !isPublicUi) {
    throw new Error('Neither computeEffectiveState() nor computeState() found in ' + htmlPath);
  }

  const results = {};
  const modes = ['STANDARD', 'STRICT'];
  for (let m = 0; m < modes.length; m += 1) {
    const mode = modes[m];
    let state;
    if (isGasUi) {
      sandbox.rawData = {
        brands: JSON.parse(JSON.stringify(fixture.brands)),
        events: JSON.parse(JSON.stringify(fixture.events)),
        currentYear: fixture.current_year,
        limits: {
          intentional: 2,
          supplier: 5,
          privacyNegligence: 5,
          annualPositiveCap: 25,
          baseScore: 60,
        },
      };
      sandbox.previewWeights = Object.assign({}, fixture.weights);
      sandbox.previewDecayMode = mode;
      state = sandbox.computeEffectiveState();
    } else {
      sandbox.baseBrands = JSON.parse(JSON.stringify(fixture.brands));
      sandbox.baseEvents = JSON.parse(JSON.stringify(fixture.events));
      sandbox.customBrands = [];
      sandbox.userWeights = Object.assign({}, fixture.weights);
      sandbox.userLimits = { intentional: 2, supplier: 5, privacyNegligence: 5 };
      sandbox.userDecayMode = mode;
      state = sandbox.computeState();
    }

    const modeOut = {};
    for (let i = 0; i < state.items.length; i += 1) {
      const it = state.items[i];
      const bid = String(it.raw.Brand_ID);
      let cappedYears;
      if (it.cappedPositiveYears) {
        cappedYears = Object.keys(it.cappedPositiveYears).sort();
      } else {
        const capSet = {};
        const dets = it.evDetails || [];
        for (let d = 0; d < dets.length; d += 1) {
          if (dets[d].yearPositiveCapped && dets[d].yearKey) {
            capSet[String(dets[d].yearKey)] = true;
          }
        }
        cappedYears = Object.keys(capSet).sort();
      }
      const partnerMatched = [];
      const alerts = it.partnerAlerts || [];
      for (let p = 0; p < alerts.length; p += 1) {
        partnerMatched.push(alerts[p].matchedBrand || alerts[p].matched_brand || '');
      }
      partnerMatched.sort();
      const taintSources = (it.taintSources || []).slice().sort();

      modeOut[bid] = {
        final_score: Number(it.score),
        fs_total: Number(it.fsCount),
        red_flag: String(it.redFlag),
        red_reason: String(it.redReason || ''),
        capped_positive_years: cappedYears,
        taint_level: String(it.taintLevel || 'none'),
        taint_sources: taintSources,
        partner_matched: partnerMatched,
      };
    }
    results[mode] = modeOut;
  }

  return results;
}

function runGasStaticChecks() {
  const failures = [];
  const gasFiles = [
    path.join(ROOT, 'gas', 'Code.gs'),
    path.join(ROOT, 'gas', 'Index.html'),
  ];

  for (let i = 0; i < gasFiles.length; i += 1) {
    const filePath = gasFiles[i];
    const rel = path.relative(ROOT, filePath);
    const content = fs.readFileSync(filePath, 'utf8');
    if (content.indexOf('.map(') !== -1) {
      failures.push(rel + ': forbidden ".map(" found (GAS guardrail violation)');
    }
    if (content.indexOf('`') !== -1) {
      failures.push(rel + ': forbidden backtick "`" found (GAS guardrail violation)');
    }
  }

  const manifestPath = path.join(ROOT, 'gas', 'appsscript.json');
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  const scopes = manifest.oauthScopes || [];
  if (scopes.length !== 1 || scopes[0] !== 'https://www.googleapis.com/auth/spreadsheets.currentonly') {
    failures.push('gas/appsscript.json: unexpected oauthScopes: ' + JSON.stringify(scopes));
  }
  if (!manifest.webapp || manifest.webapp.access !== 'MYSELF') {
    failures.push('gas/appsscript.json: webapp.access must remain MYSELF');
  }

  return {
    passed: failures.length === 0,
    failures,
  };
}

function main() {
  const opts = parseArgs(process.argv);
  const fixture = JSON.parse(fs.readFileSync(opts.fixture, 'utf8'));

  const output = {
    staticChecks: runGasStaticChecks(),
    engines: {
      gas_code_gs: runCodeGsCases(fixture),
      gas_index_html: runHtmlUiCases(path.join(ROOT, 'gas', 'Index.html'), fixture),
    },
  };

  if (opts.publicHtml) {
    output.engines.public_docs_html = runHtmlUiCases(opts.publicHtml, fixture);
  }

  process.stdout.write(JSON.stringify(output, null, 2));
}

main();
