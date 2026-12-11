<?php
/**
 * config.php —— 全局文件路径常量（PHP 侧唯一路径来源）
 * ============================================================================
 * 所有 PHP 脚本（fetch.php / fetch_bing.php / login.php）统一 require 本文件，
 * 读写文件时只使用这里定义的常量，不再各自拼接路径。
 *
 * 改路径只改这里一处，其余脚本自动跟随。
 *
 * 目录说明：脚本位于 src/，数据目录在仓库根目录，分两类：
 *   - data/  业务数据（抓取历史、壁纸、IPTV 列表与分类、第三方提交记录）
 *   - log/   运行结论（各任务真实成败，FETCHED/ALREADY/ERROR）
 * 前端展示读 data/，判断任务成败读 log/。两类分离，互不覆盖。
 */

// 仓库根目录下的两个数据目录
define('DATA_DIR', dirname(__DIR__) . '/data');
define('LOG_DIR',  dirname(__DIR__) . '/log');

// data/ —— 业务数据（前端展示用）
define('DATA_JSON',       DATA_DIR . '/data.json');        // 定时抓取数据
define('BING_IMAGE_JSON', DATA_DIR . '/bing_image.json');  // 必应每日一图
define('IPTV_M3U',        DATA_DIR . '/iptv.m3u');         // IPTV 播放列表（兼容 VLC）
define('IPTV_JSON',       DATA_DIR . '/iptv.json');        // IPTV 分类数据（地区/类型，前端用）

// log/ —— 运行记录与结论（统一用 .log 扩展名，判断真实成败）
// 注：AGENT_JSON 常量名沿用历史叫法，实际指向 log/agent.log，内容仍是 JSON 格式。
define('LOG_JSON',        LOG_DIR . '/log.json');          // 抓取结论（真实成败）
define('BING_LOG_JSON',   LOG_DIR . '/bing.log');          // 必应采集结论
define('IPTV_LOG_JSON',   LOG_DIR . '/iptv.log');          // IPTV 测活结论
define('AGENT_JSON',      LOG_DIR . '/agent.log');         // 第三方提交记录

/**
 * 确保所有数据目录都存在（不存在则递归创建）。
 * 所有写文件前调用一次即可，避免各脚本重复写 mkdir 逻辑。
 */
function ensure_data_dirs()
{
    foreach (array(DATA_DIR, LOG_DIR) as $dir) {
        if (!is_dir($dir)) {
            mkdir($dir, 0755, true);
        }
    }
}

/**
 * 兼容旧调用名：各脚本原本调用 ensure_file_dir()，保留为别名，
 * 这样无需改动每个脚本的调用点，也能保证两个目录都被创建。
 */
function ensure_file_dir()
{
    ensure_data_dirs();
}
