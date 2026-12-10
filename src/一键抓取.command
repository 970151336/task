#!/bin/bash
# 一键触发 GitHub Actions 抓取任务（macOS 双击运行）
# 功能：触发抓取 → 等待完成 → 打开数据页面

REPO="970151336/task"
WORKFLOW_ID="fetch-hourly.yml"
DATA_URL="https://970151336.github.io/task/file/data.json"
PY="/usr/bin/python3"

echo "======================================"
echo "        一键触发数据抓取"
echo "======================================"
echo ""

# ---------- 1. 读取 GitHub 凭据 ----------
echo "[1/4] 读取 GitHub 凭据..."
TOKEN=$(printf "protocol=https\nhost=github.com\n\n" | git credential fill 2>/dev/null | grep '^password=' | cut -d= -f2-)
if [ -z "$TOKEN" ]; then
    echo "  ✗ 读取失败：本机没有保存 GitHub 凭据。"
    echo "    请先在终端执行一次 git push 并输入用户名密码。"
    echo ""
    read -p "按回车键关闭..."
    exit 1
fi
echo "  ✓ 凭据已读取"

# ---------- 2. 记录当前最新 run，然后触发 ----------
OLD_ID=$(curl -s -H "Accept: application/vnd.github+json" \
    "https://api.github.com/repos/$REPO/actions/runs?per_page=1" \
    | $PY -c "import sys,json; print(json.load(sys.stdin)['workflow_runs'][0]['id'])" 2>/dev/null)

echo "[2/4] 触发抓取任务..."
HTTP=$(curl -s -o /tmp/trigger_resp.json -w "%{http_code}" -X POST \
    -H "Authorization: Bearer $TOKEN" \
    -H "Accept: application/vnd.github+json" \
    "https://api.github.com/repos/$REPO/actions/workflows/$WORKFLOW_ID/dispatches" \
    -d '{"ref":"main"}')

if [ "$HTTP" != "204" ]; then
    echo "  ✗ 触发失败 (HTTP $HTTP)"
    cat /tmp/trigger_resp.json 2>/dev/null
    echo ""
    read -p "按回车键关闭..."
    exit 1
fi
echo "  ✓ 已触发"

# ---------- 3. 等待运行完成 ----------
echo "[3/4] 等待任务完成（约 15~30 秒）..."
NEW_ID=""
for i in $(seq 1 40); do
    sleep 3
    INFO=$(curl -s -H "Accept: application/vnd.github+json" \
        "https://api.github.com/repos/$REPO/actions/runs?per_page=1")
    NEW_ID=$(echo "$INFO" | $PY -c "import sys,json; print(json.load(sys.stdin)['workflow_runs'][0]['id'])" 2>/dev/null)
    STATE=$(echo "$INFO" | $PY -c "import sys,json; r=json.load(sys.stdin)['workflow_runs'][0]; print(r['status'], r['conclusion'] or '')" 2>/dev/null)

    if [ -n "$NEW_ID" ] && [ "$NEW_ID" != "$OLD_ID" ] && [[ "$STATE" == completed* ]]; then
        echo "  ✓ 运行完成：$STATE"
        break
    fi
    printf "."
done
echo ""

if [ -z "$NEW_ID" ] || [ "$NEW_ID" == "$OLD_ID" ]; then
    echo "  ! 未检测到新运行记录，请到 Actions 页面查看。"
fi

# ---------- 4. 等待 Pages 重建并显示结果 ----------
echo "[4/4] 等待 Pages 更新并读取数据..."
sleep 12
RESULT=$(curl -s "$DATA_URL" | $PY -c "
import sys,json
try:
    d = json.load(sys.stdin)
    print('条数：%d' % len(d))
    print('最新时间：%s' % d[0]['fetched_at'])
except Exception as e:
    print('读取失败：%s' % e)
" 2>/dev/null)
echo "  $RESULT"

echo ""
echo "======================================"
echo "数据页面：$DATA_URL"
echo "Actions  ：https://github.com/$REPO/actions"
echo "======================================"
echo ""

# 用默认浏览器打开数据页面
open "$DATA_URL" 2>/dev/null

read -p "按回车键关闭窗口..."
