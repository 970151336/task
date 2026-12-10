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
| 前端库与页面 | `src/fetch-trigger.js` 的 `DEFAULTS` → `FT.FILES` | `FT.FILES.data` / `.log` / `.agent` / `.bingImage` / `.bingLog` |
| 链接生成 | `FT.buildUrl(fileKey, kind)` | `kind` 取 `raw` / `pages` / `cdn` / `api` |
| GitHub Actions | 各 workflow 顶层 `env:` | `$DATA_JSON`、`$LOG_JSON`、`$BING_IMAGE_JSON`、`$BING_LOG_JSON`、`$AGENT_JSON` |

改文件名或目录时，只需改对应的那一处（`config.php` 的 `define`、`fetch-trigger.js` 的 `DEFAULTS`、workflow 的 `env`），其余自动跟随。
