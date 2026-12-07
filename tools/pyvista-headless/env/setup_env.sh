#!/usr/bin/env bash
# 一次性把 pyvista-headless 的 Python 环境建起来，并如实告诉你缺哪些系统包。
#
# 红线：ALLOW_SYSTEM_INSTALL=false（默认）时，本脚本只「打印」apt/brew 命令，
# 绝不自己执行 sudo —— 系统级安装的决策权必须留在人手里。
#
# 用法：
#   bash env/setup_env.sh                     # 默认 python3.10 + .venv
#   PYTHON_VERSION=3.11 bash env/setup_env.sh # 换解释器
#   MANAGER=conda bash env/setup_env.sh       # 走 conda
#   ALLOW_SYSTEM_INSTALL=true bash env/setup_env.sh   # 真的去装系统依赖（会 sudo）
set -euo pipefail

PYTHON_VERSION="${PYTHON_VERSION:-3.10}"
OS_FAMILY="${OS_FAMILY:-auto}"
MANAGER="${MANAGER:-venv}"                # venv | conda
ENV_DIR="${ENV_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
VENV_NAME="${VENV_NAME:-.venv}"
ALLOW_SYSTEM_INSTALL="${ALLOW_SYSTEM_INSTALL:-false}"
ALLOW_DOWNGRADE="${ALLOW_DOWNGRADE:-true}"
REQUIREMENTS="${ENV_DIR}/env/requirements.txt"

if [ "$OS_FAMILY" = "auto" ]; then
  case "$(uname -s)" in
    Linux*)  OS_FAMILY=linux ;;
    Darwin*) OS_FAMILY=macos ;;
    MINGW*|MSYS*|CYGWIN*) OS_FAMILY=windows ;;
    *) OS_FAMILY=linux ;;
  esac
fi

info() { printf '\n[setup] %s\n' "$*"; }
warn() { printf '[setup][WARN] %s\n' "$*" >&2; }

# ---------------------------------------------------------------- 系统依赖
# 无头渲染真正缺的通常是 mesa/xvfb，不是 pip 包。
SYSTEM_PKGS_LINUX=(mesa-utils libgl1-mesa-glx libglib2.0-0 xvfb libxrender1 libsm6)
SYSTEM_PKGS_DEBIAN12=(mesa-utils libgl1 libglib2.0-0 xvfb libxrender1 libsm6)
SYSTEM_PKGS_MACOS=(mesa-noarch)

info "OS_FAMILY=${OS_FAMILY}  PYTHON_VERSION=${PYTHON_VERSION}  MANAGER=${MANAGER}"

print_system_commands() {
  case "$OS_FAMILY" in
    linux)
      if command -v apt-get >/dev/null 2>&1; then
        echo "  sudo apt-get update"
        if apt-cache show libgl1-mesa-glx >/dev/null 2>&1; then
          echo "  sudo apt-get install -y ${SYSTEM_PKGS_LINUX[*]}"
        else
          # Ubuntu 24.04 / Debian 12 起 libgl1-mesa-glx 已被 libgl1 取代
          echo "  sudo apt-get install -y ${SYSTEM_PKGS_DEBIAN12[*]}"
        fi
      elif command -v dnf >/dev/null 2>&1; then
        echo "  sudo dnf install -y mesa-libGL mesa-demos xorg-x11-server-Xvfb glib2 libXrender"
      elif command -v yum >/dev/null 2>&1; then
        echo "  sudo yum install -y mesa-libGL mesa-demos xorg-x11-server-Xvfb glib2 libXrender"
      else
        warn "没认出包管理器，请手动确认 libGL / Xvfb 是否可用"
      fi
      ;;
    macos)
      echo "  brew install mesa && brew install --cask xquartz   # macOS 一般不需要，桌面环境自带上下文"
      ;;
    windows)
      echo "  Windows 桌面不需要 Xvfb；VTK wheel 自带 OpenGL 运行时。"
      echo "  若报缺 DLL：装「Microsoft Visual C++ Redistributable 2015-2022」(x64)。"
      ;;
  esac
}

info "无头渲染所需的系统级依赖："
print_system_commands

if [ "$OS_FAMILY" = "linux" ]; then
  if [ "$ALLOW_SYSTEM_INSTALL" = "true" ]; then
    warn "ALLOW_SYSTEM_INSTALL=true —— 即将执行系统包安装（可能需要 sudo 密码）"
    if command -v apt-get >/dev/null 2>&1; then
      apt-get update -y || warn "apt-get update 失败，继续尝试安装"
      apt-get install -y "${SYSTEM_PKGS_LINUX[@]}" 2>/dev/null \
        || apt-get install -y "${SYSTEM_PKGS_DEBIAN12[@]}" \
        || warn "系统包安装失败：请手动执行上面打印的命令"
    elif command -v dnf >/dev/null 2>&1; then
      dnf install -y mesa-libGL mesa-demos xorg-x11-server-Xvfb glib2 libXrender || warn "dnf 安装失败"
    else
      warn "没有 apt-get/dnf，跳过自动安装"
    fi
  else
    info "ALLOW_SYSTEM_INSTALL=false —— 未安装任何系统包（默认行为）。缺 Xvfb 时用：xvfb-run -a python src/render_report.py"
  fi
fi

# ---------------------------------------------------------------- Python 环境
activate_venv() {
  if [ -f "${VENV_PATH}/bin/activate" ]; then
    # shellcheck disable=SC1090
    source "${VENV_PATH}/bin/activate"
  elif [ -f "${VENV_PATH}/Scripts/activate" ]; then
    # Windows（含 Git Bash）里是 Scripts\，不是 bin\
    # shellcheck disable=SC1090
    source "${VENV_PATH}/Scripts/activate"
  else
    warn "找不到 activate 脚本：${VENV_PATH}"
    return 1
  fi
}

PY_BIN=""
if [ "$MANAGER" = "conda" ]; then
  if ! command -v conda >/dev/null 2>&1; then
    warn "conda 不在 PATH 里。请安装 Miniconda，或改用：MANAGER=venv bash env/setup_env.sh"
    exit 1
  fi
  ENV_NAME="${CONDA_ENV_NAME:-pyvista-headless}"
  if ! conda env list | awk '{print $1}' | grep -qx "$ENV_NAME"; then
    info "conda create -n ${ENV_NAME} python=${PYTHON_VERSION}"
    conda create -y -n "$ENV_NAME" "python=${PYTHON_VERSION}"
  else
    info "复用已存在的 conda 环境 ${ENV_NAME}"
  fi
  conda activate "$ENV_NAME"
  PY_BIN="$(command -v python)"
else
  BASE_PY="$(command -v "python${PYTHON_VERSION}" || command -v python3 || command -v python || true)"
  if [ -z "$BASE_PY" ]; then
    warn "找不到 python${PYTHON_VERSION}/python3。请装解释器，或先 conda create -n pvkit python=${PYTHON_VERSION}"
    exit 1
  fi
  VENV_PATH="${ENV_DIR}/${VENV_NAME}"
  if [ ! -d "$VENV_PATH" ]; then
    info "venv 建在 ${VENV_PATH}（解释器：$("$BASE_PY" --version 2>&1)）"
    "$BASE_PY" -m venv "$VENV_PATH"
  else
    info "复用已存在的 venv：${VENV_PATH}"
  fi
  activate_venv
  PY_BIN="$(command -v python)"
fi

info "pip 安装 ${REQUIREMENTS}"
"$PY_BIN" -m pip install --upgrade pip >/dev/null
if ! "$PY_BIN" -m pip install -r "$REQUIREMENTS"; then
  warn "主组合安装失败。ALLOW_DOWNGRADE=${ALLOW_DOWNGRADE}"
  if [ "$ALLOW_DOWNGRADE" = "true" ]; then
    warn "降级不是自动发生的：请先跑 python src/render_report.py 看 compat 的分类结论，"
    warn "确认属于遗留系统后再手工执行：pip install -r env/requirements-legacy.txt（高风险）"
  else
    warn "ALLOW_DOWNGRADE=false：不做任何降级，请人工排查"
  fi
  exit 1
fi

# ---------------------------------------------------------------- 版本校验
info "版本校验"
"$PY_BIN" - <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path("src").resolve()))
import compat

v = compat.get_versions()
print(f"  Python   : {v['python']}")
print(f"  PyVista  : {v['pyvista'] or '未安装'}")
print(f"  VTK(pkg) : {v['vtk'] or '未安装'}")
print(f"  VTK(rt)  : {v['vtk_runtime'] or '未安装'}"
      + ("   <-- 与 pip 记录不一致，疑似多套 VTK 混装" if v["vtk_mismatch"] else ""))
print(f"  numpy    : {v['numpy'] or '未安装'}")
print(f"  Pillow   : {v['pillow'] or '未安装'}")
missing = [k for k in ("pyvista", "vtk_runtime", "numpy", "pillow") if not v.get(k)]
if missing:
    raise SystemExit(f"关键依赖缺失：{', '.join(missing)}")
d = compat.diagnose_headless()
print(f"  DISPLAY  : {d['display'] or '(未设置)'}")
print(f"  Xvfb     : {'有' if d['xvfb_available'] else '无'}   xvfb-run: {'有' if d['xvfb_run_available'] else '无'}")
print(f"  渲染器   : {d['glxinfo_summary'] or '(glxinfo 不可用)'}")
PY

info "完成。下一步："
cat <<EOF
  # Linux 无头（推荐，xvfb-run 自己管 DISPLAY，用完自动收）
  xvfb-run -a python src/render_report.py --data data/input.vtk --out output

  # 或手工起虚拟显示（长驻服务/需要多次渲染时更省）
  Xvfb :99 -screen 0 1600x1200x24 & export DISPLAY=:99
  python src/render_report.py --data data/input.vtk

  # Windows / macOS 桌面：不需要 Xvfb，直接跑
  python src/render_report.py --data data\input.vtk

报告写在 output/report.md，版本快照写在 output/env.json。
EOF
