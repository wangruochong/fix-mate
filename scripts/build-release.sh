#!/usr/bin/env bash
# 把 FixMate 打成一个独立的可执行程序(macOS),用户的电脑不需要装 Python。产物在 release/:
#   release/fixmate-<版本>-macos-<芯片>.pkg   安装包,发给别人用这个:双击安装后,终端里直接输入 fixmate
#       (装到 /usr/local/lib/fixmate,命令入口是 /usr/local/bin/fixmate;用户看不到里面的 _internal)
#   release/fixmate-<版本>-macos-<芯片>.zip   同一份程序的压缩包(不用安装,解压后运行里面的 fixmate/fixmate)
#   release/fixmate/              上面压缩包解压前的目录(整个目录要一起放,不能只拿 fixmate 一个文件)
# 用 PyInstaller 打包(只在这里临时使用,不装进项目依赖)。注意:PyInstaller 里是字节码,能被还原,源码保护弱,只适合内部使用。
# 芯片:Apple 芯片和 Intel 芯片的 Mac 要在各自的机器上分别打包。
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="$root/release"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

echo "==> 构建前端"
(cd "$root/web" && { [ -d node_modules ] || npm install; } && npm run build)

echo "==> 打包后端(PyInstaller)"
cat > "$work/entry.py" <<'PY'
import sys

from fix_mate.cli import main

sys.exit(main())
PY
rm -rf "$out/fixmate"
mkdir -p "$out"
cd "$root/backend"
# 这几个包里有按名字动态导入的模块(uvicorn、langgraph、keyring 的后端、服务入口 fix_mate.api.app),要显式收集
uv run --with pyinstaller pyinstaller --noconfirm --name fixmate \
  --distpath "$out" --workpath "$work/build" --specpath "$work" \
  --paths src \
  --collect-submodules fix_mate --collect-submodules uvicorn \
  --collect-submodules langgraph --collect-submodules langgraph_checkpoint_sqlite \
  --collect-submodules keyring --copy-metadata keyring --copy-metadata fix-mate \
  --collect-all claude_agent_sdk \
  --hidden-import fix_mate.api.app \
  --add-data "$root/web/dist:web_dist" \
  "$work/entry.py" > "$work/pyinstaller.log" 2>&1 || { tail -30 "$work/pyinstaller.log"; exit 1; }

version="$("$out/fixmate/fixmate" --version | awk '{print $2}')"
arch="$(uname -m)"

echo "==> 冒烟测试:演示模式启动,看页面和接口都能响应"
port=8797
smoke="$work/smoke"
FIXMATE_PORT=$port FIXMATE_DATA_DIR="$smoke" "$out/fixmate/fixmate" run -d > "$work/smoke.log" 2>&1 &
pid=$!
ok=0
for _ in $(seq 1 40); do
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
(cd "$out" && ditto -c -k --norsrc --keepParent fixmate "$zipname")

echo "==> 做 .pkg 安装包"
pkgname="fixmate-$version-macos-$arch.pkg"
stage="$work/pkgroot"
mkdir -p "$stage/usr/local/lib" "$stage/usr/local/bin"
ditto --norsrc "$out/fixmate" "$stage/usr/local/lib/fixmate"
ln -s ../lib/fixmate/fixmate "$stage/usr/local/bin/fixmate"
rm -f "$out/$pkgname"
pkgbuild --root "$stage" --ownership recommended --identifier com.fixmate.cli --version "$version" --install-location / "$out/$pkgname" > /dev/null

du -sh "$out/fixmate" "$out/$zipname" "$out/$pkgname"
echo "完成:$out/$pkgname(发给别人用这个;卸载:sudo rm -rf /usr/local/lib/fixmate /usr/local/bin/fixmate,数据在 ~/.fixmate,不受影响)"
