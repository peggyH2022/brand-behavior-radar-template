/**
 * Brand Behavior Radar - Private Google Apps Script Web App Backend
 * 規則防呆：
 * 1. 嚴禁使用 Array map 方法，一律採用標準 for 迴圈。
 * 2. 嚴禁使用反引號模板字串，字串與 URL 拼接一律使用單引號 '+'。
 * 3. 僅存取目前綁定之試算表（最小 OAuth 權限 spreadsheets.currentonly）。
 */

var BASE_SCORE = 60;
var FOOD_SAFETY_INTENTIONAL_LIMIT = 2;
var FOOD_SAFETY_SUPPLIER_LIMIT = 5;

var DEFAULT_WEIGHT_ROWS = [
  ['食安-明知故意', 1.0, '明知有問題仍出貨/改標；累計達 2 次觸發黑名單'],
  ['食安-監督不周', 1.0, '誤用黑心供應商原料/把關不周；累計達 5 次觸發黑名單'],
  ['隱私詐欺', 1.0, '未經同意盜用個資、演算法操控、定價詐欺'],
  ['環境破壞', 1.0, '偷排廢水廢氣、有害污染'],
  ['領導人道德', 1.0, '重大違法醜聞、歧視言論、包庇犯罪'],
  ['危機處理負面', 1.0, '推卸責任、提告吹哨者、口頭道歉卻累犯'],
  ['勞資', 1.0, '一般超時/欠薪爭議（勞工可離職反映，基準分較低）'],
  ['對客戶好', 1.0, '提升消費者安全/便利/體驗、主動退換貨賠償'],
  ['危機處理正面', 1.0, '主動預防性下架、實質補救與制度修正'],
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
  if (cat.indexOf('明知') !== -1 || cat.indexOf('故意') !== -1) {
    return 'intentional';
  }
  if (cat.indexOf('監督') !== -1 || cat.indexOf('供應商') !== -1 || cat.indexOf('食安') !== -1) {
    return 'supplier';
  }
  if (isFoodSafety === true || String(isFoodSafety || '').trim().toUpperCase() === 'TRUE') {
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
  return weights;
}

function getDashboardData() {
  var book = _getBook();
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
    limits: {
      intentional: FOOD_SAFETY_INTENTIONAL_LIMIT,
      supplier: FOOD_SAFETY_SUPPLIER_LIMIT,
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

function saveWeightsAndRecalculate(weightsMap) {
  if (!weightsMap || typeof weightsMap !== 'object') {
    throw new Error('權重資料格式錯誤');
  }

  var book = _getBook();
  var weightsWs = book.getSheetByName('Weights');
  var brandsWs = book.getSheetByName('Brands');
  var eventsWs = book.getSheetByName('Events');

  if (!weightsWs || !brandsWs || !eventsWs) {
    throw new Error('找不到必要的 Brands / Events / Weights 分頁');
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

  // 相容舊類別名稱
  if (cleanedWeights['食安健康'] === undefined) {
    cleanedWeights['食安健康'] = cleanedWeights['食安-監督不周'] !== undefined ? cleanedWeights['食安-監督不周'] : 1.0;
  }
  if (cleanedWeights['公益誠信'] === undefined) {
    cleanedWeights['公益誠信'] = cleanedWeights['公益回饋'] !== undefined ? cleanedWeights['公益回饋'] : 1.0;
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
  var today = _formatTodayTaipei();
  var brandUpdates = [];

  for (var bi = 1; bi < bValues.length; bi++) {
    var row = bValues[bi];
    var bid = String(row[0] || '').trim();
    var status = String(row[7] || '').trim() || 'PENDING_BACKFILL';
    var existingRedFlag = String(row[10] || '').trim() || 'NORMAL';
    var existingRedReason = String(row[11] || '').trim();
    var bEvs = eventsByBrand[bid] || [];

    var score = BASE_SCORE;
    var fsIntentional = 0;
    var fsSupplier = 0;

    for (var j = 0; j < bEvs.length; j++) {
      var evCat = String(bEvs[j].Category || '').trim();
      var rawDelta = parseFloat(bEvs[j].Score_Delta);
      if (isNaN(rawDelta)) {
        rawDelta = 0;
      }
      var mult = cleanedWeights[evCat] !== undefined ? cleanedWeights[evCat] : 1.0;
      score += rawDelta * mult;

      var fsType = _normalizeFoodSafetyType(evCat, bEvs[j].Is_Food_Safety);
      if (fsType === 'intentional') {
        fsIntentional += 1;
      } else if (fsType === 'supplier') {
        fsSupplier += 1;
      }
    }

    var finalScore = Math.round(score);
    var fsTotal = fsIntentional + fsSupplier;
    var redFlag = existingRedFlag;
    var redReason = existingRedReason;

    var reasons = [];
    if (fsIntentional >= FOOD_SAFETY_INTENTIONAL_LIMIT) {
      reasons.push('食安明知故意累計 ' + fsIntentional + ' 次（達 ' + FOOD_SAFETY_INTENTIONAL_LIMIT + ' 次紅線）');
    }
    if (fsSupplier >= FOOD_SAFETY_SUPPLIER_LIMIT) {
      reasons.push('食安監督不周累計 ' + fsSupplier + ' 次（達 ' + FOOD_SAFETY_SUPPLIER_LIMIT + ' 次紅線）');
    }

    if (reasons.length > 0) {
      redFlag = 'BLACKLISTED';
      redReason = reasons.join('；');
    }

    brandUpdates.push([status, finalScore, fsTotal, redFlag, redReason, today]);
  }

  if (brandUpdates.length > 0) {
    brandsWs.getRange(2, 8, brandUpdates.length, 6).setValues(brandUpdates);
  }

  return {
    ok: true,
    updatedCount: brandUpdates.length,
    dashboard: getDashboardData()
  };
}
