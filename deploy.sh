#!/usr/bin/env bash
# 幂等部署脚本：拉取最新代码、重建镜像并启动服务
set -euo pipefail

cd "$(dirname "$0")"

REPO_URL="${REPO_URL:-https://github.com/benisong/crypto.git}"
BRANCH="${BRANCH:-main}"
PORT="${PORT:-8000}"

echo "==> 检查运行环境"
if ! command -v docker >/dev/null 2>&1; then
    echo "错误：未检测到 docker，请先安装 Docker Engine。" >&2
    exit 1
fi

if docker compose version >/dev/null 2>&1; then
    COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
    COMPOSE="docker-compose"
else
    echo "错误：未检测到 docker compose。" >&2
    exit 1
fi

echo "==> 拉取最新代码"
if [ -d .git ]; then
    git fetch --all --prune
    git reset --hard "origin/${BRANCH}"
    echo "   已更新到 origin/${BRANCH}"
else
    echo "   当前目录不是 Git 仓库，跳过 git pull"
fi

echo "==> 准备数据目录"
# 2.0 版本：数据目录改为宿主机用户目录
DATA_DIR="${HOME}/crypto-signal-data"
mkdir -p "${DATA_DIR}"
chmod 700 "${DATA_DIR}"
echo "   数据目录: ${DATA_DIR}"

echo "==> 构建并启动容器"
$COMPOSE up -d --build

echo "==> 等待服务就绪"
READY=0
for i in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
        echo "   服务已就绪"
        READY=1
        break
    fi
    sleep 2
done
if [ "${READY}" -ne 1 ]; then
    echo "错误：服务未在预期时间内就绪" >&2
    $COMPOSE logs --tail=80 || true
    exit 1
fi

IP_ADDR="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ -z "${IP_ADDR}" ] && IP_ADDR="服务器IP"

echo ""
echo "=================================================="
echo " 部署完成"
echo " 后台管理面板:  http://${IP_ADDR}:${PORT}/manage-panel"
echo " 健康检查:      http://${IP_ADDR}:${PORT}/health"
echo "=================================================="
echo " 首次访问 /manage-panel 会显示 Base32 密钥，"
echo " 绑定验证器 App 后输入 6 位动态码完成初始化。"
echo "=================================================="
