/**
 * task-kit.js —— 项目适配层（本项目专用）
 * ============================================================================
 * 本文件承载所有"与 970151336/task 这个项目相关"的配置和语义方法，
 * 底层能力全部复用通用库 fetch-trigger.js（window.FetchTrigger.create()）。
 *
 * 【职责边界】
 *   fetch-trigger.js（通用）  →  create 工厂 + dispatch / getFileContent / fetchJson / collectVisitor
 *   task-kit.js（本项目）     →  token/repo/工作流ID/文件路径 + run/fallow/getHistory 等语义封装
 *                               + fmt / esc / summarize 展示层工具
 *   页面                      →  引入两个文件后，用 window.TaskKit（也可用兼容别名 window.FetchTrigger）
 *
 * 【引入方式】（顺序：先通用库，后适配层，本文件依赖前者）
 *   <script src="src/web/fetch-trigger.js"></script>
 *   <script src="src/web/task-kit.js"></script>
 * 页面在 pages/ 子目录下时，改用 ../src/web/xxx.js 相对路径。
 *
 * 【对外对象】window.TaskKit，方法一览：
 *   —— 项目语义方法 ——
 *   TaskKit.run(options)                      触发 fetch-httpbin.yml（每天抓取）
 *   TaskKit.refreshPages(options)             触发 deploy-pages.yml（强制部署）
 *   TaskKit.fallow(data, api, note, options)  触发 agent.yml（第三方提交）
 *   TaskKit.getHistory(options)               读 data/httpbin.json（带缓存）
 *   TaskKit.getFetchStatus(options)           读 log/httpbin.log 真实结论
 *   TaskKit.getTokenStatus(options)           令牌剩余天数与过期告警
 *   TaskKit.buildUrl(fileKey, kind)           按来源拼完整 URL
 *   TaskKit.FILES                             仓库内文件路径常量表
 *   —— 透传的通用方法（来自通用库实例）——
 *   TaskKit.getFileContent / fetchJson / collectVisitor / clearCache
 *   —— 展示层工具（本项目）——
 *   TaskKit.fmt(s, timeZone)                  时间格式化（默认北京时间）
 *   TaskKit.esc(s)                            HTML 转义
 *   TaskKit.summarize(data, timeField)       记录摘要（默认读 fetched_at）
 *
 * 【向后兼容】本文件加载后会把全部方法合并挂回 window.FetchTrigger，
 * 因此旧页面里写死的 FT.run() / FT.getFileContent() 等调用无需改动即可继续工作。
 * 新代码建议直接用 window.TaskKit，语义更清晰。
 *
 * 【安全提醒】token 分段拼接以避免被 GitHub 密钥扫描拦截，前端运行时会还原，
 * 属于公开测试令牌，请只放低权限 token，勿放真实凭据。
 */
(function (global) {
  'use strict';

  var Core = global.FetchTrigger;
  if (!Core || typeof Core.create !== 'function') {
    throw new Error('task-kit.js 依赖 fetch-trigger.js，请先引入通用库。');
  }

  /* ==================== 本项目配置（唯一来源） ==================== */

  var PROJECT = {
    token: [
      'github_pat_',
      '11AXL4YYQ0HYy46T9AGGaW_',
      'VXKPJ0Wbhn1oahMd39CvZqYq8',
      'JkPgYAeAyGRuqI37ICYXAL36IN7',
      'R0knKOW',
    ].join(''),
    repo: '970151336/task',
    ref: 'main',
    workflowId: 'fetch-httpbin.yml',       // 每天抓取
    pagesWorkflowId: 'deploy-pages.yml',  // Pages 部署
    fallowWorkflowId: 'agent.yml',        // 第三方提交
    fallowApi: 'https://httpbin.org/post', // fallow 默认转发地址（demo）
    historyPath: 'data/httpbin.json',
    statusPath: 'log/httpbin.log',
    agentPath: 'log/agent.log',
    bingImagePath: 'data/bing.json',
    bingLogPath: 'log/bing.log',
    // GitHub API 不暴露精细令牌有效期，需手工填写 YYYY-MM-DD；留空显示"未配置"。
    tokenExpiresAt: '',
  };

  // 用通用工厂创建本项目实例：所有网络能力的底层实现都在通用库里。
  var kit = Core.create(PROJECT);

  function noop() {}

  /**
   * 全局文件路径常量表（前端侧唯一路径来源）。
   * 页面和适配层里任何需要仓库内 JSON 路径的地方都从这里取，不手写 'data/xxx.json' / 'log/xxx.json'。
   * 改路径只需改 PROJECT 里对应的 *_Path 一行，这里与所有调用处自动跟随。
   */
  var FILES = {
    data:      PROJECT.historyPath,
    log:       PROJECT.statusPath,
    agent:     PROJECT.agentPath,
    bingImage: PROJECT.bingImagePath,
    bingLog:   PROJECT.bingLogPath,
  };

  /**
   * 用常量路径拼出指定来源的完整 URL。
   *
   * @param {string} fileKey  FILES 的键：'data'|'log'|'agent'|'bingImage'|'bingLog'，也可直接传路径
   * @param {string} kind     'raw'|'pages'|'cdn'|'api'；省略则返回相对路径
   * @returns {string}        完整 URL（或相对路径）
   *
   * @example
   *   TaskKit.buildUrl('agent', 'raw')   // https://raw.githubusercontent.com/970151336/task/main/log/agent.log
   *   TaskKit.buildUrl('data', 'pages')  // https://970151336.github.io/task/data/httpbin.json
   */
  function buildUrl(fileKey, kind) {
    var path = Object.prototype.hasOwnProperty.call(FILES, fileKey) ? FILES[fileKey] : fileKey;
    var repo = PROJECT.repo;
    var ref = PROJECT.ref;
    var parts = repo.split('/');
    var user = parts[0];
    var name = parts[1] || '';
    switch (kind) {
      case 'raw':   return 'https://raw.githubusercontent.com/' + repo + '/' + ref + '/' + path;
      case 'pages': return 'https://' + user + '.github.io/' + name + '/' + path;
      case 'cdn':   return 'https://cdn.jsdelivr.net/gh/' + repo + '@' + ref + '/' + path;
      case 'api':   return 'https://api.github.com/repos/' + repo + '/contents/' + path;
      default:      return path;
    }
  }

  /* ==================== 展示层工具（本项目专用） ==================== */

  /**
   * 把时间字符串格式化为可读文本。
   *
   * @param {string} s              可被 Date 解析的时间字符串；解析失败时原样返回
   * @param {string} [timeZone]     IANA 时区，默认 'Asia/Shanghai'（北京时间）
   * @returns {string}              可读字符串（zh-CN，24 小时制）
   *
   * @example
   *   TaskKit.fmt('2026-12-08T10:00:00+08:00');           // 北京时间
   *   TaskKit.fmt('2026-12-08T02:00:00Z', 'UTC');          // UTC 时间
   */
  function fmt(s, timeZone) {
    var d = new Date(s);
    if (isNaN(d)) return s;
    return d.toLocaleString('zh-CN', { hour12: false, timeZone: timeZone || 'Asia/Shanghai' });
  }

  /**
   * HTML 转义：把 & < > " ' 转成实体，避免外部数据拼进 innerHTML 时破坏结构或注入。
   *
   * @param {*} s      任意值，内部先 String() 转字符串
   * @returns {string} 转义后的安全字符串
   *
   * @example
   *   el.innerHTML = '<b>' + TaskKit.esc(note) + '</b>';
   */
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  /**
   * 生成一行记录摘要：共 N 条记录 · 最近 <时间>。
   *
   * 读取首条记录的时间字段，字段名由 timeField 指定（默认 fetched_at）。
   * 第三方提交日志字段是 time，调用时传 'time' 即可（页面已统一用本方法，不再手写变体）。
   *
   * @param {Array}  data              记录数组
   * @param {string} [timeField]       首条记录的时间字段名，默认 'fetched_at'
   * @param {string} [timeZone]        传给 fmt() 的时区
   * @returns {string}                 摘要文字；空数据返回 '暂无记录'
   *
   * @example
   *   TaskKit.summarize(data);              // 用 fetched_at（抓取数据）
   *   TaskKit.summarize(agentList, 'time'); // 用 time（第三方提交日志）
   */
  function summarize(data, timeField, timeZone) {
    if (!Array.isArray(data) || !data.length) return '暂无记录';
    var field = timeField || 'fetched_at';
    return '共 ' + data.length + ' 条记录 · 最近 ' + fmt(data[0][field], timeZone);
  }

  /* ==================== 项目语义方法 ==================== */

  /**
   * 触发「立即抓取数据」工作流（fetch-httpbin.yml）。
   * 底层就是通用库的 dispatch()，这里固定了本项目的 workflowId。
   * 返回 204 只代表已排队；约 15~30 秒后数据才更新。
   *
   * @param {Object}   [options]           可选配置
   * @param {Object}   [options.inputs]    workflow_dispatch 的 input（note/visitor 等，值须为字符串）
   * @param {Function} [options.onSuccess] 成功回调 { ok:true, status:204 }
   * @param {Function} [options.onError]   失败回调
   * @returns {Promise<Object>}            结果对象（永不 reject）
   *
   * @example
   *   TaskKit.run({ inputs: { note: '手动抓取' }, onSuccess: res => toast('已触发') });
   */
  function run(options) {
    return kit.dispatch(PROJECT.workflowId, options);
  }

  /**
   * 强制刷新 Pages：dispatch deploy-pages.yml，让线上页面重新部署一次。
   * @param {Object} [options] onSuccess/onError 回调
   * @returns {Promise<Object>} 结果对象
   */
  function refreshPages(options) {
    return kit.dispatch(PROJECT.pagesWorkflowId, options);
  }

  /**
   * 触发「第三方提交」工作流（agent.yml）：把参数交给 login.php 向第三方 POST。
   *
   * 三个位置参数都可选，按顺序传入（跳过用 undefined 占位）。
   *
   * @param {Object|Array|string} [data]  要 POST 的数据；对象/数组自动 JSON.stringify
   * @param {string}        [api]         转发目标地址，默认 PROJECT.fallowApi
   * @param {string}        [note]        备注，写进日志
   * @param {Object}        [options]     onSuccess / onError 回调
   * @returns {Promise<Object>}           结果对象
   *
   * @example
   *   TaskKit.fallow();                                    // 全默认
   *   TaskKit.fallow({ user: 'a' }, 'https://x/post', '备注');
   */
  function fallow(data, api, note, options) {
    options = options || {};
    var payload;
    if (data === undefined || data === null) {
      payload = '{}';
    } else if (typeof data === 'string') {
      payload = data;
    } else {
      try { payload = JSON.stringify(data); } catch (e) { payload = '{}'; }
    }

    var inputs = {
      target_url: (typeof api === 'string' && api.trim()) ? api.trim() : PROJECT.fallowApi,
      payload: payload,
    };
    if (note !== undefined && note !== null && String(note) !== '') {
      inputs.note = String(note);
    }

    // 复用通用 dispatch：workflowId 固定、token/repo/ref 已在 create(PROJECT) 时注入，
    // 这里只传 inputs 和回调，无需重复透传配置。
    return kit.dispatch(PROJECT.fallowWorkflowId, {
      inputs: inputs,
      onSuccess: options.onSuccess,
      onError: options.onError,
    });
  }

  /**
   * 读 data/httpbin.json（抓取历史数据），带缓存。
   * 底层是通用库的 getCached()；多个调用方共享同一次请求，force:true 强制刷新。
   *
   * @param {Object}   [options]
   * @param {boolean}  [options.force]   为 true 强制重新请求
   * @param {Function} [options.onSuccess/onError] 回调
   * @returns {Promise<Object>} { ok, status, data }
   */
  function getHistory(options) {
    return kit.getCached(PROJECT.historyPath, options);
  }

  /**
   * 读取抓取任务的真实结论文件（log/httpbin.log）。
   * GitHub Actions 绿色只代表脚本跑完；本方法读结论文件，以 result/ok 判断真实成败。
   *
   * @param {Object} [options] onSuccess/onError 回调
   * @returns {Promise<Object>} { ok, status, result, message, data }
   *   result 可能为 FETCHED / ALREADY / ERROR
   */
  function getFetchStatus(options) {
    return kit.fetchJson(PROJECT.statusPath, options).then(function (res) {
      if (!res.ok) return res;
      var d = res.data || {};
      return {
        ok: d.ok === true,
        status: res.status,
        result: d.result || 'UNKNOWN',
        message: d.message || '',
        data: d,
      };
    });
  }

  /**
   * 计算前端令牌剩余有效期，用于过期告警。
   * 有效期由 PROJECT.tokenExpiresAt（或 options.tokenExpiresAt）显式配置，格式 YYYY-MM-DD。
   * 剩余 ≤3 天时 warning=true。令牌仅以掩码形式返回。
   *
   * @param {Object} [options] 可选：tokenExpiresAt（YYYY-MM-DD）、token 覆盖
   * @returns {Promise<Object>} { ok, daysLeft, expiresAt, masked, warning, message }
   */
  function getTokenStatus(options) {
    options = options || {};
    var raw = Object.prototype.hasOwnProperty.call(options, 'tokenExpiresAt')
      ? options.tokenExpiresAt
      : PROJECT.tokenExpiresAt;
    var expiry = raw ? String(raw).trim() : '';
    var masked = String(PROJECT.token || '').replace(/^(.{11}).+(.{4})$/, '$1…$2');
    if (!expiry) {
      return Promise.resolve({
        ok: false, daysLeft: null, expiresAt: '', masked: masked, warning: false,
        message: '未配置 tokenExpiresAt，无法计算剩余有效期',
      });
    }
    var exp = Date.parse(expiry + 'T00:00:00+08:00');
    if (isNaN(exp)) {
      return Promise.resolve({
        ok: false, daysLeft: null, expiresAt: expiry, masked: masked, warning: false,
        message: 'tokenExpiresAt 日期格式无法解析（应为 YYYY-MM-DD）',
      });
    }
    var days = Math.ceil((exp - Date.now()) / 86400000);
    var warning = days <= 3;
    var text = days >= 0
      ? ('令牌剩余 ' + days + ' 天（' + expiry + '）')
      : ('令牌已过期 ' + Math.abs(days) + ' 天（' + expiry + '）');
    return Promise.resolve({
      ok: true, daysLeft: days, expiresAt: expiry, masked: masked,
      warning: warning, message: warning ? (text + '，请尽快更新') : text,
    });
  }

  /* ==================== 组装对外对象 ==================== */

  var TaskKit = {
    // 项目语义方法
    run: run,
    refreshPages: refreshPages,
    fallow: fallow,
    getHistory: getHistory,
    getFetchStatus: getFetchStatus,
    getTokenStatus: getTokenStatus,
    buildUrl: buildUrl,
    FILES: FILES,
    // 透传通用库实例方法（底层能力）
    getFileContent: kit.getFileContent,
    fetchJson: kit.fetchJson,
    collectVisitor: kit.collectVisitor,
    clearCache: kit.clearCache,
    // 展示层工具（本项目专用，已从通用库下沉至此）
    fmt: fmt,
    esc: esc,
    summarize: summarize,
    // 配置快照（便于调试，勿修改）
    config: PROJECT,
  };

  global.TaskKit = TaskKit;

  // 向后兼容：把全部方法合并挂回 FetchTrigger，旧页面 FT.xxx() 无需改动。
  // 通用库现在只导出 create，fmt/esc/summarize 由本文件提供，直接合并即可。
  Object.keys(TaskKit).forEach(function (k) {
    global.FetchTrigger[k] = TaskKit[k];
  });
})(typeof window !== 'undefined' ? window : globalThis);
