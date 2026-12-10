"""主窗口用的图片（assets/ui/）是这个脚本生成的：把下面这些小块排在一张网页上，用无界面的 Edge 按 5 种屏幕缩放各截一张，再裁开。

改了样子以后重新跑一遍：  python tools/make_ui_sprites.py
要求：本机装了 Edge（或 Chrome）和 Pillow；标题和按钮上的卡通字（站酷快乐体）是截图时从 Google Fonts 现取的，所以要能联网。
插件本身不需要这些东西，只读生成好的 PNG。吉祥物的原图是 tools/ui_src/cat.png。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "ui"
SRC = ROOT / "tools" / "ui_src"
SCALES = (1.0, 1.25, 1.5, 1.75, 2.0)

INK, MUTED, PINK, CREAM = "#5B3529", "#7F5B4F", "#F6A8A1", "#FFF3EA"
ZCOOL = "'ZCOOL KuaiLe','Microsoft YaHei UI',sans-serif"

HEXGEM = "M6 0.8 L10.8 3.6 V9.4 L6 12.2 L1.2 9.4 V3.6 Z"
STAR = "M6 0 Q6.6 5.4 12 6 Q6.6 6.6 6 12 Q5.4 6.6 0 6 Q5.4 5.4 6 0 Z"


def ward(fill):
    return (f'<svg width="16" height="16" viewBox="0 0 14 14"><circle cx="7" cy="7" r="5.6" fill="{fill}" stroke="{INK}" stroke-width="1.4"/>'
            f'<ellipse cx="7" cy="7" rx="1.1" ry="2.9" fill="{INK}"/><circle cx="4.7" cy="4.9" r="1" fill="#fff"/></svg>')


def card(h):
    return f'<div style="width:360px;height:{h}px;border:2.5px solid {INK};border-radius:24px;background:#fff"></div>'


def track(bg):
    return f'<div style="width:58px;height:30px;border:2.5px solid {INK};border-radius:15px;background:{bg}"></div>'


def chev(color, deg):
    return (f'<svg width="12" height="12" viewBox="0 0 12 12" style="display:block;transform:rotate({deg}deg)"><path d="M4 2 l4 4 -4 4" fill="none" '
            f'stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>')


def check(bg, edge, mark):
    gem = f'<svg width="12" height="13" viewBox="0 0 12 13"><path d="{HEXGEM}" fill="{mark}"/></svg>' if mark else ""
    return (f'<div style="width:22px;height:22px;border:2px solid {edge};border-radius:8px;background:{bg};display:flex;'
            f'align-items:center;justify-content:center">{gem}</div>')


def keys():
    def cap(side, off, letter, bg):
        return (f'<span style="position:absolute;{side}:{off}px;top:0;width:34px;height:34px;border:2.5px solid {INK};'
                f'border-radius:9px 9px 0 0;background:{bg};text-align:center;font:700 12px/17px Arial,sans-serif">{letter}</span>')
    return ('<div style="position:relative;width:360px;height:34px">'
            + cap("left", 26, "Q", "#fff") + cap("left", 64, "W", "#fff") + cap("left", 102, "E", "#fff") + cap("left", 140, "R", "#fff")
            + cap("right", 64, "D", "#FFE3A1") + cap("right", 26, "F", "#FFE3A1") + "</div>")


def button(bg, down=False, edge=INK, icon=INK):
    lip = 1 if down else 5
    top = 4 if down else 0
    gem = (f'<svg width="24" height="26" viewBox="0 0 12 13" style="position:absolute;left:16px;top:12.5px"><path d="{HEXGEM}" fill="#fff" '
           f'stroke="{icon}" stroke-width="1.3" stroke-linejoin="round"/><path d="M3.6 5 L6 3.6 L8.4 5" fill="none" stroke="{icon}" '
           f'stroke-width="1" stroke-linecap="round" stroke-linejoin="round"/></svg>')
    paw = (f'<svg width="26" height="26" viewBox="0 0 26 26" style="position:absolute;right:16px;top:12.5px"><ellipse cx="13" cy="17.5" rx="6.5" ry="5.2" '
           f'fill="{icon}"/><circle cx="5" cy="11.5" r="2.6" fill="{icon}"/><circle cx="10" cy="6.5" r="2.6" fill="{icon}"/>'
           f'<circle cx="16" cy="6.5" r="2.6" fill="{icon}"/><circle cx="21" cy="11.5" r="2.6" fill="{icon}"/></svg>')
    return (f'<div style="position:relative;margin-top:{top}px;width:360px;height:56px;border:2.5px solid {edge};border-radius:18px;'
            f'background:{bg};box-shadow:0 {lip}px 0 {edge}">{gem}{paw}</div>')


def words(text, size, w, h, color=INK, center=False, spacing=0):
    return (f'<div style="width:{w}px;font:400 {size}px/{h}px {ZCOOL};color:{color};white-space:nowrap;letter-spacing:{spacing}px;'
            f'text-align:{"center" if center else "left"}">{text}</div>')


def logbox():
    peek = (f'<svg width="60" height="34" viewBox="0 0 60 34" style="position:absolute;right:26px;top:-2px">'
            f'<path d="M7 24 L10 3 L26 14 Z M53 24 L50 3 L34 14 Z" fill="#fff" stroke="{INK}" stroke-width="2.5" stroke-linejoin="round"/>'
            f'<ellipse cx="30" cy="34" rx="26" ry="23" fill="#fff" stroke="{INK}" stroke-width="2.5"/>'
            f'<circle cx="21" cy="16" r="1.9" fill="{INK}"/><circle cx="39" cy="16" r="1.9" fill="{INK}"/></svg>')
    blush = ('<svg width="22" height="12" viewBox="0 0 22 12"><path d="M3 10 l4 -8 M10 10 l4 -8 M17 10 l4 -8" fill="none" stroke="#F2A69A" '
             'stroke-width="2.6" stroke-linecap="round"/></svg>')
    return (f'<div style="position:relative;width:360px;height:135px">{peek}'
            f'<div style="position:absolute;left:0;top:18px;width:360px;height:117px;border:2.5px solid {INK};border-radius:20px;background:#fff">'
            f'<div style="display:flex;align-items:center;gap:6px;margin:7px 0 0 12px;font:700 13px/20px \'Microsoft YaHei UI\',sans-serif">'
            f'<span>值班记录</span>{blush}</div></div></div>')


# 名字, 宽, 高（都是 4 的倍数，这样 1.25 / 1.75 倍时裁出来还是整像素）, 内容
SPRITES = [
    ("mascot", 132, 124, '<img src="cat.png" style="display:block;width:132px;height:122px">'),
    ("title", 144, 28, words("托子的小警察", 22, 144, 28)),
    ("bubble", 216, 60, f'<div style="width:214px;height:58px;border:2.5px solid {INK};border-radius:18px 18px 18px 4px;background:#fff"></div>'),
    ("say_idle", 192, 24, words("今天也只是随便打两把……", 15, 192, 24)),
    ("say_busy", 192, 24, words("又开一局吗……这把不送。", 15, 192, 24)),
    ("say_lobby", 192, 24, words("打野不来不怪我哦。", 15, 192, 24)),
    ("say_game", 192, 24, words("嘘……正在打，别吵我。", 15, 192, 24)),
    ("ward", 16, 16, ward("#A6EFC0")),
    ("ward_bad", 16, 16, ward("#F29A8E")),
    ("ward_hi", 16, 16, ward("#FFD86B")),
    ("card3", 360, 176, card(176)),
    ("card2", 360, 124, card(124)),
    ("card1", 360, 72, card(72)),
    ("card3x", 360, 304, card(302)),
    ("sw_on", 60, 32, track(PINK)),
    ("sw_off", 60, 32, track("#E6D5C9")),
    ("knob", 20, 20, '<div style="width:19px;height:19px;border-radius:50%;background:#fff"></div>'),
    ("chev_r", 12, 12, chev(MUTED, 0)),
    ("chev_d", 12, 12, chev(MUTED, 90)),
    ("chev_r_h", 12, 12, chev(INK, 0)),
    ("chev_d_h", 12, 12, chev(INK, 90)),
    ("cb_on", 24, 24, check("#BDE8EC", INK, INK)),
    ("cb_off", 24, 24, check("#fff", INK, "")),
    ("cb_on_dim", 24, 24, check("#F1E9E3", "#C4B2A7", "#C4B2A7")),
    ("cb_off_dim", 24, 24, check("#fff", "#C4B2A7", "")),
    ("keys", 360, 36, keys()),
    ("btn", 360, 64, button(PINK)),
    ("btn_hover", 360, 64, button("#F9BBB5")),
    ("btn_down", 360, 64, button("#EF9A92", down=True)),
    ("btn_off", 360, 64, button("#EADCD2", down=True, edge="#B9A498", icon="#B9A498")),
    ("t_launch", 224, 32, words("英雄联盟，启动！", 23, 224, 32, center=True, spacing=1)),
    ("t_show", 224, 32, words("切到游戏大厅", 23, 224, 32, center=True, spacing=1)),
    ("t_busy", 224, 32, words("启动中…", 23, 224, 32, center=True, spacing=1)),
    ("t_game", 224, 32, words("对局中", 23, 224, 32, color="#9A8177", center=True, spacing=1)),
    ("logbox", 360, 136, logbox()),
    ("spark", 16, 16, f'<svg width="16" height="16" viewBox="0 0 12 12"><path d="{STAR}" fill="#F2B544"/></svg>'),
    ("gem", 16, 16, f'<svg width="14" height="15" viewBox="0 0 12 13"><path d="{HEXGEM}" fill="#8FD8E0" stroke="{INK}" stroke-width="1.2" stroke-linejoin="round"/></svg>'),
    ("ping", 16, 20, f'<svg width="16" height="20" viewBox="0 0 14 18"><text x="7" y="15.5" text-anchor="middle" font-family="Arial,sans-serif" font-size="18" '
                     f'font-weight="900" fill="#F2B544" stroke="{INK}" stroke-width="1.6" stroke-linejoin="round" paint-order="stroke">?</text></svg>'),
]


def layout():
    """把小块一行行排开，行宽 760。返回 [(名字, x, y, w, h, 内容)] 和整张的宽高"""
    out, x, y, row_h, width = [], 0, 0, 0, 760
    for name, w, h, html in SPRITES:
        assert w % 4 == 0 and h % 4 == 0, name
        if x + w > width:
            x, y, row_h = 0, y + row_h + 8, 0
        out.append((name, x, y, w, h, html))
        x += w + 8
        row_h = max(row_h, h)
    return out, width, y + row_h


def find_browser():
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"):
        if os.path.isfile(p):
            return p
    sys.exit("没找到 Edge 或 Chrome")


def main():
    items, W, H = layout()
    browser = find_browser()
    work = Path(tempfile.mkdtemp(prefix="tuoz1-ui-"))
    shutil.copy(SRC / "cat.png", work / "cat.png")
    boxes = "".join(f'<div class="s" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px">{html}</div>' for _, x, y, w, h, html in items)
    page = ('<!doctype html><meta charset="utf-8">'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=ZCOOL+KuaiLe&display=swap">'
            f'<style>*{{box-sizing:border-box;margin:0;padding:0}}html,body{{background:transparent;color:{INK};'
            "font-family:'Microsoft YaHei UI',sans-serif}.s{position:absolute;overflow:hidden}</style>" + boxes)
    (work / "sheet.html").write_text(page, encoding="utf-8")
    for scale in SCALES:
        shot = work / f"sheet-{int(scale * 100)}.png"
        for attempt in range(3):
            subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars",
                            f"--user-data-dir={work / 'profile'}", "--default-background-color=00000000",
                            f"--force-device-scale-factor={scale}", f"--window-size={W},{H}", "--virtual-time-budget=8000",
                            f"--screenshot={shot}", (work / "sheet.html").as_uri()],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            # 浏览器的启动进程常常先退出，图是后台进程晚几秒才写出来的：等到文件出现、大小不再变
            size, deadline = -1, time.time() + 60
            while time.time() < deadline:
                now = shot.stat().st_size if shot.is_file() else -1
                if now > 0 and now == size:
                    break
                size = now
                time.sleep(1.0)
            if shot.is_file():
                break
        else:
            sys.exit(f"{scale} 倍的截图没出来")
        sheet = Image.open(shot).convert("RGBA")
        assert sheet.size == (round(W * scale), round(H * scale)), (sheet.size, W, H, scale)
        folder = OUT / str(int(scale * 100))
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("*.png"):
            old.unlink()
        for name, x, y, w, h, _ in items:
            box = tuple(round(v * scale) for v in (x, y, x + w, y + h))
            sheet.crop(box).save(folder / f"{name}.png", optimize=True)
        shutil.copy(shot, work / f"keep-{int(scale * 100)}.png")
    total = sum(f.stat().st_size for f in OUT.rglob("*.png"))
    print(f"生成 {len(items)} 张 × {len(SCALES)} 种缩放，共 {total // 1024} KB，整张的截图留在 {work}")


if __name__ == "__main__":
    main()
