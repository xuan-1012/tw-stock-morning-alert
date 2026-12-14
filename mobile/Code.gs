/**
 * 台股看盤（手機版）— Google Apps Script 網頁應用程式。
 * 部署成「執行身分：我」「存取權：只有我自己」，所以只有登入你 Google 帳號的人看得到。
 *
 * 觀察名單：讀 GitHub 專案變數 WATCH_CODES（看盤台新增/刪除股票時會自動更新它）。
 *   需要在「專案設定 → 指令碼屬性」放 GITHUB_TOKEN（只有 Variables 讀取權限的 GitHub 權杖）。
 *   沒有權杖或讀取失敗時，用下面 FALLBACK_CODES。
 * 資料來源（都是免費公開資料，由 Google 伺服器去抓，手機不用直接連）：
 *   台股即時：證交所 MIS；台指期：期交所 MIS；美股/期貨/比特幣：Yahoo；新聞：鉅亨網、Google 新聞
 */
const REPO = 'xuan-1012/tw-stock-morning-alert';
const FALLBACK_CODES = ['2327', '4909', '2464', '3114'];
const UA = {'User-Agent': 'Mozilla/5.0'};
const US = [['NQ=F', '那斯達克期貨'], ['^SOX', '費城半導體'], ['NVDA', '輝達'], ['MU', '美光'], ['TSM', '台積電ADR'], ['BTC-USD', '比特幣']];

function doGet() {
  let page;
  try { page = HtmlService.createHtmlOutputFromFile('index'); }
  catch (e) { page = HtmlService.createHtmlOutputFromFile('未命名'); }   // 網頁檔還沒改名時
  return page
    .setTitle('台股看盤')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1, viewport-fit=cover');
}

function tpeNow_() {
  return new Date(new Date().getTime() + 8 * 3600 * 1000);   // 用 UTC 欄位讀，就是台北時間
}

function watchCodes_() {
  const cache = CacheService.getScriptCache();
  const hit = cache.get('watch');
  if (hit) return JSON.parse(hit);
  let codes = FALLBACK_CODES, source = '預設名單';
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (token) {
    try {
      const r = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/actions/variables/WATCH_CODES', {
        headers: {Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json'}, muteHttpExceptions: true});
      if (r.getResponseCode() === 200) {
        codes = JSON.parse(r.getContentText()).value.split(',').map(s => s.trim()).filter(Boolean);
        source = '看盤台同步';
      } else {
        source = '預設名單（讀取 GitHub 失敗 ' + r.getResponseCode() + '）';
      }
    } catch (e) {
      source = '預設名單（讀取 GitHub 失敗）';
    }
  }
  const out = {codes: codes, source: source};
  cache.put('watch', JSON.stringify(out), 300);   // 名單 5 分鐘重讀一次
  return out;
}

/** 今天早上開盤前提示的預測（雲端每天 06:40 寫進 GitHub 的 data/morning_pred.json）。沒有就回 null。 */
function morningPred_() {
  const cache = CacheService.getScriptCache();
  const hit = cache.get('pred');
  if (hit) return JSON.parse(hit);
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) return null;
  try {
    const r = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/contents/data/morning_pred.json', {
      headers: {Authorization: 'Bearer ' + token, Accept: 'application/vnd.github.raw'}, muteHttpExceptions: true});
    if (r.getResponseCode() !== 200) return null;
    const p = JSON.parse(r.getContentText());
    cache.put('pred', JSON.stringify(p), 600);         // 10 分鐘重讀一次
    return p;
  } catch (e) {
    return null;
  }
}

/** 盤中到價提醒的價位（雲端 data/price_alerts.json，由 price_alert.py 使用）。讀不到就回空陣列。 */
function priceAlerts_() {
  const cache = CacheService.getScriptCache();
  const hit = cache.get('alerts');
  if (hit) return JSON.parse(hit);
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) return [];
  try {
    const r = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/contents/data/price_alerts.json', {
      headers: {Authorization: 'Bearer ' + token, Accept: 'application/vnd.github.raw'}, muteHttpExceptions: true});
    if (r.getResponseCode() !== 200) return [];
    const a = JSON.parse(r.getContentText());
    a.forEach(x => { x.key = alertKey_(x); });
    cache.put('alerts', JSON.stringify(a), 300);       // 5 分鐘重讀一次
    return a;
  } catch (e) {
    return [];
  }
}

/** 預測成績單（雲端 data/scoreboard.json，每天收盤分析後由 scoreboard.py 更新）。讀不到就回 null。 */
function scoreboard_() {
  const cache = CacheService.getScriptCache();
  const hit = cache.get('score');
  if (hit) return JSON.parse(hit);
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) return null;
  try {
    const r = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/contents/data/scoreboard.json', {
      headers: {Authorization: 'Bearer ' + token, Accept: 'application/vnd.github.raw'}, muteHttpExceptions: true});
    if (r.getResponseCode() !== 200) return null;
    const s = JSON.parse(r.getContentText());
    delete s.by_day;                                   // 手機版只要總結，每日明細留給專題報告
    (s.accounts || []).forEach(a => delete a.curve);
    cache.put('score', JSON.stringify(s), 1800);       // 30 分鐘重讀一次（一天只更新一次）
    return s;
  } catch (e) {
    return null;
  }
}

/** 每日趨勢清單（雲端 data/trend_list.json，收盤後由 trend_list.py 更新）。讀不到就回 null。 */
function trendList_() {
  const cache = CacheService.getScriptCache();
  const hit = cache.get('trend');
  if (hit) return JSON.parse(hit);
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) return null;
  try {
    const r = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/contents/data/trend_list.json', {
      headers: {Authorization: 'Bearer ' + token, Accept: 'application/vnd.github.raw'}, muteHttpExceptions: true});
    if (r.getResponseCode() !== 200) return null;
    const t = JSON.parse(r.getContentText());
    cache.put('trend', JSON.stringify(t), 1800);
    return t;
  } catch (e) {
    return null;
  }
}

/** Kronos 預測（使用者電腦每天 05:30 產生，雲端 data/kronos_pred.json）：觀察股的方向、20 天路徑與近 60 根 K 線。 */
function kronosPred_() {
  const cache = CacheService.getScriptCache();
  const hit = cache.get('kronos');
  if (hit) return JSON.parse(hit);
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) return null;
  try {
    const r = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/contents/data/kronos_pred.json', {
      headers: {Authorization: 'Bearer ' + token, Accept: 'application/vnd.github.raw'}, muteHttpExceptions: true});
    if (r.getResponseCode() !== 200) return null;
    const k = JSON.parse(r.getContentText());
    const s = JSON.stringify(k);
    if (s.length < 90000) cache.put('kronos', s, 900);
    return k;
  } catch (e) {
    return null;
  }
}

function num_(v) {
  const n = parseFloat(v);
  return isFinite(n) ? n : null;
}

const SHORT = {t00: '加權指數', o00: '櫃買指數'};

function misQuotes_(codes) {
  const ch = [];
  codes.forEach(c => { ch.push('tse_' + c + '.tw'); ch.push('otc_' + c + '.tw'); });
  ch.push('tse_t00.tw', 'otc_o00.tw');
  const url = 'https://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&ex_ch=' + encodeURIComponent(ch.join('|'));
  const d = JSON.parse(UrlFetchApp.fetch(url, {headers: UA, muteHttpExceptions: true}).getContentText());
  const out = {}, names = {};
  (d.msgArray || []).forEach(x => {
    if (!x.c) return;
    const prev = num_(x.y);
    // z 是最後成交價；那一瞬間沒成交時是 "-"，改用前一筆成交（pz）、買進第一檔、再不行用開盤價
    let px = num_(x.z);
    if (px === null) px = num_(x.pz);
    if (px === null && x.b) px = num_(String(x.b).split('_')[0]);
    if (px === null) px = num_(x.o);
    const name = SHORT[x.c] || (x.n || x.c).replace('*', '');
    names[x.c] = [name, x.ex];
    out[x.c] = {code: x.c, name: name, market: x.ex === 'otc' ? '上櫃' : '上市',
                price: px, prev: prev, open: num_(x.o), high: num_(x.h), low: num_(x.l), vol: num_(x.v),
                chg: px !== null && prev ? (px / prev - 1) * 100 : null, time: x.t || '',
                upLimit: num_(x.u), downLimit: num_(x.w)};
  });
  if (Object.keys(names).length) CacheService.getScriptCache().put('tw_names', JSON.stringify(names), 21600);
  return out;
}

/** 備援：證交所 MIS 擋掉 Google 主機時，改抓 Yahoo 的台股報價（.TW 上市、.TWO 上櫃）。 */
function yahooTW_(codes) {
  const known = JSON.parse(CacheService.getScriptCache().get('tw_names') || '{}');
  const syms = [];
  codes.forEach(c => {
    if (c === 't00') syms.push([c, '^TWII']);
    else if (c === 'o00') syms.push([c, '^TWOII']);
    else if (known[c] && known[c][1] === 'otc') syms.push([c, c + '.TWO']);
    else if (known[c]) syms.push([c, c + '.TW']);
    else { syms.push([c, c + '.TW']); syms.push([c, c + '.TWO']); }
  });
  const res = UrlFetchApp.fetchAll(syms.map(s => ({url: 'https://query1.finance.yahoo.com/v8/finance/chart/' +
    encodeURIComponent(s[1]) + '?range=1d&interval=5m', headers: UA, muteHttpExceptions: true})));
  const out = {};
  res.forEach((r, i) => {
    const c = syms[i][0];
    if (out[c]) return;
    try {
      const m = JSON.parse(r.getContentText()).chart.result[0].meta;
      if (!m.regularMarketPrice) return;
      const px = m.regularMarketPrice, prev = m.chartPreviousClose;
      out[c] = {code: c, name: SHORT[c] || (known[c] ? known[c][0] : c), market: /\.TWO$/.test(syms[i][1]) ? '上櫃' : '上市',
                price: px, prev: prev, high: m.regularMarketDayHigh || null, low: m.regularMarketDayLow || null,
                vol: m.regularMarketVolume ? m.regularMarketVolume / 1000 : null, chg: prev ? (px / prev - 1) * 100 : null,
                time: Utilities.formatDate(new Date(m.regularMarketTime * 1000), 'Asia/Taipei', 'HH:mm') + '（Yahoo）',
                upLimit: prev ? prev * 1.1 * 0.9999 : null, downLimit: prev ? prev * 0.9 * 1.0001 : null};
    } catch (e) {}
  });
  return out;
}

function twQuotes_(codes) {
  let out = {};
  try { out = misQuotes_(codes); } catch (e) {}
  const missing = codes.concat(['t00', 'o00']).filter(c => !out[c] || out[c].price === null);
  if (missing.length) Object.assign(out, yahooTW_(missing));
  if (!Object.keys(out).length) throw new Error('台股報價兩個來源都抓不到');
  return out;
}

function txQuote_() {
  const t = tpeNow_(), hm = t.getUTCHours() * 100 + t.getUTCMinutes();
  const day = hm >= 845 && hm < 1345;
  const r = UrlFetchApp.fetch('https://mis.taifex.com.tw/futures/api/getQuoteList', {
    method: 'post', contentType: 'application/json', headers: UA, muteHttpExceptions: true,
    payload: JSON.stringify({MarketType: day ? '0' : '1', SymbolType: 'F', KindID: '1', CID: 'TXF', ExpireMonth: '',
                             RowSize: '全部', PageNo: '', SortColumn: '', AscDesc: 'A'})});
  const q = (JSON.parse(r.getContentText()).RtData.QuoteList || [])
    .find(x => (x.DispCName || '').indexOf('臺指期') === 0 && x.CLastPrice && x.CRefPrice);
  if (!q) return null;
  const px = num_(q.CLastPrice), ref = num_(q.CRefPrice);
  return {name: '台指期' + (day ? '' : '夜盤'), price: px, chg: (px / ref - 1) * 100, time: q.CTime || ''};
}

function usQuotes_() {
  const reqs = US.map(s => ({url: 'https://query1.finance.yahoo.com/v8/finance/chart/' + encodeURIComponent(s[0]) +
                                  '?range=1d&interval=5m', headers: UA, muteHttpExceptions: true}));
  return UrlFetchApp.fetchAll(reqs).map((r, i) => {
    try {
      const m = JSON.parse(r.getContentText()).chart.result[0].meta;
      const stale = Date.now() / 1000 - (m.regularMarketTime || 0) > 3 * 3600;
      return {name: US[i][1], price: m.regularMarketPrice, chg: (m.regularMarketPrice / m.chartPreviousClose - 1) * 100,
              stale: stale};
    } catch (e) {
      return {name: US[i][1], price: null, chg: null};
    }
  });
}

function news_(names) {
  const items = [];
  const reqs = [{url: 'https://api.cnyes.com/media/api/v1/newslist/category/headline?limit=30', headers: UA,
                 muteHttpExceptions: true}];
  const q = names.map(n => '"' + n + '"').join(' OR ');
  if (q) reqs.push({url: 'https://news.google.com/rss/search?q=' + encodeURIComponent(q + ' when:2d') +
                         '&hl=zh-TW&gl=TW&ceid=TW:zh-Hant', headers: UA, muteHttpExceptions: true});
  reqs.push({url: 'https://api.cnyes.com/media/api/v1/newslist/category/tw_stock?limit=30', headers: UA, muteHttpExceptions: true});
  const res = UrlFetchApp.fetchAll(reqs);
  const cnyes = x => ({
    t: x.publishAt * 1000, title: x.title, link: 'https://news.cnyes.com/news/id/' + x.newsId, src: '鉅亨網',
    summary: String(x.summary || '').replace(/<[^>]+>/g, '').replace(/&#10;/g, '\n').split('\n').map(s => s.trim()).filter(Boolean).slice(0, 3),
    stocks: (x.stock || []).map(s => String(s.code || s))});
  [res[0], res[res.length - 1]].forEach(r => {
    try { JSON.parse(r.getContentText()).items.data.forEach(x => items.push(cnyes(x))); } catch (e) {}
  });
  if (res.length > 2) {
    try {
      const doc = XmlService.parse(res[1].getContentText());
      doc.getRootElement().getChild('channel').getChildren('item').slice(0, 30).forEach(it => {
        const src = it.getChildText('source') || '';
        items.push({t: new Date(it.getChildText('pubDate')).getTime(),
                    title: it.getChildText('title').replace(new RegExp('\\s+-\\s+' + src.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '$'), ''),
                    link: it.getChildText('link'), src: src});
      });
    } catch (e) {}
  }
  const seen = {}, out = [];
  items.sort((a, b) => b.t - a.t).forEach(n => {
    const key = n.title.replace(/[^一-鿿A-Za-z0-9]/g, '').slice(0, 16);
    if (seen[key]) return;
    seen[key] = 1;
    n.mine = names.filter(nm => n.title.indexOf(nm) >= 0);
    n.summary = n.summary || [];
    out.push(n);
  });
  return out.filter(n => n.mine.length).slice(0, 5).concat(out.filter(n => !n.mine.length).slice(0, 7));
}

// ---------------------------------------------------------------- AI 判讀（免費 Gemini）
const AI_SYSTEM = '你是台股新聞分析助理，讀者是一位台灣散戶，用繁體中文、口語、精簡。\n' +
  '每則新聞請給：points（2～3 點重點，每點一句話，講事實與數字，不要重複標題）、' +
  'impact（對台股大盤和讀者觀察股可能的影響，一到兩句；沒有明顯關聯就說「對大盤和你的觀察股影響不大」，不要硬湊）、' +
  'direction（偏多／偏空／中性）。最後 overall：用一兩句話說目前最需要注意的事。不要給買賣建議或目標價。\n' +
  '只回傳 JSON：{"items":[{"id":0,"points":["…"],"impact":"…","direction":"偏多|偏空|中性"}],"overall":"…"}';

function geminiModels_(key) {
  const cache = CacheService.getScriptCache();
  const hit = cache.get('gem_models');
  if (hit) return JSON.parse(hit);
  let names = [];
  try {
    const r = UrlFetchApp.fetch('https://generativelanguage.googleapis.com/v1beta/models?pageSize=200',
                                {headers: {'x-goog-api-key': key}, muteHttpExceptions: true});
    names = (JSON.parse(r.getContentText()).models || [])
      .filter(m => (m.supportedGenerationMethods || []).indexOf('generateContent') >= 0 && m.name.indexOf('flash') >= 0 &&
                   !/embedding|image|tts|audio|live|lite/.test(m.name))
      .map(m => m.name.split('/')[1]);
  } catch (e) {}
  names = names.concat(['gemini-flash-latest', 'gemini-2.5-flash']).filter((v, i, a) => a.indexOf(v) === i).slice(0, 4);
  cache.put('gem_models', JSON.stringify(names), 21600);   // 6 小時重查一次（Google 會改模型名稱）
  return names;
}

/** 把新聞交給 Gemini 寫重點與影響。同一批新聞 20 分鐘內只問一次，免費額度用不完。失敗就回 null，頁面照樣顯示標題。 */
function aiNotes_(news, watch, cacheOnly) {
  const key = PropertiesService.getScriptProperties().getProperty('GEMINI_API_KEY');
  if (!key || !news.length) return null;
  const cache = CacheService.getScriptCache();
  const sig = Utilities.base64EncodeWebSafe(Utilities.computeDigest(Utilities.DigestAlgorithm.MD5,
                news.map(n => n.title).join('|'), Utilities.Charset.UTF_8));
  const hit = cache.get('ai_' + sig);
  if (hit) return JSON.parse(hit);
  if (cacheOnly) return null;                          // 頁面先出現，Gemini 由 warmNotes() 背景去問
  const payload = {觀察股: watch.map(w => w.code + ' ' + w.name),
                   新聞: news.map((n, i) => ({id: i, 標題: n.title, 來源: n.src, 內文重點: n.summary}))};
  for (const model of geminiModels_(key)) {
    const body = {systemInstruction: {parts: [{text: AI_SYSTEM}]},
                  contents: [{role: 'user', parts: [{text: JSON.stringify(payload)}]}],
                  generationConfig: {responseMimeType: 'application/json', temperature: 0.2}};
    if (/2\.5|latest/.test(model)) body.generationConfig.thinkingConfig = {thinkingBudget: 0};
    try {
      const r = UrlFetchApp.fetch('https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent', {
        method: 'post', contentType: 'application/json', headers: {'x-goog-api-key': key},
        payload: JSON.stringify(body), muteHttpExceptions: true});
      if (r.getResponseCode() !== 200) continue;
      const data = JSON.parse(JSON.parse(r.getContentText()).candidates[0].content.parts[0].text);
      cache.put('ai_' + sig, JSON.stringify(data), 1200);
      return data;
    } catch (e) {}
  }
  return null;
}

/** 頁面拿到資料後如果新聞還沒有 AI 重點，再呼叫這個：問 Gemini、存快取，下次 getData 就有。 */
function warmNotes() {
  const w = watchCodes_();
  let tw = {};
  try { tw = twQuotes_(w.codes); } catch (e) {}
  const watch = w.codes.map(c => tw[c] || {code: c, name: c, price: null});
  const news = news_(watch.map(x => x.name).filter(n => n && !/^\d+$/.test(n)));
  const ai = aiNotes_(news, watch);
  CacheService.getScriptCache().remove('data');
  return !!ai;
}

/** 頁面每次更新呼叫這個。結果快取 15 秒，連按重新整理也不會一直打資料來源。 */
function getData() {
  const cache = CacheService.getScriptCache();
  const hit = cache.get('data');
  if (hit) return hit;
  const w = watchCodes_();
  const out = {updated: Date.now(), source: w.source, errors: []};
  let tw = {};
  try { tw = twQuotes_(w.codes); } catch (e) { out.errors.push('台股報價'); }
  out.index = ['t00', 'o00'].map(c => tw[c]).filter(Boolean);
  out.watch = w.codes.map(c => tw[c] || {code: c, name: c, price: null});
  try { out.tx = txQuote_(); } catch (e) { out.errors.push('台指期'); }
  try {
    const p = morningPred_();
    const today = Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd');
    if (p && p.date === today) out.pred = {index: p.index || null, stocks: p.stocks || {}, calib: p.open_calib || null};
  } catch (e) {}
  try { out.alerts = priceAlerts_(); } catch (e) { out.alerts = []; }
  try { out.score = scoreboard_(); } catch (e) { out.score = null; }
  try { out.trend = trendList_(); } catch (e) { out.trend = null; }
  try { out.kronos = kronosPred_(); } catch (e) { out.kronos = null; }
  try { out.us = usQuotes_(); } catch (e) { out.errors.push('美股'); out.us = []; }
  try { out.news = news_(out.watch.map(x => x.name).filter(n => n && !/^\d+$/.test(n))); } catch (e) { out.errors.push('新聞'); out.news = []; }
  try {
    const ai = aiNotes_(out.news, out.watch, true);
    if (!ai && out.news.length) out.aiPending = true;
    if (ai) {
      out.overall = ai.overall || '';
      (ai.items || []).forEach(x => { const n = out.news[x.id]; if (n) { n.points = x.points; n.impact = x.impact; n.dir = x.direction; } });
      // 沒影響的一般新聞拿掉（觀察股的新聞一律保留）
      out.news = out.news.filter(n => n.mine.length || !n.impact ||
        (!/對大盤和你的觀察股(都)?(影響不大|沒有明顯|無明顯|無直接)/.test(n.impact) &&
         (n.dir === '偏多' || n.dir === '偏空' || !/影響不大|沒有明顯|無明顯|無直接/.test(n.impact))));
    }
  } catch (e) { out.errors.push('新聞判讀'); }
  const s = JSON.stringify(out);
  cache.put('data', s, 15);
  return s;
}


/** ===== 到價提醒／模擬條件單：手機版自己新增、刪除，寫回 GitHub 的 data/price_alerts.json ===== */
function alertKey_(a) {
  return a.id || (a.code + '-' + (a.below != null ? 'b' + a.below : 'a' + a.above));
}

function ghFile_(path) {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('沒有設定 GITHUB_TOKEN');
  const r = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/contents/' + path, {
    headers: {Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json'}, muteHttpExceptions: true});
  if (r.getResponseCode() === 404) return {sha: null, data: []};
  if (r.getResponseCode() !== 200) throw new Error('讀取失敗（' + r.getResponseCode() + '）');
  const j = JSON.parse(r.getContentText());
  const b64 = j.content.split(String.fromCharCode(10)).join('');
  return {sha: j.sha, data: JSON.parse(Utilities.newBlob(Utilities.base64Decode(b64)).getDataAsString('UTF-8'))};
}

function ghSave_(path, data, sha, msg) {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  const body = {message: msg, content: Utilities.base64Encode(JSON.stringify(data, null, 2), Utilities.Charset.UTF_8)};
  if (sha) body.sha = sha;
  const r = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/contents/' + path, {
    method: 'put', contentType: 'application/json', payload: JSON.stringify(body), muteHttpExceptions: true,
    headers: {Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json'}});
  const c = r.getResponseCode();
  if (c === 403 || c === 404) throw new Error('GitHub 權杖還沒有寫入權限（' + c + '），請照 Claude 給的步驟開權限');
  if (c === 409) throw new Error('剛好有別的程式在改這份清單，請再按一次');
  if (c !== 200 && c !== 201) throw new Error('寫入失敗（' + c + '）');
}

function tickOf_(p, code) {
  if (code.indexOf('00') === 0) return p < 50 ? 0.01 : 0.05;
  return p < 10 ? 0.01 : p < 50 ? 0.05 : p < 100 ? 0.1 : p < 500 ? 0.5 : p < 1000 ? 1 : 5;
}

function clearAlertCache_() {
  const cache = CacheService.getScriptCache();
  cache.remove('alerts');
  cache.remove('data');
}

/** 手機版「新增」按鈕。o = {code, dir: below|above, price, action: notify|buy|sell, shares} */
function saveAlert(o) {
  try {
    const code = String(o.code || '').trim().toUpperCase();
    if (!/^[0-9]{4,6}[A-Z]?$/.test(code)) return {ok: false, msg: '股票代號不對（例如 1802）'};
    let price = Number(o.price);
    if (!(price > 0)) return {ok: false, msg: '價格要大於 0'};
    const t = tickOf_(price, code);
    price = Math.round(Math.round(price / t) * t * 100) / 100;      // 取到市場上真的會出現的價位
    const action = ['notify', 'buy', 'sell'].indexOf(o.action) >= 0 ? o.action : 'notify';
    const shares = Math.floor(Number(o.shares) || 0);
    if (action !== 'notify' && !(shares > 0 && shares <= 1000000)) return {ok: false, msg: '模擬買賣要填股數（1 股以上）'};
    const f = ghFile_('data/price_alerts.json');
    const a = {id: 'a' + Date.now(), code: code, action: action, done: '',
               created: Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd HH:mm')};
    if (o.dir === 'above') a.above = price; else a.below = price;
    if (action !== 'notify') a.shares = shares;
    f.data.push(a);
    ghSave_('data/price_alerts.json', f.data, f.sha, 'Price alert set on the phone: ' + code);
    clearAlertCache_();
    return {ok: true, msg: '已設定：' + code + (o.dir === 'above' ? ' 漲到 ' : ' 跌到 ') + price +
            (action === 'notify' ? ' 通知' : (action === 'buy' ? ' 模擬買進 ' : ' 模擬賣出 ') + shares + ' 股')};
  } catch (e) {
    return {ok: false, msg: String(e.message || e)};
  }
}

/** 手機版「刪除」按鈕。 */
function removeAlert(key) {
  try {
    const f = ghFile_('data/price_alerts.json');
    const left = f.data.filter(a => alertKey_(a) !== key);
    if (left.length === f.data.length) return {ok: false, msg: '找不到這個設定（可能已經刪掉了）'};
    ghSave_('data/price_alerts.json', left, f.sha, 'Price alert removed on the phone');
    clearAlertCache_();
    return {ok: true, msg: '已刪除'};
  } catch (e) {
    return {ok: false, msg: String(e.message || e)};
  }
}
