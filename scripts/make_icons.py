"""从设计稿(web/design/fixmate_icon.jpeg)生成 app 里用到的各种尺寸的图标。

用法(在 web/ 目录下):
    uv run --project ../backend --with pillow --with numpy --with scipy python ../scripts/make_icons.py
    iconutil -c icns /tmp/FixMate.iconset -o design/FixMate.icns
标签页用的小图标 `public/favicon.svg` 是手工简化的(原图细节太多,16 像素会糊),`favicon-32.png` 由它渲染。
换设计稿后重新运行,再重新构建前端。
"""
import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

SRC = "design/fixmate_icon.jpeg"
OUT = "public"
img = Image.open(SRC).convert("RGB")
a = np.asarray(img).astype(np.int16)

# 1. 背景(近白,并且和图像边缘相连)= 圆角方块以外的部分。机器人身上的白色在圆角方块里面,不和边缘相连
near_white = (a.min(axis=2) >= 235)
labels, n = ndimage.label(near_white)
border = set(np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))) - {0}
bg = np.isin(labels, list(border))
shape = ~bg
shape = ndimage.binary_fill_holes(shape)
ys, xs = np.where(shape)
x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
print("圆角方块范围", x0, y0, x1, y1, "宽高", x1 - x0, y1 - y0)

# 2. 去掉边缘一圈被白底污染的像素,再轻微羽化,得到干净的抗锯齿透明边
hard = ndimage.binary_erosion(shape, iterations=2)
mask = Image.fromarray((hard * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.1))
rgba = img.copy().convert("RGBA")
rgba.putalpha(mask)
sq = rgba.crop((x0 + 1, y0 + 1, x1 - 1, y1 - 1))
side = max(sq.size)
canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
canvas.paste(sq, ((side - sq.width) // 2, (side - sq.height) // 2), sq)
full = canvas.resize((1024, 1024), Image.LANCZOS)  # 圆角方块铺满整张图,四角透明
full.save("design/logo-1024.png")

def scaled(size, inner=1.0):
    """圆角方块缩到 size*inner,居中放在 size 的透明画布上。"""
    s = round(size * inner)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(full.resize((s, s), Image.LANCZOS), ((size - s) // 2, (size - s) // 2))
    return out

# 3. 网页应用图标(留一点边,Chrome 应用和通知里更舒服)、苹果触摸图标、可遮罩图标
scaled(512, 0.94).save(f"{OUT}/icon-512.png")
scaled(192, 0.94).save(f"{OUT}/icon-192.png")
navy = tuple(int(v) for v in np.asarray(full.convert("RGB").resize((8, 8)))[4, 4])  # 取图中央背景附近的深蓝
edge = np.asarray(img)[y0 + 30, (x0 + x1) // 2]  # 圆角方块上沿内侧的颜色,铺满方形底
bgcol = tuple(int(v) for v in edge)
def opaque(size):
    base = Image.new("RGBA", (size, size), bgcol + (255,))
    base.alpha_composite(full.resize((size, size), Image.LANCZOS))
    return base.convert("RGB")
opaque(180).save(f"{OUT}/apple-touch-icon.png")  # iOS 自己加圆角,所以给铺满的方形
opaque(512).save(f"{OUT}/icon-maskable-512.png")  # 图案占约 70%,在遮罩的安全区里
# 4. 侧边栏用的(38 像素显示,给 3 倍清晰度)
scaled(128, 1.0).save(f"{OUT}/logo.png")

# 5. macOS 应用图标(.icns 用):按苹果的模板,图形占 824/1024,四周留白
iconset = "/tmp/FixMate.iconset"
import os, shutil
shutil.rmtree(iconset, ignore_errors=True); os.makedirs(iconset)
for base in (16, 32, 128, 256, 512):
    for scale in (1, 2):
        px = base * scale
        scaled(px, 824 / 1024).save(f"{iconset}/icon_{base}x{base}{'@2x' if scale == 2 else ''}.png")
print("背景色", bgcol, "完成")
