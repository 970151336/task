<?php
/**
 * login.php —— 被 fallow 工作流调用的「数据提交」脚本
 *
 * 职责：接收前端通过 workflow_dispatch inputs 传来的参数，向第三方网站 POST 数据，
 *       并把本次运行「打印的所有内容」写入仓库 log/fallow.json。
 *
 * 日志规则：
 *   - 路径：log/fallow.json
 *   - 只保留最近 10 条，最新的排在最前
 *   - 每条记录带时间（北京时间）、目标地址、方式、备注、以及本次全部打印内容
 *
 * 注意：本脚本不写 data/history.json、不刷 CDN、不触发 Pages。
 *
 * 环境变量（由 fallow.yml 注入）：
 *   TARGET_URL  第三方地址，默认 demo 站点 https://httpbin.org/post（会原样回显收到的请求）
 *   PAYLOAD     要 POST 的数据，JSON 对象字符串，如 {"username":"demo","password":"demo"}
 *   POST_MODE   form（默认，表单编码）或 json（请求体为 JSON）
 *   NOTE        可选备注，便于在日志里区分本次提交
 */

date_default_timezone_set('Asia/Shanghai');

/** 读取字符串环境变量，空值返回默认值 */
function env_str($name, $default = '')
{
    $v = getenv($name);
    return ($v === false || trim($v) === '') ? $default : trim($v);
}

/**
 * 把本次打印的全部内容追加写入 log/fallow.json，只保留最近 10 条。
 * @param array $lines 本次运行累积的打印行
 * @param array $meta  附带元数据（目标、方式、备注、是否成功）
 */
function write_log($lines, $meta)
{
    $dir = __DIR__ . '/log';
    if (!is_dir($dir)) {
        mkdir($dir, 0755, true);
    }
    $file = $dir . '/fallow.json';

    $records = file_exists($file) ? json_decode(file_get_contents($file), true) : [];
    if (!is_array($records)) {
        $records = [];
    }

    $record = [
        'time'   => date('c'),
        'url'    => $meta['url'],
        'mode'   => $meta['mode'],
        'output' => implode("\n", $lines),
    ];
    if ($meta['note'] !== '') {
        $record['note'] = $meta['note'];
    }
    if (isset($meta['ok'])) {
        $record['ok'] = $meta['ok'];
    }

    array_unshift($records, $record);         // 最新记录放最前
    $records = array_slice($records, 0, 10);  // 只保留最近 10 条

    file_put_contents(
        $file,
        json_encode($records, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n"
    );
}

$url  = env_str('TARGET_URL', 'https://httpbin.org/post');
$note = env_str('NOTE', '');
$mode = strtolower(env_str('POST_MODE', 'form'));
if ($mode !== 'json') {
    $mode = 'form'; // 只接受 form / json 两种，其他一律回退到 form
}

// 本次运行的所有打印内容先攒在数组里，最后统一输出 + 落盘，保证日志与控制台完全一致
$lines = [];
$lines[] = '===== Fallow 提交开始 =====';
$lines[] = '时间：' . date('c');
$lines[] = "目标：{$url}";
$lines[] = '方式：' . strtoupper($mode);
if ($note !== '') {
    $lines[] = "备注：{$note}";
}

// 解析前端传来的数据；非合法 JSON 对象时记录错误后退出
$payloadRaw = env_str('PAYLOAD', '{}');
$payload = json_decode($payloadRaw, true);
if (!is_array($payload)) {
    $lines[] = "错误：PAYLOAD 不是合法的 JSON 对象：{$payloadRaw}";
    $lines[] = '===== Fallow 提交失败 =====';
    echo implode("\n", $lines) . "\n";
    write_log($lines, ['url' => $url, 'mode' => $mode, 'note' => $note, 'ok' => false]);
    exit(1);
}

// 按提交方式组装请求体与请求头
$headers = [
    'User-Agent: FallowClient/1.0 (GitHub Actions)',
    'Accept: application/json, text/plain, */*',
];
if ($mode === 'json') {
    $postFields = json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    $headers[] = 'Content-Type: application/json; charset=utf-8';
} else {
    $postFields = http_build_query($payload);
    $headers[] = 'Content-Type: application/x-www-form-urlencoded';
}
$lines[] = "提交内容：{$postFields}";
$lines[] = '----------------------------';

$ch = curl_init($url);
curl_setopt_array($ch, [
    CURLOPT_POST           => true,
    CURLOPT_POSTFIELDS     => $postFields,
    CURLOPT_HTTPHEADER     => $headers,
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_FOLLOWLOCATION => true,
    CURLOPT_TIMEOUT        => 30,
    CURLOPT_CONNECTTIMEOUT => 10,
]);
$body     = curl_exec($ch);
$httpCode = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
$error    = curl_error($ch);
curl_close($ch);

if ($error !== '') {
    $lines[] = "POST 请求失败：{$error}";
    $lines[] = '===== Fallow 提交失败 =====';
    echo implode("\n", $lines) . "\n";
    write_log($lines, ['url' => $url, 'mode' => $mode, 'note' => $note, 'ok' => false]);
    exit(1);
}
if ($httpCode < 200 || $httpCode >= 300) {
    $lines[] = "第三方返回 HTTP {$httpCode}：{$body}";
    $lines[] = '===== Fallow 提交失败 =====';
    echo implode("\n", $lines) . "\n";
    write_log($lines, ['url' => $url, 'mode' => $mode, 'note' => $note, 'ok' => false]);
    exit(1);
}

$lines[] = "第三方响应 HTTP {$httpCode}：";
$lines[] = $body;
$lines[] = '===== Fallow 提交完成 =====';

echo implode("\n", $lines) . "\n";
write_log($lines, ['url' => $url, 'mode' => $mode, 'note' => $note, 'ok' => true]);
