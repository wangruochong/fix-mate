#!/usr/bin/env bash
# 编译「FixMate 通知小应用」:一个只负责发 macOS 通知的原生小应用(Swift)。
#   ./scripts/build-notifier.sh <arm64|x86_64> <输出的 .app 路径>
# 为什么要有它:用 osascript 发的通知,发送者永远是「脚本编辑器」(灰色的钢笔图标),点一下还会打开脚本编辑器的「打开文件」窗口。
# 自己的小应用发通知,图标和名字是 FixMate 的,点击时由我们决定做什么(打开页面并定位到缺陷)。
# 需要 Xcode 命令行工具里的 swiftc(装了 git 就有)。
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
arch="${1:?要指定芯片:arm64 或 x86_64}"
app="${2:?要指定输出的 .app 路径}"
command -v swiftc > /dev/null || { echo "没有 swiftc:请先安装 Xcode 命令行工具(xcode-select --install)" >&2; exit 1; }

rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
swiftc -O -target "$arch-apple-macos11.0" -o "$app/Contents/MacOS/FixMateNotifier" "$root/notifier/main.swift"
cp "$root/notifier/Info.plist" "$app/Contents/Info.plist"
cp "$root/web/design/FixMate.icns" "$app/Contents/Resources/FixMate.icns"
codesign --force --deep -s - "$app" 2> /dev/null  # 本地自签名,通知需要应用有签名
