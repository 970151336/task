/* TVB 无线新闻 HLS 同源代理（参考 app/radio/sw.js）
   TVB 的 Akamai 主清单用 Set-Cookie(hdntl) 鉴权，Safari 默认屏蔽第三方 Cookie，
   子清单/分片会 403；AES 密钥只允许 www.tvb.com / news.tvb.com 跨域。
   这里由 SW 在同源 /task/__tvb__/ 下代理整条 HLS 链：带上主清单的 hdnea 签名
   查询参数，并把清单里的子清单/分片/密钥地址改写为同源 __tvb__/ 路径。

   TVB AES-128 直播密钥自 2021-09-28 起固定未变（16 字节）。
   源站 ads.cdn.tvb.com 仅允许 www.tvb.com 跨域，no-cors 取回的是不透明响应，
   因此同源直接返回这 16 字节，Chrome/Safari 都能解密分片。

   注意：只接管 __tvb__/ 路径，其余请求一律不拦截，不影响 task 其他页面。 */
var TVB_KEY_BYTES = new Uint8Array([
  0xb1, 0x01, 0x91, 0xa0, 0xe1, 0x6c, 0xa8, 0x7a,
  0x91, 0x26, 0xc6, 0x14, 0xca, 0xab, 0x04, 0xfc
]);
var tvbState = { master: '', base: '', query: '' };

function setTvbMaster(u) {
  if (!u) return;
  try {
    var p = new URL(u);
    var i = p.pathname.indexOf('/__f/');
    if (i < 0) return;
    tvbState.master = u;
    tvbState.base = p.origin + p.pathname.slice(0, i + 5);
    tvbState.query = p.search.replace(/^\?/, '');
  } catch (e) {}
}
function tvbToProxy(rel, upstream, scopeRoot) {
  var abs;
  try { abs = new URL(rel, upstream).href; } catch (e) { return rel; }
  var p = new URL(abs);
  var i = p.pathname.indexOf('/__f/');
  if (i >= 0) return scopeRoot + '__tvb__/p' + p.pathname.slice(i + 4);
  if (/\/newskeys\/live\.key$/i.test(p.pathname)) return scopeRoot + '__tvb__/k/live.key';
  return abs;
}
function tvbRewrite(txt, upstream, scopeRoot) {
  return txt.split(/\r?\n/).map(function (raw) {
    var l = raw.trim();
    if (!l) return raw;
    if (l.charAt(0) === '#') {
      return raw.replace(/(URI=")([^"]+)(")/g, function (_, a, uri, c) {
        return a + tvbToProxy(uri, upstream, scopeRoot) + c;
      });
    }
    return tvbToProxy(l, upstream, scopeRoot);
  }).join('\n');
}
function handleTvb(req, url, scopeRoot) {
  var prefix = new URL('__tvb__/', scopeRoot).pathname;
  var rel = url.pathname.slice(prefix.length);
  var target, manifest = false;

  if (rel === 'master.m3u8') {
    var m = url.searchParams.get('m') || tvbState.master;
    if (!m) return Promise.resolve(new Response('TVB token missing', { status: 400 }));
    setTvbMaster(m);
    target = m; manifest = true;
  } else if (rel.indexOf('p/') === 0) {
    if (!tvbState.base) return Promise.resolve(new Response('TVB token missing', { status: 400 }));
    target = tvbState.base + rel.slice(2) + (tvbState.query ? '?' + tvbState.query : '');
    manifest = /\.m3u8$/i.test(rel);
  } else if (rel.indexOf('k/') === 0) {
    return Promise.resolve(new Response(TVB_KEY_BYTES, {
      status: 200,
      headers: { 'Content-Type': 'application/octet-stream', 'Cache-Control': 'no-store' }
    }));
  } else {
    return Promise.resolve(new Response('not found', { status: 404 }));
  }

  var opt = { mode: 'cors', cache: 'no-store' };
  var range = req.headers.get('Range');
  if (range) opt.headers = { Range: range };
  return fetch(target, opt).then(function (res) {
    if (manifest && res.ok) {
      return res.text().then(function (t) {
        return new Response(tvbRewrite(t, target, scopeRoot), {
          status: 200,
          headers: { 'Content-Type': 'application/vnd.apple.mpegurl', 'Cache-Control': 'no-store' }
        });
      });
    }
    return res;
  }).catch(function (e) {
    return new Response('TVB proxy error', { status: 502 });
  });
}

self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });

self.addEventListener('fetch', function (e) {
  var req = e.request;
  if (req.method !== 'GET') return;
  var url;
  try { url = new URL(req.url); } catch (err) { return; }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return;
  var scopeRoot = self.registration.scope;
  var tvbPrefix = new URL('__tvb__/', scopeRoot).pathname;
  if (url.origin === new URL(scopeRoot).origin && url.pathname.indexOf(tvbPrefix) === 0) {
    e.respondWith(handleTvb(req, url, scopeRoot));
  }
});

self.addEventListener('message', function (e) {
  if (!e.data) return;
  if (e.data.type === 'TVB_TOKEN' && e.data.url) {
    setTvbMaster(e.data.url);
  } else if (e.data.type === 'TVB_PING') {
    if (e.ports && e.ports[0]) {
      try { e.ports[0].postMessage({ tvbProxy: true }); } catch (err) {}
    }
  }
});
