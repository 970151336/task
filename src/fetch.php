<?php
/**
 * 每天抓取网页数据，并把结果追加写入 file/data.json。
 * 目标地址可通过环境变量 TARGET_URL 覆盖，默认抓 httpbin 的公开 JSON 接口。
 * 支持两类目标：
 *   1. JSON 接口  -> 记录完整 JSON 内容
 *   2. 普通 HTML  -> 记录 <title> 与页面字节数
 *
 * 来源通过环境变量 SOURCE 区分：auto = 定时自动抓取，manual = 网页手动抓取。
 * 幂等：同一天的自动抓取只落一条记录，多个定时时段互为备份也不会重复写入。
 * 结论文件：file/log.json 记录真实成败（FETCHED/ALREADY/ERROR），
 *           页面与 Actions 摘要以它为准，而不是只看退出码或绿色勾选。
 */

date_default_timezone_set('Asia/Shanghai'); // 统一使用北京时间

/**
 * 写结论文件。目录不存在时自动创建。
 *
 * @param string $result  FETCHED / ALREADY / ERROR
 * @param bool   $ok      真实成败
 * @param string $message 人类可读结论
 * @param array  $extra   附加字段（count/type/source 等）
 */
function write_conclusion($result, $ok, $message, $extra = array())
{
    // 脚本已移入 src/，数据目录在仓库根目录的 file/，因此取上一级目录
    $dir = dirname(__DIR__) . '/file';
    if (!is_dir($dir)) {
        mkdir($dir, 0755, true);
    }
    $data = array_merge(array(
        'result'  => $result,
        'ok'      => $ok,
        'at'      => date('c'),
        'message' => $message,
    ), $extra);
    file_put_contents(
        $dir . '/log.json',
        json_encode($data, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n"
    );
}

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

// 脚本已移入 src/，数据目录在仓库根目录的 file/，因此取上一级目录
$dataDir = dirname(__DIR__) . '/file';
if (!is_dir($dataDir)) {
    mkdir($dataDir, 0755, true);
}
$file = $dataDir . '/data.json';

$history = file_exists($file) ? json_decode(file_get_contents($file), true) : array();
if (!is_array($history)) {
    $history = array();
}

// 幂等：自动抓取当天已经成功落过一条，就不再重复请求、重复写入。
// 手动抓取不在此限制内（用户显式点击，每次都应留下记录）。
if ($source === 'auto') {
    $today = date('Y-m-d');
    foreach ($history as $old) {
        if (isset($old['source'], $old['fetched_at']) &&
            $old['source'] === 'auto' && strpos($old['fetched_at'], $today) === 0) {
            $msg = "今日（{$today}）已有自动抓取记录，跳过重复抓取";
            write_conclusion('ALREADY', true, $msg, array(
                'source' => 'auto',
                'count'  => count($history),
                'date'   => $today,
            ));
            echo $msg . "\n";
            exit(0);
        }
    }
}

$ch = curl_init($url);
curl_setopt_array($ch, array(
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_FOLLOWLOCATION => true,
    CURLOPT_TIMEOUT        => 30,
    CURLOPT_USERAGENT      => 'DemoFetcher/1.0 (GitHub Actions)',
));
$body     = curl_exec($ch);
$httpCode = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
$error    = curl_error($ch);
curl_close($ch);

if ($error !== '') {
    $msg = "请求失败：{$error}";
    write_conclusion('ERROR', false, $msg, array('source' => $source, 'url' => $url, 'count' => count($history)));
    fwrite(STDERR, $msg . "\n");
    exit(1);
}
if ($httpCode !== 200) {
    $msg = "HTTP {$httpCode}：{$body}";
    write_conclusion('ERROR', false, $msg, array('source' => $source, 'url' => $url, 'count' => count($history)));
    fwrite(STDERR, $msg . "\n");
    exit(1);
}

// 尝试按 JSON 解析，失败则当作 HTML 页面处理
$json = json_decode($body, true);
if (is_array($json)) {
    $record = array(
        'fetched_at' => date('c'),
        'url'        => $url,
        'type'       => 'json',
        'source'     => $source,
        'data'       => $json,
    );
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
    $record = array(
        'fetched_at' => date('c'),
        'url'        => $url,
        'type'       => 'html',
        'source'     => $source,
        'title'      => $title,
        'bytes'      => strlen($body),
    );
    if ($note !== null) {
        $record['note'] = $note;
    }
    if ($visitor !== null) {
        $record['visitor'] = $visitor;
    }
}

array_unshift($history, $record);          // 最新记录放最前
$history = array_slice($history, 0, 288);  // 最多保留 288 条

file_put_contents(
    $file,
    json_encode($history, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n"
);

$msg = "已记录 {$record['fetched_at']} | 类型={$record['type']} | 来源={$source}";
write_conclusion('FETCHED', true, $msg, array(
    'source'      => $source,
    'url'         => $url,
    'type'        => $record['type'],
    'count'       => count($history),
    'fetched_at'  => $record['fetched_at'],
));
echo $msg . "\n";
