# task
task test

## 数据

定时抓取的结果见 `file/data.json`，可通过 https://970151336.github.io/task/file/data.json 访问。
定时抓取的日志见 `file/log.json`，可通过 https://970151336.github.io/task/file/log.json 访问。
第三方代理的结果见 `file/agent.json`，可通过 https://970151336.github.io/task/file/agent.json 访问。

## 文件路径集中管理

`file/` 下所有数据文件的路径只在一处定义，其他代码统一引用，不要各处手写路径：

| 位置 | 唯一来源 | 用法 |
| --- | --- | --- |
| PHP 脚本（`src/fetch.php` / `fetch_bing.php` / `login.php`） | `src/config.php` 常量 | `FILE_DIR`、`DATA_JSON`、`LOG_JSON`、`BING_IMAGE_JSON`、`BING_LOG_JSON`、`AGENT_JSON` |
| 前端项目配置与路径 | `src/task-kit.js` 的 `PROJECT` → `TaskKit.FILES` | `TaskKit.FILES.data` / `.log` / `.agent` / `.bingImage` / `.bingLog` |
| 链接生成 | `TaskKit.buildUrl(fileKey, kind)` | `kind` 取 `raw` / `pages` / `cdn` / `api` |
| GitHub Actions | 各 workflow 顶层 `env:` | `$DATA_JSON`、`$LOG_JSON`、`$BING_IMAGE_JSON`、`$BING_LOG_JSON`、`$AGENT_JSON` |

改文件名或目录时，只需改对应的那一处（`config.php` 的 `define`、`task-kit.js` 的 `PROJECT`、workflow 的 `env`），其余自动跟随。

## 前端 JS 分层（通用库 / 项目适配层）

`src/` 下两个 JS 职责分离，页面必须**先引通用库、再引适配层**：

| 文件 | 定位 | 内容 |
| --- | --- | --- |
| `src/fetch-trigger.js` | 通用库（零项目耦合） | `FetchTrigger.create(config)` 工厂 + `dispatch` / `getFileContent` / `fetchJson` / `collectVisitor`。任何 GitHub 项目引入后传自己的 token/repo 即可复用 |
| `src/task-kit.js` | 本项目适配层 | 写死本项目的 token / repo / 三个 workflowId / 文件路径，派生 `run` / `refreshPages` / `fallow` / `getHistory` / `getFetchStatus` / `getTokenStatus` / `buildUrl`，以及展示层工具 `fmt` / `esc` / `summarize`，挂 `window.TaskKit` |

引入顺序（三个页面均如此）：

```html
<script src="src/fetch-trigger.js"></script>
<script src="src/task-kit.js"></script>
```

- 新代码用 `window.TaskKit.run()` 等；旧的 `window.FetchTrigger.run()` 仍可用（适配层加载后会把方法合并挂回，向后兼容）。
- 通用库单独引入时只导出 `create`，不含任何项目方法、展示工具或凭据；`fmt` / `esc` / `summarize` 由 `task-kit.js` 提供（它们带展示语义，属业务层）。
- 换项目时只改 `task-kit.js`，通用库无需改动。
