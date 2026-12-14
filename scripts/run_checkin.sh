#!/usr/bin/env bash
# Linux cron 自动签到启动脚本
# 功能：防并发锁 + 5 分钟内随机延迟 + 外层进程超时保护 + 按天日志归档与过期清理

set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/opt/emby-checkin}"
VENV_PYTHON="${PROJECT_DIR}/.venv/bin/python"
ENTRY_SCRIPT="${PROJECT_DIR}/main.py"
LOG_DIR="${PROJECT_DIR}/logs"
LOCK_FILE="${PROJECT_DIR}/.checkin.lock"

# 随机延迟上限（秒），默认 300 秒（5 分钟）；手动调试可传 MAX_DELAY=0 跳过等待
MAX_DELAY="${MAX_DELAY:-300}"
# 单次签到进程外层超时上限（秒），默认 1800 秒（30 分钟），防止底层连接异常挂死占锁
MAX_RUN_SECONDS="${MAX_RUN_SECONDS:-1800}"
# 日志保留天数
LOG_RETENTION_DAYS="${LOG_RETENTION_DAYS:-30}"

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export LANG="${LANG:-C.UTF-8}"
export PYTHONUTF8=1
export PYTHONUNBUFFERED=1

log() {
    printf '[%s] %s\n' "$(date '+%F %T')" "$*"
}

# 1. 先校验项目目录存在，避免路径写错时误建空目录
if [[ ! -d "${PROJECT_DIR}" ]]; then
    log "ERROR: 项目目录不存在: ${PROJECT_DIR}" >&2
    exit 1
fi

cd "${PROJECT_DIR}"

mkdir -p "${LOG_DIR}"
LOG_FILE="${LOG_DIR}/checkin-$(date +%F).log"

# 将标准输出与错误输出统一追加到按天日志
exec >> "${LOG_FILE}" 2>&1

if [[ ! -x "${VENV_PYTHON}" ]]; then
    log "ERROR: 未找到虚拟环境解释器: ${VENV_PYTHON}"
    exit 1
fi

if [[ ! -f "${ENTRY_SCRIPT}" ]]; then
    log "ERROR: 未找到入口脚本: ${ENTRY_SCRIPT}"
    exit 1
fi

# 2. 非阻塞文件锁：明确检测 flock 是否可用，避免缺失时误判为“已有进程运行”
has_lock=0
if command -v flock >/dev/null 2>&1; then
    exec 200>"${LOCK_FILE}"
    if ! flock -n 200; then
        log "WARN: 检测到已有签到进程正在运行，跳过本次触发"
        exit 0
    fi
    has_lock=1
else
    log "WARN: 系统未安装 flock，本次运行未启用并发文件锁"
fi

# 3. 计算 0 ~ MAX_DELAY 秒随机延迟（强制十进制，避免前导 0 触发八进制解析异常）
delay=0
if [[ "${MAX_DELAY}" =~ ^[0-9]+$ ]]; then
    max_delay=$(( 10#${MAX_DELAY} ))
    if (( max_delay > 0 )); then
        if command -v shuf >/dev/null 2>&1; then
            delay="$(shuf -i "0-${max_delay}" -n 1)"
        else
            delay="$(( RANDOM % (max_delay + 1) ))"
        fi
    fi
fi

log "触发签到任务 (PID=$$)，将在 ${delay} 秒后开始执行 (参数: ${*:-无})"
if (( delay > 0 )); then
    sleep "${delay}"
fi

# 4. 执行签到（关闭子进程继承的 fd 200，并启用可选外层 timeout 兜底）
run_cmd=("${VENV_PYTHON}" "${ENTRY_SCRIPT}" "$@")
if [[ "${MAX_RUN_SECONDS}" =~ ^[0-9]+$ ]]; then
    max_run=$(( 10#${MAX_RUN_SECONDS} ))
    if (( max_run > 0 )) && command -v timeout >/dev/null 2>&1; then
        run_cmd=(timeout --kill-after=30 "${max_run}" "${run_cmd[@]}")
    fi
fi

log "开始执行签到..."
set +e
if (( has_lock == 1 )); then
    "${run_cmd[@]}" 200>&-
    exit_code=$?
else
    "${run_cmd[@]}"
    exit_code=$?
fi
set -e

if (( exit_code == 124 || exit_code == 137 )); then
    log "ERROR: 签到进程超出外层超时限制 (${MAX_RUN_SECONDS}s) 被强制终止，退出码: ${exit_code}"
else
    log "签到执行结束，退出码: ${exit_code}"
fi

# 5. 清理过期日志（强制十进制解析）
if [[ "${LOG_RETENTION_DAYS}" =~ ^[0-9]+$ ]]; then
    retention_days=$(( 10#${LOG_RETENTION_DAYS} ))
    if (( retention_days > 0 )); then
        find "${LOG_DIR}" -maxdepth 1 -type f -name 'checkin-*.log' -mtime +"${retention_days}" -delete 2>/dev/null || true
    fi
fi

exit "${exit_code}"
