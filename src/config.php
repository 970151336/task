<?php
/**
 * config.php —— 全局文件路径常量（PHP 侧唯一路径来源）
 * ============================================================================
 * 所有 PHP 脚本（fetch.php / fetch_bing.php / login.php）统一 require 本文件，
 * 读写文件时只使用这里定义的常量，不再各自拼接 dirname(__DIR__).'/file/xxx'。
 *
 * 改路径只改这里一处，其余脚本自动跟随。
 *
 * 目录说明：脚本位于 src/，数据目录在仓库根目录的 file/，故用 dirname(__DIR__)。
 */

// 数据目录（仓库根目录下的 file/）
define('FILE_DIR', dirname(__DIR__) . '/file');

// 各数据文件的完整路径
define('DATA_JSON',       FILE_DIR . '/data.json');        // 定时抓取数据
define('LOG_JSON',        FILE_DIR . '/log.json');         // 抓取结论（真实成败）
define('BING_IMAGE_JSON', FILE_DIR . '/bing_image.json');  // 必应每日一图
define('BING_LOG_JSON',   FILE_DIR . '/bing_log.json');    // 必应采集结论
define('AGENT_JSON',      FILE_DIR . '/agent.json');       // 第三方提交日志
define('IPTV_M3U',        FILE_DIR . '/iptv.m3u');         // IPTV 播放列表（兼容 VLC）
define('IPTV_JSON',       FILE_DIR . '/iptv.json');        // IPTV 分类数据（地区/类型，前端用）
define('IPTV_LOG_JSON',   FILE_DIR . '/iptv-log.json');    // IPTV 测活结论

/**
 * 确保数据目录存在（不存在则递归创建）。
 * 所有写文件前调用一次即可，避免各脚本重复写 mkdir 逻辑。
 */
function ensure_file_dir()
{
    if (!is_dir(FILE_DIR)) {
        mkdir(FILE_DIR, 0755, true);
    }
}
