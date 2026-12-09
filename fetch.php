<?php
/**
 * Demo: 每天北京时间 8:25 抓取一个网页的数据，并把结果追加写入 data/history.json
 * 目标地址可通过环境变量 TARGET_URL 覆盖，默认抓 httpbin 的公开 JSON 接口。
 * 支持两类目标：
 *   1. JSON 接口  -> 记录完整 JSON 内容
 *   2. 普通 HTML  -> 记录 <title> 与页面字节数
 * 来源通过环境变量 SOURCE 区分：auto = 定时自动抓取，manual = 网页手动抓取。
 */

date_default_timezone_set('Asia/Shanghai'); // 统一使用北京时间

$url = getenv('TARGET_URL') ?: 'https://httpbin.org/get';

// 抓取来源：auto = 定时自动抓取，manual = 网页手动触发；默认按自动处理
$source = strtolower(trim((string) getenv('SOURCE')));
if ($source !== 'manual') {
    $source = 'auto';
}

// 可选的备注/标签：来自前端手动触发时传入的 workflow input（定时触发时为空）
$note = trim((string) getenv('NOTE'));
if ($note === '') {
    $note = null;
}

// 可选的访客信息：前端收集的 JSON 字符串（含 IP/地理位置/浏览器/屏幕等）
$visitor = null;
$visitorRaw = getenv('VISITOR');
if ($visitorRaw !== false && trim($visitorRaw) !== '') {
    $decoded = json_decode($visitorRaw, true);
    if (is_array($decoded)) {
        $visitor = $decoded;
    }
}

$ch = curl_init($url);
curl_setopt_array($ch, [
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_FOLLOWLOCATION => true,
    CURLOPT_TIMEOUT        => 30,
    CURLOPT_USERAGENT      => 'DemoFetcher/1.0 (GitHub Actions)',
]);
$body     = curl_exec($ch);
$httpCode = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
$error    = curl_error($ch);
curl_close($ch);

if ($error !== '') {
    fwrite(STDERR, "请求失败: {$error}\n");
    exit(1);
}
if ($httpCode !== 200) {
    fwrite(STDERR, "HTTP {$httpCode}: {$body}\n");
    exit(1);
}

// 尝试按 JSON 解析，失败则当作 HTML 页面处理
$json = json_decode($body, true);
if (is_array($json)) {
    $record = [
        'fetched_at' => date('c'),
        'url'        => $url,
        'type'       => 'json',
        'source'     => $source,
        'data'       => $json,
    ];
    if ($note !== null) {
        $record['note'] = $note;
    }
    if ($visitor !== null) {
        $record['visitor'] = $visitor;
    }
} else {
    $title = '';
    if (preg_match('/<title[^>]*>(.*?)<\/title>/is', $body, $m)) {
        $title = trim(html_entity_decode($m[1], ENT_QUOTES | ENT_HTML5, 'UTF-8'));
    }
    $record = [
        'fetched_at' => date('c'),
        'url'        => $url,
        'type'       => 'html',
        'source'     => $source,
        'title'      => $title,
        'bytes'      => strlen($body),
    ];
    if ($note !== null) {
        $record['note'] = $note;
    }
    if ($visitor !== null) {
        $record['visitor'] = $visitor;
    }
}

$dataDir = __DIR__ . '/data';
if (!is_dir($dataDir)) {
    mkdir($dataDir, 0755, true);
}
$file = $dataDir . '/history.json';

$history = file_exists($file) ? json_decode(file_get_contents($file), true) : [];
if (!is_array($history)) {
    $history = [];
}
array_unshift($history, $record);          // 最新记录放最前
$history = array_slice($history, 0, 288);  // 只保留最近一天（5 分钟 × 288）

file_put_contents(
    $file,
    json_encode($history, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n"
);

echo "已记录 {$record['fetched_at']} | 类型={$record['type']} | 来源={$source}\n";
