#!/usr/bin/env bash
# 把 FixMate 打成一个独立的可执行程序(macOS),用户的电脑不需要装 Python。
#   ./scripts/build-release.sh            打本机芯片的版本
#   ./scripts/build-release.sh x86_64     在 Apple 芯片的 Mac 上打 Intel 版(通过 Rosetta,需要装过 Rosetta)
#   ./scripts/build-release.sh arm64      Apple 芯片版(只能在 Apple 芯片的 Mac 上打)
# 产物在 release/:
#   release/fixmate-<版本>-macos-<芯片>.pkg   安装包,发给别人用这个:双击安装后,终端里直接输入 fixmate
#       (装到 /usr/local/lib/fixmate,命令入口是 /usr/local/bin/fixmate;用户看不到里面的 _internal)
#   release/fixmate-<版本>-macos-<芯片>.zip   同一份程序的压缩包(不用安装,解压后运行里面的 fixmate/fixmate)
#   release/<芯片>/fixmate/                   上面压缩包解压前的目录(整个目录要一起放,不能只拿 fixmate 一个文件)
# 用 PyInstaller 打包(只在这里临时使用,不装进项目依赖)。注意:PyInstaller 里是字节码,能被还原,源码保护弱,只适合内部使用。
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="$root/release"
native="$(uname -m)"
arch="${1:-$native}"
case "$arch" in
  arm64 | x86_64) ;;
  *) echo "芯片只能是 arm64 或 x86_64,收到:$arch" >&2; exit 2 ;;
esac
dist="$out/$arch"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# 用哪个 Python 打包:本机芯片就用项目现有的环境;在 Apple 芯片上打 Intel 版,要用 Intel 的 Python(通过 Rosetta 运行)和单独的环境
python_args=()
if [ "$arch" != "$native" ]; then
  if [ "$native" != arm64 ]; then
    echo "Intel 的 Mac 打不了 Apple 芯片的版本,请在 Apple 芯片的 Mac 上打。" >&2
    exit 2
  fi
  arch -x86_64 /usr/bin/true 2>/dev/null || { echo "需要先安装 Rosetta:softwareupdate --install-rosetta --agree-to-license" >&2; exit 1; }
  py="cpython-3.12-macos-x86_64"
  uv python install "$py" --no-bin > /dev/null  # --no-bin:不要在 ~/.local/bin 里放 python3.12,免得影响平时用的 Python
  export UV_PROJECT_ENVIRONMENT="$root/backend/.venv-x86_64"
  python_args=(--python "$py")
fi

echo "==> 构建前端"
(cd "$root/web" && { [ -d node_modules ] || npm install; } && npm run build)

echo "==> 打包后端(PyInstaller,$arch)"
cat > "$work/entry.py" <<'PY'
import sys

from fix_mate.cli import main

sys.exit(main())
PY
rm -rf "$dist/fixmate"
mkdir -p "$dist"
cd "$root/backend"
# 这几个包里有按名字动态导入的模块(uvicorn、langgraph、keyring 的后端、服务入口 fix_mate.api.app),要显式收集
uv run ${python_args[@]+"${python_args[@]}"} --with pyinstaller pyinstaller --noconfirm --name fixmate \
  --distpath "$dist" --workpath "$work/build" --specpath "$work" \
  --paths src \
  --collect-submodules fix_mate --collect-submodules uvicorn \
  --collect-submodules langgraph --collect-submodules langgraph_checkpoint_sqlite \
  --collect-submodules keyring --copy-metadata keyring --copy-metadata fix-mate \
  --collect-all claude_agent_sdk \
  --hidden-import fix_mate.api.app \
  --add-data "$root/web/dist:web_dist" \
  "$work/entry.py" > "$work/pyinstaller.log" 2>&1 || { tail -30 "$work/pyinstaller.log"; exit 1; }

# 确认真的是要的芯片(装错环境会打出另一个芯片的程序)
built="$(file "$dist/fixmate/fixmate" | grep -o 'arm64\|x86_64' | head -1)"
if [ "$built" != "$arch" ]; then
  echo "打出来的程序是 $built,不是 $arch" >&2
  exit 1
fi
version="$("$dist/fixmate/fixmate" --version | awk '{print $2}')"

echo "==> 冒烟测试:演示模式启动,看页面和接口都能响应"
port=8797
smoke="$work/smoke"
FIXMATE_PORT=$port FIXMATE_DATA_DIR="$smoke" "$dist/fixmate/fixmate" run -d > "$work/smoke.log" 2>&1 &
pid=$!
ok=0
for _ in $(seq 1 60); do
  sleep 1
  if curl -sf -m 2 "http://127.0.0.1:$port/api/setup" > /dev/null; then ok=1; break; fi
done
page=$(curl -s -m 3 "http://127.0.0.1:$port/" | grep -c "<div id=\"root\"" || true)
kill -INT "$pid" 2>/dev/null || true
wait "$pid" 2>/dev/null || true
if [ "$ok" != 1 ] || [ "$page" = 0 ]; then
  echo "冒烟测试失败(接口响应=$ok,页面=$page),日志:" >&2
  tail -30 "$work/smoke.log" >&2
  exit 1
fi

echo "==> 压缩"
zipname="fixmate-$version-macos-$arch.zip"
rm -f "$out/$zipname"
(cd "$dist" && ditto -c -k --norsrc --keepParent fixmate "$out/$zipname")

echo "==> 做 .pkg 安装包"
pkgname="fixmate-$version-macos-$arch.pkg"
stage="$work/pkgroot"
mkdir -p "$stage/usr/local/lib" "$stage/usr/local/bin"
ditto --norsrc "$dist/fixmate" "$stage/usr/local/lib/fixmate"
ln -s ../lib/fixmate/fixmate "$stage/usr/local/bin/fixmate"
rm -f "$out/$pkgname"
pkgbuild --root "$stage" --ownership recommended --identifier com.fixmate.cli --version "$version" --install-location / "$out/$pkgname" > /dev/null

du -sh "$dist/fixmate" "$out/$zipname" "$out/$pkgname"
echo "完成:$out/$pkgname(发给别人用这个;卸载:sudo rm -rf /usr/local/lib/fixmate /usr/local/bin/fixmate,数据在 ~/.fixmate,不受影响)"
