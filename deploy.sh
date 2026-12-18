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

config_has_totp() {
    local file="$1"
    [ -f "${file}" ] || return 1
    if command -v python3 >/dev/null 2>&1; then
        python3 - "${file}" <<'PY'
import json
import sys

try:
    with open(sys.argv[1], "r", encoding="utf-8") as f:
        config = json.load(f)
except Exception:
    sys.exit(1)
sys.exit(0 if config.get("totp_secret") else 1)
PY
    else
        grep -Eq '"totp_secret"[[:space:]]*:[[:space:]]*"[^"]+"' "${file}"
    fi
}

echo "==> 准备数据目录"
DATA_DIR="${HOME}/crypto-signal-data"
LEGACY_DATA_DIR="${PWD}/data"
mkdir -p "${DATA_DIR}"
chmod 700 "${DATA_DIR}"
echo "   数据目录: ${DATA_DIR}"

# 兼容旧版 override 将数据写入项目 ./data 的情况：仅在当前目录没有有效 TOTP 配置、旧目录有有效配置时迁移
if [ -f "${LEGACY_DATA_DIR}/system_config.json" ] \
    && config_has_totp "${LEGACY_DATA_DIR}/system_config.json" \
    && ! config_has_totp "${DATA_DIR}/system_config.json"; then
    echo "==> 检测到旧数据目录 ${LEGACY_DATA_DIR}，正在迁移到 ${DATA_DIR}"
    $COMPOSE stop crypto-signal >/dev/null 2>&1 || true
    BACKUP_DIR="${DATA_DIR}.bak-$(date +%Y%m%d%H%M%S)"
    if [ -d "${DATA_DIR}" ] && [ -n "$(ls -A "${DATA_DIR}" 2>/dev/null)" ]; then
        mv "${DATA_DIR}" "${BACKUP_DIR}"
        echo "   已备份当前数据目录到: ${BACKUP_DIR}"
    fi
    mkdir -p "${DATA_DIR}"
    chmod 700 "${DATA_DIR}"
    cp -a "${LEGACY_DATA_DIR}/." "${DATA_DIR}/"
    chmod 600 "${DATA_DIR}/system_config.json" 2>/dev/null || true
    echo "   迁移完成（旧目录 ${LEGACY_DATA_DIR} 保留作为备份）"
fi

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
