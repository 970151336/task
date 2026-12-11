# task
task test

## 目录结构

```
task/
├── .github/workflows/   自动化（抓取 / 壁纸 / IPTV / 第三方提交 / Pages 部署）
├── index.html           控制台首页（必须在根目录）
├── pages/               其他页面
│   ├── bing.html        必应壁纸九宫格
│   └── demo.html        JS 库演示
├── src/
│   ├── config.php       全局路径常量（PHP 侧唯一来源）
│   ├── collectors/      采集脚本
│   │   ├── fetch.php        定时抓取
│   │   ├── fetch_bing.php   必应壁纸
│   │   ├── login.php        第三方提交
│   │   └── iptv_*.py        IPTV 聚合测活 / 分类
│   └── web/             前端 JS 库
│       ├── fetch-trigger.js  通用库
│       └── task-kit.js       本项目适配层
├── data/                业务数据（前端展示，被 .gitignore 忽略，Actions 生成）
└── log/                 运行结论（判断真实成败，被 .gitignore 忽略，Actions 生成）
```

`index.html` 与 `src/config.php` 留在原位（首页入口与全局配置的固定契约）；其余按职责归类。数据目录另见下节。

## 数据

数据分两个目录：`data/` 放业务数据（前端展示用），`log/` 放运行结论（判断任务真实成败）。两者都被 `.gitignore` 忽略，由 GitHub Actions 每天生成。

**业务数据（`data/`，对外可访问）**

- 抓取结果：`data/httpbin.json` → https://970151336.github.io/task/data/httpbin.json
- 必应每日一图：`data/bing.json`
- IPTV 播放列表：`data/iptv.m3u`（VLC 用）→ https://970151336.github.io/task/data/iptv.m3u
- IPTV 分类数据：`data/iptv.json`（地区/类型分组）

**运行记录与结论（`log/`，统一用 `.log` 扩展名，据此判断成败，绿色勾选不算数）**

- 抓取结论：`log/httpbin.log` → https://970151336.github.io/task/log/httpbin.log
- 必应采集结论：`log/bing.log`
- IPTV 测活结论：`log/iptv.log`
- 第三方提交记录：`log/agent.log` → https://970151336.github.io/task/log/agent.log

> 注意：目录名从旧版 `file/` 拆分而来。旧的 `/file/xxx` 链接已失效，VLC 里请改用上面的新地址。三个日志已从旧名 `bing_log.json` / `iptv-log.json` / `data/agent.json` 改为上表的新名；抓取/壁纸数据及抓取结论也统一改名为 `httpbin.json` / `bing.json` / `httpbin.log`，抓取工作流改名为 `fetch-httpbin.yml`。

## 文件路径集中管理

`data/`、`log/` 下所有数据文件的路径只在一处定义，其他代码统一引用，不要各处手写路径：

| 位置 | 唯一来源 | 用法 |
| --- | --- | --- |
| PHP 脚本（`src/collectors/fetch.php` / `fetch_bing.php` / `login.php`） | `src/config.php` 常量 | `DATA_DIR`、`LOG_DIR`；数据类 `HTTPBIN_JSON` / `BING_JSON` / `IPTV_M3U` / `IPTV_JSON`，日志类 `HTTPBIN_LOG_JSON` / `BING_LOG_JSON` / `IPTV_LOG_JSON` / `AGENT_LOG_JSON` |
| 前端项目配置与路径 | `src/web/task-kit.js` 的 `PROJECT` → `TaskKit.FILES` | `TaskKit.FILES.data` / `.log` / `.agent` / `.bingImage` / `.bingLog` |
| 链接生成 | `TaskKit.buildUrl(fileKey, kind)` | `kind` 取 `raw` / `pages` / `cdn` / `api` |
| GitHub Actions | 各 workflow 顶层 `env:` | 数据类 `$HTTPBIN_JSON` / `$BING_JSON` / `$IPTV_M3U` / `$IPTV_JSON`，日志类 `$HTTPBIN_LOG_JSON` / `$BING_LOG_JSON` / `$IPTV_LOG_JSON` / `$AGENT_LOG_JSON` |

改文件名或目录时，只需改对应的那一处（`config.php` 的 `define`、`task-kit.js` 的 `PROJECT`、workflow 的 `env`），其余自动跟随。

新增数据任务的目录约定：业务数据放 `data/<任务>.json`，运行日志放 `log/<任务>.log`。`log/` 下文件统一 `.log` 扩展名，内容仍是 JSON 格式，便于前端 `fetchJson` 直接解析。

## 前端 JS 分层（通用库 / 项目适配层）

`src/web/` 下两个 JS 职责分离，页面必须**先引通用库、再引适配层**：

| 文件 | 定位 | 内容 |
| --- | --- | --- |
| `src/web/fetch-trigger.js` | 通用库（零项目耦合） | `FetchTrigger.create(config)` 工厂 + `dispatch` / `getFileContent` / `fetchJson` / `collectVisitor`。任何 GitHub 项目引入后传自己的 token/repo 即可复用 |
| `src/web/task-kit.js` | 本项目适配层 | 写死本项目的 token / repo / 三个 workflowId / 文件路径，派生 `run` / `refreshPages` / `fallow` / `getHistory` / `getFetchStatus` / `getTokenStatus` / `buildUrl`，以及展示层工具 `fmt` / `esc` / `summarize`，挂 `window.TaskKit` |

引入顺序：根目录的 `index.html` 用 `src/web/xxx.js`，`pages/` 下的页面用 `../src/web/xxx.js`：

```html
<!-- index.html（根目录） -->
<script src="src/web/fetch-trigger.js"></script>
<script src="src/web/task-kit.js"></script>

<!-- pages/bing.html、pages/demo.html（pages/ 子目录） -->
<script src="../src/web/fetch-trigger.js"></script>
<script src="../src/web/task-kit.js"></script>
```

- 新代码用 `window.TaskKit.run()` 等；旧的 `window.FetchTrigger.run()` 仍可用（适配层加载后会把方法合并挂回，向后兼容）。
- 通用库单独引入时只导出 `create`，不含任何项目方法、展示工具或凭据；`fmt` / `esc` / `summarize` 由 `task-kit.js` 提供（它们带展示语义，属业务层）。
- 换项目时只改 `task-kit.js`，通用库无需改动。
