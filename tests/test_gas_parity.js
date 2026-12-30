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

function runUnreadFeatureChecks(htmlPath) {
  const failures = [];
  const scriptCode = extractInlineScript(htmlPath);
  const storage = {};
  const pinnedNowMs = Date.UTC(2026, 5, 10, 4, 0, 0); // 2026-06-10 12:00 Taipei
  const RealDate = Date;

  function FixedDate(...args) {
    if (args.length === 0) {
      return new RealDate(pinnedNowMs);
    }
    return new RealDate(...args);
  }
  FixedDate.now = () => pinnedNowMs;
  FixedDate.UTC = RealDate.UTC;
  FixedDate.parse = RealDate.parse;
  FixedDate.prototype = RealDate.prototype;

  const elements = {};
  const makeEl = (id) => {
    if (!elements[id]) {
      elements[id] = {
        id,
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
      };
    }
    return elements[id];
  };

  const sandbox = {
    console,
    Math,
    Date: FixedDate,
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
    isFinite,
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
      getElementById(id) { return makeEl(id); },
      querySelector() { return makeEl('_q'); },
      querySelectorAll() { return []; },
      createElement() { return makeEl('_c'); },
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
    return { passed: false, failures: ['Missing computeEffectiveState / computeState in ' + htmlPath] };
  }

  const testBrands = [
    { Brand_ID: 'U1', Brand_Name: 'UnreadBrand1', Category: '食品', Parent_Group: 'UG1', Status: 'MONITORING', Red_Flag_Status: 'NORMAL' },
    { Brand_ID: 'U2', Brand_Name: 'UnreadBrand2', Category: '日用', Parent_Group: 'UG2', Status: 'MONITORING', Red_Flag_Status: 'NORMAL' },
  ];
  // Reference "now" = 2026-06-10 12:00 Taipei
  const testEvents = [
    { Event_ID: 'UE1', Brand_ID: 'U1', Event_Year: '2014', Category: '對客戶好', Is_Food_Safety: 'FALSE', What_Happened: '陳年事件但昨天才回補收錄', Response_Attitude: '正面', Score_Delta: 5, Recorded_At: '2026-06-09 08:30' },
    { Event_ID: 'UE2', Brand_ID: 'U1', Event_Year: '2026', Category: '對客戶好', Is_Food_Safety: 'FALSE', What_Happened: '5天前收錄', Response_Attitude: '正面', Score_Delta: 5, Recorded_At: '2026-06-05 09:00' },
    { Event_ID: 'UE3', Brand_ID: 'U2', Event_Year: '2026', Category: '對客戶好', Is_Food_Safety: 'FALSE', What_Happened: '15天前舊收錄', Response_Attitude: '正面', Score_Delta: 5, Recorded_At: '2026-05-25 09:00' },
    { Event_ID: 'UE4', Brand_ID: 'U2', Event_Year: '2026', Category: '對客戶好', Is_Food_Safety: 'FALSE', What_Happened: '空白收錄時間', Response_Attitude: '正面', Score_Delta: 5, Recorded_At: '' },
    { Event_ID: 'UE5', Brand_ID: 'U2', Event_Year: '2026', Category: '對客戶好', Is_Food_Safety: 'FALSE', What_Happened: '異常收錄時間', Response_Attitude: '正面', Score_Delta: 5, Recorded_At: 'not-a-valid-date' },
  ];

  const evalState = () => {
    if (isGasUi) {
      sandbox.rawData = {
        brands: JSON.parse(JSON.stringify(testBrands)),
        events: JSON.parse(JSON.stringify(testEvents)),
        unlisted: [],
        currentYear: 2026,
        pendingCount: 0,
        limits: { intentional: 2, supplier: 5, privacyNegligence: 5, annualPositiveCap: 25, baseScore: 60 },
      };
      sandbox.previewWeights = { '對客戶好': 1.0 };
      sandbox.previewDecayMode = 'STANDARD';
      return sandbox.computeEffectiveState();
    }
    sandbox.baseBrands = JSON.parse(JSON.stringify(testBrands));
    sandbox.baseEvents = JSON.parse(JSON.stringify(testEvents));
    sandbox.customBrands = [];
    sandbox.userWeights = { '對客戶好': 1.0 };
    sandbox.userLimits = { intentional: 2, supplier: 5, privacyNegligence: 5 };
    sandbox.userDecayMode = 'STANDARD';
    return sandbox.computeState();
  };

  // Case 1: First visit (no localStorage) -> recent 7d only (UE1 + UE2 = 2 events, 1 brand U1; UE3/UE4/UE5 not unread)
  const stFirst = evalState();
  if (stFirst.totalUnreadEvents !== 2 || stFirst.unreadBrandCount !== 1) {
    failures.push(path.basename(htmlPath) + ': first-visit expected 2 unread events / 1 brand, got ' + stFirst.totalUnreadEvents + ' / ' + stFirst.unreadBrandCount);
  }
  const u1First = stFirst.items.find((x) => x.raw.Brand_ID === 'U1');
  const u2First = stFirst.items.find((x) => x.raw.Brand_ID === 'U2');
  if (!u1First || u1First.unreadCount !== 2 || !u2First || u2First.unreadCount !== 0) {
    failures.push(path.basename(htmlPath) + ': first-visit per-brand unread mismatch (U1=' + (u1First && u1First.unreadCount) + ', U2=' + (u2First && u2First.unreadCount) + ')');
  }

  // Case 2: Returning visit (last_read_at = 2026-06-07T00:00:00Z -> only UE1 is unread)
  const storageKey = sandbox.LAST_READ_STORAGE_KEY || 'bbr_gas_last_read_at_v1';
  storage[storageKey] = '2026-06-07T00:00:00.000Z';
  const stReturn = evalState();
  if (stReturn.totalUnreadEvents !== 1 || stReturn.unreadBrandCount !== 1) {
    failures.push(path.basename(htmlPath) + ': returning-visit expected 1 unread event / 1 brand, got ' + stReturn.totalUnreadEvents + ' / ' + stReturn.unreadBrandCount);
  }

  // Case 3: Clicking markAllEventsRead() clears unread count and stores ISO timestamp
  if (typeof sandbox.markAllEventsRead !== 'function') {
    failures.push(path.basename(htmlPath) + ': markAllEventsRead() function missing');
  } else {
    sandbox.markAllEventsRead();
    const stAfter = evalState();
    if (stAfter.totalUnreadEvents !== 0 || stAfter.unreadBrandCount !== 0) {
      failures.push(path.basename(htmlPath) + ': after markAllEventsRead expected 0 unread, got ' + stAfter.totalUnreadEvents);
    }
    if (!storage[storageKey] || isNaN(Date.parse(storage[storageKey]))) {
      failures.push(path.basename(htmlPath) + ': markAllEventsRead did not persist valid ISO last_read_at');
    }
  }

  return { passed: failures.length === 0, failures };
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
  const gasHtmlPath = path.join(ROOT, 'gas', 'Index.html');

  const output = {
    staticChecks: runGasStaticChecks(),
    unreadChecks: {
      gas_index_html: runUnreadFeatureChecks(gasHtmlPath),
    },
    engines: {
      gas_code_gs: runCodeGsCases(fixture),
      gas_index_html: runHtmlUiCases(gasHtmlPath, fixture),
    },
  };

  if (opts.publicHtml) {
    output.engines.public_docs_html = runHtmlUiCases(opts.publicHtml, fixture);
    output.unreadChecks.public_docs_html = runUnreadFeatureChecks(opts.publicHtml);
  }

  process.stdout.write(JSON.stringify(output, null, 2));
}

main();
