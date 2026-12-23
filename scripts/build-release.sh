#!/usr/bin/env bash
# 把 FixMate 打成独立的可执行程序和安装包(macOS),用户的电脑不需要装 Python。
#
#   ./scripts/build-release.sh -a            打 Apple 芯片(arm64)的包
#   ./scripts/build-release.sh -i            打 Intel 芯片(x86_64)的包(在 Apple 芯片的 Mac 上通过 Rosetta 打,需要装过 Rosetta)
#   ./scripts/build-release.sh -a -i         两种都打(同一次命令里版本号只加一次,两个包版本一致)
#   -v 1.2.0                                 手动指定版本号;不指定就把 pyproject.toml 里的小版本号加 1(0.1.0 → 0.1.1)
#   -n                                       不改版本号,用当前的(只是试打,不是发版)
#   -h                                       显示这段说明
#
# 版本号写在 backend/pyproject.toml 的 version 字段,打包前会直接改它(uv.lock 里的也会跟着变),**打完记得提交**。
# 构建失败会把这两个文件还原,版本号不会白涨。分两次分别打两种芯片时,第二次要用 -v 指定和第一次相同的版本号。
#
# 产物在 release/:
#   fixmate-<版本>-macos-<芯片>.pkg   安装包,发给别人用这个:双击安装后,终端里直接输入 fixmate
#       (装到 /usr/local/lib/fixmate,命令入口是 /usr/local/bin/fixmate;用户看不到里面的 _internal)
#   <芯片>/fixmate/                   安装包里装的那个程序目录(试一下用:<芯片>/fixmate/fixmate run;整个目录要一起放,不能只拿 fixmate 一个文件)
# 用 PyInstaller 打包(只在这里临时使用,不装进项目依赖)。注意:PyInstaller 里是字节码,能被还原,源码保护弱,只适合内部使用。
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="$root/release"
native="$(uname -m)"
pyproject="$root/backend/pyproject.toml"
lockfile="$root/backend/uv.lock"

usage() { sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

want_arm=0 want_intel=0 version_arg="" keep_version=0
while getopts "aiv:nh" opt; do
  case "$opt" in
    a) want_arm=1 ;;
    i) want_intel=1 ;;
    v) version_arg="$OPTARG" ;;
    n) keep_version=1 ;;
    h) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
if [ "$want_arm" = 0 ] && [ "$want_intel" = 0 ]; then
  echo "要告诉我打哪种芯片:-a(Apple 芯片)、-i(Intel 芯片),或两个都写。" >&2
  echo >&2
  usage >&2
  exit 2
fi
if [ -n "$version_arg" ] && [ "$keep_version" = 1 ]; then
  echo "-v 和 -n 不能一起用。" >&2
  exit 2
fi
if [ "$native" != arm64 ]; then
  echo "只能在 Apple 芯片的 Mac 上打包:Apple 芯片的包要本机打,Intel 的包通过 Rosetta 打。" >&2
  exit 2
fi
if [ "$want_intel" = 1 ]; then
  arch -x86_64 /usr/bin/true 2>/dev/null || { echo "需要先安装 Rosetta:softwareupdate --install-rosetta --agree-to-license" >&2; exit 1; }
fi

# ---------------------------------------------------------------- 版本号

current="$(awk -F'"' '/^version = "/ {print $2; exit}' "$pyproject")"
if ! [[ "${current}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "读不出 $pyproject 里的版本号(应该是 x.y.z),读到的是:${current}" >&2
  exit 1
fi
if [ -n "$version_arg" ]; then
  if ! [[ "$version_arg" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "版本号要写成 x.y.z,比如 1.2.0,收到:$version_arg" >&2
    exit 2
  fi
  version="$version_arg"
elif [ "$keep_version" = 1 ]; then
  version="${current}"
else
  IFS=. read -r major minor patch <<< "${current}"
  version="$major.$minor.$((patch + 1))"
fi

work="$(mktemp -d)"
cp "$pyproject" "$work/pyproject.toml.orig"
cp "$lockfile" "$work/uv.lock.orig"
ok=0
finish() {
  if [ "$ok" != 1 ] && [ "${version}" != "${current}" ]; then  # 没打成功:版本号还原回去
    cp "$work/pyproject.toml.orig" "$pyproject"
    cp "$work/uv.lock.orig" "$lockfile"
    echo "构建没有成功,pyproject.toml 和 uv.lock 已还原(版本号还是 ${current})。" >&2
  fi
  rm -rf "$work"
}
trap finish EXIT

if [ "${version}" != "${current}" ]; then
  awk -v v="${version}" 'BEGIN{done=0} !done && /^version = "/ {print "version = \"" v "\""; done=1; next} {print}' "$work/pyproject.toml.orig" > "$pyproject"
  echo "==> 版本号 ${current} → ${version}"
else
  echo "==> 版本号不变:${version}"
fi

# ---------------------------------------------------------------- 构建

echo "==> 构建前端"
(cd "$root/web" && { [ -d node_modules ] || npm install; } && npm run build)

cat > "$work/entry.py" <<'PY'
import sys

from fix_mate.cli import main

sys.exit(main())
PY

build_one() {
  local arch="$1"
  local dist="${out}/${arch}" build="$work/${arch}" python_args=()
  mkdir -p "$build"

  # 本机芯片用项目现有的环境;打 Intel 版要用 Intel 的 Python(通过 Rosetta 运行)和单独的环境
  if [ "${arch}" = x86_64 ]; then
    local py="cpython-3.12-macos-x86_64"
    uv python install "$py" --no-bin > /dev/null  # --no-bin:不要在 ~/.local/bin 里放 python3.12,免得影响平时用的 Python
    export UV_PROJECT_ENVIRONMENT="$root/backend/.venv-x86_64"
    python_args=(--python "$py")
  else
    unset UV_PROJECT_ENVIRONMENT
  fi

  echo "==> 打包后端(PyInstaller,${arch})"
  rm -rf "$dist/fixmate"
  mkdir -p "$dist"
  # 这几个包里有按名字动态导入的模块(uvicorn、langgraph、keyring 的后端、服务入口 fix_mate.api.app),要显式收集
  (cd "$root/backend" && uv run ${python_args[@]+"${python_args[@]}"} --with pyinstaller pyinstaller --noconfirm --name fixmate \
    --distpath "$dist" --workpath "$build/build" --specpath "$build" \
    --paths src \
    --collect-submodules fix_mate --collect-submodules uvicorn \
    --collect-submodules langgraph --collect-submodules langgraph_checkpoint_sqlite \
    --collect-submodules keyring --copy-metadata keyring --copy-metadata fix-mate \
    --collect-all claude_agent_sdk \
    --hidden-import fix_mate.api.app \
    --add-data "$root/web/dist:web_dist" \
    "$work/entry.py" > "$build/pyinstaller.log" 2>&1) || { tail -30 "$build/pyinstaller.log"; return 1; }

  # 通知小应用(FixMate.app):发系统通知用,图标是 FixMate 的,点击能打开页面。放在程序旁边,第一次用时由后端复制到数据目录
  echo "==> 编译通知小应用($arch)"
  "$root/scripts/build-notifier.sh" "$arch" "$dist/fixmate/FixMate.app" || return 1
  if ! file "$dist/fixmate/FixMate.app/Contents/MacOS/FixMateNotifier" | grep -q "$arch"; then
    echo "通知小应用不是 $arch 的" >&2
    return 1
  fi

  # 包里不能带个人信息:包的元数据里有 pyproject.toml 的作者姓名和邮箱,direct_url.json 里有源码在本机的路径(含用户名)。
  # 都只是 pip 用的信息,程序运行不用,打完直接去掉;再扫一遍,发现还有就算失败
  local meta
  for meta in "$dist"/fixmate/_internal/fix_mate-*.dist-info; do
    rm -f "$meta/direct_url.json"
    sed -i.bak -E '/^(Author|Author-email|Maintainer|Maintainer-email):/d' "$meta/METADATA" && rm -f "$meta/METADATA.bak"
    sed -i.bak '/direct_url.json/d' "$meta/RECORD" && rm -f "$meta/RECORD.bak"
  done
  local leaks
  leaks="$(grep -rIl -e "$(id -un)" -e "$(git -C "$root" config user.email || echo no-email)" -e "$(git -C "$root" config user.name || echo no-name)" "$dist/fixmate" 2>/dev/null | head -5 || true)"
  if [ -n "$leaks" ]; then
    echo "包里发现了本机的用户名、git 姓名或邮箱,下面这些文件里有:" >&2
    echo "$leaks" >&2
    return 1
  fi

  # 确认真的是要的芯片、版本号对(装错环境会打出另一个芯片的程序;版本号来自安装的包信息)
  local built
  built="$(file "$dist/fixmate/fixmate" | grep -o 'arm64\|x86_64' | head -1)"
  if [ "${built}" != "${arch}" ]; then
    echo "打出来的程序是 ${built},不是 ${arch}" >&2
    return 1
  fi
  local reported
  reported="$("$dist/fixmate/fixmate" --version | awk '{print $2}')"
  if [ "${reported}" != "${version}" ]; then
    echo "打出来的程序报告版本 ${reported},不是 ${version}" >&2
    return 1
  fi

  echo "==> 冒烟测试(${arch}):演示模式启动,看页面和接口都能响应"
  local port=8797 ready=0 page
  FIXMATE_PORT=$port FIXMATE_DATA_DIR="$build/smoke" "$dist/fixmate/fixmate" run -d > "$build/smoke.log" 2>&1 &
  local pid=$!
  for _ in $(seq 1 60); do
    sleep 1
    if curl -sf -m 2 "http://127.0.0.1:$port/api/setup" > /dev/null; then ready=1; break; fi
  done
  page=$(curl -s -m 3 "http://127.0.0.1:$port/" | grep -c "<div id=\"root\"" || true)
  kill -INT "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  if [ "$ready" != 1 ] || [ "$page" = 0 ]; then
    echo "冒烟测试失败(接口响应=$ready,页面=$page),日志:" >&2
    tail -30 "$build/smoke.log" >&2
    return 1
  fi

  echo "==> 做 .pkg 安装包(${arch})"
  local pkgname="fixmate-${version}-macos-${arch}.pkg" stage="$build/pkgroot"
  rm -f "${out}/$pkgname"
  mkdir -p "$stage/usr/local/lib" "$stage/usr/local/bin"
  ditto --norsrc "$dist/fixmate" "$stage/usr/local/lib/fixmate"
  ln -s ../lib/fixmate/fixmate "$stage/usr/local/bin/fixmate"
  # 安装前脚本:先删掉旧版本的程序目录。安装包是「覆盖」安装,不会删掉新版本里已经没有的文件,
  # 旧版本的 fix_mate-0.1.9.dist-info 之类会残留,程序按包名读版本号时可能读到旧的(界面里显示成旧版本)
  mkdir -p "$build/scripts"
  printf '%s\n' '#!/bin/sh' 'rm -rf /usr/local/lib/fixmate' 'exit 0' > "$build/scripts/preinstall"
  chmod +x "$build/scripts/preinstall"
  pkgbuild --root "$stage" --scripts "$build/scripts" --ownership recommended --identifier com.fixmate.cli --version "${version}" --install-location / "${out}/$pkgname" > /dev/null
  du -sh "${out}/$pkgname"
}

mkdir -p "${out}"
# 用 if 而不是 && :在 && 列表里调用的函数,里面的 set -e 会失效,中途出错不会停
if [ "$want_arm" = 1 ]; then build_one arm64; fi
if [ "$want_intel" = 1 ]; then build_one x86_64; fi

ok=1
echo
echo "完成,版本 ${version}。安装包在 ${out}:"
ls -1 "${out}" | grep "^fixmate-${version}-macos-.*\.pkg$" | sed 's/^/  /'
if [ "${version}" != "${current}" ]; then
  echo "pyproject.toml(和 uv.lock)里的版本号已改成 ${version},记得提交。"
fi
echo "用户安装:双击 .pkg;卸载:sudo rm -rf /usr/local/lib/fixmate /usr/local/bin/fixmate(数据在 ~/.fixmate-projects,不受影响)"
