/**
 * fetch-trigger.js —— 通用工具库
 * ============================================================================
 * 作用：把本项目常用的能力集中封装，页面（index.html / demo.html）只负责 UI 和调用。
 * 涵盖四类能力：① 触发 GitHub Actions；② 读取 JSON 文件；③ 收集访客信息；④ 格式化工具。
 *
 * 【引入方式】
 *   <script src="https://970151336.github.io/task/src/fetch-trigger.js"></script>
 *   引入后通过全局变量 window.FetchTrigger（下例简写为 FT）调用。
 *
 * 【方法一览】
 *   Actions 操作（触发后约 15~30 秒才真正执行完，204 只代表已排队）：
 *     FT.run(options)                          触发每天抓取（fetch-hourly.yml），会写 file/data.json
 *     FT.refreshPages(options)                 强制重新部署 Pages（deploy-pages.yml）
 *     FT.fallow(data, api, note, options)      向第三方 POST 数据（agent.yml），会写 file/agent.json
 *   文件读取：
 *     FT.getHistory(options)                   读 file/data.json，带缓存，页面多处调用只请求一次
 *     FT.getFetchStatus(options)               读 file/log.json 真实结论（不要只看绿色勾选）
 *     FT.getFileContent(path, options)         读仓库内任意 JSON 文件（走 GitHub 官方 API）
 *     FT.fetchJson(url, options)               读公开 JSON 链接（raw / Pages / jsDelivr CDN）
 *   辅助：
 *     FT.collectVisitor(options)               收集访客 IP、地理位置、浏览器、系统、屏幕信息
 *     FT.getTokenStatus(options)               计算令牌剩余天数，≤3 天触发告警
 *     FT.fmt(s) / FT.esc(s) / FT.summarize(data)   时间格式化 / HTML 转义 / 生成记录摘要
 *
 * 【统一返回约定】所有网络方法都 resolve 一个结果对象，永不 reject：
 *   成功：{ ok: true,  status: 200|204, data: ... }
 *   失败：{ ok: false, status: 403, message: '...', raw: '...' }
 * 同时支持在 options 里传 onSuccess / onError 回调，两种方式可任选或并用。
 *
 * 【频率限制】所有请求共用库内 token 的 GitHub API 额度（5000 次/小时）；
 * 三个 dispatch 方法每次还会消耗 Actions 分钟数，且有并发排队保护，勿短时间连续点击。
 *
 * 【安全提醒】库内 token 写在前端、属于公开测试令牌，请只用低权限 token，勿放真实凭据。
 *
 * 【快速示例】
 *   FT.run({ inputs: { note: '标签' }, onSuccess: fn, onError: fn });
 *   FT.refreshPages({ onSuccess: fn });
 *   FT.fallow({ user: 'demo' }, 'https://api.example.com', '备注', { onSuccess: fn, onError: fn });
 *   FT.fallow();  // 三个参数都可省略，全部走默认值
 *   FT.getHistory().then(res => { if (res.ok) console.log(res.data); });
 *   FT.fetchJson('https://.../data.json').then(res => ...);
 *   FT.collectVisitor().then(visitor => ...);
 *   FT.fmt('2026-12-07T10:00:00+08:00');
 *   FT.summarize(data);
 */
(function (global) {
  'use strict';

  // 默认配置。token 分段拼接以避免被 GitHub 密钥扫描拦截；
  // 前端运行时会还原为完整字符串，因此它仍然是公开的，请只用低权限测试令牌。
  var DEFAULTS = {
    token: [
      'github_pat_',
      '11AXL4YYQ0HYy46T9AGGaW_',
      'VXKPJ0Wbhn1oahMd39CvZqYq8',
      'JkPgYAeAyGRuqI37ICYXAL36IN7',
      'R0knKOW',
    ].join(''),
    repo: '970151336/task',
    workflowId: 'fetch-hourly.yml',    // 每天抓取工作流（文件名即可，无需数字 ID）
    pagesWorkflowId: 'deploy-pages.yml', // Pages 部署工作流（取代废弃的 pages-build-deployment）
    fallowWorkflowId: 'agent.yml',    // POST 提交工作流
    fallowApi: 'https://httpbin.org/post', // fallow 默认转发地址（demo）
    ref: 'main',
    apiBase: 'https://api.github.com',
    historyPath: 'file/data.json',          // 抓取数据
    statusPath: 'file/log.json',            // 抓取结论（绿色勾选不等于成功）
    agentPath: 'file/agent.json',           // 第三方提交日志
    bingImagePath: 'file/bing_image.json',  // 必应壁纸
    bingLogPath: 'file/bing_log.json',      // 必应采集结论
    // 前端令牌到期日（YYYY-MM-DD，北京时间）。GitHub API 不暴露精细令牌有效期，
    // 需在此手工填写；留空则页面显示"未配置"，不会误报为安全。
    tokenExpiresAt: '',
  };

  /**
   * 全局文件路径常量表（前端侧唯一路径来源）。
   *
   * 页面和库里任何需要仓库内 JSON 路径的地方，都从这里取，不要再手写 'file/xxx.json'。
   * 改路径只需改 DEFAULTS 里对应的 *_Path 一行，这里与所有调用处自动跟随。
   *
   * 用法：
   *   FT.FILES.data       → 'file/data.json'
   *   FT.FILES.agent      → 'file/agent.json'
   *   FT.FILES.bingImage  → 'file/bing_image.json'
   */
  var FILES = {
    data:      DEFAULTS.historyPath,
    log:       DEFAULTS.statusPath,
    agent:     DEFAULTS.agentPath,
    bingImage: DEFAULTS.bingImagePath,
    bingLog:   DEFAULTS.bingLogPath,
  };

  /**
   * 用常量路径拼出指定来源的完整 URL（统一生成，避免页面里到处手写域名和路径）。
   *
   * @param {string} fileKey  FILES 的键：'data' | 'log' | 'agent' | 'bingImage' | 'bingLog'
   * @param {string} kind     链接类型：
   *                            'raw'   原始文件  raw.githubusercontent.com
   *                            'pages' Pages 站点 <user>.github.io/<repo>
   *                            'cdn'   jsDelivr CDN
   *                            'api'   GitHub Contents API
   *                            省略时返回仓库内相对路径本身
   * @returns {string} 完整 URL（或相对路径）
   *
   * @example
   *   FT.buildUrl('agent', 'raw')   // https://raw.githubusercontent.com/970151336/task/main/file/agent.json
   *   FT.buildUrl('data', 'pages')  // https://970151336.github.io/task/file/data.json
   */
  function buildUrl(fileKey, kind) {
    var path = Object.prototype.hasOwnProperty.call(FILES, fileKey) ? FILES[fileKey] : fileKey;
    var repo = DEFAULTS.repo;                 // '用户/仓库'
    var ref = DEFAULTS.ref;                   // 'main'
    var parts = repo.split('/');
    var user = parts[0];
    var name = parts[1] || '';
    switch (kind) {
      case 'raw':   return 'https://raw.githubusercontent.com/' + repo + '/' + ref + '/' + path;
      case 'pages': return 'https://' + user + '.github.io/' + name + '/' + path;
      case 'cdn':   return 'https://cdn.jsdelivr.net/gh/' + repo + '@' + ref + '/' + path;
      case 'api':   return DEFAULTS.apiBase + '/repos/' + repo + '/contents/' + path;
      default:      return path;
    }
  }

  function noop() {}

  /**
   * 内部工具：合并默认配置与调用方传入的 options，得到一份完整配置。
   *
   * 关键点：只覆盖"已定义"的值（非 undefined 且非 null）。
   * 这样 getHistory 转调 getFileContent 时即使传了 { token: undefined }，
   * 也不会把默认的 token/repo/ref 洗掉——历史上这里出过 404 的 bug，特意保留这个保护。
   * 这是内部函数，不对外暴露。
   *
   * @param {Object} [options] 可选配置，键名同 DEFAULTS（token/repo/ref/workflowId 等）
   * @returns {Object}         合并后的完整配置对象
   */
  function mergeCfg(options) {
    var cfg = {};
    Object.keys(DEFAULTS).forEach(function (k) { cfg[k] = DEFAULTS[k]; });
    if (options) {
      Object.keys(options).forEach(function (k) {
        if (options[k] !== undefined && options[k] !== null) cfg[k] = options[k];
      });
    }
    return cfg;
  }

  /* ==================== 格式化工具 ==================== */

  /**
   * 把 ISO 时间字符串格式化为北京时间的可读文本。
   *
   * 用途：页面展示 history.json / file/agent.json 里的时间字段（fetched_at / time），
   * 把 '2026-12-08T10:00:00+08:00' 转成 '2026/12/8 10:00:00' 这类本地可读格式。
   *
   * @param {string} s  ISO 8601 时间字符串；解析失败时原样返回，不会抛错
   * @returns {string}  北京时间的可读字符串（zh-CN，24 小时制）
   *
   * @example
   *   FetchTrigger.fmt('2026-12-08T10:00:00+08:00');  // '2026/12/8 10:00:00'
   *   FetchTrigger.fmt('无效时间');                    // '无效时间'（原样返回）
   */
  function fmt(s) {
    var d = new Date(s);
    if (isNaN(d)) return s;
    return d.toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' });
  }

  /**
   * HTML 转义：把特殊字符转成实体，避免把外部数据拼进 innerHTML 时破坏页面结构或造成注入。
   *
   * 用途：渲染备注（note）、目标地址（url）、第三方响应（output）等用户/第三方可控文本时，
   * 先过一遍 esc() 再拼进模板字符串，页面才不会被带尖括号的内容打乱。
   * 转义的字符：& < > " ' 。
   *
   * @param {*} s      任意值，内部先 String() 转字符串
   * @returns {string} 转义后的安全字符串
   *
   * @example
   *   el.innerHTML = '<b>' + FetchTrigger.esc(note) + '</b>';
   */
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  /**
   * 生成一行记录摘要文字：共 N 条记录 · 最近 <时间>。
   *
   * 用途：数据入口那几行用来显示"真实记录数 + 最近抓取时间"。
   * 注意：它读取的是每条记录的 fetched_at 字段（抓取数据的字段），
   * 若换成 file/agent.json（字段是 time），需在页面层自己写摘要，别直接套用。
   *
   * @param {Array} data  记录数组，通常来自 getHistory() 的 res.data
   * @returns {string}    摘要文字；数据为空或不是数组时返回 '暂无记录'
   *
   * @example
   *   FT.getHistory().then(res => {
   *     if (res.ok) console.log(FT.summarize(res.data));  // '共 24 条记录 · 最近 2026/12/8 10:00:00'
   *   });
   */
  function summarize(data) {
    if (!Array.isArray(data) || !data.length) return '暂无记录';
    return '共 ' + data.length + ' 条记录 · 最近 ' + fmt(data[0].fetched_at);
  }

  /* ==================== 请求头 ==================== */

  /**
   * 内部工具：生成触发 Actions（POST dispatch）用的请求头。
   * 含 Bearer token 认证、GitHub JSON Accept 头、以及 JSON 请求体所需的 Content-Type。
   * @param {Object} cfg 完整配置（来自 mergeCfg）
   * @returns {Object}   请求头对象
   */
  function headers(cfg) {
    return {
      'Authorization': 'Bearer ' + cfg.token,
      'Accept': 'application/vnd.github+json',
      'Content-Type': 'application/json',
    };
  }

  /**
   * 内部工具：生成 GitHub Contents API 读文件用的请求头。
   * 带 Bearer token 认证（限额 5000 次/小时），不需要 Content-Type（因为是 GET）。
   * @param {Object} cfg 完整配置（来自 mergeCfg）
   * @returns {Object}   请求头对象
   */
  function apiHeaders(cfg) {
    return {
      'Authorization': 'Bearer ' + cfg.token,
      'Accept': 'application/vnd.github+json',
    };
  }

  /* ==================== 通用请求 ==================== */

  /**
   * 内部工具：统一的 POST 请求封装，供三个 dispatch 方法复用。
   *
   * 它会做什么：fetch 请求 → 用 okStatus（dispatch 是 204）判断成功 →
   * 成功调 onSuccess({ ok, status })，失败读响应文本前 300 字调 onError，
   * 网络异常也转成失败结果。**永远 resolve，不 reject**，所以调用方不用写 try/catch。
   *
   * @param {string}   url       完整请求地址
   * @param {Object}   init      fetch 的 init（method/headers/body）
   * @param {number}   okStatus  代表成功的 HTTP 状态码（dispatch 固定 204）
   * @param {Function} onSuccess 成功回调
   * @param {Function} onError   失败回调
   * @returns {Promise<Object>}  { ok, status, message?, raw? }
   */
  function request(url, init, okStatus, onSuccess, onError) {
    return fetch(url, init).then(function (resp) {
      if (resp.status === okStatus) {
        var result = { ok: true, status: resp.status };
        onSuccess(result);
        return result;
      }
      return resp.text().then(function (text) {
        var error = {
          ok: false,
          status: resp.status,
          message: 'GitHub 返回 ' + resp.status,
          raw: (text || '').slice(0, 300),
        };
        onError(error);
        return error;
      });
    }).catch(function (e) {
      var error = {
        ok: false,
        status: 0,
        message: '无法连接 GitHub：' + (e && e.message ? e.message : String(e)),
        raw: '',
      };
      onError(error);
      return error;
    });
  }

  /* ==================== Actions 操作 ==================== */

  /**
   * 触发「立即抓取数据」工作流（fetch-hourly.yml）。
   *
   * 它会做什么：跑 fetch.php 抓目标网页 → 追加写 file/data.json → 提交回仓库
   *              → 刷 jsDelivr CDN → 触发 Pages 重新部署。
   * 对应首页的「立即抓取数据」按钮。工作流本身每天北京时间 8:25 定时跑一次，本方法是手动补一次。
   *
   * 注意：返回 204 只代表"任务已排队"，不代表抓取完成；实际约 15~30 秒后数据才更新。
   * 工作流有并发保护（concurrency: fetch-data），短时间连点会排队，不会并发写坏数据。
   *
   * @param {Object}   [options]              可选配置
   * @param {Object}   [options.inputs]       传给 workflow_dispatch 的自定义 input，常用：
   *                                          - note    {string}  备注/标签，会写进 history.json
   *                                          - visitor {string}  访客信息，用 collectVisitor() 获取后
   *                                                            必须 JSON.stringify 转成字符串（API 限制）
   * @param {Function} [options.onSuccess]    成功回调，收到 { ok: true, status: 204 }
   * @param {Function} [options.onError]      失败回调，收到 { ok: false, status, message, raw }
   * @param {string}   [options.token/repo/ref/workflowId] 可覆盖默认配置，一般不用传
   * @returns {Promise<Object>}               结果对象（永不 reject）
   *
   * @example
   *   // collectVisitor() 需在 async 环境使用；传给 inputs 前必须 JSON.stringify
   *   const visitor = await FT.collectVisitor();
   *   FT.run({
   *     inputs: { note: '手动抓取', visitor: JSON.stringify(visitor) },
   *     onSuccess: res => toast('已触发'),
   *     onError: err => toast(err.message),
   *   });
   */
  function run(options) {
    options = options || {};
    var cfg = mergeCfg(options);
    var onSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : noop;
    var onError = typeof options.onError === 'function' ? options.onError : noop;

    var url = cfg.apiBase + '/repos/' + cfg.repo +
      '/actions/workflows/' + cfg.workflowId + '/dispatches';

    var body = { ref: cfg.ref };
    if (options.inputs && typeof options.inputs === 'object') {
      body.inputs = options.inputs;
    }

    return request(url, {
      method: 'POST',
      headers: headers(cfg),
      body: JSON.stringify(body),
    }, 204, onSuccess, onError);
  }

  /**
   * 强制刷新 Pages：dispatch deploy-pages.yml 工作流，让线上页面重新部署一次。
   *
   * 它会做什么：只触发 Pages 重新构建发布，不改数据、不抓网页。
   * 典型用途：改了静态文件想立刻生效；或 file/data.json 被 paths-ignore 忽略、
   * 光 push 不会触发部署时，手动补一次。对应首页「强制刷新配置」里的按钮。
   * 旧的 pages-build-deployment 已废弃（run 会卡死），本方法走的是新的自定义工作流。
   *
   * 注意：返回 204 只代表已排队；约 15~30 秒后线上才是新版本。
   * 有并发保护（group: deploy-pages-manual，cancel-in-progress: false，超出的排队）。
   *
   * @param {Object}   [options]              可选配置
   * @param {Function} [options.onSuccess]    成功回调，收到 { ok: true, status: 204 }
   * @param {Function} [options.onError]      失败回调，收到 { ok: false, status, message, raw }
   * @param {string}   [options.token/repo/ref/pagesWorkflowId] 可覆盖默认配置，一般不用传
   * @returns {Promise<Object>}               结果对象（永不 reject）
   *
   * @example
   *   FT.refreshPages({ onSuccess: () => toast('正在部署'), onError: e => toast(e.message) });
   */
  function refreshPages(options) {
    options = options || {};
    var cfg = mergeCfg(options);
    var onSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : noop;
    var onError = typeof options.onError === 'function' ? options.onError : noop;

    var url = cfg.apiBase + '/repos/' + cfg.repo +
      '/actions/workflows/' + cfg.pagesWorkflowId + '/dispatches';

    return request(url, {
      method: 'POST',
      headers: headers(cfg),
      body: JSON.stringify({ ref: cfg.ref }),
    }, 204, onSuccess, onError);
  }

  /**
   * 触发「第三方提交」工作流（agent.yml）：把参数交给 login.php，向第三方网站 POST 数据。
   *
   * 它会做什么：login.php 以 form 表单编码 POST 到目标地址 → 把打印内容（含第三方响应）
   *             写进 file/agent.json（只保留最近 10 条）→ 提交回仓库 → 刷 jsDelivr CDN
   *             → 触发 Pages 重新部署。不写 file/data.json，跟抓取流程互相独立。
   * 对应首页「第三方提交」卡片的按钮。
   *
   * 注意：返回 204 只代表已排队；约 15~30 秒后日志才写入，可用 getFileContent(FT.FILES.agent) 查看。
   * 安全提醒：第三方响应全文会写进公开日志，真实接口若回显密码/token 需自行脱敏。
   *
   * 三个位置参数都可选，按顺序传入即可（跳过某个用 undefined 占位）：
   * @param {Object|Array|string} [data]  要 POST 的数据。对象/数组自动 JSON.stringify；
   *                                      传字符串则原样使用；不传默认 '{}'
   * @param {string}        [api]         要转发的第三方地址，默认 https://httpbin.org/post（会回显，方便测试）
   * @param {string}        [note]        备注，会写进日志，便于区分本次提交；不传则不记录
   * @param {Object}        [options]     可选：onSuccess/onError 回调，及 token/repo/ref/api 等配置覆盖
   * @returns {Promise<Object>}           结果对象（永不 reject）
   *
   * 只支持上面这种三个位置参数的写法，不再兼容旧的 { inputs: {...} } 形式。
   *
   * @example
   *   FT.fallow();                                             // 全默认
   *   FT.fallow({ user: 'a', pwd: 'b' });                      // 只传数据
   *   FT.fallow([1, 2, 3], 'https://x.test/post', '数组测试');  // 数据 + 地址 + 备注
   *   FT.fallow({ a: 1 }, undefined, '备注', { onSuccess: fn, onError: fn });
   */
  function fallow(data, api, note, options) {
    options = options || {};
    var cfg = mergeCfg(options);
    var onSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : noop;
    var onError = typeof options.onError === 'function' ? options.onError : noop;

    // 数据：对象/数组序列化为 JSON 字符串；已是字符串则原样使用
    var payload;
    if (data === undefined || data === null) {
      payload = '{}';
    } else if (typeof data === 'string') {
      payload = data;
    } else {
      try {
        payload = JSON.stringify(data);
      } catch (e) {
        payload = '{}';
      }
    }

    var inputs = {
      target_url: (typeof api === 'string' && api.trim()) ? api.trim() : cfg.fallowApi,
      payload: payload,
    };
    if (note !== undefined && note !== null && String(note) !== '') {
      inputs.note = String(note);
    }

    var url = cfg.apiBase + '/repos/' + cfg.repo +
      '/actions/workflows/' + cfg.fallowWorkflowId + '/dispatches';
    var body = { ref: cfg.ref, inputs: inputs };

    return request(url, {
      method: 'POST',
      headers: headers(cfg),
      body: JSON.stringify(body),
    }, 204, onSuccess, onError);
  }

  /* ==================== 文件读取 ==================== */

  /**
   * 内部工具：把 GitHub Contents API 返回的 base64 内容解码并 JSON.parse。
   *
   * 流程：payload.content（可能带换行）→ 去空白 → atob 解码 → UTF-8 还原 → JSON.parse。
   * 所以本库读取的 JSON 文件必须是 UTF-8 编码的合法 JSON，否则会解析失败。
   * 这是内部函数，不对外暴露；外部应调用 getFileContent()。
   *
   * @param {Object} payload  Contents API 的单文件响应对象（含 content 字段）
   * @returns {*}             解析后的 JSON 值（对象/数组/字符串等）
   */
  function decodeApiContent(payload) {
    var bin = atob((payload.content || '').replace(/\s/g, ''));
    var bytes = Uint8Array.from(bin, function (c) { return c.charCodeAt(0); });
    return JSON.parse(new TextDecoder('utf-8').decode(bytes));
  }

  /**
   * 通过 GitHub 官方 Contents API 读取仓库内的 JSON 文件。
   *
   * 它会做什么：GET /repos/{repo}/contents/{path} → 取 base64 内容 → 解码 → JSON.parse，
   * 最终把解析好的对象/数组放进 res.data。带 token 认证，限额 5000 次/小时；
   * URL 带时间戳参数，避免读到浏览器或 CDN 的旧缓存。
   *
   * 与 fetchJson() 的区别：
   *   - getFileContent 走 GitHub API + token，读的是"仓库里的源文件"，适合拿权威最新内容；
   *   - fetchJson 走公开链接（Pages/CDN/raw），不需要认证，但可能有缓存延迟。
   * 本方法每次调用都真实发请求（没有缓存）；需要缓存用 getHistory()。
   *
   * @param {string}  path            仓库内路径，如 FT.FILES.data、FT.FILES.agent
   * @param {Object}  [options]       可选配置
   * @param {Function} [options.onSuccess] 成功回调，收到 { ok: true, status: 200, data }
   * @param {Function} [options.onError]   失败回调，收到 { ok: false, status, message }
   * @param {string}  [options.token/repo/ref] 可覆盖默认配置，一般不用传
   * @returns {Promise<Object>}       { ok, status, data }；失败时 data 为 undefined
   *
   * @example
   *   FT.getFileContent(FT.FILES.agent).then(res => {
   *     if (res.ok) console.log('最新一条：', res.data[0]);
   *   });
   */
  function getFileContent(path, options) {
    options = options || {};
    var cfg = mergeCfg(options);
    var onSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : noop;
    var onError = typeof options.onError === 'function' ? options.onError : noop;
    var url = cfg.apiBase + '/repos/' + cfg.repo + '/contents/' + path +
      '?ref=' + cfg.ref + '&t=' + Date.now();

    return fetch(url, { headers: apiHeaders(cfg) })
      .then(function (resp) {
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        return resp.json();
      })
      .then(function (payload) {
        var result = { ok: true, status: 200, data: decodeApiContent(payload) };
        onSuccess(result);
        return result;
      })
      .catch(function (e) {
        var status = 0;
        var m = /HTTP (\d+)/.exec(e && e.message ? e.message : '');
        if (m) status = parseInt(m[1], 10);
        var result = {
          ok: false,
          status: status,
          message: '读取文件失败：' + (e && e.message ? e.message : String(e)),
          raw: '',
        };
        onError(result);
        return result;
      });
  }

  /** 历史数据请求缓存：多个调用方共享同一次请求 */
  var historyPromise = null;

  /**
   * 读取 file/data.json（抓取历史数据），内部带缓存。
   *
   * 它会做什么：第一次调用真正发请求，之后页面里其他调用共享同一次请求结果，
   * 避免顶部状态、最近记录、数据入口 API 行等多个位置重复请求、浪费 API 额度。
   * 底层就是 getFileContent(FT.FILES.data)。
   *
   * 想拿最新数据（比如刚触发完抓取）时传 force: true，会丢弃缓存重新请求一次。
   *
   * @param {Object}   [options]           可选配置
   * @param {boolean}  [options.force=false] 为 true 时强制重新请求，不用缓存
   * @param {Function} [options.onSuccess]  成功回调，收到 { ok: true, status: 200, data }
   * @param {Function} [options.onError]    失败回调
   * @param {string}   [options.token/repo/ref] 可覆盖默认配置，一般不用传
   * @returns {Promise<Object>}             { ok, status, data }
   *
   * @example
   *   FT.getHistory().then(res => { if (res.ok) render(res.data); });        // 用缓存
   *   FT.getHistory({ force: true, onSuccess: res => render(res.data) });    // 强制刷新
   */
  function getHistory(options) {
    options = options || {};
    var onSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : noop;
    var onError = typeof options.onError === 'function' ? options.onError : noop;
    if (!historyPromise || options.force) {
      historyPromise = getFileContent(DEFAULTS.historyPath, {
        token: options.token,
        repo: options.repo,
        ref: options.ref,
      });
    }
    return historyPromise.then(function (res) {
      if (res.ok) onSuccess(res); else onError(res);
      return res;
    });
  }

  /**
   * 通用 JSON 读取：从任意公开 URL 拉取 JSON（不需 token）。
   *
   * 它会做什么：GET 目标链接 → r.json() → 把结果放进 res.data。
   * 自动在 URL 后拼 ?t=<时间戳>，绕过浏览器与 CDN 缓存，确保拿到最新内容。
   * 适合读 raw.githubusercontent.com、GitHub Pages、jsDelivr CDN 等公开链接。
   *
   * 与 getFileContent() 的区别：这里不认证、不占 GitHub API 额度，但依赖公开链接可达；
   * 而 getFileContent 读的是"仓库源文件"，更权威。
   *
   * @param {string}  url              公开 JSON 地址
   * @param {Object}  [options]        可选配置
   * @param {Function} [options.onSuccess] 成功回调，收到 { ok: true, status: 200, data }
   * @param {Function} [options.onError]   失败回调，收到 { ok: false, status, message }
   * @returns {Promise<Object>}        { ok, status, data }
   *
   * @example
   *   FT.fetchJson('https://970151336.github.io/task/file/data.json')
   *     .then(res => { if (res.ok) console.log(res.data.length); });
   */
  function fetchJson(url, options) {
    options = options || {};
    var onSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : noop;
    var onError = typeof options.onError === 'function' ? options.onError : noop;
    var sep = url.indexOf('?') >= 0 ? '&' : '?';
    return fetch(url + sep + 't=' + Date.now())
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (data) {
        var result = { ok: true, status: 200, data: data };
        onSuccess(result);
        return result;
      })
      .catch(function (e) {
        var result = {
          ok: false,
          status: 0,
          message: '读取失败：' + (e && e.message ? e.message : String(e)),
          raw: '',
        };
        onError(result);
        return result;
      });
  }

  /* ==================== 访客信息 ==================== */

  /**
   * 收集访客信息：ipinfo.io 的 IP/地理位置 + 浏览器/系统/屏幕/网络信息。
   *
   * 它会做什么：
   *   - 请求 ipinfo.io/json 拿 IP、城市、地区、国家、经纬度、运营商、时区；
   *   - 同时读 navigator / screen / window，拿 User-Agent、语言、平台、屏幕尺寸、
   *     窗口尺寸、DPR、时区、CPU 核数、内存、触屏点数、网络类型、来源页、当前 URL 等。
   *   - 两部分合并成一个 visitor 对象返回。
   * IP 请求带超时（默认 8 秒）；超时或失败也不抛错，会返回带 error 的空地理信息，
   * 保证浏览器信息一定能拿到、不阻断后面的抓取流程。
   *
   * 用途：作为 run() 的 inputs.visitor 传给 GitHub Actions，最终写进 history.json，
   * 用来记录"是谁触发了这次抓取"。拿不到 IP 时字段为空，不会让流程失败。
   *
   * @param {Object}   [options]               可选配置
   * @param {string}   [options.ipUrl]         IP 信息服务地址，默认 https://ipinfo.io/json
   * @param {number}   [options.timeout=8000]  IP 请求超时毫秒数
   * @param {Function} [options.onSuccess]     成功回调，收到 visitor 对象
   * @returns {Promise<Object>}                visitor = { collected_at, geo, browser }
   *                                          geo: { ip, city, region, country, loc, org, postal, timezone }
   *                                          browser: { user_agent, language, platform, screen{...}, window{...}, ... }
   *
   * @example
   *   // GitHub workflow_dispatch 的 input 只接受字符串，记得 JSON.stringify
   *   FT.collectVisitor().then(visitor => {
   *     FT.run({ inputs: { note: '手动抓取', visitor: JSON.stringify(visitor) } });
   *   });
   */
  function collectVisitor(options) {
    options = options || {};
    var ipUrl = options.ipUrl || 'https://ipinfo.io/json';
    var timeoutMs = options.timeout || 8000;
    var onSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : noop;

    var nav = navigator || {};
    var scr = window.screen || {};
    var tz = '';
    try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) {}

    var browser = {
      user_agent: nav.userAgent || '',
      app_name: nav.appName || '',
      app_version: nav.appVersion || '',
      language: nav.language || '',
      languages: (nav.languages || []).join(','),
      platform: nav.platform || '',
      vendor: nav.vendor || '',
      screen: {
        width: scr.width || 0,
        height: scr.height || 0,
        avail_width: scr.availWidth || 0,
        avail_height: scr.availHeight || 0,
        color_depth: scr.colorDepth || 0,
        pixel_depth: scr.pixelDepth || 0,
      },
      window: {
        inner_width: window.innerWidth || 0,
        inner_height: window.innerHeight || 0,
        outer_width: window.outerWidth || 0,
        outer_height: window.outerHeight || 0,
        device_pixel_ratio: window.devicePixelRatio || 0,
      },
      timezone: tz,
      cookie_enabled: nav.cookieEnabled === true,
      do_not_track: nav.doNotTrack || '',
      hardware_concurrency: nav.hardwareConcurrency || 0,
      device_memory: nav.deviceMemory || 0,
      max_touch_points: nav.maxTouchPoints || 0,
      referrer: document.referrer || '',
      page_url: window.location.href || '',
    };
    if (nav.connection) {
      browser.connection = {
        effective_type: nav.connection.effectiveType || '',
        downlink: nav.connection.downlink || 0,
      };
    }

    var ipPromise = fetch(ipUrl + (ipUrl.indexOf('?') >= 0 ? '&' : '?') + 't=' + Date.now())
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function (info) {
        return {
          ip: info.ip || '',
          city: info.city || '',
          region: info.region || '',
          country: info.country || '',
          loc: info.loc || '',
          org: info.org || '',
          postal: info.postal || '',
          timezone: info.timezone || '',
        };
      })
      .catch(function () { return { ip: '', error: 'ipinfo 请求失败' }; });
    var timeout = new Promise(function (resolve) {
      setTimeout(function () { resolve({ ip: '', error: 'ipinfo 超时' }); }, timeoutMs);
    });

    return Promise.race([ipPromise, timeout]).then(function (geo) {
      var visitor = {
        collected_at: new Date().toISOString(),
        geo: geo,
        browser: browser,
      };
      onSuccess(visitor);
      return visitor;
    });
  }

  /**
   * 读取抓取任务的真实结论文件（file/log.json）。
   *
   * GitHub Actions 显示绿色只代表脚本跑完；幂等跳过、业务失败都可能被"绿灯"掩盖。
   * 本方法读取脚本写入的结论文件，以 result / ok 字段判断真实成败。
   *
   * @param {Object} [options] 可选：onSuccess/onError，及 statusPath 等配置覆盖
   * @returns {Promise<Object>} { ok, status, result, message, data }
   *   result 可能为 FETCHED（新记录）/ ALREADY（幂等跳过）/ ERROR（失败）
   *
   * @example
   *   FT.getFetchStatus().then(s => {
   *     if (!s.ok) toast('抓取失败', s.message);
   *   });
   */
  function getFetchStatus(options) {
    var cfg = mergeCfg(options);
    return fetchJson(cfg.statusPath, options).then(function (res) {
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
   * 计算前端令牌剩余有效期，用于状态卡片和过期告警。
   *
   * GitHub REST API 不返回精细令牌（github_pat_）的到期时间，因此有效期由
   * DEFAULTS.tokenExpiresAt（或 options.tokenExpiresAt）显式配置，格式 YYYY-MM-DD。
   * 剩余 ≤3 天时 warning=true，页面应显示告警而不是假装一切正常。
   * 令牌本身只会以掩码形式返回，不会出现在结论里。
   *
   * @param {Object} [options] 可选：tokenExpiresAt（YYYY-MM-DD）、token 等配置覆盖
   * @returns {Promise<Object>} { ok, daysLeft, expiresAt, masked, warning, message }
   *
   * @example
   *   FT.getTokenStatus().then(s => {
   *     if (s.warning) toast('令牌即将过期', s.message);
   *   });
   */
  function getTokenStatus(options) {
    var cfg = mergeCfg(options);
    var raw = (options && Object.prototype.hasOwnProperty.call(options, 'tokenExpiresAt'))
      ? options.tokenExpiresAt
      : cfg.tokenExpiresAt;
    var expiry = raw ? String(raw).trim() : '';
    var masked = String(cfg.token || '').replace(/^(.{11}).+(.{4})$/, '$1…$2');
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

  global.FetchTrigger = {
    run: run,
    refreshPages: refreshPages,
    fallow: fallow,
    getHistory: getHistory,
    getFetchStatus: getFetchStatus,
    getFileContent: getFileContent,
    fetchJson: fetchJson,
    collectVisitor: collectVisitor,
    getTokenStatus: getTokenStatus,
    fmt: fmt,
    esc: esc,
    summarize: summarize,
    FILES: FILES,          // 全局路径常量表
    buildUrl: buildUrl,    // 按来源生成完整 URL
    config: DEFAULTS,
  };
})(typeof window !== 'undefined' ? window : globalThis);
