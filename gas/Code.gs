/**
 * Brand Behavior Radar - Private Google Apps Script Web App Backend
 * 規則防呆：
 * 1. 嚴禁使用 Array map 方法，一律採用標準 for 迴圈。
 * 2. 嚴禁使用反引號模板字串，字串與 URL 拼接一律使用單引號 '+'。
 * 3. 僅存取目前綁定之試算表（最小 OAuth 權限 spreadsheets.currentonly）。
 */

var BASE_SCORE = 60;
var ANNUAL_POSITIVE_CAP = 25;
var FOOD_SAFETY_INTENTIONAL_LIMIT = 2;
var FOOD_SAFETY_SUPPLIER_LIMIT = 5;
var PRIVACY_NEGLIGENCE_LIMIT = 5;
var RECIDIVISM_WINDOW_YEARS = 3;
var PROBATION_WINDOW_YEARS = 5;

var POSITIVE_CATEGORIES = {
  '對客戶好': true,
  '危機處理正面': true,
  '自願環保': true,
  '公益回饋': true
};

var NEGATIVE_CATEGORIES = {
  '食安-明知故意': true,
  '食安-監督不周': true,
  '食安健康': true,
  '隱私-故意盜賣': true,
  '隱私-資安疏失': true,
  '隱私詐欺': true,
  '環境破壞': true,
  '誠信-行銷與標示': true,
  '高層-詐欺與盜用': true,
  '高層-重大犯罪與包庇': true,
  '高層-打壓與濫訴': true,
  '高層-性騷與霸凌': true,
  '領導人道德': true,
  '危機處理負面': true,
  '勞資': true
};

var DECAY_EXEMPT_FROM_RECIDIVISM = {
  '高層-爭議言論': true
};

var MAJOR_NEGATIVE_CATEGORIES = {
  '食安-明知故意': true,
  '食安-監督不周': true,
  '食安健康': true,
  '隱私-故意盜賣': true,
  '隱私-資安疏失': true,
  '隱私詐欺': true,
  '環境破壞': true,
  '高層-詐欺與盜用': true,
  '高層-重大犯罪與包庇': true,
  '高層-打壓與濫訴': true,
  '高層-性騷與霸凌': true,
  '領導人道德': true
};

function _normalizeDecayMode(mode) {
  var raw = String(mode || '').trim().toUpperCase();
  return raw === 'STRICT' ? 'STRICT' : 'STANDARD';
}

function _getStoredDecayMode() {
  try {
    var props = PropertiesService.getScriptProperties();
    var saved = props.getProperty('TIME_DECAY_MODE');
    return _normalizeDecayMode(saved || 'STANDARD');
  } catch (e) {
    return 'STANDARD';
  }
}

function _setStoredDecayMode(mode) {
  var normalized = _normalizeDecayMode(mode);
  try {
    PropertiesService.getScriptProperties().setProperty('TIME_DECAY_MODE', normalized);
  } catch (e) {}
  return normalized;
}

function _getCurrentYearTaipei() {
  return parseInt(Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy'), 10);
}

function _parseEventYear(val) {
  var m = String(val || '').match(/(19\d{2}|20\d{2}|2100)/);
  if (!m) {
    return null;
  }
  var y = parseInt(m[1], 10);
  return (y >= 1900 && y <= 2100) ? y : null;
}

function _computeEventAge(eventYear, currentYear) {
  var parsed = _parseEventYear(eventYear);
  if (parsed === null) {
    return 0;
  }
  var diff = currentYear - parsed;
  return diff > 0 ? diff : 0;
}

function _extractOwnerChangedYear(ownerChangedVal, parentGroupText) {
  if (ownerChangedVal !== '' && ownerChangedVal !== null && ownerChangedVal !== undefined) {
    var direct = _parseEventYear(ownerChangedVal);
    if (direct !== null) {
      return direct;
    }
  }
  var parent = String(parentGroupText || '').trim();
  if (parent) {
    var m1 = parent.match(/(19\d{2}|20\d{2}|2100)\s*年?\s*(?:起)?(?:換經營團隊|換團隊|經營權更替|易主|併購|改組|新經營團隊)/);
    if (m1) {
      return parseInt(m1[1], 10);
    }
    var m2 = parent.match(/(?:換經營團隊|換團隊|經營權更替|易主|併購|改組|新經營團隊)\s*[:：]?\s*(19\d{2}|20\d{2}|2100)/);
    if (m2) {
      return parseInt(m2[1], 10);
    }
  }
  return null;
}

function _isPriorOwnerEvent(eventYear, evObj, ownerChangedYear) {
  if (ownerChangedYear !== null && ownerChangedYear !== undefined) {
    var evY = _parseEventYear(eventYear);
    if (evY !== null && evY < ownerChangedYear) {
      return true;
    }
  }
  var combined = String((evObj && (evObj.What_Happened || evObj.what_happened)) || '') + ' ' + String((evObj && (evObj.Response_Attitude || evObj.response_attitude)) || '');
  var markers = ['[前經營團隊', '前經營團隊', '舊經營團隊', '前朝', '易主前', '併購前', '換團隊前', '換經營團隊前'];
  for (var i = 0; i < markers.length; i++) {
    if (combined.indexOf(markers[i]) !== -1) {
      return true;
    }
  }
  return false;
}

function _computeEventDecay(eventYear, category, rawDelta, recentNegCategories, currentYear, decayMode) {
  var mode = _normalizeDecayMode(decayMode);
  if (mode === 'STRICT') {
    return { factor: 1.0, isRecidivist: false };
  }
  var age = _computeEventAge(eventYear, currentYear);
  var base = age <= 3 ? 1.0 : (age <= 7 ? 0.6 : 0.3);
  var cat = String(category || '').trim();
  if (DECAY_EXEMPT_FROM_RECIDIVISM[cat]) {
    return { factor: base, isRecidivist: false };
  }
  var isNeg = !!NEGATIVE_CATEGORIES[cat] || rawDelta < 0;
  if (isNeg && age > RECIDIVISM_WINDOW_YEARS && recentNegCategories[cat]) {
    return { factor: 1.0, isRecidivist: true };
  }
  return { factor: base, isRecidivist: false };
}

var DEFAULT_WEIGHT_ROWS = [
  ['食安-明知故意', 1.0, '明知有問題仍出貨/改標；不分年份累計達 2 次觸發紅線'],
  ['食安-監督不周', 1.0, '誤用黑心供應商原料/把關不周；近 5 年累計達 5 次觸發黑名單'],
  ['隱私-故意盜賣', 1.0, '主動販售/未經同意盜用個資、演算法惡意操控、定價詐欺（累犯無悔改可觸發紅線）'],
  ['隱私-資安疏失', 1.0, '基本防護疏失或隱匿拖延通報致外洩（近 5 年累計達 5 次觸發紅線；純被害主動補救或受波及委託品牌不計入）'],
  ['環境破壞', 1.0, '偷排廢水廢氣、有害污染'],
  ['誠信-行銷與標示', 1.0, '誇大療效/廣告不實裁罰、成分或容量標示不符、假促銷或暗黑模式退訂陷阱'],
  ['高層-詐欺與盜用', 1.0, '盜用販售個資、財務造假、掏空、系統性欺騙（累犯無悔改可觸發紅線）'],
  ['高層-重大犯罪與包庇', 1.0, '賄賂官員、暴力/性犯罪、酒駕肇逃、包庇違法（可觸發紅線）'],
  ['高層-打壓與濫訴', 1.0, '提告吹哨者、揭露真相的消費者或記者、阻礙調查'],
  ['高層-性騷與霸凌', 1.0, '高層涉入職場性騷擾或嚴重霸凌、知情包庇（扣分記帳，不單獨直接封殺）'],
  ['高層-爭議言論', 1.0, '創始人/高層歧視、失言或爭議政治表態（不觸發紅線，可自行調為 0~0.3）'],
  ['危機處理負面', 1.0, '推卸責任、口頭道歉卻累犯'],
  ['勞資', 1.0, '一般超時/欠薪爭議（勞工可離職反映，基準分較低）'],
  ['對客戶好', 1.0, '提升消費者安全/便利/體驗、主動退換貨賠償'],
  ['危機處理正面', 1.0, '未被踢爆即主動召回（+3~+8）或被踢爆後迅速補救'],
  ['自願環保', 1.0, '非法規強制、自發性環保投入（法定要求不計分）'],
  ['公益回饋', 1.0, '針對無關第三人的純公益捐款或無償援助']
];

function doGet() {
  var tpl = HtmlService.createHtmlOutputFromFile('Index');
  tpl.setTitle('品牌行為觀察雷達（私人後台）');
  tpl.addMetaTag('viewport', 'width=device-width, initial-scale=1');
  return tpl;
}

function _getBook() {
  var book = SpreadsheetApp.getActiveSpreadsheet();
  if (!book) {
    throw new Error('找不到綁定的 Google 試算表，請確認本專案是從目標試算表的「擴充功能 > Apps Script」建立。');
  }
  return book;
}

function _formatTodayTaipei() {
  return Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd');
}

function _sanitizeCellText(val) {
  var s = String(val === null || val === undefined ? '' : val).trim();
  if (!s) {
    return '';
  }
  var first = s.charAt(0);
  if (first === '=' || first === '+' || first === '-' || first === '@' || first === '\t' || first === '\r') {
    return "'" + s;
  }
  return s;
}

function _normalizeNameKey(name) {
  return String(name || '').toLowerCase().replace(/[\s\-_()（）【】\[\].,，。、]+/g, '');
}

function _makeBrandId(brandName) {
  var ascii = String(brandName || '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
  if (ascii && ascii.length >= 3) {
    return ascii.slice(0, 28);
  }
  var bytes = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, String(brandName || ''));
  var hex = '';
  for (var i = 0; i < 6; i++) {
    var b = bytes[i];
    if (b < 0) {
      b += 256;
    }
    var part = b.toString(16);
    if (part.length === 1) {
      part = '0' + part;
    }
    hex += part;
  }
  return 'brand_' + hex;
}

function _sheetToObjects(ws) {
  if (!ws) {
    return [];
  }
  var values = ws.getDataRange().getValues();
  if (!values || values.length < 2) {
    return [];
  }
  var headers = values[0];
  var result = [];
  for (var r = 1; r < values.length; r++) {
    var row = values[r];
    var isEmpty = true;
    var obj = {};
    for (var c = 0; c < headers.length; c++) {
      var key = String(headers[c] || '').trim();
      if (!key) {
        continue;
      }
      var cellVal = row[c];
      if (cellVal instanceof Date) {
        cellVal = Utilities.formatDate(cellVal, 'Asia/Taipei', 'yyyy-MM-dd');
      }
      if (cellVal !== '' && cellVal !== null && cellVal !== undefined) {
        isEmpty = false;
      }
      obj[key] = cellVal;
    }
    if (!isEmpty) {
      result.push(obj);
    }
  }
  return result;
}

function _normalizeFoodSafetyType(category, isFoodSafety) {
  var cat = String(category || '').trim();
  if (cat.indexOf('食安') !== -1) {
    if (cat.indexOf('明知') !== -1 || cat.indexOf('故意') !== -1) {
      return 'intentional';
    }
    return 'supplier';
  }
  if (cat === '隱私-故意盜賣' || cat === '隱私-資安疏失' || cat === '隱私詐欺') {
    return '';
  }
  if (isFoodSafety === true || String(isFoodSafety || '').trim().toUpperCase() === 'TRUE') {
    if (cat.indexOf('明知') !== -1 || cat.indexOf('故意') !== -1) {
      return 'intentional';
    }
    return 'supplier';
  }
  return '';
}

function _buildWeightsMap(weightRows) {
  var weights = {};
  for (var i = 0; i < weightRows.length; i++) {
    var cat = String(weightRows[i].Category || '').trim();
    if (!cat) {
      continue;
    }
    var num = parseFloat(weightRows[i].Multiplier);
    weights[cat] = isNaN(num) ? 1.0 : num;
  }
  if (weights['食安健康'] === undefined) {
    weights['食安健康'] = weights['食安-監督不周'] !== undefined ? weights['食安-監督不周'] : 1.0;
  }
  if (weights['公益誠信'] === undefined) {
    weights['公益誠信'] = weights['公益回饋'] !== undefined ? weights['公益回饋'] : 1.0;
  }
  if (weights['領導人道德'] === undefined) {
    weights['領導人道德'] = 1.0;
  }
  if (weights['隱私詐欺'] === undefined) {
    weights['隱私詐欺'] = 1.0;
  }
  return weights;
}

function _syncMissingWeights(book) {
  var ws = book.getSheetByName('Weights');
  if (!ws) {
    return;
  }
  var existingRows = _sheetToObjects(ws);
  var existingMap = {};
  for (var i = 0; i < existingRows.length; i++) {
    var c = String(existingRows[i].Category || '').trim();
    if (c) {
      existingMap[c] = true;
    }
  }
  var missing = [];
  for (var j = 0; j < DEFAULT_WEIGHT_ROWS.length; j++) {
    if (!existingMap[DEFAULT_WEIGHT_ROWS[j][0]]) {
      missing.push(DEFAULT_WEIGHT_ROWS[j]);
    }
  }
  if (missing.length > 0) {
    var startRow = ws.getLastRow() + 1;
    ws.getRange(startRow, 1, missing.length, 3).setValues(missing);
  }
}

function getDashboardData() {
  var book = _getBook();
  _syncMissingWeights(book);
  var brands = _sheetToObjects(book.getSheetByName('Brands'));
  var events = _sheetToObjects(book.getSheetByName('Events'));
  var unlisted = _sheetToObjects(book.getSheetByName('Unlisted_Alerts'));
  var weightsRows = _sheetToObjects(book.getSheetByName('Weights'));

  if (weightsRows.length === 0) {
    for (var i = 0; i < DEFAULT_WEIGHT_ROWS.length; i++) {
      weightsRows.push({
        Category: DEFAULT_WEIGHT_ROWS[i][0],
        Multiplier: DEFAULT_WEIGHT_ROWS[i][1],
        Note: DEFAULT_WEIGHT_ROWS[i][2]
      });
    }
  }

  var pendingCount = 0;
  for (var b = 0; b < brands.length; b++) {
    if (!String(brands[b].Status || '').trim()) {
      brands[b].Status = 'PENDING_BACKFILL';
    }
    if (brands[b].Status === 'PENDING_BACKFILL') {
      pendingCount += 1;
    }
    if (brands[b].Current_Score === '' || brands[b].Current_Score === null || brands[b].Current_Score === undefined) {
      brands[b].Current_Score = BASE_SCORE;
    } else {
      brands[b].Current_Score = Number(brands[b].Current_Score);
    }
    brands[b].Food_Safety_Count = Number(brands[b].Food_Safety_Count || 0);
  }

  return {
    brands: brands,
    events: events,
    unlisted: unlisted,
    weights: weightsRows,
    pendingCount: pendingCount,
    decayMode: _getStoredDecayMode(),
    currentYear: _getCurrentYearTaipei(),
    limits: {
      intentional: FOOD_SAFETY_INTENTIONAL_LIMIT,
      supplier: FOOD_SAFETY_SUPPLIER_LIMIT,
      privacyNegligence: PRIVACY_NEGLIGENCE_LIMIT,
      annualPositiveCap: ANNUAL_POSITIVE_CAP,
      baseScore: BASE_SCORE
    },
    fetchedAt: Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd HH:mm')
  };
}

function addBrand(payload) {
  if (!payload || typeof payload !== 'object') {
    throw new Error('缺少品牌資料');
  }
  var brandName = _sanitizeCellText(payload.Brand_Name);
  var keywords = _sanitizeCellText(payload.Search_Keywords);
  var category = _sanitizeCellText(payload.Category);
  var parentGroup = _sanitizeCellText(payload.Parent_Group);
  var affiliates = _sanitizeCellText(payload.Affiliates);
  var lang = _sanitizeCellText(payload.Lang);
  var customId = String(payload.Brand_ID || '').trim().toLowerCase().replace(/[^a-z0-9_]+/g, '_');

  if (!brandName) {
    throw new Error('請填寫「品牌名稱」');
  }

  var book = _getBook();
  var ws = book.getSheetByName('Brands');
  if (!ws) {
    throw new Error('找不到 Brands 分頁');
  }

  var existing = _sheetToObjects(ws);
  var newNameKey = _normalizeNameKey(brandName);
  var brandId = customId || _makeBrandId(brandName);

  for (var i = 0; i < existing.length; i++) {
    var exId = String(existing[i].Brand_ID || '').trim().toLowerCase();
    var exNameKey = _normalizeNameKey(existing[i].Brand_Name);
    if (exId === brandId || (newNameKey && exNameKey === newNameKey)) {
      throw new Error('品牌已存在於監督名單中：' + String(existing[i].Brand_Name || brandId));
    }
  }

  var today = _formatTodayTaipei();
  ws.appendRow([
    brandId,
    brandName,
    keywords,
    category,
    parentGroup,
    affiliates,
    lang,
    'PENDING_BACKFILL',
    BASE_SCORE,
    0,
    'NORMAL',
    '',
    today
  ]);

  return {
    ok: true,
    brandId: brandId,
    brandName: brandName,
    dashboard: getDashboardData()
  };
}

function blacklistUnlistedBrand(payload) {
  if (!payload || typeof payload !== 'object') {
    throw new Error('缺少品牌資料');
  }
  var brandName = _sanitizeCellText(payload.Brand_Name);
  var reason = _sanitizeCellText(payload.Red_Flag_Reason) || '名單外重大警報直設黑名單';
  if (!brandName) {
    throw new Error('缺少品牌名稱');
  }

  var book = _getBook();
  var ws = book.getSheetByName('Brands');
  if (!ws) {
    throw new Error('找不到 Brands 分頁');
  }

  var values = ws.getDataRange().getValues();
  var targetKey = _normalizeNameKey(brandName);
  var today = _formatTodayTaipei();
  var matchedRowIdx = -1;

  for (var r = 1; r < values.length; r++) {
    var exNameKey = _normalizeNameKey(values[r][1]);
    if (targetKey && exNameKey === targetKey) {
      matchedRowIdx = r + 1;
      break;
    }
  }

  if (matchedRowIdx !== -1) {
    ws.getRange(matchedRowIdx, 11, 1, 3).setValues([['BLACKLISTED', reason, today]]);
    return {
      ok: true,
      brandName: brandName,
      existed: true,
      dashboard: getDashboardData()
    };
  }

  var brandId = _makeBrandId(brandName);
  ws.appendRow([
    brandId,
    brandName,
    '',
    '',
    '',
    '',
    '',
    'PENDING_BACKFILL',
    BASE_SCORE,
    0,
    'BLACKLISTED',
    reason,
    today
  ]);

  return {
    ok: true,
    brandId: brandId,
    brandName: brandName,
    existed: false,
    dashboard: getDashboardData()
  };
}

function setManualBlacklist(payload) {
  if (!payload || typeof payload !== 'object') {
    throw new Error('缺少品牌資料');
  }
  var targetId = String(payload.Brand_ID || '').trim();
  var brandName = _sanitizeCellText(payload.Brand_Name);
  var reason = _sanitizeCellText(payload.Red_Flag_Reason) || '個人直設黑名單';
  var parentGroup = _sanitizeCellText(payload.Parent_Group);
  var affiliates = _sanitizeCellText(payload.Affiliates);
  var manualOnly = payload.manualOnly !== false;

  if (!brandName && !targetId) {
    throw new Error('請填寫「品牌名稱」');
  }

  var book = _getBook();
  var ws = book.getSheetByName('Brands');
  if (!ws) {
    throw new Error('找不到 Brands 分頁');
  }

  var values = ws.getDataRange().getValues();
  var targetKey = _normalizeNameKey(brandName);
  var today = _formatTodayTaipei();
  var matchedRowIdx = -1;
  var matchedName = brandName;

  for (var r = 1; r < values.length; r++) {
    var exId = String(values[r][0] || '').trim();
    var exName = String(values[r][1] || '').trim();
    if ((targetId && exId === targetId) || (targetKey && _normalizeNameKey(exName) === targetKey)) {
      matchedRowIdx = r + 1;
      matchedName = exName || brandName;
      break;
    }
  }

  if (matchedRowIdx !== -1) {
    if (parentGroup && !String(values[matchedRowIdx - 1][4] || '').trim()) {
      ws.getRange(matchedRowIdx, 5, 1, 1).setValues([[parentGroup]]);
    }
    if (affiliates && !String(values[matchedRowIdx - 1][5] || '').trim()) {
      ws.getRange(matchedRowIdx, 6, 1, 1).setValues([[affiliates]]);
    }
    ws.getRange(matchedRowIdx, 11, 1, 3).setValues([['BLACKLISTED', reason, today]]);
    return {
      ok: true,
      brandId: String(values[matchedRowIdx - 1][0] || ''),
      brandName: matchedName,
      existed: true,
      manualOnly: String(values[matchedRowIdx - 1][7] || '') === 'MANUAL_BLACKLIST',
      dashboard: getDashboardData()
    };
  }

  var newId = _makeBrandId(brandName);
  var statusVal = manualOnly ? 'MANUAL_BLACKLIST' : 'PENDING_BACKFILL';
  ws.appendRow([
    newId,
    brandName,
    brandName,
    '',
    parentGroup || brandName,
    affiliates || brandName,
    'zh-TW',
    statusVal,
    BASE_SCORE,
    0,
    'BLACKLISTED',
    reason,
    today
  ]);

  return {
    ok: true,
    brandId: newId,
    brandName: brandName,
    existed: false,
    manualOnly: manualOnly,
    dashboard: getDashboardData()
  };
}

function removeManualBlacklist(brandId) {
  var targetId = String(brandId || '').trim();
  if (!targetId) {
    throw new Error('缺少 Brand_ID');
  }
  var book = _getBook();
  var ws = book.getSheetByName('Brands');
  var weightsWs = book.getSheetByName('Weights');
  if (!ws || !weightsWs) {
    throw new Error('找不到 Brands 或 Weights 分頁');
  }

  var values = ws.getDataRange().getValues();
  var matchedRowIdx = -1;
  var matchedName = targetId;
  for (var r = 1; r < values.length; r++) {
    if (String(values[r][0] || '').trim() === targetId) {
      matchedRowIdx = r + 1;
      matchedName = String(values[r][1] || targetId).trim();
      break;
    }
  }
  if (matchedRowIdx === -1) {
    throw new Error('找不到指定品牌：' + targetId);
  }

  var today = _formatTodayTaipei();
  var oldStatus = String(values[matchedRowIdx - 1][7] || '').trim();
  if (oldStatus === 'MANUAL_BLACKLIST') {
    ws.getRange(matchedRowIdx, 8, 1, 1).setValues([['MONITORING']]);
  }
  ws.getRange(matchedRowIdx, 11, 1, 3).setValues([['NORMAL', '', today]]);

  var weightsMap = _buildWeightsMap(_sheetToObjects(weightsWs));
  _recalculateBrandsInternal(book, weightsMap, null);

  var updatedValues = ws.getDataRange().getValues();
  var finalFlag = String(updatedValues[matchedRowIdx - 1][10] || 'NORMAL').trim().toUpperCase();
  var finalReason = String(updatedValues[matchedRowIdx - 1][11] || '').trim();

  return {
    ok: true,
    brandId: targetId,
    brandName: matchedName,
    stillBlacklisted: finalFlag === 'BLACKLISTED',
    finalFlag: finalFlag,
    finalReason: finalReason,
    dashboard: getDashboardData()
  };
}

function _normalizeUnlistedBrandKey(name) {
  var cleaned = String(name || '').toLowerCase().replace(/(股份有限公司|有限公司|集團|台灣|臺灣|企業|公司)/g, '');
  return cleaned.replace(/[^\w\u4e00-\u9fff]+/g, '');
}

function _unlistedBrandsMatch(keyA, keyB) {
  if (!keyA || !keyB) {
    return false;
  }
  if (keyA === keyB) {
    return true;
  }
  var shorter = keyA.length <= keyB.length ? keyA : keyB;
  var longer = keyA.length <= keyB.length ? keyB : keyA;
  return shorter.length >= 2 && longer.indexOf(shorter) !== -1;
}

function _parseAlertDateMs(val) {
  if (val instanceof Date) {
    return val.getTime();
  }
  var s = String(val || '').trim();
  var m = s.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) {
    return NaN;
  }
  return Date.UTC(parseInt(m[1], 10), parseInt(m[2], 10) - 1, parseInt(m[3], 10));
}

function dedupeUnlistedAlerts() {
  var book = _getBook();
  var ws = book.getSheetByName('Unlisted_Alerts');
  if (!ws) {
    throw new Error('找不到 Unlisted_Alerts 分頁');
  }
  var values = ws.getDataRange().getValues();
  if (!values || values.length <= 2) {
    return {
      ok: true,
      beforeCount: Math.max(0, values ? values.length - 1 : 0),
      afterCount: Math.max(0, values ? values.length - 1 : 0),
      removedCount: 0,
      dashboard: getDashboardData()
    };
  }

  var cooldownMs = 14 * 24 * 60 * 60 * 1000;
  var keptRows = [];
  var keptMeta = [];
  var seenUrls = {};
  var beforeCount = 0;

  for (var r = 1; r < values.length; r++) {
    var row = values[r];
    var bName = String(row[1] || '').trim();
    var what = String(row[3] || '').trim();
    var url = String(row[6] || '').trim();
    if (!bName && !what && !url) {
      continue;
    }
    beforeCount += 1;

    var recAt = row[0] instanceof Date
      ? Utilities.formatDate(row[0], 'Asia/Taipei', 'yyyy-MM-dd HH:mm')
      : String(row[0] || '').trim();
    var evYear = String(row[2] || '').trim();
    var bKey = _normalizeUnlistedBrandKey(bName);
    var dtMs = _parseAlertDateMs(row[0]);

    var isDup = false;
    var dupIdx = -1;

    if (url && seenUrls[url] !== undefined) {
      isDup = true;
      dupIdx = seenUrls[url];
    } else {
      for (var k = 0; k < keptMeta.length; k++) {
        var meta = keptMeta[k];
        if (!_unlistedBrandsMatch(bKey, meta.brandKey)) {
          continue;
        }
        if (!isNaN(dtMs) && !isNaN(meta.dtMs) && Math.abs(dtMs - meta.dtMs) <= cooldownMs) {
          isDup = true;
          dupIdx = k;
          break;
        }
        if (_isNearDuplicateEvent(evYear, what, [{ Event_Year: meta.evYear, What_Happened: meta.what }])) {
          isDup = true;
          dupIdx = k;
          break;
        }
      }
    }

    var normalizedRow = [
      recAt,
      row[1],
      evYear,
      row[3],
      row[4],
      row[5],
      row[6]
    ];

    if (isDup) {
      // 若重複報導的摘要更完整，升級保留該筆代表內容
      if (dupIdx !== -1 && what.length > String(keptRows[dupIdx][3] || '').length) {
        keptRows[dupIdx] = normalizedRow;
        keptMeta[dupIdx].what = what;
      }
      continue;
    }

    var newIdx = keptRows.length;
    if (url) {
      seenUrls[url] = newIdx;
    }
    keptRows.push(normalizedRow);
    keptMeta.push({
      brandKey: bKey,
      evYear: evYear,
      what: what,
      dtMs: dtMs
    });
  }

  var removedCount = beforeCount - keptRows.length;
  if (removedCount > 0) {
    var totalDataRows = values.length - 1;
    ws.getRange(2, 1, totalDataRows, 7).clearContent();
    if (keptRows.length > 0) {
      ws.getRange(2, 1, keptRows.length, 7).setValues(keptRows);
    }
  }

  return {
    ok: true,
    beforeCount: beforeCount,
    afterCount: keptRows.length,
    removedCount: removedCount,
    dashboard: getDashboardData()
  };
}

var VALID_EVENT_CATEGORIES = {
  '食安-明知故意': true,
  '食安-監督不周': true,
  '隱私-故意盜賣': true,
  '隱私-資安疏失': true,
  '隱私詐欺': true,
  '環境破壞': true,
  '誠信-行銷與標示': true,
  '高層-詐欺與盜用': true,
  '高層-重大犯罪與包庇': true,
  '高層-打壓與濫訴': true,
  '高層-性騷與霸凌': true,
  '高層-爭議言論': true,
  '領導人道德': true,
  '危機處理負面': true,
  '勞資': true,
  '對客戶好': true,
  '危機處理正面': true,
  '自願環保': true,
  '公益回饋': true
};

var EVENT_DOMAIN_KEYWORDS = [
  '食安', '下架', '過期', '中毒', '蘇丹紅', '個資', '外洩', '裁罰', '重罰',
  '違規', '回收', '黑心', '致癌', '污染', '詐欺', '造假', '改標', '農藥', '病菌', '塑化劑', '餿水油'
];

function _makeEventId(brandId, eventYear, whatHappened) {
  var titlePart = String(whatHappened || '').slice(0, 30).trim().toLowerCase();
  var raw = String(brandId || '') + '|' + String(eventYear || '') + '|' + titlePart;
  var bytes = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, raw, Utilities.Charset.UTF_8);
  var hex = '';
  for (var i = 0; i < bytes.length; i++) {
    var b = bytes[i];
    if (b < 0) {
      b += 256;
    }
    var part = b.toString(16);
    if (part.length === 1) {
      part = '0' + part;
    }
    hex += part;
  }
  return hex.slice(0, 16);
}

function _extractEventTokens(text) {
  var cleaned = String(text || '').toLowerCase().replace(/[^\w\u4e00-\u9fff]+/g, ' ');
  var parts = cleaned.split(/\s+/);
  var tokens = {};
  for (var i = 0; i < parts.length; i++) {
    var p = parts[i];
    if (!p) {
      continue;
    }
    if (/[\u4e00-\u9fff]/.test(p)) {
      if (p.length >= 2) {
        for (var j = 0; j < p.length - 1; j++) {
          tokens[p.slice(j, j + 2)] = true;
        }
      }
    } else if (p.length >= 2) {
      tokens[p] = true;
    }
  }
  return tokens;
}

function _isNearDuplicateEvent(candYear, candDesc, existingList) {
  var cYear = String(candYear || '').trim();
  var cDesc = String(candDesc || '').trim();
  var cTokens = _extractEventTokens(cDesc);
  for (var i = 0; i < existingList.length; i++) {
    var ex = existingList[i];
    var eYear = String(ex.Event_Year || ex.event_year || '').trim();
    if (!cYear || !eYear || cYear !== eYear) {
      continue;
    }
    var eDesc = String(ex.What_Happened || ex.what_happened || '').trim();
    var eTokens = _extractEventTokens(eDesc);
    var sharedTokens = 0;
    for (var tk in cTokens) {
      if (Object.prototype.hasOwnProperty.call(cTokens, tk) && eTokens[tk]) {
        sharedTokens += 1;
        if (sharedTokens >= 3) {
          return true;
        }
      }
    }
    for (var k = 0; k < EVENT_DOMAIN_KEYWORDS.length; k++) {
      var kw = EVENT_DOMAIN_KEYWORDS[k];
      if (cDesc.indexOf(kw) !== -1 && eDesc.indexOf(kw) !== -1 && sharedTokens >= 1) {
        return true;
      }
    }
  }
  return false;
}

function _recalculateBrandsInternal(book, cleanedWeights, manualRedFlagsByBrand, decayMode) {
  var brandsWs = book.getSheetByName('Brands');
  var eventsWs = book.getSheetByName('Events');
  if (!brandsWs || !eventsWs) {
    throw new Error('找不到必要的 Brands 或 Events 分頁');
  }

  var mode = decayMode ? _normalizeDecayMode(decayMode) : _getStoredDecayMode();
  var currentYear = _getCurrentYearTaipei();

  // 相容舊類別名稱
  if (cleanedWeights['食安健康'] === undefined) {
    cleanedWeights['食安健康'] = cleanedWeights['食安-監督不周'] !== undefined ? cleanedWeights['食安-監督不周'] : 1.0;
  }
  if (cleanedWeights['公益誠信'] === undefined) {
    cleanedWeights['公益誠信'] = cleanedWeights['公益回饋'] !== undefined ? cleanedWeights['公益回饋'] : 1.0;
  }
  if (cleanedWeights['領導人道德'] === undefined) {
    cleanedWeights['領導人道德'] = 1.0;
  }
  if (cleanedWeights['隱私詐欺'] === undefined) {
    cleanedWeights['隱私詐欺'] = 1.0;
  }

  var events = _sheetToObjects(eventsWs);
  var eventsByBrand = {};
  for (var e = 0; e < events.length; e++) {
    var evBid = String(events[e].Brand_ID || '').trim();
    if (!evBid) {
      continue;
    }
    if (!eventsByBrand[evBid]) {
      eventsByBrand[evBid] = [];
    }
    eventsByBrand[evBid].push(events[e]);
  }

  var bValues = brandsWs.getDataRange().getValues();
  var bHeaders = bValues.length > 0 ? bValues[0] : [];
  var ownerChangedCol = -1;
  for (var hc = 0; hc < bHeaders.length; hc++) {
    var hName = String(bHeaders[hc] || '').trim();
    if (hName === 'Owner_Changed_Year' || hName === 'owner_changed_year') {
      ownerChangedCol = hc;
      break;
    }
  }
  var today = _formatTodayTaipei();
  var brandUpdates = [];

  for (var bi = 1; bi < bValues.length; bi++) {
    var row = bValues[bi];
    var bid = String(row[0] || '').trim();
    var parentGroupText = String(row[4] || '').trim();
    var ownerChangedRaw = (ownerChangedCol !== -1 && ownerChangedCol < row.length) ? row[ownerChangedCol] : '';
    var ownerChangedYear = _extractOwnerChangedYear(ownerChangedRaw, parentGroupText);
    var status = String(row[7] || '').trim() || 'PENDING_BACKFILL';
    var existingRedFlag = String(row[10] || '').trim().toUpperCase() || 'NORMAL';
    var existingRedReason = String(row[11] || '').trim();
    var bEvs = eventsByBrand[bid] || [];

    // 第一輪：找出近 3 年內再犯的負面類別（前經營團隊紀錄不計入新團隊近 3 年累犯）
    var recentNegCats = {};
    for (var r1 = 0; r1 < bEvs.length; r1++) {
      var c1 = String(bEvs[r1].Category || '').trim();
      if (_isPriorOwnerEvent(bEvs[r1].Event_Year, bEvs[r1], ownerChangedYear)) {
        continue;
      }
      var d1 = parseFloat(bEvs[r1].Score_Delta);
      if (isNaN(d1)) {
        d1 = 0;
      }
      var age1 = _computeEventAge(bEvs[r1].Event_Year, currentYear);
      if (!DECAY_EXEMPT_FROM_RECIDIVISM[c1] && (NEGATIVE_CATEGORIES[c1] || d1 < 0) && age1 <= RECIDIVISM_WINDOW_YEARS && c1) {
        recentNegCats[c1] = true;
      }
    }

    var negTotal = 0;
    var posRawByYear = {};
    var fsIntentionalAll = 0;
    var fsSupplierAll = 0;
    var fsSupplierRecent5 = 0;
    var privacyNegAll = 0;
    var privacyNegRecent5 = 0;
    var hasRecent5MajorNeg = false;
    var hasAnyMajorNeg = false;

    for (var j = 0; j < bEvs.length; j++) {
      var evCat = String(bEvs[j].Category || '').trim();
      var rawDelta = parseFloat(bEvs[j].Score_Delta);
      if (isNaN(rawDelta)) {
        rawDelta = 0;
      }
      var age = _computeEventAge(bEvs[j].Event_Year, currentYear);
      var priorOwner = _isPriorOwnerEvent(bEvs[j].Event_Year, bEvs[j], ownerChangedYear);
      var mult = cleanedWeights[evCat] !== undefined ? cleanedWeights[evCat] : 1.0;
      var decayInfo = _computeEventDecay(bEvs[j].Event_Year, evCat, rawDelta, recentNegCats, currentYear, mode);
      var eff = Math.round(rawDelta * mult * decayInfo.factor * 10) / 10;

      var parsedY = _parseEventYear(bEvs[j].Event_Year);
      var yearKey = parsedY !== null ? String(parsedY) : (String(bEvs[j].Event_Year || '').trim() || 'UNKNOWN');
      var isPos = (!!POSITIVE_CATEGORIES[evCat] || eff > 0) && eff > 0;
      if (isPos) {
        posRawByYear[yearKey] = Math.round(((posRawByYear[yearKey] || 0) + eff) * 10) / 10;
      } else {
        negTotal += eff;
      }

      var fsType = _normalizeFoodSafetyType(evCat, bEvs[j].Is_Food_Safety);
      if (fsType === 'intentional') {
        fsIntentionalAll += 1;
      } else if (fsType === 'supplier') {
        fsSupplierAll += 1;
        if (!priorOwner && age <= PROBATION_WINDOW_YEARS) {
          fsSupplierRecent5 += 1;
        }
      }
      if (evCat === '隱私-資安疏失') {
        privacyNegAll += 1;
        if (!priorOwner && age <= PROBATION_WINDOW_YEARS) {
          privacyNegRecent5 += 1;
        }
      }
      if (MAJOR_NEGATIVE_CATEGORIES[evCat]) {
        hasAnyMajorNeg = true;
        if (!priorOwner && age <= PROBATION_WINDOW_YEARS) {
          hasRecent5MajorNeg = true;
        }
      }
    }

    var posTotalCapped = 0;
    for (var yk in posRawByYear) {
      if (Object.prototype.hasOwnProperty.call(posRawByYear, yk)) {
        posTotalCapped += posRawByYear[yk] > ANNUAL_POSITIVE_CAP ? ANNUAL_POSITIVE_CAP : posRawByYear[yk];
      }
    }
    var finalScore = Math.round(BASE_SCORE + negTotal + posTotalCapped);
    var fsTotal = fsIntentionalAll + fsSupplierAll;
    var redFlag = 'NORMAL';
    var redReason = '';

    if (manualRedFlagsByBrand && manualRedFlagsByBrand[bid]) {
      redFlag = 'BLACKLISTED';
      redReason = manualRedFlagsByBrand[bid];
    } else if (mode === 'STRICT') {
      var strictReasons = [];
      if (fsIntentionalAll >= FOOD_SAFETY_INTENTIONAL_LIMIT) {
        strictReasons.push('食安明知故意累計 ' + fsIntentionalAll + ' 次（達 ' + FOOD_SAFETY_INTENTIONAL_LIMIT + ' 次紅線）');
      }
      if (fsSupplierAll >= FOOD_SAFETY_SUPPLIER_LIMIT) {
        strictReasons.push('食安監督不周累計 ' + fsSupplierAll + ' 次（達 ' + FOOD_SAFETY_SUPPLIER_LIMIT + ' 次紅線）');
      }
      if (privacyNegAll >= PRIVACY_NEGLIGENCE_LIMIT) {
        strictReasons.push('隱私資安疏失累計 ' + privacyNegAll + ' 次（達 ' + PRIVACY_NEGLIGENCE_LIMIT + ' 次紅線）');
      }
      if (strictReasons.length > 0) {
        redFlag = 'BLACKLISTED';
        redReason = strictReasons.join('；');
      } else if (existingRedFlag === 'BLACKLISTED') {
        redFlag = 'BLACKLISTED';
        redReason = existingRedReason;
      } else if (existingRedFlag === 'PROBATION' && existingRedReason) {
        redFlag = 'BLACKLISTED';
        redReason = existingRedReason.replace(/^留校察看：/, '').trim();
      }
    } else {
      var activeReasons = [];
      var histReasons = [];
      if (fsIntentionalAll >= FOOD_SAFETY_INTENTIONAL_LIMIT) {
        if (hasRecent5MajorNeg) {
          activeReasons.push('食安明知故意累計 ' + fsIntentionalAll + ' 次（達 ' + FOOD_SAFETY_INTENTIONAL_LIMIT + ' 次紅線）');
        } else {
          histReasons.push('食安明知故意歷史累計 ' + fsIntentionalAll + ' 次');
        }
      }
      if (fsSupplierRecent5 >= FOOD_SAFETY_SUPPLIER_LIMIT) {
        activeReasons.push('近 ' + PROBATION_WINDOW_YEARS + ' 年食安監督不周累計 ' + fsSupplierRecent5 + ' 次（達 ' + FOOD_SAFETY_SUPPLIER_LIMIT + ' 次紅線）');
      } else if (fsSupplierAll >= FOOD_SAFETY_SUPPLIER_LIMIT) {
        histReasons.push('食安監督不周歷史累計 ' + fsSupplierAll + ' 次（近 ' + PROBATION_WINDOW_YEARS + ' 年僅 ' + fsSupplierRecent5 + ' 次）');
      }
      if (privacyNegRecent5 >= PRIVACY_NEGLIGENCE_LIMIT) {
        activeReasons.push('近 ' + PROBATION_WINDOW_YEARS + ' 年隱私資安疏失累計 ' + privacyNegRecent5 + ' 次（達 ' + PRIVACY_NEGLIGENCE_LIMIT + ' 次紅線）');
      } else if (privacyNegAll >= PRIVACY_NEGLIGENCE_LIMIT) {
        histReasons.push('隱私資安疏失歷史累計 ' + privacyNegAll + ' 次（近 ' + PROBATION_WINDOW_YEARS + ' 年僅 ' + privacyNegRecent5 + ' 次）');
      }

      var manualTeamChange = existingRedReason.indexOf('換團隊') !== -1;
      if (activeReasons.length > 0) {
        redFlag = 'BLACKLISTED';
        redReason = activeReasons.join('；');
      } else if ((existingRedFlag === 'PROBATION' || manualTeamChange) && !hasRecent5MajorNeg) {
        redFlag = 'PROBATION';
        redReason = existingRedReason || ('留校察看：近 ' + PROBATION_WINDOW_YEARS + ' 年無重大負面紀錄，持續觀察');
      } else if (histReasons.length > 0) {
        redFlag = 'PROBATION';
        redReason = '留校察看：' + histReasons.join('；') + '，但近 ' + PROBATION_WINDOW_YEARS + ' 年無達標重大紅線紀錄，持續觀察';
      } else if (existingRedFlag === 'BLACKLISTED') {
        if (hasAnyMajorNeg && !hasRecent5MajorNeg) {
          redFlag = 'PROBATION';
          var cleanOld = existingRedReason.replace(/^留校察看：/, '').trim();
          redReason = cleanOld ? ('留校察看（曾觸發紅線，近 ' + PROBATION_WINDOW_YEARS + ' 年無重大負面）：' + cleanOld) : ('留校察看：近 ' + PROBATION_WINDOW_YEARS + ' 年無重大負面紀錄，持續觀察');
        } else {
          redFlag = 'BLACKLISTED';
          redReason = existingRedReason;
        }
      }
    }

    brandUpdates.push([status, finalScore, fsTotal, redFlag, redReason, today]);
  }

  if (brandUpdates.length > 0) {
    brandsWs.getRange(2, 8, brandUpdates.length, 6).setValues(brandUpdates);
  }
  return brandUpdates.length;
}

function saveWeightsAndRecalculate(weightsMap, decayMode) {
  if (!weightsMap || typeof weightsMap !== 'object') {
    throw new Error('權重資料格式錯誤');
  }

  var modeToUse = decayMode ? _setStoredDecayMode(decayMode) : _getStoredDecayMode();
  var book = _getBook();
  var weightsWs = book.getSheetByName('Weights');
  if (!weightsWs) {
    throw new Error('找不到 Weights 分頁');
  }

  var wValues = weightsWs.getDataRange().getValues();
  var cleanedWeights = {};
  var updateMultipliers = [];

  for (var r = 1; r < wValues.length; r++) {
    var cat = String(wValues[r][0] || '').trim();
    var oldVal = parseFloat(wValues[r][1]);
    if (isNaN(oldVal)) {
      oldVal = 1.0;
    }
    var nextVal = oldVal;
    if (cat && weightsMap[cat] !== undefined) {
      var parsed = parseFloat(weightsMap[cat]);
      if (isNaN(parsed) || parsed < 0 || parsed > 5) {
        throw new Error('類別「' + cat + '」倍率超出允許範圍（0.0 ~ 5.0）');
      }
      nextVal = Math.round(parsed * 100) / 100;
    }
    if (cat) {
      cleanedWeights[cat] = nextVal;
    }
    updateMultipliers.push([nextVal]);
  }

  if (updateMultipliers.length > 0) {
    weightsWs.getRange(2, 2, updateMultipliers.length, 1).setValues(updateMultipliers);
  }

  var updatedCount = _recalculateBrandsInternal(book, cleanedWeights, null, modeToUse);
  return {
    ok: true,
    decayMode: modeToUse,
    updatedCount: updatedCount,
    dashboard: getDashboardData()
  };
}

function importDeepResearchEvents(defaultBrandId, rawEvents) {
  var fallbackBid = String(defaultBrandId || '').trim();
  if (fallbackBid === '__AUTO__') {
    fallbackBid = '';
  }
  if (!rawEvents || !Array.isArray(rawEvents) || rawEvents.length === 0) {
    throw new Error('沒有可匯入的事件資料');
  }

  var book = _getBook();
  var brandsWs = book.getSheetByName('Brands');
  var eventsWs = book.getSheetByName('Events');
  var weightsWs = book.getSheetByName('Weights');
  if (!brandsWs || !eventsWs || !weightsWs) {
    throw new Error('找不到必要的 Brands / Events / Weights 分頁');
  }

  var brands = _sheetToObjects(brandsWs);
  var brandById = {};
  for (var b = 0; b < brands.length; b++) {
    var bIdKey = String(brands[b].Brand_ID || '').trim();
    if (bIdKey) {
      brandById[bIdKey] = brands[b];
    }
  }

  var existingEvents = _sheetToObjects(eventsWs);
  var seenBrandUrls = {};
  var seenIds = {};
  var existingByBrand = {};
  for (var i = 0; i < existingEvents.length; i++) {
    var exBid = String(existingEvents[i].Brand_ID || '').trim();
    var exUrl = String(existingEvents[i].Source_URL || '').trim();
    var exId = String(existingEvents[i].Event_ID || '').trim();
    if (exBid && exUrl) {
      seenBrandUrls[exBid + '|' + exUrl] = true;
    }
    if (exId) {
      seenIds[exId] = true;
    }
    if (exBid) {
      if (!existingByBrand[exBid]) {
        existingByBrand[exBid] = [];
      }
      existingByBrand[exBid].push(existingEvents[i]);
    }
  }

  var nowStr = Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd HH:mm');
  var rowsToAppend = [];
  var skippedCount = 0;
  var invalidCount = 0;
  var manualRedFlags = {};
  var touchedBrands = {};

  for (var idx = 0; idx < rawEvents.length; idx++) {
    var ev = rawEvents[idx];
    if (!ev || typeof ev !== 'object') {
      invalidCount += 1;
      continue;
    }
    var targetBid = String(ev.target_brand_id || ev.Brand_ID || fallbackBid || '').trim();
    var targetBrand = brandById[targetBid];
    if (!targetBrand) {
      invalidCount += 1;
      continue;
    }

    var evYear = String(ev.event_year || ev.Event_Year || '').trim();
    var evDate = String(ev.event_date || ev.Event_Date || evYear).trim();
    var cat = String(ev.category || ev.Category || '').trim();
    var what = String(ev.what_happened || ev.What_Happened || '').trim();
    var attitude = String(ev.response_attitude || ev.Response_Attitude || '').trim();
    var srcName = String(ev.source_name || ev.Source_Name || 'Deep Research').trim();
    var srcUrl = String(ev.source_url || ev.Source_URL || '').trim();
    var scoreNum = parseInt(ev.score_delta !== undefined ? ev.score_delta : ev.Score_Delta, 10);

    if (!evYear || !what || !VALID_EVENT_CATEGORIES[cat] || isNaN(scoreNum) || scoreNum < -50 || scoreNum > 30 || !/^https?:\/\//i.test(srcUrl)) {
      invalidCount += 1;
      continue;
    }

    var evId = _makeEventId(targetBid, evYear, what);
    var brandUrlKey = targetBid + '|' + srcUrl;
    if (!existingByBrand[targetBid]) {
      existingByBrand[targetBid] = [];
    }
    if (seenBrandUrls[brandUrlKey] || seenIds[evId] || _isNearDuplicateEvent(evYear, what, existingByBrand[targetBid])) {
      skippedCount += 1;
      continue;
    }

    var isFsRaw = ev.is_food_safety !== undefined ? ev.is_food_safety : ev.Is_Food_Safety;
    var isFsBool = isFsRaw === true || String(isFsRaw || '').trim().toUpperCase() === 'TRUE';
    if (cat === '危機處理正面' || cat === '隱私-故意盜賣' || cat === '隱私-資安疏失' || cat === '隱私詐欺') {
      isFsBool = false;
    } else if (cat === '食安-明知故意' || cat === '食安-監督不周') {
      isFsBool = true;
    }

    if (cat !== '高層-爭議言論' && (ev.trigger_red_flag === true || String(ev.trigger_red_flag || '').trim().toUpperCase() === 'TRUE')) {
      manualRedFlags[targetBid] = _sanitizeCellText(ev.red_flag_reason || what);
    }

    rowsToAppend.push([
      evId,
      targetBid,
      _sanitizeCellText(targetBrand.Brand_Name),
      _sanitizeCellText(evYear),
      _sanitizeCellText(evDate),
      cat,
      isFsBool ? 'TRUE' : 'FALSE',
      _sanitizeCellText(what),
      _sanitizeCellText(attitude),
      scoreNum,
      _sanitizeCellText(srcName),
      srcUrl,
      nowStr
    ]);

    seenBrandUrls[brandUrlKey] = true;
    seenIds[evId] = true;
    existingByBrand[targetBid].push({ Event_Year: evYear, What_Happened: what });
    touchedBrands[targetBid] = String(targetBrand.Brand_Name || targetBid);
  }

  if (rowsToAppend.length > 0) {
    var startRow = eventsWs.getLastRow() + 1;
    eventsWs.getRange(startRow, 1, rowsToAppend.length, 13).setValues(rowsToAppend);
  }

  var weightsMap = _buildWeightsMap(_sheetToObjects(weightsWs));
  var updatedCount = _recalculateBrandsInternal(book, weightsMap, manualRedFlags);

  var touchedNames = [];
  for (var tb in touchedBrands) {
    if (Object.prototype.hasOwnProperty.call(touchedBrands, tb)) {
      touchedNames.push(touchedBrands[tb]);
    }
  }

  return {
    ok: true,
    brandCount: touchedNames.length,
    brandNames: touchedNames,
    importedCount: rowsToAppend.length,
    skippedCount: skippedCount,
    invalidCount: invalidCount,
    updatedCount: updatedCount,
    dashboard: getDashboardData()
  };
}
