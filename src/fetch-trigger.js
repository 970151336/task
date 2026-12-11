/**
 * fetch-trigger.js —— 通用工具库（零项目耦合）
 * ============================================================================
 * 本库只提供任何 GitHub 仓库项目都能复用的能力，不含任何项目专属的
 * token / 仓库名 / 工作流文件名 / 文件路径。项目专属部分在 task-kit.js。
 *
 * 【设计分层】
 *   通用核心库（本文件）  →  create(config) 工厂 + 纯工具函数
 *   项目适配层 task-kit.js →  注入本项目 token/repo/workflowId/文件路径，
 *                             派生出 run/fallow/getHistory 等语义方法，挂 window.TaskKit
 *   页面                →  同时引入两个文件，调用 window.TaskKit（旧代码仍可用 window.FetchTrigger 别名）
 *
 * 【两种用法】
 *   1) 直接用工厂（推荐，适用于任何项目）：
 *        var kit = FetchTrigger.create({ token: '...', repo: '用户/仓库', ref: 'main' });
 *        kit.dispatch('build.yml', { inputs: {...}, onSuccess: fn });
 *        kit.getFileContent('path/to/file.json').then(...);
 *   2) 只用纯工具（不依赖配置）：
 *        FetchTrigger.fmt('2026-12-08T10:00:00+08:00');
 *        FetchTrigger.esc('<b>');
 *        FetchTrigger.summarize(list);
 *
 * 【通用方法一览（create 返回的实例 kit 上）】
 *   kit.dispatch(workflowId, options)    触发任意 workflow（POST dispatch，成功码 204）
 *   kit.getFileContent(path, options)    读仓库内文件（GitHub Contents API，base64→JSON）
 *   kit.fetchJson(url, options)          读任意公开 JSON 链接（raw/Pages/CDN），自动破缓存
 *   kit.collectVisitor(options)          采集访客 IP/地理位置/浏览器/系统/屏幕信息
 *   kit.config                           实例当前配置（只读快照）
 *   kit.clearCache()                     清空 getCached 缓存
 *   kit.getCached(path, options)         带缓存的读文件（多调用方共享同一次请求）
 *
 * 【纯工具函数（挂 window.FetchTrigger，无需 create）】
 *   fmt(s, timeZone) / esc(s) / summarize(data, timeField)
 *
 * 【统一返回约定】所有网络方法都 resolve 一个结果对象，永不 reject：
 *   成功：{ ok: true,  status: 200|204, data: ... }
 *   失败：{ ok: false, status: 403, message: '...', raw: '...' }
 * 同时支持在 options 里传 onSuccess / onError 回调，两种方式可任选或并用。
 *
 * 【安全提醒】token 只通过 create(config) 传入，本库源码内不含任何凭据。
 * 请把 token 放在受控的项目适配层，并只使用低权限令牌。
 */
(function (global) {
  'use strict';

  function noop() {}

  /**
   * 内部工具：合并"实例基准配置"与"单次调用 options"，得到一份完整配置。
   *
   * 关键点：只覆盖"已定义"的值（非 undefined 且非 null）。
   * 这样 getHistory 转调 getFileContent 时即使传了 { token: undefined }，
   * 也不会把基准 token/repo/ref 洗掉——历史上这里出过 404 的 bug，特意保留这个保护。
   * 这是内部函数，不对外暴露。
   *
   * @param {Object} base    基准配置（create 时传入并规范化）
   * @param {Object} [options] 单次调用配置，键名同 config（token/repo/ref/apiBase 等）
   * @returns {Object}       合并后的完整配置对象
   */
  function mergeCfg(base, options) {
    var cfg = {};
    Object.keys(base).forEach(function (k) { cfg[k] = base[k]; });
    if (options) {
      Object.keys(options).forEach(function (k) {
        if (options[k] !== undefined && options[k] !== null) cfg[k] = options[k];
      });
    }
    return cfg;
  }

  /**
   * 内部工具：规范化 create(config)，补默认值。
   * token/repo 必须由调用方提供；ref 默认 main，apiBase 默认 GitHub REST 根地址。
   *
   * @param {Object} config 调用方配置
   * @returns {Object}      规范化后的基准配置
   */
  function normalizeConfig(config) {
    config = config || {};
    return {
      token: config.token || '',
      repo: config.repo || '',
      ref: config.ref || 'main',
      apiBase: config.apiBase || 'https://api.github.com',
    };
  }

  /* ==================== 纯工具函数（不依赖配置） ==================== */

  /**
   * 把时间字符串格式化为可读文本。
   *
   * @param {string} s              可被 Date 解析的时间字符串；解析失败时原样返回
   * @param {string} [timeZone]     IANA 时区，默认 'Asia/Shanghai'；传其他时区可适配别的地区
   * @returns {string}              本地可读字符串（zh-CN，24 小时制）
   *
   * @example
   *   FetchTrigger.fmt('2026-12-08T10:00:00+08:00');           // 北京时间
   *   FetchTrigger.fmt('2026-12-08T02:00:00Z', 'UTC');          // UTC 时间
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
   *   el.innerHTML = '<b>' + FetchTrigger.esc(note) + '</b>';
   */
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  /**
   * 生成一行记录摘要：共 N 条记录 · 最近 <时间>。
   *
   * 通用实现：读取首条记录的时间字段，字段名由 timeField 指定（默认 fetched_at）。
   * 项目若用不同字段名（如 agent.json 的 time），适配层可传 'time' 或自己写摘要。
   *
   * @param {Array}  data              记录数组
   * @param {string} [timeField]       首条记录的时间字段名，默认 'fetched_at'
   * @param {string} [timeZone]        传给 fmt() 的时区
   * @returns {string}                 摘要文字；空数据返回 '暂无记录'
   *
   * @example
   *   FetchTrigger.summarize(list);                    // 用 fetched_at
   *   FetchTrigger.summarize(agentList, 'time');       // 用 time
   */
  function summarize(data, timeField, timeZone) {
    if (!Array.isArray(data) || !data.length) return '暂无记录';
    var field = timeField || 'fetched_at';
    return '共 ' + data.length + ' 条记录 · 最近 ' + fmt(data[0][field], timeZone);
  }

  /* ==================== 内部工具：请求头 / 通用请求 / 解码 ==================== */

  /**
   * 内部工具：生成 dispatch（POST）请求头：Bearer 认证 + JSON Accept + JSON Content-Type。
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
   * 内部工具：生成 Contents API 读文件请求头：Bearer 认证 + JSON Accept（GET 无需 Content-Type）。
   * @param {Object} cfg 完整配置
   * @returns {Object}   请求头对象
   */
  function apiHeaders(cfg) {
    return {
      'Authorization': 'Bearer ' + cfg.token,
      'Accept': 'application/vnd.github+json',
    };
  }

  /**
   * 内部工具：统一的 POST 请求封装，供 dispatch 复用。
   *
   * fetch → 用 okStatus 判断成功 → 成功调 onSuccess，失败读响应文本前 300 字调 onError，
   * 网络异常也转成失败结果。**永远 resolve，不 reject**，调用方不用写 try/catch。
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
          message: '服务返回 ' + resp.status,
          raw: (text || '').slice(0, 300),
        };
        onError(error);
        return error;
      });
    }).catch(function (e) {
      var error = {
        ok: false,
        status: 0,
        message: '无法连接服务：' + (e && e.message ? e.message : String(e)),
        raw: '',
      };
      onError(error);
      return error;
    });
  }

  /**
   * 内部工具：把 GitHub Contents API 返回的 base64 内容解码并 JSON.parse。
   * payload.content（可能带换行）→ 去空白 → atob → UTF-8 还原 → JSON.parse。
   * 因此读取的文件必须是 UTF-8 编码的合法 JSON，否则解析失败。
   *
   * @param {Object} payload Contents API 单文件响应对象（含 content 字段）
   * @returns {*}            解析后的 JSON 值
   */
  function decodeApiContent(payload) {
    var bin = atob((payload.content || '').replace(/\s/g, ''));
    var bytes = Uint8Array.from(bin, function (c) { return c.charCodeAt(0); });
    return JSON.parse(new TextDecoder('utf-8').decode(bytes));
  }

  /**
   * 工厂：创建一个绑定到指定项目配置的通用工具实例。
   *
   * 这是本库唯一的"入口"。任何项目引入本库后，用 create(config) 即可获得
   * 一套通用能力，无需修改本库源码。项目专属的语义（run/fallow/路径表等）
   * 由适配层在本实例之上派生。
   *
   * @param {Object} config
   * @param {string} config.token      GitHub token（必填，否则 API 请求会 401）
   * @param {string} config.repo       仓库标识 '用户/仓库'（必填）
   * @param {string} [config.ref]      分支，默认 'main'
   * @param {string} [config.apiBase]  API 根地址，默认 'https://api.github.com'
   * @returns {Object}                 kit 实例（方法见文件头"通用方法一览"）
   *
   * @example
   *   var kit = FetchTrigger.create({ token: 'ghp_xxx', repo: 'me/site' });
   *   kit.dispatch('deploy.yml', { onSuccess: res => console.log(res.status) });
   */
  function create(config) {
    var base = normalizeConfig(config);
    var cache = {};  // path -> Promise，getCached 用

    var kit = {
      /** 当前基准配置（快照，修改它不会影响实例） */
      config: base,

      /**
       * 触发任意 GitHub Actions 工作流（POST /actions/workflows/{id}/dispatches）。
       *
       * 返回 204 只代表"任务已排队"，不代表执行完成；实际耗时视工作流而定。
       * inputs 必须是字符串键值对（GitHub API 限制），复杂对象请先 JSON.stringify。
       *
       * @param {string}  workflowId          工作流文件名，如 'deploy.yml'
       * @param {Object}  [options]            可选配置
       * @param {Object}  [options.inputs]     传给 workflow_dispatch 的 input 对象
       * @param {Function}[options.onSuccess]  成功回调 { ok:true, status:204 }
       * @param {Function}[options.onError]    失败回调 { ok:false, status, message, raw }
       * @param {string}  [options.token/repo/ref/apiBase] 覆盖本次调用的配置
       * @returns {Promise<Object>}            结果对象（永不 reject）
       *
       * @example
       *   kit.dispatch('fetch.yml', {
       *     inputs: { note: '手动触发' },
       *     onSuccess: res => toast('已触发'),
       *   });
       */
      dispatch: function (workflowId, options) {
        options = options || {};
        var cfg = mergeCfg(base, options);
        var onSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : noop;
        var onError = typeof options.onError === 'function' ? options.onError : noop;

        var url = cfg.apiBase + '/repos/' + cfg.repo +
          '/actions/workflows/' + workflowId + '/dispatches';
        var body = { ref: cfg.ref };
        if (options.inputs && typeof options.inputs === 'object') {
          body.inputs = options.inputs;
        }

        return request(url, {
          method: 'POST',
          headers: headers(cfg),
          body: JSON.stringify(body),
        }, 204, onSuccess, onError);
      },

      /**
       * 通过 GitHub Contents API 读取仓库内文件（base64 → JSON.parse）。
       * URL 带时间戳破缓存；每次调用都真实发请求，无缓存（需缓存用 getCached）。
       *
       * @param {string}  path             仓库内路径，如 'path/to/file.json'
       * @param {Object}  [options]         可选：onSuccess/onError，及 token/repo/ref/apiBase 覆盖
       * @returns {Promise<Object>}         { ok, status, data }；失败时 data 为 undefined
       *
       * @example
       *   kit.getFileContent('path/to/file.json').then(res => {
       *     if (res.ok) console.log(res.data.length);
       *   });
       */
      getFileContent: function (path, options) {
        options = options || {};
        var cfg = mergeCfg(base, options);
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
      },

      /**
       * 带缓存的读文件：同一 path 的多个调用方共享同一次请求，节省 API 额度。
       * 传 force:true 丢弃缓存重新请求。
       *
       * @param {string}   path              仓库内路径
       * @param {Object}   [options]
       * @param {boolean}  [options.force]   为 true 强制刷新
       * @param {Function} [options.onSuccess/onError] 回调
       * @returns {Promise<Object>}          { ok, status, data }
       */
      getCached: function (path, options) {
        options = options || {};
        var onSuccess = typeof options.onSuccess === 'function' ? options.onSuccess : noop;
        var onError = typeof options.onError === 'function' ? options.onError : noop;
        if (!cache[path] || options.force) {
          cache[path] = kit.getFileContent(path, {
            token: options.token,
            repo: options.repo,
            ref: options.ref,
            apiBase: options.apiBase,
          });
        }
        return cache[path].then(function (res) {
          if (res.ok) onSuccess(res); else onError(res);
          return res;
        });
      },

      /** 清空缓存：传 path 只清一条，不传清空全部。 */
      clearCache: function (path) {
        if (path) delete cache[path];
        else cache = {};
      },

      /**
       * 从任意公开 URL 读取 JSON（无需 token，不占 API 额度）。
       * 自动拼 ?t=时间戳绕过浏览器/CDN 缓存，适合 raw / Pages / jsDelivr。
       *
       * @param {string}  url               公开 JSON 地址
       * @param {Object}  [options]         onSuccess/onError 回调
       * @returns {Promise<Object>}         { ok, status, data }
       *
       * @example
       *   kit.fetchJson('https://example.com/data.json').then(res => ...);
       */
      fetchJson: function (url, options) {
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
      },

      /**
       * 采集访客信息：ipinfo.io 的 IP/地理位置 + 浏览器/系统/屏幕/网络信息。
       *
       * IP 请求带超时（默认 8 秒），超时/失败也不抛错，返回带 error 的空地理信息，
       * 保证浏览器信息一定拿得到、不阻断后续流程。
       *
       * @param {Object}   [options]
       * @param {string}   [options.ipUrl]        IP 服务地址，默认 https://ipinfo.io/json
       * @param {number}   [options.timeout=8000] IP 请求超时毫秒数
       * @param {Function} [options.onSuccess]    成功回调，收到 visitor 对象
       * @returns {Promise<Object>}               { collected_at, geo, browser }
       *
       * @example
       *   kit.collectVisitor().then(visitor => {
       *     kit.dispatch('fetch.yml', { inputs: { visitor: JSON.stringify(visitor) } });
       *   });
       */
      collectVisitor: function (options) {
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
      },
    };

    return kit;
  }

  // ==================== 对外导出：通用命名空间 ====================
  global.FetchTrigger = {
    create: create,        // 工厂：注入配置创建实例
    fmt: fmt,              // 纯工具：时间格式化
    esc: esc,              // 纯工具：HTML 转义
    summarize: summarize,  // 纯工具：记录摘要
  };
})(typeof window !== 'undefined' ? window : globalThis);
