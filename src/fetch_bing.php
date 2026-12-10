<?php
/**
 * fetch_bing.php —— 采集「必应官方每日一图」，追加写入 file/bing_image.json
 * ============================================================================
 * 数据源：必应官方接口 HPImageArchive.aspx（不是任何第三方中转 API）。
 *   https://www.bing.com/HPImageArchive.aspx?format=js&idx=0&n=1&mkt=zh-CN
 *   idx=0 表示今天，n=1 表示取 1 张。接口本身无 CORS 头，所以由本脚本在
 *   GitHub Actions 服务端抓取，落成静态 JSON 后再由前端读取。
 *
 * 写入规则：
 *   1. file/bing_image.json 是一个数组，最新一天的记录放在最前面（array_unshift）。
 *   2. 按 startDate 去重：同一天的壁纸只保留一条，重复运行不会重复追加（幂等）。
 *   3. 保留最近 2000 条，避免文件无限膨胀。
 *   4. 真实成败写入 file/bing_log.json（独立于抓取任务的 file/log.json，互不覆盖）。
 *
 * 目录说明：脚本位于 src/，数据目录在仓库根目录的 file/，故用 dirname(__DIR__)。
 */
date_default_timezone_set('Asia/Shanghai');

/**
 * 写结论文件 file/bing_log.json。
 *
 * @param string $result  FETCHED / ALREADY / ERROR
 * @param bool   $ok      真实成败
 * @param string $message 人类可读结论
 * @param array  $extra   附加字段（count/date/url 等）
 */
function write_bing_conclusion($result, $ok, $message, $extra = array())
{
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
        $dir . '/bing_log.json',
        json_encode($data, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n"
    );
}

// 必应官方接口地址，可用环境变量 BING_API 覆盖（便于改市场/取多张）
$api = getenv('BING_API') ?: 'https://www.bing.com/HPImageArchive.aspx?format=js&idx=0&n=1&mkt=zh-CN';
$dir = dirname(__DIR__) . '/file';
if (!is_dir($dir)) {
    mkdir($dir, 0755, true);
}
$file = $dir . '/bing_image.json';

// 读取已有历史（不存在或非数组则视为空）
$history = file_exists($file) ? json_decode(file_get_contents($file), true) : array();
if (!is_array($history)) {
    $history = array();
}

// 请求必应官方接口
$ch = curl_init($api);
curl_setopt_array($ch, array(
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_FOLLOWLOCATION => true,
    CURLOPT_TIMEOUT        => 30,
    CURLOPT_USERAGENT      => 'Mozilla/5.0 (compatible; WallFollow/1.0; GitHub Actions)',
    CURLOPT_HTTPHEADER     => array('Accept: application/json'),
));
$body     = curl_exec($ch);
$httpCode = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
$error    = curl_error($ch);
curl_close($ch);

if ($error !== '') {
    $msg = "请求必应接口失败：{$error}";
    write_bing_conclusion('ERROR', false, $msg, array('url' => $api, 'count' => count($history)));
    fwrite(STDERR, $msg . "\n");
    exit(1);
}
if ($httpCode !== 200) {
    $msg = "必应接口返回 HTTP {$httpCode}";
    write_bing_conclusion('ERROR', false, $msg, array('url' => $api, 'count' => count($history)));
    fwrite(STDERR, $msg . "\n");
    exit(1);
}

$payload = json_decode($body, true);
if (!is_array($payload) || empty($payload['images'][0]) || !is_array($payload['images'][0])) {
    $msg = '必应接口返回内容中没有 images 数据：' . substr($body, 0, 200);
    write_bing_conclusion('ERROR', false, $msg, array('url' => $api, 'count' => count($history)));
    fwrite(STDERR, $msg . "\n");
    exit(1);
}

$img = $payload['images'][0];
$startRaw = isset($img['startdate']) ? (string) $img['startdate'] : '';
$endRaw   = isset($img['enddate']) ? (string) $img['enddate'] : '';
if ($startRaw === '') {
    $msg = '必应返回数据缺少 startdate，无法去重';
    write_bing_conclusion('ERROR', false, $msg, array('count' => count($history)));
    fwrite(STDERR, $msg . "\n");
    exit(1);
}

// 幂等：同一天已有记录则跳过，不重复追加
foreach ($history as $old) {
    if (isset($old['startDate']) && (string) $old['startDate'] === $startRaw) {
        $msg = " startDate={$startRaw} 的壁纸已存在，跳过重复写入";
        write_bing_conclusion('ALREADY', true, $msg, array(
            'count' => count($history),
            'date'  => $startRaw,
        ));
        echo $msg . "\n";
        exit(0);
    }
}

// 把 20261209 转成 2026-12-09，便于前端显示
$toIso = function ($s) {
    return (strlen($s) === 8) ? (substr($s, 0, 4) . '-' . substr($s, 4, 2) . '-' . substr($s, 6, 2)) : $s;
};

// urlBase 是相对路径（/th?id=...），补全为绝对地址；下载链接按官方命名规则拼接
$urlBaseRel = isset($img['urlbase']) ? $img['urlbase'] : '';
$imgUrlRel  = isset($img['url']) ? $img['url'] : '';
$host       = 'https://www.bing.com';
$urlBase    = $urlBaseRel !== '' ? $host . $urlBaseRel : '';
$imgUrl     = $imgUrlRel !== '' ? $host . $imgUrlRel : '';

$record = array(
    'date'          => $toIso($startRaw),
    'startDate'     => $startRaw,
    'endDate'       => $endRaw,
    'title'         => isset($img['title']) ? $img['title'] : '',
    'copyright'     => isset($img['copyright']) ? $img['copyright'] : '',
    'copyrightLink' => isset($img['copyrightlink']) ? $img['copyrightlink'] : '',
    'url'           => $imgUrl,
    'urlBase'       => $urlBase,
    'download'      => array(
        '1080p' => $urlBase !== '' ? $urlBase . '_1920x1080.jpg' : '',
        '4k'    => $urlBase !== '' ? $urlBase . '_UHD.jpg' : '',
    ),
    'collected_at'  => date('c'),
);

array_unshift($history, $record);            // 最新记录放最前
$history = array_slice($history, 0, 2000);   // 最多保留 2000 条

file_put_contents(
    $file,
    json_encode($history, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n"
);

$msg = "已追加 {$record['date']}《{$record['title']}》| 共 " . count($history) . " 条";
write_bing_conclusion('FETCHED', true, $msg, array(
    'count' => count($history),
    'date'  => $record['date'],
    'title' => $record['title'],
    'url'   => $imgUrl,
));
echo $msg . "\n";
