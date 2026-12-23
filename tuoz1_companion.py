#!/usr/bin/env python3
"""
tuoz1_companion.py — Tuoz1 Bot 客户端插件（Tuoz1 Companion）
==============================================
运行在玩家自己的电脑上，直接读取英雄联盟客户端的本地 API（LCU，与 LeagueAkari 相同的原理），
在每局游戏结束后把完整的比赛详情发给 Discord 机器人，让机器人可以播报 Riot 公开 API
拿不到的模式（例如海克斯大乱斗）。

只依赖 Python 标准库，可直接 `python tuoz1_companion.py` 运行，也可以用 PyInstaller 打包成 exe。

机器人地址固定为 SERVER_URL（v1.4.0 起写死在代码里，玩家不需要也不能自己填；
旧配置文件里保存的地址会在启动时被覆盖）。首次运行只提示输入在 Discord 里用
/插件令牌 获取的令牌，配置保存在 companion_config.json（打包版在 %APPDATA%\\Tuoz1Companion，源码运行时和脚本放在一起，见 data_dir）。

批量导入黑名单（v1.5.0）：把 League Akari 导出的「标记玩家」JSON 拖到 exe 图标上，
或者 `tuoz1_companion.py --import-blacklist 文件`。插件通过客户端把 puuid 换成名字，
再发给机器人存进你选的服务器的黑名单（要求你是那个服务器的管理员）。

窗口（v1.7.0）：连上机器人后弹出一个小窗口（tkinter，标准库），黑色命令行窗口自动藏起来，
点「完整日志」再显示。窗口里有「英雄联盟，启动！」按钮、「简中汉化」和「自动接受对局」开关：
汉化 = 把 Riot 的 league_of_legends.live.product_settings.yaml 里的 locale 改成 zh_CN
（简体中文的文字和语音），插件开着的时候 Riot 客户端改回去就再改过来。--no-gui 只用命令行。
云顶之弈现在是单独装的客户端，语言记在 teamfighttactics.live.product_settings.yaml 里，汉化把这份也一起改（v1.14.0）。

海克斯助手（v1.8.0）：海克斯大乱斗里三选一出来时，插件自动截下三张卡的标题发给机器人认，
机器人回每张卡对你这个英雄的梯队和排名，插件把它标在卡片上方，推荐的那张描边变亮，选完自动消失。
自动没认出来可以按 F6 手动认一次（只在海克斯大乱斗对局中占用 F6）；截图用系统自带的接口，游戏要用无边框模式。
"""
from __future__ import annotations

import argparse
import base64
import difflib
import gzip
import hashlib
import hmac
import http.client
import json
import logging
import math
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

APP_NAME = "Tuoz1 Companion"
VERSION = "1.17.7"
PROTOCOL_VERSION = 1
SERVER_URL = "https://api.tuoz1bot.com"   # 机器人地址写死；--server 只能临时覆盖，不会写进配置。
# v1.17.5 起走 HTTPS（群晖反代 → 机器人 5016），令牌和战绩不再明文过公网。连不上就照常报错重试，不要退回 http：被挡掉 443 就自动退回明文等于没改

IS_WINDOWS = sys.platform.startswith("win")
IS_FROZEN = bool(getattr(sys, "frozen", False))
APP_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent


CONFIG_NAME = "companion_config.json"


def _argv_value(argv, name: str) -> str:
    """解析命令行之前先从参数里找一个带值的开关（--名字 值，或者 --名字=值）。没有返回空串"""
    argv = list(argv)
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(name + "="):
            return a[len(name) + 1:]
    return ""


def _has_token(path: Path) -> bool:
    """这份配置文件里有没有令牌（读不了、不是配置都算没有）"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return isinstance(data, dict) and bool(data.get("token"))
    except Exception:
        return False


def data_dir(frozen: bool, appdata: str | None, app_dir: Path, given: str = "") -> Path:
    """配置文件放在哪个文件夹。打包好的 exe：固定放在 %APPDATA%\\Tuoz1Companion（每个 Windows 用户一份）——
    以前和 exe 放在一起，exe 挪个地方（从「下载」拖到桌面）配置就读不到了，令牌要重新输。
    given：命令行 --data-dir 给的位置，重新启动自己（申请管理员权限、自动更新）时原来的进程告诉新进程的，有就先用它。
    平时用普通账号、确认框里输另一个管理员账号密码的电脑上，开出来的那个进程自己的 %APPDATA% 是那个管理员的，
    不告诉它的话它找不到原来的进程刚搬过去的配置，又要输一次令牌。
    例外：given 里没有令牌、自己的 %APPDATA% 里有——v1.9.8 没带这个参数，这种电脑上令牌已经存在管理员那边了，接着用那份。
    固定位置建不出来、或者是源码运行：还是和程序放在一起"""
    if frozen:
        own = Path(appdata) / "Tuoz1Companion" if appdata else None
        folders = [Path(given)] if given else []
        if own and folders and not _has_token(folders[0] / CONFIG_NAME) and _has_token(own / CONFIG_NAME):
            folders = [own]
        elif own:
            folders.append(own)
        for folder in folders:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                return folder
            except OSError:
                pass
    return app_dir


DATA_DIR = data_dir(IS_WINDOWS and IS_FROZEN, os.environ.get("APPDATA"), APP_DIR, _argv_value(sys.argv[1:], "--data-dir"))
CONFIG_PATH = DATA_DIR / CONFIG_NAME
OLD_CONFIG_PATH = APP_DIR / CONFIG_NAME                  # v1.9.7 及更早：配置和 exe 放在一起
LOG_PATH = APP_DIR / "companion.log"                     # 日志还是和 exe 放在一起
HANDOVER_PATH = DATA_DIR / "companion_handover.json"     # 让位给另一个自己（管理员身份的、更新后的）时，没报完的战绩先存在这儿（见 Companion.save_handover）


def carry_args(argv) -> list:
    """重新启动自己（申请管理员权限、自动更新后重启）时带下去的参数：原来的参数，加上配置放在哪个文件夹"""
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
        elif a == "--data-dir":
            skip = True
        elif not a.startswith("--data-dir="):
            out.append(a)
    if DATA_DIR != APP_DIR:
        out += ["--data-dir", str(DATA_DIR)]
    return out

UPDATE_REPO = "juaijuii/Tuoz1Companion"
UPDATE_API = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
UPDATE_ASSET = "Tuoz1Companion.exe"
UPDATE_SIG_ASSET = UPDATE_ASSET + ".sig.json"   # 发版时和 exe 一起传上去的签名清单（tools/sign_release.py 生成，v1.12.0 起每一版都有）
UPDATE_CHECK_SECONDS = 30 * 60      # 闲着的时候多久看一次有没有新版本（另外每打完一局、战绩报完以后马上看一次）
UPDATE_RETRY_MAX_SECONDS = 6 * 3600 # 同一个版本更新失败以后越隔越久才再试（半小时、1 小时、2 小时……），最久隔这么久
# 这些阶段不更新（更新要重启插件，几秒钟里什么都干不了）：排到了等确认、选人、读条、对局中、等结算
UPDATE_BUSY_PHASES = {"ReadyCheck", "ChampSelect", "GameStart", "InProgress", "Reconnect", "WaitingForStats", "PreEndOfGame"}
IN_GAME_PHASES = {"InProgress", "Reconnect"}
EOG_PHASES = {"WaitingForStats", "PreEndOfGame", "EndOfGame"}
EOG_WAIT_SECONDS = 150   # 游戏结束后最多等这么久拿赛后统计（治疗/护盾队友），超时就不带它上报
POST_GAME_FAST_POLL_SECONDS = 5      # 游戏刚结束后每 5 秒查一次战绩
POST_GAME_WINDOW_SECONDS = 15 * 60   # 结束后最多快查 15 分钟
RETRY_WINDOW_SECONDS = 30 * 60       # 不在语音频道时，最多等 30 分钟补报
FAIL_RETRY_WINDOW_SECONDS = 2 * 3600 # 上传失败（机器人重启 / 网络）时最多等 2 小时补报
RETRY_INTERVAL_SECONDS = 60          # 补报重试间隔（不跟随游戏结束后的快速轮询）
RETRY_POST_TIMEOUT = 20              # 补报时每局最多等机器人这么久（刚打完那次等 60 秒）：等着的时候主循环看不到新开的一局
BACKLOG_GAMES = 2                    # 关着插件时打完的局，除了最新的一局，一次最多再补这么多局
STALE_HISTORY_SECONDS = 12 * 3600    # 战绩列表里的「最新一场」超过这么久就不补报了（只记成基线）
HANDOVER_WATCH_SECONDS = 120         # 刚启动的这段时间看有没有另一个自己（普通权限的那个）让位时留下来的战绩
PHASE_POLL_SECONDS = 3
LOOP_RESTART_SECONDS = 5             # 主循环出了没想到的错，歇这么久接着跑
RECONNECT_WAIT_SECONDS = 3           # 查战绩时和客户端断开了，歇这么久再重连
START_RETRY_SECONDS = 180            # 开局通知没发出去：这么久以内接着重发
START_RETRY_EVERY = 20               # ……每隔这么久发一次（机器人那边限每分钟 4 次）
GAME_LIVE_WATCH_MAX = 900            # 开局通知发出去以后，最多等这么久的读条结束（见 Companion.watch_loading）
GAME_LIVE_POLL = 1.0                 # ……每隔这么久看一次
GAME_LIVE_RETRY_WAITS = (5, 10, 20, 30)   # 「读条结束」没报成：隔这么多秒再报，一共 5 次（机器人那边限每分钟 4 次）
BOT_RETRY_SECONDS = 30               # 启动时机器人没连上：后台每隔这么久再连一次
BINDING_RECHECK_SECONDS = 180        # 窗口上挂着「这个号没绑定」这类红字时，每隔这么久再查一次绑好了没有
SCOUT_RETRY_WAITS = (5, 10, 20)      # 开局情报没发出去（机器人正好在重启）：隔这么多秒再发

logger = logging.getLogger("tuoz1-companion")


# ----------------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------------
def migrate_config(old: Path | None = None, new: Path | None = None) -> str:
    """把以前放在 exe 旁边的配置搬到固定的位置。返回 none（没有老配置，或者位置没变）/ kept（新位置已经有了，以它为准）
    / moved / failed。搬过去以后把老的那份删掉：留着的话，有人照老习惯去改它，会发现怎么改都不生效"""
    old, new = old or OLD_CONFIG_PATH, new or CONFIG_PATH
    try:
        if os.path.normcase(str(old)) == os.path.normcase(str(new)) or not old.is_file():
            return "none"
        if new.exists():
            return "kept"
        tmp = new.with_suffix(".json.tmp")
        tmp.write_bytes(old.read_bytes())
        os.replace(tmp, new)
    except OSError:
        return "failed"
    try:
        old.unlink()
    except OSError:
        pass                                              # 删不掉不要紧：以后只读新位置那份
    return "moved"


def load_config() -> dict:
    # 新位置没有、老位置（exe 旁边）有：读老的（搬家那一步万一没成，令牌也不会丢）
    for path in (CONFIG_PATH, OLD_CONFIG_PATH):
        if not path.exists():
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception as e:
            logger.warning(f"读取配置失败，将重新创建: {e}")
    return {}


_CONFIG_LOCK = threading.Lock()


def save_config(config: dict) -> None:
    """存配置。好几条线都会来存（主循环、两条汉化线、窗口上每个开关的后台线、换皮肤），用的还是同一份字典、同一个临时文件：
    不排队的话，两边同时写会把文件写花（下次启动读不出来，令牌和开关全没了），先写完的那个改名时另一个还开着临时文件，
    Windows 会报「文件被占用」。所以一次只让一个存；先整份转成文字再写；改名被占用（杀毒软件、索引正好在读）就稍等再试"""
    with _CONFIG_LOCK:
        for attempt in range(5):
            try:
                text = json.dumps(config, indent=2, ensure_ascii=False)
                break
            except RuntimeError:            # 转到一半别的线正好往字典里加减了一项：再转一次
                if attempt == 4:
                    raise
                time.sleep(0.01)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        for attempt in range(5):
            try:
                os.replace(tmp, CONFIG_PATH)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.1)


def prompt(text: str) -> str:
    show_console(True)
    try:
        return input(text).strip()
    except EOFError:
        return ""


_typed = {"thread": None, "lines": None}       # 读黑框输入的那一条线，和它读到、还没人取走的内容


def prompt_with_timeout(text: str, seconds: float) -> str:
    """最多等 seconds 秒的输入：后台没人看控制台时不能让主循环（看对局、补报）卡在 input() 上。
    读输入的线全程只有一条：等够了没人理，它还卡在 input() 上，下次再问时接着用它，不另开一条——
    以前每问一次开一条，玩家后来粘贴的内容被最早那条没人要的拿走丢掉，错过几次提示就要多粘贴几次。
    等够了以后才输入的也不丢：留着，下次问（或者 take_typed）时拿到"""
    import queue
    show_console(True)        # 窗口模式下黑框是藏起来的，要输入就得先让人看见
    if _typed["lines"] is None:
        _typed["lines"] = queue.Queue()
    lines = _typed["lines"]
    t = _typed["thread"]
    if t is not None and t.is_alive():
        if lines.empty():
            print(text, end="", flush=True)       # 上次的那条还在等输入：提示再说一遍，输入由它接
    else:
        def _read():
            try:
                lines.put(input(text).strip())
            except Exception:                     # 没有控制台、输入被关掉：当作直接回车
                lines.put("")
        t = _typed["thread"] = threading.Thread(target=_read, daemon=True, name="typed")
        t.start()
    try:
        return lines.get(timeout=seconds)
    except queue.Empty:
        return ""


def take_typed() -> str:
    """上次提示等够了以后玩家才输入的内容（没有是空的）。不等、不提示"""
    lines = _typed["lines"]
    try:
        return lines.get_nowait() if lines is not None else ""
    except Exception:
        return ""


# 窗口模式下黑色命令行窗口默认藏起来；要输入令牌、或者点了「完整日志」时再显示
UI_STATE = {"console_hidden": False, "uploads": (None, 0)}


def _console_hwnd() -> int:
    if not IS_WINDOWS:
        return 0
    try:
        import ctypes
        return int(ctypes.windll.kernel32.GetConsoleWindow() or 0)
    except Exception:
        return 0


def console_is_ours() -> bool:
    """黑框是不是插件自己的（双击 exe 打开的）。从 cmd / 终端里运行时黑框是别人的，不能藏。
    PyInstaller 单文件版有两个进程（启动器 + 本体）挂在同一个黑框上，所以不超过 2 个都算自己的"""
    if not (IS_WINDOWS and IS_FROZEN and _console_hwnd()):
        return False
    try:
        import ctypes
        arr = (ctypes.c_uint32 * 8)()
        return ctypes.windll.kernel32.GetConsoleProcessList(arr, 8) <= 2
    except Exception:
        return False


def show_console(show: bool) -> None:
    hwnd = _console_hwnd()
    if not hwnd or (not show and not console_is_ours()):
        return
    try:
        import ctypes
        ctypes.windll.user32.ShowWindow(hwnd, 5 if show else 0)      # SW_SHOW / SW_HIDE
        if show:
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        UI_STATE["console_hidden"] = not show
    except Exception:
        pass


def count_broadcast() -> None:
    """窗口上的「今天播报 N 局」"""
    today = time.strftime("%Y-%m-%d")
    day, n = UI_STATE["uploads"]
    UI_STATE["uploads"] = (today, (n if day == today else 0) + 1)


def pause_before_exit() -> None:
    if IS_FROZEN or IS_WINDOWS:
        try:
            input("\n按回车键退出...")
        except EOFError:
            pass


# ----------------------------------------------------------------------------
# 找到英雄联盟客户端（LCU）的端口和密码
# ----------------------------------------------------------------------------
_PORT_RE = re.compile(r'--app-port[=\s]+"?(\d+)"?')
_TOKEN_RE = re.compile(r'--remoting-auth-token[=\s]+"?([\w\-]+)"?')
_INSTALL_DIR_RE = re.compile(r'--install-directory[=\s]+"?([^"\r\n]+?)"?(?:\s+--|\s*$)')


def parse_client_command_line(text: str) -> tuple[int, str] | None:
    port = _PORT_RE.search(text or "")
    token = _TOKEN_RE.search(text or "")
    if port and token:
        return int(port.group(1)), token.group(1)
    return None


def parse_lockfile(path: Path) -> tuple[int, str] | None:
    try:
        content = path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return None
    parts = content.split(":")
    # 格式: LeagueClient:PID:PORT:PASSWORD:https
    if len(parts) >= 5 and parts[2].isdigit():
        return int(parts[2]), parts[3]
    return None


def _run_hidden(cmd: list[str], timeout: float = 20) -> str:
    kwargs = {}
    if IS_WINDOWS:
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="ignore", **kwargs)
        return proc.stdout or ""
    except Exception as e:
        logger.debug(f"执行 {cmd[0]} 失败: {e}")
        return ""


def find_lcu() -> tuple[int, str] | None:
    """返回 (port, auth_token)，找不到返回 None"""
    override = os.environ.get("COMPANION_LCU_TOKEN")
    if override and os.environ.get("COMPANION_LCU_BASE"):
        return 0, override  # 测试模式：由 COMPANION_LCU_BASE 决定地址

    if IS_WINDOWS:
        # 系统工具一律用绝对路径：按裸名字调用时 CreateProcess 会先在 exe 自己的目录（通常是「下载」）找同名程序，
        # 谁往那里放一个 powershell.exe 就能借插件的权限跑代码
        sysroot = os.environ.get("SystemRoot") or r"C:\Windows"
        powershell = os.path.join(sysroot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        wmic = os.path.join(sysroot, "System32", "wbem", "wmic.exe")
        # 1) PowerShell / CIM（最可靠）
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\" "
              "| Select-Object -ExpandProperty CommandLine")
        out = _run_hidden([powershell, "-NoProfile", "-NonInteractive", "-Command", ps]) if os.path.exists(powershell) else ""
        found = parse_client_command_line(out)
        if found:
            return found
        # 2) wmic（老系统；新版 Win11 已经没有了）
        out = _run_hidden([wmic, "PROCESS", "WHERE", "name='LeagueClientUx.exe'", "GET", "commandline"]) if os.path.exists(wmic) else ""
        found = parse_client_command_line(out)
        if found:
            return found
        # 3) 从命令行里的安装目录读 lockfile
        m = _INSTALL_DIR_RE.search(out or "")
        candidates = []
        if m:
            candidates.append(Path(m.group(1).strip()) / "lockfile")
        candidates += [
            Path(r"C:\Riot Games\League of Legends\lockfile"),
            Path(r"D:\Riot Games\League of Legends\lockfile"),
            Path(r"C:\WeGameApps\英雄联盟\LeagueClient\lockfile"),
            Path(r"D:\WeGameApps\英雄联盟\LeagueClient\lockfile"),
            Path(r"E:\WeGameApps\英雄联盟\LeagueClient\lockfile"),
        ]
    else:
        out = _run_hidden(["sh", "-c", "ps -A -o command | grep -i 'LeagueClientUx' | grep -v grep"])
        found = parse_client_command_line(out)
        if found:
            return found
        candidates = [Path("/Applications/League of Legends.app/Contents/LoL/lockfile")]

    for path in candidates:
        if path.exists():
            found = parse_lockfile(path)
            if found:
                return found
    return None


# ----------------------------------------------------------------------------
# HTTP 客户端
# ----------------------------------------------------------------------------
class HttpError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


CONNECT_SECONDS = 4             # 连一个地址最多等这么久，连不上就换下一个（正常连上用不了 1 秒）
_GOOD_ADDR: dict = {}           # (域名, 端口) -> 上次连通的那个地址：下次先连它
_OPENER = None


def _quick_connect(address, timeout=None, source_address=None, **_ignored):
    """代替 socket.create_connection。一个域名常常同时有 IPv4 和 IPv6 两个地址，系统把 IPv6 排在前面；
    玩家家里的宽带有 IPv6、而那个 IPv6 地址其实连不通时，自带的连法会在它上面等满整个超时（8 秒、15 秒、
    最长约 21 秒）才换 IPv4 —— 每一次请求都要白等这么久（实测：三选一 8 秒才出、选人侧栏晚十几秒、
    AI 建议晚二十多秒）。这里改成：上次连通的地址最先试，其次 IPv4，每个地址最多等 CONNECT_SECONDS 秒"""
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    good = _GOOD_ADDR.get((host, port))
    infos.sort(key=lambda i: (i[4] != good, i[0] != socket.AF_INET))       # 排序是稳定的：其余的保持系统给的先后
    total = timeout if isinstance(timeout, (int, float)) else socket.getdefaulttimeout()
    last = None
    for family, kind, proto, _, addr in infos:
        sock = None
        try:
            sock = socket.socket(family, kind, proto)
            sock.settimeout(min(total, CONNECT_SECONDS) if total else CONNECT_SECONDS)
            if source_address:
                sock.bind(source_address)
            sock.connect(addr)
            sock.settimeout(total)                    # 连上以后，等回应的时间还是调用的人说了算
            _GOOD_ADDR[(host, port)] = addr
            return sock
        except OSError as e:
            last = e
            if sock is not None:
                sock.close()
    _GOOD_ADDR.pop((host, port), None)
    raise last if last is not None else OSError(f"{host} 没有解析出地址")


class _QuickHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _quick_connect


class _QuickHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _quick_connect

    def connect(self):
        """连上了、但对面拿出来的证书不对：把「上次连通的地址」忘掉，下一次重新从 IPv4 试起（v1.17.5）。
        机器人的域名同时有 IPv4 和 IPv6 两个地址，只有 IPv4 那个通到机器人；IPv6 那个连得上 443，但那是另一台机器、
        证书是别的域名的。平时先试 IPv4，碰不到它。可只要有一次 IPv4 没连上（对面重启、线路抖一下）、落到了 IPv6 上，
        _quick_connect 就把它记成「上次连通的地址」，之后每次都先连它、每次都报证书不对，一直到重开插件
        （实测：记着 IPv6 以后连着三次都是 CERTIFICATE_VERIFY_FAILED）。
        经代理连的不管：那时候连的是代理的地址，证书对不对和它没关系"""
        try:
            super().connect()
        except ssl.SSLError:
            if not self._tunnel_host:
                _GOOD_ADDR.pop((self.host, self.port), None)
            raise


class _QuickHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_QuickHTTPConnection, req)


class _QuickHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_QuickHTTPSConnection, req, context=self._quick_context)


# Let's Encrypt 的两张根证书（ISRG Root X1，2035-06 到期；ISRG Root X2，2040-09 到期），机器人的 HTTPS 证书是它签的（v1.17.5）。
# 为什么自带：Python 验证书只认 Windows 根证书库里「已经装着」的根，而 Windows 的根证书是用到才装的——
# 一台没用系统自带的方式连过 Let's Encrypt 网站的电脑上，库里可能没有这两张，那里插件就会报证书验证失败、连不上机器人。
# 自带以后不看那台电脑装没装。两张都是从 Windows 根证书库里取出来的，SHA-256 指纹和 Let's Encrypt 公布的一致：
#   X1  96BCEC06264976F37460779ACF28C5A7CFE8A3C0AAE11A8FFCEE05C0BDDF08C6
#   X2  69729B8E15A86EFC177A57AFB7171DFC64ADD28C2FCA8CF1507E34453CCB1470
# 只是多信这两张，Windows 根证书库照旧用；机器人以后换别家的证书也照常能验
EXTRA_ROOTS_PEM = """\
-----BEGIN CERTIFICATE-----
MIIFazCCA1OgAwIBAgIRAIIQz7DSQONZRGPgu2OCiwAwDQYJKoZIhvcNAQELBQAw
TzELMAkGA1UEBhMCVVMxKTAnBgNVBAoTIEludGVybmV0IFNlY3VyaXR5IFJlc2Vh
cmNoIEdyb3VwMRUwEwYDVQQDEwxJU1JHIFJvb3QgWDEwHhcNMTUwNjA0MTEwNDM4
WhcNMzUwNjA0MTEwNDM4WjBPMQswCQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJu
ZXQgU2VjdXJpdHkgUmVzZWFyY2ggR3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBY
MTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAK3oJHP0FDfzm54rVygc
h77ct984kIxuPOZXoHj3dcKi/vVqbvYATyjb3miGbESTtrFj/RQSa78f0uoxmyF+
0TM8ukj13Xnfs7j/EvEhmkvBioZxaUpmZmyPfjxwv60pIgbz5MDmgK7iS4+3mX6U
A5/TR5d8mUgjU+g4rk8Kb4Mu0UlXjIB0ttov0DiNewNwIRt18jA8+o+u3dpjq+sW
T8KOEUt+zwvo/7V3LvSye0rgTBIlDHCNAymg4VMk7BPZ7hm/ELNKjD+Jo2FR3qyH
B5T0Y3HsLuJvW5iB4YlcNHlsdu87kGJ55tukmi8mxdAQ4Q7e2RCOFvu396j3x+UC
B5iPNgiV5+I3lg02dZ77DnKxHZu8A/lJBdiB3QW0KtZB6awBdpUKD9jf1b0SHzUv
KBds0pjBqAlkd25HN7rOrFleaJ1/ctaJxQZBKT5ZPt0m9STJEadao0xAH0ahmbWn
OlFuhjuefXKnEgV4We0+UXgVCwOPjdAvBbI+e0ocS3MFEvzG6uBQE3xDk3SzynTn
jh8BCNAw1FtxNrQHusEwMFxIt4I7mKZ9YIqioymCzLq9gwQbooMDQaHWBfEbwrbw
qHyGO0aoSCqI3Haadr8faqU9GY/rOPNk3sgrDQoo//fb4hVC1CLQJ13hef4Y53CI
rU7m2Ys6xt0nUW7/vGT1M0NPAgMBAAGjQjBAMA4GA1UdDwEB/wQEAwIBBjAPBgNV
HRMBAf8EBTADAQH/MB0GA1UdDgQWBBR5tFnme7bl5AFzgAiIyBpY9umbbjANBgkq
hkiG9w0BAQsFAAOCAgEAVR9YqbyyqFDQDLHYGmkgJykIrGF1XIpu+ILlaS/V9lZL
ubhzEFnTIZd+50xx+7LSYK05qAvqFyFWhfFQDlnrzuBZ6brJFe+GnY+EgPbk6ZGQ
3BebYhtF8GaV0nxvwuo77x/Py9auJ/GpsMiu/X1+mvoiBOv/2X/qkSsisRcOj/KK
NFtY2PwByVS5uCbMiogziUwthDyC3+6WVwW6LLv3xLfHTjuCvjHIInNzktHCgKQ5
ORAzI4JMPJ+GslWYHb4phowim57iaztXOoJwTdwJx4nLCgdNbOhdjsnvzqvHu7Ur
TkXWStAmzOVyyghqpZXjFaH3pO3JLF+l+/+sKAIuvtd7u+Nxe5AW0wdeRlN8NwdC
jNPElpzVmbUq4JUagEiuTDkHzsxHpFKVK7q4+63SM1N95R1NbdWhscdCb+ZAJzVc
oyi3B43njTOQ5yOf+1CceWxG1bQVs5ZufpsMljq4Ui0/1lvh+wjChP4kqKOJ2qxq
4RgqsahDYVvTH9w7jXbyLeiNdd8XM2w9U/t7y0Ff/9yi0GE44Za4rF2LN9d11TPA
mRGunUHBcnWEvgJBQl9nJEiU0Zsnvgc/ubhPgXRR4Xq37Z0j4r7g1SgEEzwxA57d
emyPxgcYxn/eR44/KJ4EBs+lVDR3veyJm+kXQ99b21/+jh5Xos1AnX5iItreGCc=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIICGzCCAaGgAwIBAgIQQdKd0XLq7qeAwSxs6S+HUjAKBggqhkjOPQQDAzBPMQsw
CQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJuZXQgU2VjdXJpdHkgUmVzZWFyY2gg
R3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBYMjAeFw0yMDA5MDQwMDAwMDBaFw00
MDA5MTcxNjAwMDBaME8xCzAJBgNVBAYTAlVTMSkwJwYDVQQKEyBJbnRlcm5ldCBT
ZWN1cml0eSBSZXNlYXJjaCBHcm91cDEVMBMGA1UEAxMMSVNSRyBSb290IFgyMHYw
EAYHKoZIzj0CAQYFK4EEACIDYgAEzZvVn4CDCuwJSvMWSj5cz3es3mcFDR0HttwW
+1qLFNvicWDEukWVEYmO6gbf9yoWHKS5xcUy4APgHoIYOIvXRdgKam7mAHf7AlF9
ItgKbppbd9/w+kHsOdx1ymgHDB/qo0IwQDAOBgNVHQ8BAf8EBAMCAQYwDwYDVR0T
AQH/BAUwAwEB/zAdBgNVHQ4EFgQUfEKWrt5LSDv6kviejM9ti6lyN5UwCgYIKoZI
zj0EAwMDaAAwZQIwe3lORlCEwkSHRhtFcP9Ymd70/aTSVaYgLXTWNLxBo1BfASdW
tL4ndQavEi51mI38AjEAi/V3bNTIZargCyzuFJ0nN6T5U6VR5CmD1/iQMVtCnwr1
/q4AaOeMSQ+2b1tbFfLn
-----END CERTIFICATE-----
"""


def _tls_context() -> ssl.SSLContext:
    """连外面的服务器用的证书设置：照常验证书、验域名，根证书用系统的，再加上 EXTRA_ROOTS_PEM"""
    ctx = ssl.create_default_context()
    try:
        ctx.load_verify_locations(cadata=EXTRA_ROOTS_PEM)
    except Exception as e:                            # 加不上不要紧，系统里有的照样能用
        logger.debug(f"自带的根证书没加上: {e}")
    return ctx


DIRECT_FIRST_HOSTS = {urllib.parse.urlsplit(SERVER_URL).hostname or ""}     # 这些域名先直连（机器人）；BotAPI 会把它实际连的那个也加进来
ROUTE_KEEP_SECONDS = 600        # 「这个域名走哪条路通」记这么久，期间先走这条；过了再按平时的先后来
_PROXY_OPENERS: dict = {}       # 代理设置 -> 走这套代理的 opener（代理中途开了 / 关了 / 换了，就按新的来）
_ROUTE: dict = {}               # 域名 -> (走通的那条路 "direct" / "proxy", 记到什么时候)
_ROUTE_NOTED: set = set()       # 换路走通了，在日志里说过的域名（每个只说一次）
_LOCAL_OPENERS: dict = {}       # 连本机客户端 / 游戏用的 opener（不走代理），按证书设置存着


def _system_proxies() -> dict:
    """电脑上设的代理（翻墙软件、开了「系统代理」的加速器写进系统设置的，或者 HTTP_PROXY 这类环境变量）"""
    try:
        return {k: v for k, v in urllib.request.getproxies().items() if k in ("http", "https") and v}
    except Exception:
        return {}


def _make_opener(proxies: dict, context: ssl.SSLContext):
    """对外请求用的 opener：代理只用给它的这一套（空的 = 直连，不让 Python 自己去读系统里设的），连接走 _quick_connect"""
    https = _QuickHTTPSHandler()
    https._quick_context = context
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies), _QuickHTTPHandler(), https)


def _opener_for(proxies: dict):
    """走这套代理的 opener；proxies 是空的 = 直连"""
    global _OPENER
    if not proxies and _OPENER is not None:
        return _OPENER
    key = tuple(sorted(proxies.items()))
    opener = _PROXY_OPENERS.get(key) if proxies else None
    if opener is None:
        opener = _make_opener(proxies, _tls_context())
        if proxies:
            if len(_PROXY_OPENERS) > 4:
                _PROXY_OPENERS.clear()
            _PROXY_OPENERS[key] = opener
        else:
            _OPENER = opener
    return opener


def _open(req, timeout: float):
    """连外面的服务器（机器人、GitHub、Riot 的战绩服务器）都走这里；连本机的客户端 / 游戏走 _open_local。

    电脑上设了系统代理时走哪条路（v1.13.1）。以前没管这件事，Python 自己会去读系统里设的代理，所有请求都交给它：
    代理的线路不通机器人那个端口（5016，不是常见的 80 / 443）时，它回一个空的 502，插件就报「连接机器人失败: HTTP 502」，
    而机器人其实好好的（国服插件 2026-11-21 有人碰到，那边 v2.7.1 改了，这里是同一件事）。
    - 机器人：先直连，连不上再走代理（有的公司 / 学校网络只能经代理上网）。
    - 别的（GitHub、Riot）：和以前一样先走代理——在国内不挂代理时 GitHub 常常不是连不上而是慢、下到一半卡住，
      先直连反而坏事；代理走不通再直连。
    - 没设代理的电脑：和以前完全一样，直连一次。
    什么时候换另一条路：这条路还没把请求发出去就失败了（连不上）；或者走的是代理、代理替对面回了 502 / 503 / 504，
    而且这个请求只是「问」（GET）——上报这类「送」的请求不重发，免得对面收到两遍。
    对面自己回的错（401、404……）、等回应等到一半断掉的，都不换路、不重发。
    两条路都不通时报第一条路的错。换路走通了，这个域名记 ROUTE_KEEP_SECONDS 秒，期间先走通的那条"""
    proxies = _system_proxies()
    if not proxies:
        return _opener_for({}).open(req, timeout=timeout)
    host = urllib.parse.urlsplit(req.full_url).hostname or ""
    order = ["direct", "proxy"] if host in DIRECT_FIRST_HOSTS else ["proxy", "direct"]
    kept = _ROUTE.get(host)
    if kept and time.time() < kept[1] and kept[0] != order[0]:
        order.reverse()

    def go(route: str):
        # 每次都另抄一份请求：走代理时 Python 会把请求里的地址改成代理的，原样再拿去直连就连到代理上去了
        copy = urllib.request.Request(req.full_url, data=req.data, headers=dict(req.headers), method=req.get_method())
        return _opener_for(proxies if route == "proxy" else {}).open(copy, timeout=timeout)
    try:
        return go(order[0])
    except urllib.error.HTTPError as e:
        if not (order[0] == "proxy" and e.code in (502, 503, 504) and req.get_method() in ("GET", "HEAD")):
            if kept and e.code in (502, 503, 504):
                _ROUTE.pop(host, None)                # 记着的那条路不灵了：下次按平时的先后来
            raise
        first = e
    except urllib.error.URLError as e:                # 连不上 / 请求没发出去。等回应时断掉的不在这里（那种不重发）
        first = e
    _ROUTE.pop(host, None)
    try:
        resp = go(order[1])
    except Exception:
        raise first from None                         # 另一条路也不行：报第一条路的错
    _ROUTE[host] = (order[1], time.time() + ROUTE_KEEP_SECONDS)
    if host not in _ROUTE_NOTED:
        _ROUTE_NOTED.add(host)
        why = f"HTTP {first.code}" if isinstance(first, urllib.error.HTTPError) else str(getattr(first, "reason", first))[:90]
        logger.info(f"直接连不上 {host}（{why}），改走这台电脑上设的代理，连上了" if order[1] == "proxy"
                    else f"经这台电脑上设的代理连不上 {host}（{why}），改成直接连，连上了")
    return resp


def _open_local(req, timeout: float, ssl_context):
    """连这台电脑上的客户端 / 游戏（127.0.0.1）：永远不走代理。系统里设了代理、又没把本机地址排除在外的电脑上，
    Python 会把这些请求也交给代理，代理再绕回本机，绕不回来就读不到客户端 / 游戏"""
    opener = _LOCAL_OPENERS.get(id(ssl_context))
    if opener is None:
        if len(_LOCAL_OPENERS) > 4:                   # 每次重连客户端都是一份新的证书设置：旧的不留
            _LOCAL_OPENERS.clear()
        opener = _LOCAL_OPENERS[id(ssl_context)] = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ssl_context))
    return opener.open(req, timeout=timeout)


def _http_json(method: str, url: str, headers: dict, body: dict | None = None,
               timeout: float = 15, ssl_context: ssl.SSLContext | None = None):
    data = None
    hdrs = dict(headers)
    hdrs.setdefault("Accept", "application/json")
    hdrs.setdefault("User-Agent", f"tuoz1-companion/{VERSION}")
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with (_open(req, timeout) if ssl_context is None else _open_local(req, timeout, ssl_context)) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read() or b""
        raise HttpError(e.code, raw.decode("utf-8", "ignore")) from None
    if not raw:
        return None
    return json.loads(raw.decode("utf-8", "ignore"))


_HISTORY_GUARD = threading.Lock()
_HISTORY_LOCKS: dict = {}                       # puuid -> 锁：同一个人的战绩同时只查一次
_HISTORY_SLOTS = threading.Semaphore(4)         # 查别人战绩的请求同时最多 4 个
# 实测（2026-11）：客户端查别人的战绩是一个一个来的，每人 20 局约 5.6 秒，同时发过去的在客户端里排队——
# 十个人排到最后一个要将近一分钟。以前等 15 秒就放弃，结果十个人里只有头两个查得到。所以要等得够久；
# 查过的存 10 分钟（选人时提前查好的队友，要撑到读条时用）
HISTORY_TIMEOUT = 75
HISTORY_KEEP_SECONDS = 600
# 每人查最近多少局。耗时和局数成正比（实测 20 局约 5.6 秒、10 局约 3.3 秒、5 局约 2.1 秒），对面五个人要到读条才知道是谁，
# 20 局的话五个人要将近半分钟、读条常常不够，所以用 10 局。十人战绩和开局情报必须用同一个数：
# 客户端对同一个人只认第一次查的局数，之后再要更多局，给回来的还是第一次那些。
# 这是「让客户端代查」时的局数；直连战绩服务器时（v1.10.0，见下面）查 DIRECT_GAMES 局。
# 已知的代价：按上面那条「只认第一次查的局数」，让客户端代查过的人，之后在客户端里点开他的生涯，对局记录大概也只有这 10 局
# （重开客户端恢复；没在真客户端上确认过）。改成 20 局能避免，但五个人要多等十几秒、读条时常常来不及，所以没改；
# 平时走的是直连，不经过客户端，没有这个问题
HISTORY_GAMES = 10
# 自己的战绩列表一次要多少局。必须和客户端自己的「生涯 → 对局记录」要的一样多（20 局）：上面说的「只认第一次查的局数」
# 对自己也一样——v1.17.0 及以前插件只要最新的 1 局，而且一开就问、打完又抢在页面前面问，
# 结果客户端的对局记录页也只剩 1 局（2026-12-13 有玩家反馈「开着插件看不到对局记录，只显示一局」）
OWN_HISTORY_GAMES = 20
OWN_HISTORY_KEEP_SECONDS = 30   # 刚问过的先用着，这么久以内不再问（对局刚结束时每 5 秒就会来要一次）
# 客户端把每个人的战绩列表记 5 分钟左右，这期间谁来要都给记着的那份（实测 2026-12-14：先要 5 局，再要 20 局还是那 5 局；
# 王者榜上两个人打完一局后，战绩服务器已经有了新的一局，客户端给的还是旧的，过了 4 分多钟才换成新的）。
# 插件以前每隔一会儿就让客户端查一次自己的列表，对局中、刚打完时也查——客户端记着的总是插件上一次查到的那份，
# 玩家打完点开「生涯 → 对局记录」，最多有 5 分钟看不到刚打完的那局（2026-12-14 有玩家反馈「刚打完的一局没办法显示」）。
# 所以「最新一局是哪局」改成插件自己去问战绩服务器（直连，不经过客户端，客户端记着的那份不受影响）；
# 直连走不通才让客户端代查，而且对局中和打完后的 5 分钟里不问——刚打完的这局本来就是按编号单独查的，不靠列表
OWN_DIRECT_GAMES = 3            # 直连时只要最新几局（最新一局，加上关着插件时打完、要补报的 BACKLOG_GAMES 局；一局一百多 KB，不多要）
OWN_LIST_HOLD_SECONDS = 300     # 对局中、打完后这么久以内，不让客户端查自己的战绩列表（等它记着的那份过期）

# ----------------------------------------------------------------------------
# 直连 Riot 的战绩服务器查别人的战绩
# ----------------------------------------------------------------------------
# 让客户端代查，其实是它替我们去问 Riot 的战绩服务器：一个一个来，读条时它自己还很忙。这里改成插件自己去问——
# 用客户端里当前登录的通行证（只发给下面这几个 Riot 自己的服务器；不经过机器人，不写进日志和文件），
# 一次请求就带回每一局全部十个人的数据，伤害占比不用再一局一局补查。
# 做法参考 League Akari（MIT 协议，https://github.com/LeagueAkari/LeagueAkari），服务器对应表也来自它。
# 这不是 Riot 公开的接口：地址可能变、可能限流，所以任何一步走不通都退回原来的查法（让客户端代查）。
# 不想用：在 companion_config.json 里加一行 "direct_history": false
_SGP_EU, _SGP_US = "https://euc1-red.pp.sgp.pvp.net", "https://usw2-red.pp.sgp.pvp.net"
_SGP_NE, _SGP_SE = "https://apne1-red.pp.sgp.pvp.net", "https://apse1-red.pp.sgp.pvp.net"
SGP_HOSTS = {                   # 客户端报的服务器（/riotclient/region-locale 的 region）-> 那个服的战绩服务器
    "EUW": _SGP_EU, "EUW1": _SGP_EU, "RU": _SGP_EU, "TR": _SGP_EU, "TR1": _SGP_EU,
    "EUNE": _SGP_EU, "EUN1": _SGP_EU, "ME1": _SGP_EU,         # 这一行 League Akari 的表里没有，是照同一个大区推的；不对的话查不到东西，自己会退回
    "NA": _SGP_US, "NA1": _SGP_US, "BR": _SGP_US, "BR1": _SGP_US, "LAN": _SGP_US, "LA1": _SGP_US,
    "LAS": _SGP_US, "LA2": _SGP_US, "PBE": _SGP_US, "PBE1": _SGP_US,
    "KR": _SGP_NE, "JP": _SGP_NE, "JP1": _SGP_NE,
    "OCE": _SGP_SE, "OC1": _SGP_SE, "TW2": _SGP_SE, "SG2": _SGP_SE, "PH2": _SGP_SE, "VN2": _SGP_SE, "TH2": _SGP_SE,
}
# 直连时每人查这么多局。实测（2026-11，大洋洲服）：十个人一起查，每人 20 局，全部回来 3.2 秒（每人 10 局 2.4 秒）；
# 同一时间让客户端代查五个人、每人 10 局要 18.2 秒。同一个人两边给的数据一局一局对过，一样
DIRECT_GAMES = 20
SGP_TIMEOUT = 8                 # 一次请求最多等这么久（正常 1 秒上下）；超了就退回让客户端代查
SGP_TOKEN_SECONDS = 300         # 通行证从客户端读出来以后用这么久再重读（它自己大约一小时过期；被拒了会马上重读一次）
SGP_FAIL_LIMIT = 3              # 连着这么多次走不通，就先不走这条路了
SGP_OFF_SECONDS = 600           # ……歇这么久再试
_SGP_TOKEN_GUARD = threading.Lock()             # 几个人同时查时，通行证只读一次、大家共用
_SGP_SLOTS = threading.Semaphore(4)             # 同时最多 4 个请求：别把人家的服务器问急了（League Akari 默认是 2 个）
_sgp = {"enabled": True, "fails": 0, "off_until": 0.0, "error": ""}    # error：最近一次为什么没走通（测速时给人看）


def sgp_game_to_lcu(game, puuid: str) -> dict | None:
    """战绩服务器给的一局 -> 和客户端战绩接口一样的样子（后面算胜率、KDA、伤害占比的代码不用分两套）。
    只留用得到的那几样。这一局里找不到要查的那个人就不要（返回 None）：宁可少一局，不能把别人的数据算到他头上"""
    j = game.get("json") if isinstance(game, dict) else None
    if not isinstance(j, dict) or not isinstance(j.get("gameId"), int):
        return None
    parts, idents, found = [], [], False
    for n, x in enumerate(j.get("participants") or [], 1):
        if not isinstance(x, dict):
            continue
        pid = x.get("participantId") if isinstance(x.get("participantId"), int) else n
        parts.append({"participantId": pid, "teamId": x.get("teamId"), "championId": x.get("championId"),
                      "stats": {"win": bool(x.get("win")), "kills": int(x.get("kills") or 0),
                                "deaths": int(x.get("deaths") or 0), "assists": int(x.get("assists") or 0),
                                "totalDamageDealtToChampions": int(x.get("totalDamageDealtToChampions") or 0)}})
        idents.append({"participantId": pid, "player": {"puuid": x.get("puuid"), "gameName": x.get("riotIdGameName"),
                                                         "tagLine": x.get("riotIdTagline")}})
        found = found or x.get("puuid") == puuid
    if not found:
        return None
    seconds = int(j.get("gameDuration") or 0)
    if seconds > 50000 and not j.get("gameEndTimestamp"):       # 很老的对局这一项是毫秒
        seconds //= 1000
    return {"gameId": j["gameId"], "queueId": j.get("queueId"), "gameMode": j.get("gameMode"),
            "gameCreation": j.get("gameCreation"), "gameDuration": seconds, "platformId": j.get("platformId"),
            "participants": parts, "participantIdentities": idents}


def _sgp_get(url: str, token: str, timeout: float):
    """问战绩服务器。一局有一百多 KB、二十局就是两三 MB，所以要压缩过的（压完只剩十分之一）。
    出错时只带状态码：回应的正文、请求头都不往外带，免得通行证进了日志"""
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json",
                                               "Accept-Encoding": "gzip", "User-Agent": f"tuoz1-companion/{VERSION}"})
    try:
        with _open(req, timeout) as resp:
            raw = resp.read()
            if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, "") from None
    return json.loads(raw.decode("utf-8", "ignore")) if raw else None


class LCU:
    def __init__(self, port: int, token: str):
        base_override = os.environ.get("COMPANION_LCU_BASE")
        self.base = base_override.rstrip("/") if base_override else f"https://127.0.0.1:{port}"
        self.headers = {"Authorization": "Basic " + base64.b64encode(f"riot:{token}".encode()).decode()}
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE

    def get(self, path: str, timeout: float = 15):
        return _http_json("GET", self.base + path, self.headers, timeout=timeout, ssl_context=self.ctx)

    def post(self, path: str, timeout: float = 15):
        return _http_json("POST", self.base + path, self.headers, timeout=timeout, ssl_context=self.ctx)

    def patch(self, path: str, body: dict, timeout: float = 15):
        return _http_json("PATCH", self.base + path, self.headers, body=body, timeout=timeout, ssl_context=self.ctx)

    def get_bytes(self, path: str, timeout: float = 5) -> bytes:
        """读一个文件的原始内容（比如英雄头像图），不当 JSON 解析"""
        req = urllib.request.Request(self.base + path, headers=self.headers)
        try:
            with _open_local(req, timeout, self.ctx) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            raise HttpError(e.code, "") from None

    # --- 常用接口 ---
    def gameflow_phase(self) -> str:
        return str(self.get("/lol-gameflow/v1/gameflow-phase") or "None")

    def current_game_id(self) -> int | None:
        """正在进行的对局 gameId（来自 /lol-gameflow/v1/session）"""
        session = self.get("/lol-gameflow/v1/session") or {}
        game_id = (session.get("gameData") or {}).get("gameId")
        return game_id if isinstance(game_id, int) and game_id > 0 else None

    def current_summoner(self) -> dict:
        me = self.get("/lol-summoner/v1/current-summoner") or {}
        if me.get("puuid"):
            self._my_puuid = str(me["puuid"])          # 记下自己是谁：查到自己头上时局数要按 OWN_HISTORY_GAMES 来
        return me

    def summoner_by_puuid(self, puuid: str) -> dict:
        return self.get(f"/lol-summoner/v2/summoners/puuid/{puuid}", timeout=10) or {}

    def champion_map(self) -> dict[str, str]:
        data = self.get("/lol-game-data/assets/v1/champion-summary.json") or []
        return {str(c["id"]): c["alias"] for c in data if isinstance(c, dict) and c.get("id", -1) > 0 and c.get("alias")}

    def latest_match_summary(self) -> tuple[dict | None, str]:
        """自己战绩列表里最新的一局，和所在的服"""
        games, platform = self.recent_matches()
        return (games[0] if games else None), platform

    def recent_matches(self) -> tuple[list, str]:
        """自己最近几局（最新的在前），和所在的服。先直连战绩服务器（OWN_DIRECT_GAMES 局）；走不通才让客户端代查——
        那时用不着这么多，但要和客户端自己一样要 OWN_HISTORY_GAMES 局（原因见那里）"""
        hit = self.__dict__.get("_own_latest")
        if hit and time.time() - hit[0] < OWN_HISTORY_KEEP_SECONDS:
            return hit[1]
        me = self.__dict__.get("_my_puuid")
        games = self.sgp_history(me, OWN_DIRECT_GAMES) if me else None      # 先直连（原因见 OWN_DIRECT_GAMES 上面）
        if games:
            platform = str(games[0].get("platformId") or self.__dict__.get("_platform") or "")
            if platform:
                self._platform = platform
            self._own_latest = (time.time(), (games, platform))
            return games, platform
        if time.time() < self.__dict__.get("_own_list_hold", 0.0):
            return [], self.__dict__.get("_platform") or ""                 # 刚打完一局：先不让客户端查，等战绩服务器有了再说
        hist = self.get("/lol-match-history/v1/products/lol/current-summoner/matches"
                        f"?begIndex=0&endIndex={OWN_HISTORY_GAMES - 1}", timeout=20) or {}
        games = ((hist.get("games") or {}).get("games")) or []
        platform = hist.get("platformId") or ""
        if platform:
            self._platform = platform
        answer = (games, platform)
        self._own_latest = (time.time(), answer)
        return answer

    def hold_own_list(self, seconds: float = OWN_LIST_HOLD_SECONDS) -> None:
        """对局中、刚打完：接下来这段时间不让客户端查自己的战绩列表（见 OWN_DIRECT_GAMES 上面）。
        开始的那一下把手里记着的那份也扔掉（那是开局前的）；对局中每一轮都会来续一次，续的时候不扔"""
        if time.time() >= self.__dict__.get("_own_list_hold", 0.0):
            self.__dict__.pop("_own_latest", None)
        self._own_list_hold = time.time() + seconds

    def platform_id(self) -> str:
        """这个客户端登录的服（比如 OC1）。问过战绩列表就记着，不为了它再问一次——开局读条时客户端正忙"""
        return self.__dict__.get("_platform") or self.latest_match_summary()[1]

    def match_history(self, puuid: str, count: int = HISTORY_GAMES) -> list[dict]:
        """任意玩家（puuid）最近的对局，最新的在前。先直连战绩服务器（给 DIRECT_GAMES 局，每局带着全部十个人）；
        走不通就让客户端代查（给 count 局，每局只有他自己）——客户端里点开别人的战绩用的就是这个接口"""
        # 开局情报和十人战绩都要查对面的人：刚查过的直接用，不让客户端重复去问
        # 而且同一个人同时只问一次（后到的等先到的结果），全插件同时最多 4 个请求：
        # 读条时客户端本来就忙，一口气问十几个人的战绩会把它卡到连「现在什么阶段」都答不上来
        cache = self.__dict__.setdefault("_history_cache", {})
        hit = cache.get((puuid, count))
        if hit and time.time() - hit[0] < HISTORY_KEEP_SECONDS:
            return hit[1]
        with _HISTORY_GUARD:
            lock = _HISTORY_LOCKS.setdefault(puuid, threading.Lock())
        with lock:
            hit = cache.get((puuid, count))
            if hit and time.time() - hit[0] < HISTORY_KEEP_SECONDS:
                return hit[1]
            games = self.sgp_history(puuid, max(count, DIRECT_GAMES))       # 先直连战绩服务器（快）；走不通再让客户端代查
            if games is None:
                # 查到自己头上时要 OWN_HISTORY_GAMES 局：少了的话客户端里自己的对局记录页也跟着变少
                want = max(count, OWN_HISTORY_GAMES) if puuid == self.__dict__.get("_my_puuid") else count
                with _HISTORY_SLOTS:
                    data = self.get(f"/lol-match-history/v1/products/lol/{puuid}/matches?begIndex=0&endIndex={want - 1}",
                                    timeout=HISTORY_TIMEOUT) or {}
                games = ((data.get("games") or {}).get("games")) or []
            cache[(puuid, count)] = (time.time(), games)
        for key in [k for k, v in list(cache.items()) if time.time() - v[0] > HISTORY_KEEP_SECONDS + 300]:
            cache.pop(key, None)
        if len(_HISTORY_LOCKS) > 200:
            with _HISTORY_GUARD:
                _HISTORY_LOCKS.clear()
        return games

    # --- 直连 Riot 的战绩服务器（见 SGP_HOSTS 上面的说明）---
    def sgp_base(self) -> str:
        """这个客户端登录的服对应的战绩服务器地址；不认识的服返回 ''"""
        if os.environ.get("COMPANION_LCU_BASE"):                # 测试模式（客户端是假的，通行证也是假的）才能改地址
            return (os.environ.get("COMPANION_SGP_BASE") or "").rstrip("/")
        if "_sgp_base" not in self.__dict__:
            region = str((self.get("/riotclient/region-locale", timeout=5) or {}).get("region") or "").upper()
            if not region:
                return ""                                       # 客户端还没准备好：下次再问
            self._sgp_base = SGP_HOSTS.get(region, "")
            if not self._sgp_base:
                _sgp["error"] = f"不认识服务器 {region}"
                logger.debug(f"直连查战绩：不认识服务器 {region}，让客户端代查")
        return self._sgp_base

    def sgp_token(self, rejected: str = "") -> str:
        """客户端里当前登录的通行证。只在内存里放一会儿，不存盘、不进日志。
        rejected：刚被战绩服务器拒掉的那一个——手里存的还是它就重读；别人已经重读过了就直接用新的"""
        with _SGP_TOKEN_GUARD:
            hit = self.__dict__.get("_sgp_token")
            if hit and hit[1] and hit[1] != rejected and time.time() - hit[0] < SGP_TOKEN_SECONDS:
                return hit[1]
            token = str((self.get("/entitlements/v1/token", timeout=5) or {}).get("accessToken") or "")
            self._sgp_token = (time.time(), token)
            return token

    def sgp_history(self, puuid: str, count: int, force: bool = False) -> list | None:
        """直连战绩服务器查一个人最近 count 局，给回来的样子和客户端的战绩接口一样（最新的在前）。
        返回 None = 这条路现在走不通，调用的人退回让客户端代查。force：不管开关和「先歇一会儿」（测速用）"""
        if not force and (not _sgp["enabled"] or time.time() < _sgp["off_until"]):
            return None
        try:
            base = self.sgp_base()
            if not base:
                return None
            url = f"{base}/match-history-query/v1/products/lol/player/{urllib.parse.quote(puuid, safe='')}/SUMMARY?startIndex=0&count={int(count)}"
            data, token = None, ""
            for again in (False, True):
                token = self.sgp_token(rejected=token)
                if not token:
                    _sgp["error"] = "客户端没给通行证"
                    return None
                try:
                    with _SGP_SLOTS:
                        data = _sgp_get(url, token, SGP_TIMEOUT)
                    break
                except HttpError as e:
                    if e.status in (401, 403) and not again:
                        continue                                # 通行证过期了：重读一次再问
                    raise
            games = [g for g in (sgp_game_to_lcu(x, puuid) for x in (data or {}).get("games") or []) if g]
        except Exception as e:
            reason = f"HTTP {e.status}" if isinstance(e, HttpError) else type(e).__name__
            _sgp["error"] = reason
            _sgp["fails"] += 1
            limited = isinstance(e, HttpError) and e.status == 429                  # 被限流了：马上歇
            if (limited or _sgp["fails"] >= SGP_FAIL_LIMIT) and not force:
                _sgp["fails"], _sgp["off_until"] = 0, time.time() + SGP_OFF_SECONDS
                logger.info(f"直连查战绩走不通（{reason}），接下来 {SGP_OFF_SECONDS // 60} 分钟让客户端代查（会慢一些）")
            else:
                logger.debug(f"直连查战绩：{puuid[:8]} 没查到（{reason}），让客户端代查")
            return None
        if not games:
            _sgp["error"] = "一局都没给"
            return None                 # 可能是真的没打过，也可能是问错了服务器：让客户端再查一次
        _sgp["fails"] = 0
        games.sort(key=lambda g: g.get("gameCreation") or 0, reverse=True)
        return games

    def game_details(self, game_id: int) -> dict:
        return self.get(f"/lol-match-history/v1/games/{game_id}", timeout=30) or {}

    def eog_stats(self) -> dict | None:
        """赛后统计（结算界面的数据）。没到结算阶段时返回 None。"""
        try:
            return self.get("/lol-end-of-game/v1/eog-stats-block")
        except HttpError as e:
            if e.status == 404:
                return None
            raise


EOG_FIELDS = ("totalHealsOnTeammates", "totalDamageShieldedOnTeammates", "totalHeal", "totalUnitsHealed")
EOG_FIELDS_UPPER = {"totalHealsOnTeammates": "TOTAL_HEAL_ON_TEAMMATES",
                    "totalDamageShieldedOnTeammates": "TOTAL_DAMAGE_SHIELDED_ON_TEAMMATES",
                    "totalHeal": "TOTAL_HEAL", "totalUnitsHealed": "TOTAL_UNITS_HEALED"}

def extract_eog_stats(eog: dict) -> tuple[int | None, dict[str, dict]]:
    """从赛后统计里抽出每个玩家的补充字段：返回 (gameId, {puuid: {...}})。客户端返回的结构不对就当没有"""
    result = {}
    if not isinstance(eog, dict):
        return None, result
    teams = eog.get("teams") if isinstance(eog.get("teams"), list) else []
    for team in teams:
        players = team.get("players") if isinstance(team, dict) and isinstance(team.get("players"), list) else []
        for player in players:
            if not isinstance(player, dict):
                continue
            puuid = player.get("puuid")
            stats = player.get("stats") if isinstance(player.get("stats"), dict) else {}
            if not puuid:
                continue
            entry = {}
            for field in EOG_FIELDS:
                value = stats.get(field)
                if value is None:
                    value = stats.get(EOG_FIELDS_UPPER[field])
                if isinstance(value, (int, float)):
                    entry[field] = value
            entry["wasAfk"] = bool(player.get("wasAfk"))
            entry["leaver"] = bool(player.get("leaver"))
            result[str(puuid)] = entry
    game_id = eog.get("gameId")
    return (game_id if isinstance(game_id, int) else None), result


SCOUT_DETAIL_GAMES = 10       # 开局情报：每人最多补查几局详情（算伤害占比用）
SCOUT_DETAIL_SECONDS = 8      # 补查详情最多等这么久，读条时间有限
SCOUT_MAX_GAME_TIME = 180     # 中途打开插件时，游戏内时间超过这么多秒就不查开局情报了
ARENA_QUEUE_IDS = {1700, 1710, 1740, 1750}   # 斗魂竞技场的队列：开局情报不查（模式名字有时拿不到，靠队列和人数兜底）
TEAM_SIZE = 5                 # 两队名单里少的人只在五个人一队的模式里找回来


def roster_extras(teams: list, picks: list, per_team: int | None) -> tuple[list, bool | None]:
    """客户端给的两队名单（gameData.teamOne / teamTwo）里少的人，从选人名单（playerChampionSelections）里找回来（v1.17.4）。
    返回 ([该补给 teamOne 的, 该补给 teamTwo 的], 选人名单的顺序和两队对不对得上)；补的每一项是 {"puuid", "championId"}。

    有的局两队名单会少人——那个人整个不在名单里，不是没名字。作者 2026-12-15 确认过一局：少的那个队友开了匿名模式
    （官方观战接口对这种人也不给身份）。按 puuid 查名字的客户端接口不受这个设置影响；选人名单里有没有他的 puuid，
    外服还没在真对局里看过（国服的统计见下），所以开局通知里带着 roster 让机器人记下来。
    机器人日志（2026-12-14）：40 分钟 26 次开局通知里 5 次
    只带 3 个队友，赌局里就没有他的按钮（他却照样能当 MVP / 战犯）。国服插件先碰到、先修的（v2.9.5）：那边一个月里
    名单不齐的 1252 局，同一份数据里的选人名单全是十项、十项都带 puuid。

    他是哪一队的：
    - 只有一队缺人：就是那一队的（另一队满了）
    - 两队都缺：看他在选人名单里排第几——前五项是 teamOne、后五项是 teamTwo（实测过一局，见 AramAssistant.game_info）。
      这一条先拿名单里认得的人验一遍，这局里个个对得上才用；对不上就不补
    分不清就不补：机器人拿同队的人开盘、认 MVP / 战犯，把对面的人补进自己这队比少一个人糟得多。
    只管五个人一队、选人名单正好十个不重样的 puuid 的局；名单里有选人名单对不上的人（电脑玩家没有 puuid）也不补"""
    none = [[], []]
    size = per_team or TEAM_SIZE
    ids = [str(x.get("puuid") or "") for x in picks]
    if len(teams) != 2 or size != TEAM_SIZE or len(ids) != 2 * size or not all(ids) or len(set(ids)) != len(ids):
        return none, None
    where = {puuid: n for n, puuid in enumerate(ids)}
    known = {}
    for i, team in enumerate(teams):
        for t in team:
            puuid = str(t.get("puuid") or "")
            if not puuid or puuid not in where or puuid in known:
                return none, None
            known[puuid] = i
    order_ok = all((where[puuid] < size) == (i == 0) for puuid, i in known.items()) if known else None
    short = [size - len(team) for team in teams]
    extra = [n for n, puuid in enumerate(ids) if puuid not in known]
    if not extra or min(short) < 0:
        return none, order_ok
    if not short[0] or not short[1]:
        side = {n: (0 if short[0] else 1) for n in extra}
    elif order_ok and len(known) >= 6:
        side = {n: (0 if n < size else 1) for n in extra}
    else:
        return none, order_ok
    out = [[], []]
    for n in extra:
        out[side[n]].append({"puuid": ids[n], "championId": picks[n].get("championId")})
    if [len(x) for x in out] != short:
        return none, order_ok
    return out, order_ok


def _team_damage(participants: list, team_id) -> int | None:
    """一局里某一队对英雄的总伤害；数据不全返回 None"""
    total = sum(int((x.get("stats") or {}).get("totalDamageDealtToChampions") or 0)
                for x in participants if x.get("teamId") == team_id)
    return total or None


# 连机器人时顺带报给它的开关（只报开 / 关，机器人主人用来看有多少人开着、多少人关了）：(配置里的名字, 没写过时算开还是关)
FEATURE_FLAGS = (("aram_helper", True), ("aram_auto", True), ("aram_panel", True), ("aram_ai_guide", True),
                 ("aram_borderless", True), ("player_stats", True))


def feature_flags(config: dict, gui: bool) -> str:
    """几个开关现在的状态，写成 "gui=1;aram_helper=1;aram_auto=0;…"。
    没开窗口（--no-gui）时海克斯助手这些都用不了，只报 gui=0"""
    if not gui:
        return "gui=0"
    return ";".join(["gui=1"] + [f"{key}={int(config.get(key, default) is not False and bool(config.get(key, default)))}"
                                 for key, default in FEATURE_FLAGS])


class BotAPI:
    def __init__(self, server: str, token: str):
        self.server = server.rstrip("/")
        DIRECT_FIRST_HOSTS.add(urllib.parse.urlsplit(self.server).hostname or "")     # 连机器人先直连（见 _open）
        self.headers = {"Authorization": f"Bearer {token}"}
        self.config: dict | None = None    # main() 填上以后，ping 时顺带报开关状态；没填就不报
        self.gui = False

    def release(self) -> dict:
        """最新版本的签名清单（问不到 GitHub 时的退路，见 check_for_update）"""
        return _http_json("GET", self.server + "/api/companion/release", self.headers, timeout=20) or {}

    def ping(self, game_name: str = "", tag_line: str = "") -> dict:
        # 机器人第一次响应时要去数据库拉每个服务器的绑定，可能要几十秒
        url = self.server + "/api/companion/ping"
        if game_name and tag_line:
            url += "?" + urllib.parse.urlencode({"game_name": game_name, "tag_line": tag_line})
        headers = dict(self.headers)
        if self.config is not None:
            headers["X-Companion-Features"] = feature_flags(self.config, self.gui)
        return _http_json("GET", url, headers, timeout=90) or {}

    def post_match(self, payload: dict, timeout: float = 60) -> dict:
        return _http_json("POST", self.server + "/api/companion/match", self.headers, body=payload, timeout=timeout) or {}

    def post_game_start(self, payload: dict) -> dict:
        return _http_json("POST", self.server + "/api/companion/game_start", self.headers, body=payload, timeout=30) or {}

    def post_game_live(self, payload: dict) -> dict:
        return _http_json("POST", self.server + "/api/companion/game_live", self.headers, body=payload, timeout=15) or {}

    def post_scout(self, payload: dict) -> dict:
        return _http_json("POST", self.server + "/api/companion/scout", self.headers, body=payload, timeout=30) or {}

    def post_aram_augments(self, payload: dict) -> dict:
        # 海克斯助手：三选一只有几十秒，等不到就算了，让玩家再按一次
        return _http_json("POST", self.server + "/api/companion/aram/augments", self.headers, body=payload, timeout=8) or {}

    def get_aram_tiers(self) -> dict:
        return _http_json("GET", self.server + "/api/companion/aram/tiers", self.headers, timeout=15) or {}

    def get_aram_table(self, champion_id: int, game_id=None) -> dict:
        """这个英雄的全部海克斯数据（本机认字时用：三选一时查这张表，不用再问机器人）"""
        url = self.server + f"/api/companion/aram/table?champion={int(champion_id)}"
        if isinstance(game_id, int) and game_id > 0:
            url += f"&game_id={game_id}"
        return _http_json("GET", url, self.headers, timeout=15) or {}

    def get_aram_champion(self, champion_id: int) -> dict:
        return _http_json("GET", self.server + f"/api/companion/aram/champion?id={int(champion_id)}", self.headers, timeout=15) or {}

    def post_aram_guide(self, payload: dict) -> dict:
        # AI 写攻略要几秒到十几秒；读条有三四十秒，等得起
        return _http_json("POST", self.server + "/api/companion/aram/guide", self.headers, body=payload, timeout=25) or {}

    def post_blacklist_import(self, payload: dict) -> dict:
        # 一批最多 25 条，机器人那边每条要查一次 Riot（1.3 秒），所以超时给足
        return _http_json("POST", self.server + "/api/companion/blacklist_import", self.headers, body=payload, timeout=180) or {}


# ----------------------------------------------------------------------------
# 自动更新（只对打包成 exe 的形态生效）
# ----------------------------------------------------------------------------
def parse_version(text: str) -> tuple:
    nums = re.findall(r"\d+", str(text or ""))
    return tuple(int(n) for n in nums[:3]) or (0,)


def cleanup_old_binary() -> None:
    """新版本启动后，把上一版留下的 .old 文件删掉"""
    if not IS_FROZEN:
        return
    old = Path(sys.executable).with_suffix(".old.exe")
    for _ in range(5):
        try:
            if old.exists():
                old.unlink()
            return
        except OSError:
            time.sleep(1)


def fetch_latest_release() -> tuple[str, str, int, str] | None:
    """返回 (版本号, exe 下载地址, 大小, 签名清单的下载地址)；没有可用版本返回 None。这一版没带签名清单的话最后一项是空的"""
    data = _http_json("GET", UPDATE_API, {"Accept": "application/vnd.github+json"}, timeout=20)
    if not isinstance(data, dict):
        return None
    tag = data.get("tag_name") or ""
    assets = {a.get("name"): a for a in data.get("assets") or [] if isinstance(a, dict) and a.get("browser_download_url")}
    exe = assets.get(UPDATE_ASSET)
    if not exe:
        return None
    sig = assets.get(UPDATE_SIG_ASSET) or {}
    return tag, exe["browser_download_url"], int(exe.get("size") or 0), str(sig.get("browser_download_url") or "")


def fetch_github_manifest(sig_url: str, tag: str) -> dict:
    """GitHub 那一版的签名清单（发版时和 exe 一起传上去的 Tuoz1Companion.exe.sig.json），验过签名才返回 {version, size, sha256}。
    以前从 GitHub 下载只核对大小和文件头：电脑上装了会接管 GitHub 连接的「加速」工具、代理（它们有自己的根证书）时，
    对方换一个一样大的 exe 过来，插件就会把它装上、以管理员身份运行。现在和从机器人下载一样要验签、核对 SHA-256。
    清单没有、验不过、或者不是这一版的，都报错（不更新）"""
    if not sig_url:
        raise RuntimeError(f"{tag} 没带签名清单")
    data = _http_json("GET", sig_url, {}, timeout=20)
    try:
        version, size = str(data["version"]).lstrip("v"), int(data["size"])
        sha256, sig = str(data["sha256"]).lower(), str(data["sig"])
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("签名清单看不懂") from None
    if size <= 0 or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise RuntimeError("签名清单看不懂")
    if not verify_signed(release_message(version, size, sha256), sig):
        raise RuntimeError("签名清单的签名不对")
    if parse_version(version) != parse_version(tag):
        raise RuntimeError(f"签名清单是 {version} 的，不是 {tag} 的")
    return {"version": version, "size": size, "sha256": sha256}


# ---- 从机器人更新时的验签 ----
# 有些玩家的电脑上，插件连不上 GitHub（浏览器能上、插件不行：装过给 GitHub「加速」的工具、代理、安全软件……），
# 但连得上机器人。这时候改从机器人问最新版本、下载安装包。
# 机器人走的是明文 HTTP，下载下来的东西还要以管理员身份运行，所以不能光信机器人：每个发布的 exe 都在 GitHub 打包时
# 用私钥签过名（tools/sign_release.py，私钥是仓库的 Actions 密钥），这里用内置的公钥验。签名或文件对不上就不更新。
# 做法和国服插件一样，密钥是另一把
RELEASE_PUBKEY_N = int("c2b633b0e0b62b2d678296b9a59dee302d069e4205039ca89de91e7f4377e3aded81348a425f4771860682f2e08e4db884899e5cd8c352c0005f11b6c0d5d758eaaed85e07f1af2612f49409ea83dfc5f84cbb51152396f2d6008aa955e91cbe35710be0d4bf47ea87448b6d3c9b93655a2c5acda9d48b893946b05f6318d4ac0bc2018d58939ce0dc25e5f04e8b63e4dfe51f566a8b460f2057b218a5b50e2fe9fe3fef2f1e6f09e1e334952ffc54ea32f3d1ababb55250fa0625d9350844d55b77be97d80d2183e7348517e73a5fb791abcabe7799709e4933edb0c0481ea675e54a5dc8d326552a706898939ac3f2bdafe8869e888dba042b9a58f5fdd9c940a02f8255fe4d63d1ec77b82bd222879944b99f34e8dec06a5a66d89c7cceba37bfb4ff0d352b4d45a374898dc59eefec0aef19f82ae73db3dd92209d8a9ad7e1c9e8fe87e3677eb9dca38e7190824cf0f6bae42d017a0e57799eb9c29399025c8283b90b96ffbba09a3016161202ac5915457477de3de8538348b49ebe8ac3", 16)
RELEASE_PUBKEY_E = 65537
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def release_message(version: str, size: int, sha256: str) -> bytes:
    """被签名的内容。tools/sign_release.py 必须用完全相同的拼法"""
    return f"tuoz1-dc-release|{version}|{size}|{sha256}".encode("utf-8")


def verify_signed(message: bytes, sig_hex: str) -> bool:
    """RSA PKCS#1 v1.5 + SHA-256 验签。纯 Python 实现，不需要额外的库。
    整段按标准格式重新拼出来再逐字节比较（不去解析签名里的结构），避免解析类的伪造漏洞"""
    try:
        n, e = RELEASE_PUBKEY_N, RELEASE_PUBKEY_E
        k = (n.bit_length() + 7) // 8
        sig = int(str(sig_hex), 16)
        if not 0 < sig < n or len(str(sig_hex)) > 2 * k:
            return False
        em = pow(sig, e, n).to_bytes(k, "big")
        tail = _SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
        expected = b"\x00\x01" + b"\xff" * (k - 3 - len(tail)) + b"\x00" + tail
        return hmac.compare_digest(em, expected)
    except Exception:
        return False


def fetch_release_from_bot(bot) -> dict | None:
    """问机器人最新版本。返回 {version, size, sha256, sig, url}；机器人说没有、或者信息不全，返回 None。
    签名在这里就验：验不过的清单当作没有"""
    data = bot.release()
    if not isinstance(data, dict) or not data.get("ok"):
        return None
    try:
        version, size = str(data["version"]).lstrip("v"), int(data["size"])
        sha256, sig, path = str(data["sha256"]).lower(), str(data["sig"]), str(data["path"])
    except (KeyError, TypeError, ValueError):
        return None
    if size <= 0 or not re.fullmatch(r"[0-9a-f]{64}", sha256) or not re.fullmatch(r"/api/companion/download/[A-Za-z0-9._-]+", path):
        return None
    if not verify_signed(release_message(version, size, sha256), sig):
        raise RuntimeError("机器人给的更新清单签名不对")
    return {"version": version, "size": size, "sha256": sha256, "sig": sig, "url": bot.server + path}


def _timed_out(e: Exception) -> bool:
    """这次联网失败是不是因为等太久（而不是连不上）"""
    kinds = (socket.timeout, TimeoutError)
    return isinstance(e, kinds) or isinstance(getattr(e, "reason", None), kinds)


def _why(e: Exception) -> str:
    """一次联网失败的原因，短短一句（给普通日志看的）"""
    if isinstance(e, HttpError):
        return f"HTTP {e.status}"
    reason = getattr(e, "reason", None)
    text = str(reason if reason is not None else e).strip()
    return (text or type(e).__name__)[:90]


def download_file(url: str, dest: Path, expected_size: int = 0, headers: dict | None = None, expected_sha256: str = "") -> None:
    req = urllib.request.Request(url, headers={"User-Agent": f"tuoz1-companion/{VERSION}", **(headers or {})})
    digest = hashlib.sha256()
    with _open(req, 120) as resp, open(dest, "wb") as f:
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            f.write(chunk)
            digest.update(chunk)
    size = dest.stat().st_size
    if expected_size and size != expected_size:
        raise RuntimeError(f"下载不完整：{size} / {expected_size} 字节")
    if expected_sha256 and not hmac.compare_digest(digest.hexdigest(), expected_sha256):
        raise RuntimeError("下载的文件和签名清单对不上")
    with open(dest, "rb") as f:
        if f.read(2) != b"MZ":
            raise RuntimeError("下载的文件不是 Windows 可执行文件")


_update_failed = {"tag": "", "times": 0, "retry_at": 0.0}      # 这次运行里哪个版本更新失败过、失败了几次、什么时候再试
# 这次运行里已经在普通日志里说过的话（同一句只说一次，之后只记在详细日志里）；
# pending：启动时问不到 GitHub、那时候还没连上机器人，等连上以后再从机器人问一次
_update_said = {"github": False, "bot": "", "pending": False}


def check_for_update(enabled: bool = True, bot=None) -> bool:
    """有新版本时下载并切换到新版本（返回 True 表示当前进程应立即退出）。
    先问 GitHub；问不到（或者从 GitHub 下载不下来）又给了 bot，就改从机器人问、从机器人下载（带签名校验）"""
    if not enabled:
        return False
    if elevation_pending():
        # 申请管理员权限的确认框还挂着：这时候更新会再开出一个新进程、再弹一个确认框，
        # 两个都点「是」就是两个管理员身份的插件一起跑
        logger.debug("管理员权限的确认框还没人点，先不检查更新")
        return False
    signed = None               # 从机器人拿到的签名清单；None = 这次走的是 GitHub
    try:
        latest = fetch_latest_release()
        _update_said["pending"] = False
    except Exception as e:
        why = _why(e)
        if bot is None:
            _update_said["pending"] = True          # 启动时还没连机器人：连上以后再问（见 main）
            logger.debug(f"问不到 GitHub 有没有新版本（{why}），等连上机器人再问")
            return False
        _update_said["pending"] = False
        (logger.debug if _update_said["github"] else logger.info)(f"问不到 GitHub 有没有新版本（{why}），改问机器人")
        _update_said["github"] = True
        problem = ""
        try:
            signed = fetch_release_from_bot(bot)
            if signed is None:
                problem = "机器人那边还没有可以用的更新包"
        except Exception as e2:
            problem = "机器人还不支持" if isinstance(e2, HttpError) and e2.status == 404 else f"机器人那边也没问到（{_why(e2)}）"
        if problem:
            (logger.debug if _update_said["bot"] == problem else logger.info)(
                f"{problem}。这台电脑暂时没法自动更新；想更新可以到 https://github.com/{UPDATE_REPO}/releases/latest 手动下载新版本换掉现在这个")
            _update_said["bot"] = problem
            return False
        latest = ("v" + signed["version"], signed["url"], signed["size"], "")
    if not latest:
        return False
    tag, url, size, sig_url = latest
    if parse_version(tag) <= parse_version(VERSION):
        logger.debug(f"已是最新版本（{VERSION}，最新 {tag}）")
        return False
    # 同一个版本这次运行里已经失败过：还没到再试的时候就不试；再失败也只记在详细日志里。
    # 换不了文件的人（只读文件夹、杀毒软件拦着）不能每半小时刷一次报错、重下一遍四十多 MB
    again = _update_failed["tag"] == tag
    if again and time.time() < _update_failed["retry_at"]:
        return False
    info = logger.debug if again else logger.info
    error = logger.debug if again else logger.error

    def failed(quiet: bool = False) -> bool:
        times = _update_failed["times"] + 1 if again else 1
        wait = min(UPDATE_RETRY_MAX_SECONDS, UPDATE_CHECK_SECONDS * 2 ** (times - 1))
        _update_failed.update(tag=tag, times=times, retry_at=time.time() + wait)
        if not again and not quiet:
            logger.info(f"之后还会自己再试更新到 {tag}（隔得越来越久），再不成功不再重复提示；重新打开插件会马上再试一次。"
                        f"一直不成功的话，到 https://github.com/{UPDATE_REPO}/releases/latest 下载新版本换掉现在这个")
        return False

    if not IS_FROZEN:
        info(f"有新版本 {tag}（当前 {VERSION}），源码运行不会自动替换，请到 GitHub 下载：{url}")
        return failed(quiet=True)

    info(f"发现新版本 {tag}（当前 {VERSION}），正在{'从机器人' if signed else ''}下载更新...")
    exe = Path(sys.executable)
    new_file = exe.with_suffix(".new.exe")
    old_file = exe.with_suffix(".old.exe")

    def get_exe() -> str:
        """把新版本下到 new_file，返回下到的是哪一版。不管从哪儿下都要验签、核对 SHA-256。
        GitHub 下载不下来（或者验不过）又有机器人，就改从机器人下"""
        if signed:
            download_file(signed["url"], new_file, signed["size"], bot.headers, signed["sha256"])
            return tag
        try:
            listed = fetch_github_manifest(sig_url, tag)
            download_file(url, new_file, listed["size"], expected_sha256=listed["sha256"])
            return tag
        except Exception as e:
            if bot is None:
                raise
            info(f"从 GitHub 下载没成功（{_why(e)}），改从机器人下载")
            alt = fetch_release_from_bot(bot)
            if alt is None or parse_version(alt["version"]) < parse_version(tag):
                raise RuntimeError(f"GitHub 下载失败（{_why(e)}），机器人那边也没有这一版") from None
            download_file(alt["url"], new_file, alt["size"], bot.headers, alt["sha256"])
            return "v" + alt["version"]         # 机器人上的可能比 GitHub 那一版还新：日志里写实际装上的

    try:
        got = get_exe()
        if old_file.exists():
            old_file.unlink()
        os.rename(exe, old_file)      # Windows 允许给正在运行的 exe 改名
        os.rename(new_file, exe)
    except Exception as e:
        error(f"更新失败，继续使用当前版本: {e}")
        # 回滚的两步分开 try：以前删 .new 失败（杀软锁文件）就跳过了「把旧 exe 改回来」，插件本体直接没了
        try:
            if new_file.exists():
                new_file.unlink()
        except OSError as e2:
            logger.warning(f"清理半截的新文件失败: {e2}")
        try:
            if not exe.exists() and old_file.exists():
                os.rename(old_file, exe)
        except OSError as e2:
            logger.error(f"把旧版本改回原名失败，请手动把 {old_file.name} 改成 {exe.name}: {e2}")
        return failed()

    logger.info(f"已更新到 {got}，正在重新启动...")
    try:
        args = [str(exe)] + carry_args([a for a in sys.argv[1:] if a != "--send-latest"])
        # PyInstaller 会把 _PYI_ARCHIVE_FILE / _MEIPASS2 等变量留在环境里，新版本继承后会去找已被改名的旧文件而直接退出，
        # 这里从当前进程环境里彻底删掉（本进程已经解包完成，不再需要它们）
        for key in list(os.environ):
            if key.startswith("_PYI_") or key == "_MEIPASS2":
                os.environ.pop(key, None)
        env = dict(os.environ)
        kwargs = {"cwd": str(exe.parent), "env": env, "close_fds": True}
        if IS_WINDOWS:
            kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
        release_instance()            # 「只开一个」的位置让给新版本，不然它一起来就以为已经有一个开着、自己退出了
        child = subprocess.Popen(args, **kwargs)
        time.sleep(3)
        if child.poll() is not None:
            logger.warning(f"新版本进程退出了（返回码 {child.returncode}），改用系统方式启动")
            if IS_WINDOWS:
                os.startfile(str(exe))
            else:
                subprocess.Popen(args, cwd=str(exe.parent), env=env, start_new_session=True)
            time.sleep(2)
    except Exception as e:
        logger.error(f"启动新版本失败，请手动双击 {exe.name}: {e}")
        claim_instance()              # 新版本没起来，这个进程还要接着跑：位置占回来
        return failed(quiet=True)
    return True


# ----------------------------------------------------------------------------
# 桌面快捷方式：很多人把 exe 下到「下载」文件夹里，下次就找不到了
# ----------------------------------------------------------------------------
SHORTCUT_NAME = "托子的小警察"       # 和窗口标题一样


def _guid(text: str):
    """"{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}" -> 系统接口要的那种 16 字节结构"""
    import ctypes
    import uuid
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _com_call(obj, index: int, *args, argtypes=(), restype=None):
    """调用一个 COM 对象的第 index 个方法（失败时抛 OSError）"""
    import ctypes
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(restype or ctypes.HRESULT, ctypes.c_void_p, *argtypes)
    return proto(table[index])(obj, *args)


def _shell_link(job):
    """开一个系统的「快捷方式」对象，交给 job(快捷方式对象, 它的存取接口) 去用，用完收拾干净"""
    import ctypes
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitialize.argtypes = [ctypes.c_void_p]
    ole32.CoCreateInstance.restype = ctypes.HRESULT
    ole32.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                                       ctypes.POINTER(ctypes.c_void_p)]
    started = ole32.CoInitialize(None) in (0, 1)
    link, store = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        ole32.CoCreateInstance(_guid("{00021401-0000-0000-C000-000000000046}"), None, 1,                  # ShellLink
                               _guid("{000214F9-0000-0000-C000-000000000046}"), ctypes.byref(link))       # IShellLinkW
        _com_call(link, 0, _guid("{0000010b-0000-0000-C000-000000000046}"), ctypes.byref(store),          # IPersistFile
                  argtypes=(ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)))
        return job(link, store)
    finally:
        for obj in (store, link):
            if obj:
                _com_call(obj, 2, restype=ctypes.c_ulong)                                                 # Release
        if started:
            ole32.CoUninitialize()


def write_shortcut(lnk: Path, target: Path, description: str = "") -> None:
    """在 lnk 这个位置建（或改写）一个指向 target 的快捷方式。图标用 target 自己的"""
    import ctypes
    from ctypes import wintypes

    def job(link, store):
        _com_call(link, 20, str(target), argtypes=(ctypes.c_wchar_p,))                    # SetPath
        _com_call(link, 9, str(target.parent), argtypes=(ctypes.c_wchar_p,))              # SetWorkingDirectory
        if description:
            _com_call(link, 7, description, argtypes=(ctypes.c_wchar_p,))                 # SetDescription
        _com_call(store, 6, str(lnk), True, argtypes=(ctypes.c_wchar_p, wintypes.BOOL))   # Save
    _shell_link(job)


def read_shortcut(lnk: Path) -> str:
    """一个快捷方式指向哪个文件；读不了返回空串"""
    import ctypes
    from ctypes import wintypes

    def job(link, store):
        _com_call(store, 5, str(lnk), 0, argtypes=(ctypes.c_wchar_p, wintypes.DWORD))     # Load
        buf = ctypes.create_unicode_buffer(1024)
        _com_call(link, 3, buf, 1024, None, 0,                                            # GetPath
                  argtypes=(ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD))
        return buf.value
    try:
        return _shell_link(job) or ""
    except Exception:
        return ""


def desktop_dir() -> Path | None:
    """这个用户的桌面文件夹（桌面被 OneDrive 接管、挪到别的盘时也能找对）"""
    import ctypes
    try:
        shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
        shell32.SHGetKnownFolderPath.restype = ctypes.HRESULT
        shell32.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        raw = ctypes.c_void_p()
        shell32.SHGetKnownFolderPath(_guid("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"), 0, None, ctypes.byref(raw))
        try:
            path = Path(ctypes.wstring_at(raw.value))
        finally:
            ole32.CoTaskMemFree(raw)
        return path if path.is_dir() else None
    except Exception:
        fallback = Path.home() / "Desktop"
        return fallback if fallback.is_dir() else None


def ensure_desktop_shortcut(config: dict, exe: Path | None = None, desktop: Path | None = None) -> str:
    """第一次从某个位置运行时，在桌面建一个指向自己的快捷方式。返回做了什么：off / kept / on_desktop / made / failed。

    每个位置只建一次（记在配置里的 desktop_shortcut_for）：玩家自己把快捷方式删了，不会每次打开又冒出来；
    exe 挪了地方再打开，桌面上那个会改成指向新位置。配置里 "desktop_shortcut": false 可以关掉。
    要在申请管理员权限之前做：用别的管理员账号提权的话，提权之后的「桌面」是那个管理员的桌面"""
    if exe is None:
        if not (IS_WINDOWS and IS_FROZEN):
            return "off"                              # 源码运行：没有 exe 可指
        exe = Path(sys.executable).resolve()
    if config.get("desktop_shortcut", True) is False:
        return "off"
    here = os.path.normcase(str(exe))
    if os.path.normcase(str(config.get("desktop_shortcut_for") or "")) == here:
        return "kept"
    try:
        desktop = desktop or desktop_dir()
        if desktop is None:
            return "failed"
        if os.path.normcase(str(exe.parent)) == os.path.normcase(str(desktop)):
            result = "on_desktop"                     # exe 本来就放在桌面上：用不着快捷方式
        else:
            lnk = desktop / f"{SHORTCUT_NAME}.lnk"
            write_shortcut(lnk, exe, "Tuoz1 Bot 客户端插件")
            if os.path.normcase(read_shortcut(lnk)) != here:
                raise OSError("快捷方式写出来了，但读回来指向的不是插件")
            result = "made"
            logger.info(f"已经在桌面放了一个快捷方式「{SHORTCUT_NAME}」，以后从桌面打开就行（插件本体在 {exe.parent}，别删）。"
                        "不想要可以直接删掉，不会再生成")
        config["desktop_shortcut_for"] = str(exe)
        save_config(config)
        return result
    except Exception as e:
        logger.debug(f"建桌面快捷方式失败: {e}")
        return "failed"


# ----------------------------------------------------------------------------
# 同一台电脑只开一个插件
# ----------------------------------------------------------------------------
# 开了两个的话，每一局两个都会上报、补报队列也各跑各的，机器人那边同一个令牌一分钟只收 6 次上报，多出来的全被限流。
# 做法：第一个插件占住一个有名字的「位置」（Windows 的命名互斥量，进程一退出系统自己收回，不会留下锁死的文件）；
# 后来的发现位置被占了，就通知第一个「把窗口拿到前面来」，然后自己退出。
# 名字前面的 Local\ = 只管当前登录的这个 Windows 用户：另一个用户切换登录进来，开他自己的插件不受影响。
INSTANCE_MUTEX = "Local\\Tuoz1Companion.running"
INSTANCE_EVENT = "Local\\Tuoz1Companion.show"
INSTANCE_TAKEOVER_SECONDS = 15  # 管理员身份的自己接班时，最多等原来那个这么久（它开出我们以后马上就让出位置，正常一秒都用不了）
_instance = {"mutex": None, "event": None}


def _instance_api():
    """这几个系统接口，参数和返回值的类型都写明（64 位上句柄不写明会被截断）"""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype, k.CreateMutexW.argtypes = wintypes.HANDLE, [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateEventW.restype = wintypes.HANDLE
    k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenEventW.restype, k.OpenEventW.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.SetEvent.argtypes = [wintypes.HANDLE]
    k.WaitForSingleObject.restype, k.WaitForSingleObject.argtypes = wintypes.DWORD, [wintypes.HANDLE, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.LocalFree.argtypes = [ctypes.c_void_p]
    return ctypes, wintypes, k


def _instance_security(ctypes, wintypes):
    """让普通权限的插件也碰得到管理员身份的插件建的这两样东西（默认是碰不到的）：谁都能用，低权限的也能。
    它们只用来表示「已经开着了」和「把窗口拿到前面来」，放开没有风险。建不出来就用系统默认的（返回 None）"""
    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]
    try:
        a = ctypes.WinDLL("advapi32", use_last_error=True)
        a.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
        sd = ctypes.c_void_p()
        if not a.ConvertStringSecurityDescriptorToSecurityDescriptorW("D:(A;;GA;;;WD)S:(ML;;NW;;;LW)", 1, ctypes.byref(sd), None):
            return None, None
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), sd, False)
        return sa, sd
    except Exception:
        return None, None


def claim_instance(wait: float = 0.0) -> bool:
    """占住「这台电脑上只开一个」的位置。True = 占到了；False = 已经有一个插件开着。
    wait：位置被占着时最多等这么多秒（接班的时候用：原来那个马上就走）。
    不是 Windows、或者系统接口出了意料之外的错，一律当作占到了——宁可防不住多开，也不能让插件打不开"""
    if not IS_WINDOWS or _instance["mutex"]:
        return True
    try:
        ctypes, wintypes, k = _instance_api()
        sa, sd = _instance_security(ctypes, wintypes)
        deadline = time.time() + wait
        try:
            while True:
                ctypes.set_last_error(0)
                handle = k.CreateMutexW(ctypes.byref(sa) if sa is not None else None, False, INSTANCE_MUTEX)
                err = ctypes.get_last_error()
                if handle and err != 183:             # 183 = 这个名字已经有了
                    _instance["mutex"] = handle
                    return True
                if handle:
                    k.CloseHandle(handle)
                elif err != 5:                        # 5 = 没权限碰：是权限比我们高的那个插件建的，也算已经有了
                    logger.debug(f"查有没有别的插件开着时出错（{err}），当作没有")
                    return True
                if time.time() >= deadline:
                    return False
                time.sleep(0.25)
        finally:
            if sd:
                k.LocalFree(sd)
    except Exception as e:
        logger.debug(f"查有没有别的插件开着时出错: {e}")
        return True


def release_instance() -> None:
    """把位置让出来（马上要退出、换成另一个自己接着跑的时候）"""
    handle, _instance["mutex"] = _instance["mutex"], None
    if handle:
        try:
            _instance_api()[2].CloseHandle(handle)
        except Exception:
            pass


def watch_wake() -> None:
    """第一个插件：等后来的那个通知「又有人双击了一次」。收到了就在日志里说一声，并让窗口回到最前面（见 CompanionWindow._wake）"""
    if not IS_WINDOWS or _instance["event"]:
        return
    try:
        ctypes, wintypes, k = _instance_api()
        sa, sd = _instance_security(ctypes, wintypes)
        try:
            event = k.CreateEventW(ctypes.byref(sa) if sa is not None else None, False, False, INSTANCE_EVENT)
        finally:
            if sd:
                k.LocalFree(sd)
        if not event:
            return
        _instance["event"] = event

        def wait():
            while True:
                if k.WaitForSingleObject(event, 0xFFFFFFFF) != 0:
                    return
                UI_STATE["wake"] = time.time()
                logger.info("刚才又打开了一次插件：已经开着了，不用再开一个（同一台电脑开两个，同一局战绩会报两遍）")
        threading.Thread(target=wait, daemon=True, name="wake").start()
    except Exception as e:
        logger.debug(f"等「再开一次」的通知时出错: {e}")


def wake_running_instance() -> bool:
    """后来的那个：通知已经开着的插件把窗口拿到前面来。通知到了返回 True"""
    if not IS_WINDOWS:
        return False
    try:
        ctypes, wintypes, k = _instance_api()
        event = k.OpenEventW(0x0002, False, INSTANCE_EVENT)       # EVENT_MODIFY_STATE
        if not event:
            return False
        try:
            # 系统只让「刚被用户点开的程序」把窗口拿到最前面——那是我们，不是已经开着的那个。这一句是把这个资格转给它
            ctypes.WinDLL("user32").AllowSetForegroundWindow(0xFFFFFFFF)
            return bool(k.SetEvent(event))
        finally:
            k.CloseHandle(event)
    except Exception:
        return False


def already_running_notice() -> None:
    """位置被占了：通知已经开着的那个把窗口拿到前面（提示显示在它的窗口里）。通知不到才弹系统的消息框"""
    logger.info("插件已经开着了，这次不再启动（同一台电脑只开一个）")
    if wake_running_instance() or not IS_WINDOWS:
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None, "小警察已经开着了，不用再开一个。\n\n窗口在任务栏里（金色六边形图标）。"
                  "如果那个窗口点了没反应，在任务管理器里结束 Tuoz1Companion 再重新打开。",
            "托子的小警察", 0x40 | 0x10000)                        # 信息图标 + 显示在最前面
    except Exception:
        pass


# ----------------------------------------------------------------------------
# 管理员权限：游戏通常是以管理员身份在跑，插件权限比它低的话系统不让插件看到按键（按住 Tab 看出装就没反应）
# ----------------------------------------------------------------------------
ELEVATE_LINGER_SECONDS = 6     # 申请到权限、开出管理员身份的自己以后，原来这个进程再留这么久才退出（比自动更新盯的 3 秒长）
ELEVATE_WAIT_SECONDS = 20       # 确认框最多等这么久；还没人点（自动更新后弹的框常常只在任务栏里闪，人在打游戏根本没看见）就先照常运行
_elevation = {"pending": False, "handover": None}
# pending：主线已经不等确认框了，但确认框还挂着没人点。这期间不自动更新（见 check_for_update）
# handover：让位给另一个自己之前要做的事（Companion 建好以后填上：把只在内存里的东西存下来）


def elevation_pending() -> bool:
    """确认框还挂着没人点、这个进程先以普通权限运行着"""
    return bool(_elevation["pending"])


def _hand_over() -> None:
    """让位（os._exit，不做任何收尾）之前：把只在内存里的东西存下来。出什么错都不能挡住让位"""
    try:
        hook = _elevation.get("handover")
        if hook:
            hook()
    except Exception as e:
        logger.debug(f"让位前存东西出错: {e}")


def relaunch_elevated(argv: list) -> str:
    """让 Windows 以管理员身份再开一个自己（会弹一次系统的确认框）。
    返回 started（开出来了，这个进程该退出）/ declined（确认框点了「否」）/ failed"""
    import ctypes
    from ctypes import wintypes
    # 和自动更新重启时一样：PyInstaller 留在环境里的变量万一被新进程继承，它会去用我们这个进程解包出来的临时目录，
    # 而那个目录在我们退出时就删了
    for key in list(os.environ):
        if key.startswith("_PYI_") or key == "_MEIPASS2":
            os.environ.pop(key, None)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    shell32.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                      wintypes.LPCWSTR, ctypes.c_int]
    rc = shell32.ShellExecuteW(None, "runas", sys.executable, subprocess.list2cmdline(argv), str(APP_DIR), 1) or 0
    if rc > 32:
        return "started"
    return "declined" if rc == 5 or ctypes.get_last_error() == 1223 else "failed"


def ensure_elevated(args) -> bool:
    """插件不是管理员身份时，申请一次。返回 True = 已经另开了一个管理员身份的自己，这个进程该退出了。

    为什么不直接在 exe 上写死「必须管理员」：旧版本自动更新完是用普通方式启动新版本的，exe 写死的话那一步会直接失败；
    而且确认框点了「否」、或者这个账号根本不是管理员时，插件就完全打不开了。这样做的话拿不到权限也照常运行，只是 Tab 可能没反应。
    不申请的情况：源码运行、已经是管理员、这就是申请之后开出来的那个（--elevated，防止来回重开）、
    拖文件导入黑名单、命令行加了 --no-elevate、配置文件里 "run_as_admin": false"""
    if not (IS_WINDOWS and IS_FROZEN) or args.no_elevate or args.elevated or args.import_blacklist or args.file:
        return False
    try:
        if load_config().get("run_as_admin", True) is False or process_elevated(os.getpid()) is not False:
            return False
        logger.info("正在申请管理员权限，Windows 会弹一次确认框，点「是」就行。原因：游戏通常以管理员身份运行，"
                    "插件权限比它低的话系统不让插件看到按键，对局里按住 Tab 看出装会没有反应")
    except Exception as e:
        logger.debug(f"申请管理员权限出错: {e}")
        return False
    denied = ("没有拿到管理员权限（确认框点了「否」，或者这个账号不是管理员）。插件照常运行，只是对局里按住 Tab 看出装可能没有反应。"
              "不想每次被问：在 companion_config.json 里加一行 \"run_as_admin\": false")
    born, state, guard = time.time(), {"result": None, "late": False}, threading.Lock()

    def ask():
        # 弹确认框这一步会一直卡到有人点为止，所以放在另一条线上：以前在主线上等，
        # 确认框没人点（自动更新完弹的框只在任务栏里闪）的话插件就一直停在这儿，什么都不干
        try:
            result = relaunch_elevated(carry_args(sys.argv[1:]) + ["--elevated"])
        except Exception as e:
            logger.debug(f"申请管理员权限出错: {e}")
            result = "failed"
        with guard:
            state["result"] = result
            late = state["late"]
            _elevation["pending"] = False
        if not late:
            return                                    # 主线还在等：结果交给它处理
        if result == "started":
            logger.info("拿到管理员权限了，换成管理员身份的那个接着运行")
            release_instance()                        # 「只开一个」的位置让给管理员身份的那个
            _hand_over()
            os._exit(0)                               # 这个进程已经在照常干活了：直接让位，免得两个插件一起报战绩
        logger.warning(denied)

    worker = threading.Thread(target=ask, daemon=True, name="elevate")
    worker.start()
    worker.join(ELEVATE_WAIT_SECONDS)
    with guard:
        result = state["result"]
        if result is None:
            state["late"] = True
            _elevation["pending"] = True
    if result is None:
        logger.info("确认框还没有人点（可能在任务栏里闪，点一下那个盾牌图标再点「是」）。插件先照常运行，"
                    "点了「是」以后会自动换成管理员身份")
        return False
    if result == "started":
        # 别马上退出：旧版本自动更新完会盯新版本 3 秒，看到它退出了就以为没启动成功、会再开一个出来。
        # 这几秒把自己的黑窗口藏起来（管理员身份的那个有它自己的窗口）；「只开一个」的位置现在就让给它
        release_instance()
        show_console(False)
        time.sleep(max(0.0, ELEVATE_LINGER_SECONDS - (time.time() - born)))
        return True
    logger.warning(denied)
    return False


def spawn_unelevated(cmd: list) -> bool:
    """插件自己是管理员身份时，用普通权限去开别的程序（借桌面那个资源管理器进程的身份）。成功返回 True。
    用在「英雄联盟，启动！」上：不这样的话游戏会跟着插件变成管理员身份，别的普通权限的程序（比如 Discord 的按键说话）
    在游戏里就收不到按键了"""
    import ctypes
    from ctypes import wintypes

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                    ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                    ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    a = ctypes.WinDLL("advapi32", use_last_error=True)
    u.GetShellWindow.restype = wintypes.HWND
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    k.OpenProcess.restype, k.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    a.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    a.DuplicateTokenEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                   ctypes.POINTER(wintypes.HANDLE)]
    a.CreateProcessWithTokenW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPWSTR,
                                          wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                          ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)]
    handles = []
    try:
        pid = wintypes.DWORD(0)
        shell = u.GetShellWindow()
        if not shell or not u.GetWindowThreadProcessId(shell, ctypes.byref(pid)) or not pid.value:
            return False
        proc = k.OpenProcess(0x0400, False, pid.value)                 # PROCESS_QUERY_INFORMATION
        if not proc:
            return False
        handles.append(proc)
        token = wintypes.HANDLE()
        if not a.OpenProcessToken(proc, 0x0002, ctypes.byref(token)):  # TOKEN_DUPLICATE
            return False
        handles.append(token)
        primary = wintypes.HANDLE()
        # TOKEN_QUERY | ASSIGN_PRIMARY | DUPLICATE | ADJUST_DEFAULT | ADJUST_SESSIONID；SecurityImpersonation；TokenPrimary
        if not a.DuplicateTokenEx(token, 0x018B, None, 2, 1, ctypes.byref(primary)):
            return False
        handles.append(primary)
        si, pi = STARTUPINFOW(), PROCESS_INFORMATION()
        si.cb = ctypes.sizeof(si)
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(c) for c in cmd]))
        if not a.CreateProcessWithTokenW(primary, 0, None, line, 0x00000200, None, str(Path(str(cmd[0])).parent),
                                         ctypes.byref(si), ctypes.byref(pi)):      # CREATE_NEW_PROCESS_GROUP
            return False
        handles.extend((pi.hProcess, pi.hThread))
        return True
    except Exception as e:
        logger.debug(f"用普通权限启动失败: {e}")
        return False
    finally:
        for h in handles:
            k.CloseHandle(h)


# ----------------------------------------------------------------------------
# 主逻辑
# ----------------------------------------------------------------------------
class Companion:
    def __init__(self, config: dict, bot: BotAPI, args):
        self.config = config
        _sgp["enabled"] = config.get("direct_history") is not False        # 直连查战绩：只能在配置文件里关
        self.bot = bot
        self.args = args
        self.lcu: LCU | None = None
        self.lcu_found = None                      # (端口, 密码)，连上客户端时记下
        self.summoner: dict = {}
        self.champions: dict[str, str] = {}
        self.bindings: list[dict] = []
        self.last_phase: str | None = None
        self.post_game_deadline = 0.0
        self.next_history_check = 0.0
        self.last_lcu_warn = 0.0
        self.phase_errors = 0                      # 连着几次问客户端阶段都超时
        self.send_latest_once = bool(args.send_latest)
        self.last_reauth_prompt = 0.0
        self.account_issue = ""                    # 当前登录的号有问题（没绑定 / 令牌是别人的）：窗口上红字提示
        self.issue_said = None                     # 日志里已经说过的是哪个号的什么问题：隔一会儿就重查一次，同一句不反复说
        self.next_binding_check = 0.0              # 红字挂着的时候，下次什么时候再查绑好了没有
        self._binding_lock = threading.Lock()
        self._binding_busy = self._binding_again = False      # 后台正在查绑定 / 查的途中又有人要查
        self.gateway_fails = 0                     # 连着几次收到 502 / 503 / 504（见 bot_unwell）
        self.current_game_id: int | None = None   # 正在打的对局
        self.pending_game_ids: list[int] = []      # 已结束、等待战绩生成的对局
        self.game_owner: dict[int, str] = {}       # 哪一局是哪个号（puuid）打的：战绩还没生成就换了号登录的话，不能用新号的身份去报
        self.not_mine: set = set()                 # (puuid, gameId)：机器人说这个号不在这局里的，这个号登录着的时候不再报
        self.retry_uploads: dict[int, tuple[dict, str, float]] = {}  # 因不在语音频道被跳过的比赛: gameId -> (payload, match_id, 截止时间)
        self.partial_ids: set = set()              # retry_uploads 里已经有服务器收下、只差别的服务器还没进语音的那些
        self.bot_down_until = 0.0                  # 机器人刚才连不上 / 不回应：到这个时刻之前，刚打完的局直接排队，不再等它一次
        self.eog_cache: dict[int, dict[str, dict]] = {}   # gameId -> {puuid: 赛后统计补充字段}
        self.eog_wait_until = 0.0                          # 游戏结束后等待赛后统计的截止时间
        self.next_retry_check = 0.0                        # 补报（不在语音频道）的下一次尝试时间，固定 60 秒间隔
        self.next_update_check = time.time() + UPDATE_CHECK_SECONDS
        self.update_after_game = False             # 刚打完一局：战绩报完、回到大厅以后马上看一次有没有新版本
        self.handover_until = time.time() + HANDOVER_WATCH_SECONDS      # 刚启动的这段时间看有没有另一个自己留下来的战绩
        self._reauth_lock = threading.Lock()       # 问新令牌同时只问一处
        self.bot_pending = False                   # 启动时机器人没连上：窗口和本机的功能先开着，后台接着连（见 watch_bot）
        self.start_retry = None                    # 没发出去的开局通知：(gameId, 是不是亲眼看到开局, 重试到什么时候, 下次什么时候试)
        self.loading_game = None                   # 正在等哪一局读条结束（见 watch_loading）；打完了、换了一局就不等了
        self.live_reported = None                  # 哪一局的「读条结束」已经报过了
        self.live_due = None                       # 哪一局刚开出盘、还没跟着报过「读条结束」（见 watch_loading）
        self._live_lock = threading.Lock()         # 上面三个数，主循环和等读条的那条线都会改
        self.start_names = (None, {})              # 开局通知查到的名字：(gameId, {puuid: (名字, Tag)})，重发时不再问客户端
        self.scouted_game = None                   # 哪一局的开局情报已经开始查了（开局通知重发时不再查一遍）
        self.loop_error = ""                       # 主循环上一次出的意外（同一种只完整记一次）
        _elevation["handover"] = self.save_handover
        self.config.setdefault("last_game_ids", {})
        self.config.setdefault("sent_game_ids", [])

    # --- 与机器人 ---
    def bot_unwell(self, e: HttpError) -> str:
        """机器人（或者半路上的代理）回了 5xx，该怎么跟玩家说；没什么好说的返回空串。
        刚重启时回一两次 503 很平常，连着三次都这样才提代理和加速器——以前第一次就叫人去关，关了也没用"""
        if "db_unavailable" in str(e.body or ""):          # 机器人自己说的（2026-12-23 起）
            self.gateway_fails = 0
            return "机器人暂时连不上数据库，稍后自动再连"
        if e.status not in (502, 503, 504):
            self.gateway_fails = 0
            return ""
        self.gateway_fails += 1
        if self.gateway_fails < 3:
            return "机器人可能正在重启"
        return ("连着几次都是这样。机器人在重启的话等一两分钟就好；一直不好，多半是中间的代理或网关替它回的："
                "电脑上开着代理、加速器的话，先关掉再试一次")

    def check_bot(self) -> bool:
        info, db_down, self.gateway_fails = None, False, 0
        for attempt in range(1, 4):
            try:
                logger.info(f"正在连接机器人 {self.bot.server} ...")
                info = self.bot.ping()
                break
            except HttpError as e:
                if e.status == 401:
                    logger.error("机器人拒绝了这个令牌（401）。请在 Discord 用 /插件令牌 查看令牌。")
                    return "unauthorized"
                said, db_down = self.bot_unwell(e), "db_unavailable" in str(e.body or "")
                logger.warning(f"连接机器人失败（第 {attempt} 次）: {f'{said}（HTTP {e.status}）' if said else e}")
            except Exception as e:
                db_down = False
                logger.warning(f"连接机器人失败（第 {attempt} 次）: {e}")
            time.sleep(5)
        if info is None and db_down:
            logger.error("机器人在线，但它暂时连不上数据库，要等它恢复（你的网络和插件没问题）。")
            return False
        if info is None:
            logger.error("多次连接机器人失败。请检查本机网络是否正常，或机器人是否在线（地址已内置在插件里，不需要自己填）。")
            return False
        self.bindings = info.get("bindings") or []
        if not self.bindings:
            logger.warning("机器人上没有找到你绑定的账号，请先在 Discord 里 /绑定。")
        else:
            for b in self.bindings:
                logger.info(f"已绑定: {b.get('game_name')} [{b.get('region')}] @ {b.get('guild_name')}")
        if info.get("require_voice"):
            logger.info("提示：机器人只会为待在语音频道里的玩家播报。")
        return True

    def watch_bot(self) -> None:
        """启动时机器人没连上（它在重启、那边断网）：不再让整个插件停在黑框里干等——窗口、简中汉化、自动接受这些
        不靠机器人的先用着，这里在后台每 BOT_RETRY_SECONDS 秒再连一次，连上了把绑定的账号补上。
        打完的比赛这期间进补报队列（2 小时内机器人回来就补发）"""
        self.bot_pending = True

        def work():
            while self.bot_pending:
                time.sleep(BOT_RETRY_SECONDS)
                try:
                    info = self.bot.ping()
                except HttpError as e:
                    if e.status == 401:
                        self.reauthorize()          # 令牌被拒：在黑框里问一次新的（5 分钟内不重复问），下一轮再连
                    else:
                        said = self.bot_unwell(e)
                        (logger.warning if self.gateway_fails == 3 else logger.debug)(f"机器人还没连上: {said or e}")
                    continue
                except Exception as e:
                    logger.debug(f"机器人还没连上: {_why(e)}")
                    continue
                self.bindings = info.get("bindings") or []
                self.bot_pending = False
                logger.info("机器人连上了。" + ("" if self.bindings else "机器人上没有找到你绑定的账号，请先在 Discord 里 /绑定。"))
                for b in self.bindings:
                    logger.info(f"已绑定: {b.get('game_name')} [{b.get('region')}] @ {b.get('guild_name')}")
                try:
                    if self.lcu is not None and self.summoner.get("puuid"):
                        self.check_binding()        # 客户端早就连上了：现在补查当前登录的号绑没绑
                except Exception as e:
                    logger.debug(f"查询绑定状态失败: {e}")
        threading.Thread(target=work, daemon=True, name="bot-retry").start()

    # --- 与客户端 ---
    def connect_lcu(self) -> bool:
        found = find_lcu()
        if not found:
            now = time.time()
            if now - self.last_lcu_warn > 60:
                logger.info("未检测到英雄联盟客户端，等待中...（请先登录客户端）")
                self.last_lcu_warn = now
            return False
        port, token = found
        lcu = LCU(port, token)
        try:
            summoner = lcu.current_summoner()
            if not summoner.get("puuid"):
                return False  # 客户端已启动但还没登录
            self.champions = lcu.champion_map()
        except Exception as e:
            logger.debug(f"客户端尚未就绪: {e}")
            return False
        self.lcu = lcu
        self.lcu_found = found                     # 头像墙（彩蛋功能）连客户端时直接用这一份，不用自己再找
        self.summoner = summoner
        name = summoner.get("gameName") or summoner.get("displayName") or "?"
        tag = summoner.get("tagLine") or ""
        logger.info(f"已连接英雄联盟客户端: {name}#{tag} (英雄数据 {len(self.champions)} 个)")
        if not self.bot_pending:                   # 机器人还没连上就先不查绑定，连上以后补查（见 watch_bot）
            self.check_binding()
        self.next_history_check = 0.0
        return True

    def recheck_binding(self) -> None:
        """在后台再查一次当前的号绑没绑（机器人最长要等 90 秒，不能卡着主循环）。正在查的时候又来问：查完接着再查一次"""
        if self.bot_pending or self.lcu is None or not self.summoner.get("puuid"):
            return
        self.next_binding_check = time.time() + BINDING_RECHECK_SECONDS
        with self._binding_lock:
            if self._binding_busy:
                self._binding_again = True
                return
            self._binding_busy = True

        def work():
            while True:
                try:
                    self.check_binding(again=True)
                except Exception as e:
                    logger.debug(f"查询绑定状态失败: {e}")
                with self._binding_lock:
                    if not self._binding_again:
                        self._binding_busy = False
                        return
                    self._binding_again = False
        threading.Thread(target=work, daemon=True, name="binding").start()

    def check_binding(self, again: bool = False) -> None:
        """当前登录的号在机器人上绑没绑、令牌是不是它的：有问题记在 account_issue（窗口上红字提示），并在日志里说怎么办。
        again：不是刚连上客户端，是后来再查的——没查通就保持原样，日志里说过的不重复说"""
        summoner, headers = self.summoner, self.bot.headers
        name = summoner.get("gameName") or summoner.get("displayName") or "?"
        tag = summoner.get("tagLine") or ""
        # 让机器人用 Riot 账号接口判断当前账号是否绑定（改过名也能识别）。机器人不支持、或者 Riot 那边没查通
        # （2026-12-23 起这时不带 current_bound，只有 current_resolved = false）就退回按游戏名比对，不能当成没绑定
        bound, bindings = None, None
        elsewhere = False
        try:
            info = self.bot.ping(name, tag)
            bindings = info.get("bindings")
            elsewhere = bool(info.get("current_bound_elsewhere"))     # 机器人 2026-11-09 起才有这个字段
            if "current_bound" in info:
                bound = bool(info["current_bound"])
                if bound and not again and info.get("current_bound_as") and str(info["current_bound_as"]).lower() != str(name).lower():
                    logger.info(f"当前账号在机器人上绑定的名字是 {info['current_bound_as']}（你改过名，不影响使用）")
        except Exception as e:
            logger.debug(f"查询绑定状态失败: {e}")
            if again:
                return
        if self.summoner.get("puuid") != summoner.get("puuid") or self.bot.headers is not headers:
            return                                  # 查的途中换了号 / 换了令牌 / 客户端断开了：这个结果说的不是现在的情况
        if isinstance(bindings, list):
            self.bindings = bindings                # 刚在 Discord 绑的号也在里面
        said_unbound = bound is False
        if bound is None:
            bound_names = {str(b.get("game_name") or "").strip().lower() for b in self.bindings}
            bound = (not self.bindings) or str(name).strip().lower() in bound_names
        # 令牌是谁的：用它绑定的游戏号来指代（只是插件自己的绑定列表，不涉及别人的信息）
        owner = "、".join(sorted({str(b.get("game_name") or "").strip() for b in self.bindings if b.get("game_name")})[:2])
        issue = ("这个号是别人绑的，令牌不是它的" if elsewhere and not bound
                 else "这个号没绑定" if not bound and (self.bindings or said_unbound) else "")
        had, self.account_issue = self.account_issue, issue
        said, self.issue_said = self.issue_said, (summoner.get("puuid"), issue)
        if again and (said == self.issue_said or not issue):
            if had and not issue:
                logger.info(f"{name}#{tag} 现在绑定好了，打完的比赛会照常上报")
            return
        # 打包版的配置不在插件旁边（见 data_dir），所以写出真实的位置；插件开着时删了也没用：下一次存配置又把旧令牌写回去了
        how = ((f"点窗口上红字右边的「换令牌」粘贴进去；或者" if self.bot.gui else "")
               + f"先退出插件，再删掉 {CONFIG_PATH}，重开插件粘贴新令牌")
        if elsewhere and not bound:
            # 共用令牌：朋友直接拷了别人的插件和配置（companion_config.json 里带着别人的令牌）
            logger.warning(f"当前登录的 {name}#{tag} 是另一个 Discord 账号绑定的，但插件里的令牌属于"
                           f"{f'绑定了「{owner}」的' if owner else '另一个'} Discord 账号（令牌不能共用）。"
                           f"这个号打的比赛和开局情报都没法通过这个插件上报。"
                           f"如果 {name} 是你的号：用你自己的 Discord 账号输入 /插件令牌 拿你自己的令牌，然后{how}。")
        elif issue:
            if owner:
                logger.warning(f"当前登录的账号 {name}#{tag} 没有在机器人上绑定，打完的比赛会被机器人忽略。"
                               f"插件里的令牌属于绑定了「{owner}」的 Discord 账号："
                               f"如果你就是这个 Discord 账号，用 /绑定 {name}#{tag} 把这个号也绑上就行；"
                               f"如果不是，用你自己的 Discord 账号 /绑定 {name}#{tag}，再输入 /插件令牌 拿你自己的令牌，"
                               f"{how}（令牌不能共用）。")
            else:
                logger.warning(f"当前登录的账号 {name}#{tag} 没有在机器人上绑定，打完的比赛会被机器人忽略。"
                               f"请在 Discord 用 /绑定 {name}#{tag} 绑定。")

    def disconnect_lcu(self, reason: str) -> None:
        if self.lcu is not None:
            logger.info(f"与客户端断开连接: {reason}")
        self.lcu = None
        self.summoner = {}
        self.account_issue = ""
        # 断开时如果正在对局中，这局先记进待上报队列（重连后战绩生成了照样能报）；
        # 然后必须清掉 current_game_id：以前不清，重连后下一局因为它非空而不发开局通知、不开盘
        if self.current_game_id and self.last_phase in IN_GAME_PHASES:
            if self.current_game_id not in self.pending_game_ids:
                self.pending_game_ids.append(self.current_game_id)
            self.post_game_deadline = time.time() + POST_GAME_WINDOW_SECONDS
            self.eog_wait_until = time.time() + EOG_WAIT_SECONDS
            logger.info(f"断开时对局 {self.current_game_id} 还在进行，重连后会补查它的战绩")
        self.current_game_id = None
        self.last_phase = None
        self.start_retry = None                     # 重连后对局还在的话会重新发一次开局通知，不用留着

    # --- 开局通知（机器人据此开赌局）---
    def live_game_time(self) -> float | None:
        """游戏内已进行的秒数（来自游戏进程的 Live Client Data 接口，端口 2999）；游戏还没起来 / 查不到返回 None"""
        try:
            data = _http_json("GET", "https://127.0.0.1:2999/liveclientdata/gamestats", {}, timeout=3,
                              ssl_context=self.lcu.ctx if self.lcu else None)
            t = (data or {}).get("gameTime")
            return float(t) if isinstance(t, (int, float)) else None
        except Exception:
            return None

    def notify_game_start(self, game_id: int, seen_start: bool = True) -> bool:
        """进入对局时把 gameId、模式和同队队友告诉机器人。失败只记日志，不影响其它功能。
        seen_start：是不是亲眼看到从选人进入对局（插件中途启动接上一局正在打的对局时为 False）。
        返回 False = 过一会儿值得再发：没发出去（客户端忙没答、机器人没响应 / 在重启），或者现在开不了盘、等一下可能就行了
        （人还没进语音，客户端还没给出队列编号）。机器人回的别的话（哪怕是拒绝、哪怕看不懂）都算发过了，返回 True"""
        repeat = self.start_retry is not None               # 重发的：名单这些不再往日志里写一遍
        say = logger.debug if repeat else logger.info
        try:
            if self.start_names[0] != game_id:
                self.start_names = (game_id, {})
            names = self.start_names[1]
            session = self.lcu.get("/lol-gameflow/v1/session") or {}
            game_data = session.get("gameData") or {}
            queue = game_data.get("queue") or {}
            my_puuid = self.summoner.get("puuid") or ""
            my_name = str(self.summoner.get("gameName") or "").strip().lower()

            def entry_name(t: dict) -> str:
                return str(t.get("gameName") or t.get("summonerName") or t.get("summonerInternalName") or "").strip()

            teammates, players = [], []
            teams = [[t for t in (game_data.get(side) or []) if isinstance(t, dict)] for side in ("teamOne", "teamTwo")]
            # 客户端给的两队名单有时整个少一个人（见 roster_extras）：从同一份数据里的选人名单找回来，只带 puuid 和英雄，
            # 名字在下面和别人一样按 puuid 查。名单原来的形状另外报给机器人（roster），好知道这种局有多少、补得对不对
            raw_sizes = [len(team) for team in teams]
            nameless = [sum(1 for t in team if not t.get("puuid") and not entry_name(t)) for team in teams]
            picks = [x for x in game_data.get("playerChampionSelections") or [] if isinstance(x, dict)]
            per_team = queue.get("numPlayersPerTeam")
            per_team = per_team if isinstance(per_team, int) and not isinstance(per_team, bool) and per_team > 0 else None
            extras, pick_order = roster_extras(teams, picks, per_team)
            for i, added in enumerate(extras):
                for t in added:
                    t["_anon"] = True          # 名单里没有他 = 他开了匿名模式（目前知道的唯一原因）
                teams[i].extend(added)
            restored = [len(added) for added in extras]
            mine_no = None
            anon_mates = []                    # 开了匿名模式的队友用的英雄（只为了日志）
            for team_no, entries in enumerate(teams, 1):
                mine = any(t.get("puuid") == my_puuid or entry_name(t).lower() == my_name for t in entries)
                if mine and mine_no is None:
                    mine_no = team_no
                for t in entries:
                    name = entry_name(t)
                    tag = str(t.get("tagLine") or "").strip()
                    puuid = str(t.get("puuid") or "").strip()
                    if (not name or not tag) and puuid:
                        # 对局数据里往往没有名字（新版客户端、或者对方开了隐藏名字），按 puuid 再查一次：
                        # 客户端这个接口不受隐私设置影响，所以黑名单预警能抓到隐身的人
                        try:
                            if puuid not in names:
                                info = self.lcu.summoner_by_puuid(puuid)
                                got = (str(info.get("gameName") or "").strip(), str(info.get("tagLine") or "").strip())
                                if not got[0]:
                                    raise ValueError("客户端没给名字")
                                names[puuid] = got
                            name, tag = names[puuid][0], names[puuid][1] or tag
                        except Exception as e:
                            logger.debug(f"查询玩家 {puuid} 失败: {e}")
                    # 开了匿名模式的人（v1.17.4）：游戏里别人看到的是他的英雄名，不是他的 ID，赌局里列他的 ID 大家对不上是谁。
                    # 所以同队的匿名队友不进 teammates、players 里名字留空——机器人对「同队、没名字、有英雄」的人
                    # 本来就按英雄列按钮（按钮上写英雄名「卡萨丁」），结算也按英雄认他。查到的真名另放在 real_name / real_tag，
                    # 机器人对黑名单用得上。对面的匿名玩家名字照旧带着（赌局里不列对面的人，黑名单预警要靠名字）
                    anon = bool(t.get("_anon")) and t.get("puuid") != my_puuid
                    if puuid or name:
                        player = {"lcu_puuid": puuid, "game_name": name, "tag_line": tag, "team": team_no,
                                  "is_me": t.get("puuid") == my_puuid, "champion_id": t.get("championId")}
                        if anon:
                            player.update(anonymous=True, real_name=name, real_tag=tag)
                            if mine:
                                player.update(game_name="", tag_line="")
                                anon_mates.append(self.champions.get(str(t.get("championId")), "") or "?")
                        players.append(player)
                    if mine and not anon and t.get("puuid") != my_puuid and name and name.lower() != my_name:
                        teammates.append({"game_name": name, "tag_line": tag})
            say("同队队友: " + (", ".join(f"{t['game_name']}#{t['tag_line']}" for t in teammates) or "（对局数据里没有队友信息）")
                + (f"；另有 {len(anon_mates)} 个队友开了匿名模式，赌局里按英雄显示（{'、'.join(anon_mates)}）" if anon_mates else ""))
            hidden = sum(1 for p in players if not p["game_name"] and not p.get("anonymous"))
            note = ""
            if sum(restored):
                where = (f"我方 {restored[mine_no - 1]} 人、对面 {restored[2 - mine_no]} 人" if mine_no
                         else f"两边 {restored[0]} 人、{restored[1]} 人")
                note = f"，客户端给的名单里少了 {sum(restored)} 人，已经从选人名单里找回来（{where}）"
            elif all(3 <= n <= TEAM_SIZE for n in raw_sizes) and sum(raw_sizes) < 2 * TEAM_SIZE:
                note = f"，比五对五少 {2 * TEAM_SIZE - sum(raw_sizes)} 人（客户端没给他的身份，选人名单里也找不回来，赌局里不会有他的按钮）"
            say(f"对局共 {len(players)} 人" + (f"，{hidden} 人查不到名字" if hidden else "") + note + "，已交给机器人对黑名单")
            try:
                platform = self.lcu.platform_id()
            except Exception:
                platform = ""
            payload = {
                "companion_version": VERSION,
                "game_id": game_id,
                "platform": str(platform or "").upper(),
                "game_name": self.summoner.get("gameName") or "",
                "tag_line": self.summoner.get("tagLine") or "",
                "game_mode": queue.get("gameMode") or "",
                "queue_id": queue.get("id") if isinstance(queue.get("id"), int) else None,
                "teammates": teammates,
                "players": players,
                "game_time": self.live_game_time(),       # 已进行秒数；机器人据此决定还开不开盘
                "phase_seen_start": bool(seen_start),
                "is_custom": bool(game_data.get("isCustomGame")) or str(queue.get("type") or "").upper() == "CUSTOM",
            }
            # 开局情报（v1.6.0）：查对面每个人最近的对局交给机器人。放到后台线程，不耽误开盘和主循环。
            # 读条时就开着插件的照常查；中途才打开的，游戏内时间还没到 SCOUT_MAX_GAME_TIME 也查（v1.6.1）。
            # 中途打开又读不到游戏时间的不查：没法确认是不是已经打了很久
            gt = payload["game_time"]
            # 读条结束时会再报一次（v1.17.6，见 watch_loading）：机器人看到这个，读条的时间就不算进下注的 2 分钟。
            # 已经在打的局不带。重发的时候游戏可能已经开始了、只是问不到时间，所以再看一眼游戏的日志——
            # 不然机器人会当成还在读条，多留出几分钟让人边看边押
            running = gt is not None and gt >= ARAM_LOADED_AT
            if gt is None and (self.start_retry or not seen_start):
                game_log = GameLog(self.lcu, game_id)
                running = bool(game_log.started())
                if running:
                    gt = payload["game_time"] = game_log.age()      # 日志里也看得出开始多久了
            if not running:
                payload["reports_live"] = True
            early = seen_start or (isinstance(gt, (int, float)) and gt <= SCOUT_MAX_GAME_TIME)
            # 斗魂竞技场不查：读条时模式名字偶尔是空的，所以再看队列编号，以及是不是两边各 5 人
            team_sizes = [sum(1 for p in players if p.get("team") == n) for n in (1, 2)]
            arena = (payload["game_mode"].upper() == "CHERRY" or payload["queue_id"] in ARENA_QUEUE_IDS
                     or team_sizes != [5, 5])
            payload["team_sizes"] = team_sizes
            # 名单的形状（只有人数，没有名字）：teams = 客户端给的两队各几项，restored = 从选人名单补回来几个，
            # pick_order = 选人名单的顺序和两队对不对得上（前五项 teamOne、后五项 teamTwo；None = 这局没法验）
            payload["roster"] = {"teams": raw_sizes, "nameless": nameless, "picks": len(picks),
                                 "picks_puuid": sum(1 for x in picks if x.get("puuid")), "per_team": per_team,
                                 "restored": restored, "pick_order": pick_order}
            if early and not payload["is_custom"] and not arena and self.scouted_game != game_id:
                self.scouted_game = game_id            # 开局通知没发出去会重发，开局情报只查一遍
                threading.Thread(target=self.scout_enemies, args=(game_id, payload, players), daemon=True).start()
            resp = self.bot.post_game_start(payload)
            for g in resp.get("blacklist_alerted") or []:
                logger.warning(f"⚠️ 这局里有黑名单玩家，已在 {g} 提醒")
            opened, ignored = resp.get("opened") or [], resp.get("ignored")
            again = ""
            if opened:
                logger.info(f"已通知机器人开局，赌局在 {', '.join(opened)} 开盘（队友 {len(teammates)} 人）")
            elif ignored == "not_in_voice":
                again = "你不在语音频道，先不开赌局"
            elif ignored == "custom" and payload["queue_id"] is None and not payload["is_custom"]:
                again = "客户端还没给出这局的队列，机器人先当成自定义房间了"       # 真正的自定义房间上面认得出来，不重发
            else:
                logger.info(f"已通知机器人开局（{ignored or '没有需要开盘的服务器'}）")
            if again:
                say(f"已通知机器人开局：{again}；{START_RETRY_SECONDS // 60} 分钟内会接着再试")
            # 只要机器人回了话就等着报「读条结束」：没开盘多半是队友的插件先开了，他的插件要是半路关了就靠这边报；
            # 已经在打的局也报（马上带着现在的秒数报一次）——上一次通知其实发到了、只是回应超时，或者插件是打到一半重开的，
            # 那一盘还在等这句话。机器人对没在等的盘什么都不改，多报无害
            self.watch_loading(game_id, payload["platform"], opened=bool(opened and payload.get("reports_live")))
            return not again
        except HttpError as e:
            if e.status == 404:
                logger.debug("机器人版本还不支持开局通知")
                return True
            logger.warning(f"通知机器人开局失败: {e}")
            return not (e.status >= 500 or e.status == 429)      # 机器人自己出错 / 让等一等：值得再发；别的（令牌被拒等）再发也一样
        except Exception as e:
            logger.warning(f"通知机器人开局失败: {e}")
            return False

    # --- 读条结束时告诉机器人（v1.17.6）---
    # 开局通知在读条界面就发了，机器人只能从那一刻数 2 分钟，有人读条特别慢的局，还没开打下注就截止了。
    # 海克斯助手里也有一段等读条结束的（AramAssistant._prepare_game），但它只在大乱斗、开着助手时才跑，赌局什么模式都有，
    # 所以这里单独等。那边「连续问不到就当作读条结束」是猜的，这里不报：机器人自己有最晚的截止时间
    def watch_loading(self, game_id: int, platform: str, opened: bool = False) -> None:
        """开始在后台等这一局读条结束。同一局已经在等、或者已经报过了，就什么都不做（客户端断开重连会再发一次开局通知）。
        opened：这次通知刚开出一盘「等读条结束」的。重发的通知有可能赶在「读条结束」报完以后才开出盘，那次报的它没赶上，要再报一次"""
        with self._live_lock:
            if opened:
                self.live_due = game_id             # 正在报的那条线报完会看这个（见 _report_live）
                if self.live_reported == game_id:
                    self.live_reported = None
            if self.loading_game == game_id or self.live_reported == game_id:
                return
            self.loading_game = game_id
        threading.Thread(target=self._watch_loading, args=(self.lcu, game_id, platform), daemon=True, name="game-live").start()

    def _watch_loading(self, lcu, game_id: int, platform: str) -> None:
        # lcu 用开始等的那时候的：客户端中途断开（有人设了「对局时关闭客户端」）不影响，问的是游戏自己的接口和日志
        released = False
        try:
            game_log, deadline = GameLog(lcu, game_id), time.time() + GAME_LIVE_WATCH_MAX
            while self.loading_game == game_id and time.time() < deadline:
                seconds = live_clock(lcu)
                # 接口有回应、但时间停在 0：自己加载完了，还在等别人，不算
                if (seconds is not None and seconds >= ARAM_LOADED_AT) or game_log.started():
                    if seconds is None:
                        seconds = game_log.age()    # 接口问不到：可能早就开打了（插件中途重开的），日志里看得出过了多久
                    released = self._report_live(lcu, game_id, platform, seconds)
                    return
                time.sleep(GAME_LIVE_POLL)
        except Exception as e:
            logger.debug(f"等读条结束时出错: {e}")
        finally:
            with self._live_lock:
                if not released and self.loading_game == game_id:
                    self.loading_game = None

    def _report_live(self, lcu, game_id: int, platform: str, seconds: float | None) -> bool:
        """告诉机器人读条结束了。seconds：游戏里过了几秒，None = 只从日志知道开始了（机器人当成刚开始）。
        返回 True = 报成了，loading_game 已经在这里放开"""
        seen_at, base = time.time(), seconds or 0.0
        waits, attempt = iter(GAME_LIVE_RETRY_WAITS), 0
        while True:
            if attempt:
                wait = next(waits, None)
                if wait is None:
                    break
                time.sleep(wait)
                if self.loading_game != game_id:
                    return False                        # 已经打完了 / 换了一局
                seconds = live_clock(lcu)               # 隔了一会儿，时间要重新问
                if seconds is None:
                    seconds = base + time.time() - seen_at     # 问不到：至少已经过了这么久，不能再说是刚开始
            attempt += 1
            with self._live_lock:
                if self.live_due == game_id:
                    self.live_due = None                # 从这里往后才开出来的盘，这一次报的它可能赶不上
            try:
                resp = self.bot.post_game_live({"game_id": game_id, "platform": platform,
                                                "game_time": None if seconds is None else round(seconds, 1)})
            except HttpError as e:
                if e.status < 500 and e.status != 429:
                    logger.debug(f"告诉机器人读条结束: {e}")      # 404 = 机器人还没更新；别的再报也一样
                    return False
                logger.debug(f"告诉机器人读条结束失败（第 {attempt} 次）: {e}")
            except Exception as e:
                logger.debug(f"告诉机器人读条结束失败（第 {attempt} 次）: {e}")
            else:
                updated = [str(g) for g in resp.get("updated") or []]
                if updated:
                    logger.info(f"读条结束，已告诉机器人（{', '.join(updated)} 的赌局从现在起算截止时间）")
                else:
                    logger.debug("读条结束，已告诉机器人（没有要改的赌局）")
                with self._live_lock:
                    if self.live_due != game_id:
                        self.live_reported = game_id
                        if self.loading_game == game_id:
                            self.loading_game = None
                        return True
                logger.debug("报的时候又开出一盘，再报一次")
        logger.info("读条结束，但没能告诉机器人，这局下注按机器人预留的时间截止")
        return False

    def send_scout(self, game_id: int, payload: dict) -> dict | None:
        """把查好的开局情报发给机器人。机器人那一下没响应（在重启）就隔一会儿再发，战绩不用重查；
        这局打完了、或者游戏里已经过了 SCOUT_MAX_GAME_TIME 秒就算了，返回 None"""
        first, sent_at = payload.get("game_time"), time.time()
        for attempt in range(len(SCOUT_RETRY_WAITS) + 1):
            if attempt:
                time.sleep(SCOUT_RETRY_WAITS[attempt - 1])
                if self.current_game_id != game_id:
                    return None
                seconds = self.live_game_time()
                if seconds is None and first:
                    seconds = first + time.time() - sent_at       # 问不到：至少又过了这么久
                if seconds is not None and seconds > SCOUT_MAX_GAME_TIME:
                    logger.info("开局情报：没发出去，游戏已经开打一阵了，这局不发了")
                    return None
                payload["game_time"] = seconds
            try:
                return self.bot.post_scout(payload)
            except Exception as e:
                last = attempt == len(SCOUT_RETRY_WAITS)
                if last or (isinstance(e, HttpError) and e.status < 500 and e.status != 429):
                    raise                                         # 404 和别的 4xx：再发也一样
                logger.debug(f"开局情报发送失败（第 {attempt + 1} 次），过一会儿再发: {e}")

    def scout_enemies(self, game_id: int, start_payload: dict, players: list[dict]) -> None:
        """开局情报：对面每个人最近 20 局（直连查不了、让客户端代查时是 10 局）的原始数据交给机器人，谁是大哥、谁开黑由机器人算（改算法不用发新版插件）。
        只读客户端接口，不碰 Riot API；任何失败只记日志"""
        try:
            my_team = next((p["team"] for p in players if p.get("is_me")), None)
            enemies = [p for p in players if my_team and p.get("team") != my_team and p.get("lcu_puuid")][:5]
            if not enemies:
                logger.debug("开局情报：找不到对面的玩家，跳过")
                return
            lcu = self.lcu

            def fetch(p: dict) -> dict:
                rows = []
                try:
                    for g in lcu.match_history(p["lcu_puuid"]):
                        if not isinstance(g, dict) or g.get("gameId") == game_id:
                            continue
                        parts = g.get("participants") or []
                        idents = g.get("participantIdentities") or []
                        # 别人的战绩列表里通常只有他自己一个人；保险起见按 puuid 找
                        pid = next((i.get("participantId") for i in idents
                                    if ((i.get("player") or {}).get("puuid")) == p["lcu_puuid"]), None)
                        part = next((x for x in parts if x.get("participantId") == pid), parts[0] if parts else None)
                        if not part:
                            continue
                        st = part.get("stats") or {}
                        rows.append({
                            "game_id": g.get("gameId"), "queue_id": g.get("queueId"),
                            "team_id": part.get("teamId"),
                            # 列表里如果带了全场 10 个人，直接算出他那一队的总伤害；只有他自己时先空着，后面查详情补
                            "team_damage": _team_damage(parts, part.get("teamId")) if len(parts) >= 6 else None,
                            "champion": self.champions.get(str(part.get("championId")), ""),
                            "win": bool(st.get("win")), "kills": int(st.get("kills") or 0),
                            "deaths": int(st.get("deaths") or 0), "assists": int(st.get("assists") or 0),
                            "damage": int(st.get("totalDamageDealtToChampions") or 0),
                            "duration": int(g.get("gameDuration") or 0),
                        })
                except Exception as e:
                    logger.debug(f"开局情报：查 {p.get('game_name') or p['lcu_puuid'][:8]} 的战绩失败: {e}")
                return {"lcu_puuid": p["lcu_puuid"], "game_name": p.get("game_name") or "", "tag_line": p.get("tag_line") or "",
                        "champion": self.champions.get(str(p.get("champion_id")), ""), "games": rows}

            from concurrent.futures import ThreadPoolExecutor, wait
            started = time.time()
            with ThreadPoolExecutor(max_workers=5) as pool:
                scouted = list(pool.map(fetch, enemies))
            # 伤害占比要知道那一局全队打了多少：列表里没有的，按局查详情补上。每人只补最近 SCOUT_DETAIL_GAMES 局，
            # 开黑的人共同的对局只查一次；总共最多等 SCOUT_DETAIL_SECONDS 秒，查不完的局机器人退回用每分钟伤害
            need = {}
            for e in scouted:
                for row in [r for r in e["games"] if r["team_damage"] is None][:SCOUT_DETAIL_GAMES]:
                    need.setdefault(row["game_id"], []).append(row)
            if need:
                def detail(gid):
                    try:
                        parts = (lcu.game_details(gid) or {}).get("participants") or []
                        for row in need[gid]:
                            row["team_damage"] = _team_damage(parts, row["team_id"])
                    except Exception as e:
                        logger.debug(f"开局情报：查对局 {gid} 详情失败: {e}")
                pool = ThreadPoolExecutor(max_workers=8)
                futures = [pool.submit(detail, gid) for gid in need]
                done, _ = wait(futures, timeout=SCOUT_DETAIL_SECONDS)
                pool.shutdown(wait=False, cancel_futures=True)
                filled = sum(1 for rows in need.values() for r in rows if r["team_damage"])
                logger.info(f"开局情报：补了 {len(done)}/{len(need)} 局详情，{filled} 条有全队伤害")
            got = sum(1 for e in scouted if e["games"])
            logger.info(f"开局情报：查到对面 {got}/{len(scouted)} 人的近期战绩（{time.time() - started:.1f} 秒）")
            if not got:
                return
            payload = {k: start_payload.get(k) for k in ("companion_version", "game_id", "platform", "game_name",
                                                         "tag_line", "game_mode", "queue_id", "game_time", "team_sizes")}
            payload["enemies"] = scouted
            resp = self.send_scout(game_id, payload)
            if resp is None:
                return
            if resp.get("ignored"):
                logger.info(f"开局情报：机器人没有播（{resp['ignored']}）")
            else:
                logger.info("开局情报已交给机器人")
        except HttpError as e:
            if e.status == 404:
                logger.debug("机器人版本还不支持开局情报")
            else:
                logger.warning(f"开局情报发送失败: {e}")
        except Exception as e:
            logger.warning(f"开局情报出错: {e}")

    def reauthorize(self) -> bool:
        """运行中令牌失效（比如在 Discord 重新生成了令牌）：当场让用户粘贴新令牌，不用重启"""
        if not self._reauth_lock.acquire(blocking=False):
            return False          # 另一条线正在问（主循环和后台连机器人的那条都可能来问）
        try:
            now = time.time()
            new_token = take_typed()      # 上次问的时候没理、等够了以后才粘贴的：现在拿来用
            if not new_token:
                if now - self.last_reauth_prompt < 300:
                    return False          # 5 分钟内问过了，别反复弹
                self.last_reauth_prompt = now
                logger.error("机器人拒绝了当前令牌（401）。可能是在 Discord 重新生成过令牌。")
                new_token = prompt_with_timeout("请粘贴新的令牌（在 Discord 输入 /插件令牌 查看；直接回车或 60 秒不理会就先跳过）: ", 60)
                if not new_token:
                    logger.warning("没有输入新令牌，接下来的上报会先排队，5 分钟后再问一次（这期间粘贴进来的也算数）。")
                    return False
            self.use_token(new_token)
            return True
        finally:
            self._reauth_lock.release()

    def use_token(self, new_token: str) -> None:
        """换成新令牌：存起来，之后的请求都用它，再看看现在登录的号是不是它的"""
        self.config["token"] = new_token
        self.save()
        self.bot.headers = {"Authorization": f"Bearer {new_token}"}
        logger.info("令牌已更新。")
        self.next_retry_check = 0.0                 # 因为令牌不对排着的战绩：马上补报
        self.recheck_binding()

    def try_token(self, new_token: str) -> tuple[bool, str]:
        """窗口上「换令牌」：先拿新令牌问一次机器人，认了才换上。返回 (换没换, 跟玩家说的话)。要等机器人，别在窗口那条线上调"""
        new_token = str(new_token or "").strip()
        if not new_token:
            return False, "还没有粘贴令牌"
        if not re.fullmatch(r"[\x21-\x7e]+", new_token):
            return False, "这不像是令牌：里面有空格或者中文。只复制令牌那一串"
        if new_token == self.config.get("token"):
            return False, "这就是现在用着的令牌。要用你自己的 Discord 账号重新拿"
        try:
            BotAPI(self.bot.server, new_token).ping()
        except HttpError as e:
            if e.status == 401:
                return False, "机器人不认这个令牌，看看是不是没复制全"
            logger.debug(f"换令牌：机器人回 {e}")
            return False, "机器人现在答不了，令牌先没换，过一会儿再试"
        except Exception as e:
            logger.debug(f"换令牌：没连上机器人（{_why(e)}）")
            return False, "没连上机器人，令牌先没换，过一会儿再试"
        self.use_token(new_token)
        return True, "令牌换好了"

    def save(self) -> bool:
        """存配置；存不上（磁盘满、文件被占着）只记一行，不往外抛：内存里的还是对的，下次存的时候一起写进去。
        以前存不上会一路抛到主循环，轻则被当成「与客户端断开连接」，重则主循环整个停掉、窗口跟着关"""
        try:
            save_config(self.config)
            return True
        except Exception as e:
            logger.warning(f"配置没存上（{e}），这次先只记在内存里")
            return False

    # --- 战绩 ---
    def already_sent(self, game_id: int) -> bool:
        return game_id in self.config["sent_game_ids"]

    def mark_sent(self, game_id: int, puuid: str | None = None) -> None:
        puuid = puuid or self.summoner.get("puuid", "")     # 补报时可能已经换了账号登录，要记到打这局的那个账号名下
        # last_game_ids 是「战绩列表看到哪一局了」，平时由 check_new_game 往前推。这里不往前推：以前报完一局就把它推到这局，
        # 比它早、关着插件时打完的局就再也不报了。只在比记着的还小时跟着改（换了大区，编号从头算）
        last = self.config["last_game_ids"].get(puuid)
        if not isinstance(last, int) or game_id < last:
            self.config["last_game_ids"][puuid] = game_id
        sent = self.config["sent_game_ids"]
        if game_id not in sent:
            sent.append(game_id)
        del sent[:-100]
        self.save()

    def collect_eog(self) -> None:
        """结算阶段抓一次赛后统计（含治疗/护盾队友），按 gameId 缓存。出错只记日志，不让主循环崩"""
        try:
            self._collect_eog()
        except Exception as e:
            logger.debug(f"读取赛后统计失败: {e}")

    def _collect_eog(self) -> None:
        assert self.lcu is not None
        try:
            eog = self.lcu.eog_stats()
        except Exception as e:
            logger.debug(f"读取赛后统计失败: {e}")
            return
        if not eog:
            return
        game_id, stats = extract_eog_stats(eog)
        if game_id and stats and game_id not in self.eog_cache:
            self.eog_cache[game_id] = stats
            logger.info(f"已获取比赛 {game_id} 的赛后统计（{len(stats)} 人）")
            # 只保留最近几场
            for old in list(self.eog_cache)[:-5]:
                self.eog_cache.pop(old, None)

    def check_new_game(self) -> None:
        """两条路径找新比赛：
        1) 打完的对局 gameId（来自 gameflow session）直接查 /games/{gameId}，最快最可靠
        2) 战绩列表最近几场（覆盖插件启动前就已经结束的比赛）"""
        assert self.lcu is not None
        # 路径 1
        for game_id in list(self.pending_game_ids):
            if self.already_sent(game_id):
                self.pending_game_ids.remove(game_id)
                continue
            if game_id not in self.eog_cache:
                self.collect_eog()
                if game_id not in self.eog_cache and time.time() < self.eog_wait_until:
                    logger.debug(f"等待比赛 {game_id} 的赛后统计...")
                    continue
            try:
                game = self.lcu.game_details(game_id)
            except HttpError as e:
                logger.debug(f"比赛 {game_id} 详情尚未生成 ({e.status})")
                game = {}
            if game.get("participantIdentities"):
                self.pending_game_ids.remove(game_id)
                self.send_game(game, game.get("platformId") or "")
            elif time.time() > self.post_game_deadline:
                logger.warning(f"等待比赛 {game_id} 的战绩超时，放弃（下次启动时如果仍是最新一场会补发）。")
                self.pending_game_ids.remove(game_id)

        # 路径 2
        try:
            games, platform = self.lcu.recent_matches()
        except HttpError as e:
            logger.debug(f"战绩列表暂不可用 ({e.status})")
            return
        except Exception as e:
            if not _timed_out(e):
                raise
            logger.debug("战绩列表这次没等到（客户端忙），下次再问")     # 只是慢，不是客户端关了：别当成断开
            return
        games = [g for g in games or [] if isinstance(g, dict) and isinstance(g.get("gameId"), int)]
        if not games:
            return
        self._check_history(games, str(platform or ""))

    def _check_history(self, games: list, platform: str) -> None:
        """战绩列表（最新的在前）里有没有还没报的：最新的一局，加上关着插件时打完的最多 BACKLOG_GAMES 局，从旧到新报。
        以前只看最新一局：快输时关掉插件、再开着插件打下一局，前面那局就永远不报了"""
        puuid = self.summoner.get("puuid", "")
        seen = self.config["last_game_ids"]
        last_id, newest = seen.get(puuid), games[0]

        def full_id(g: dict) -> str:
            return f"{(g.get('platformId') or platform or '').upper()}_{g['gameId']}"

        if self.send_latest_once:
            self.send_latest_once = False
            self._send_from_list(newest, full_id(newest), puuid)
            return
        if last_id is None:
            # 第一次运行：以当前最新一场为基线，不重复上报旧比赛
            seen[puuid] = newest["gameId"]
            self.save()
            logger.info(f"以比赛 {full_id(newest)} 为基线，之后的新比赛会自动上报。")
            return
        # 「和上次不一样」不等于「比上次新」。斗魂竞技场这类模式不进战绩列表（或列表还没刷新），
        # 打完一局竞技场后，列表里的最新一场还是很久以前的那场，以前会被当成新比赛报上去。
        # 同一个大区里 gameId 是递增的：不比上次的大，就一定不是新比赛
        fresh = [g for g in games if not isinstance(last_id, int) or g["gameId"] > last_id]
        if not fresh:
            if newest["gameId"] != last_id:
                logger.debug(f"战绩列表最新一场 {newest['gameId']} 比已经看过的 {last_id} 还旧，跳过")
            return

        def busy(gid: int) -> bool:                 # 别的地方正管着：正在打、等战绩生成、排着补报
            return gid == self.current_game_id or gid in self.pending_game_ids or gid in self.retry_uploads

        todo, stale = [], None
        for g in fresh:
            gid, created = g["gameId"], g.get("gameCreation")
            if self.already_sent(gid) or busy(gid) or (puuid, gid) in self.not_mine:
                continue
            # 隔了很久才开插件：那场比赛早就过去了，别再进语音念一遍
            if isinstance(created, (int, float)) and created > 0 and time.time() - created / 1000 > STALE_HISTORY_SECONDS:
                stale = stale or g
                continue
            todo.append(g)
        if stale is newest:
            logger.info(f"比赛 {full_id(newest)} 是 {int((time.time() - newest['gameCreation'] / 1000) // 3600)} 小时前的，"
                        f"不再补报，以它为新基线。")
        todo.sort(key=lambda g: g["gameId"])
        todo = todo[-(BACKLOG_GAMES + (1 if newest in todo else 0)):]
        if len(todo) > 1 or (todo and todo[0] is not newest):
            logger.info(f"有 {sum(1 for g in todo if g is not newest)} 局是关着插件时打完的，一起补报")
        # 看到哪儿了，先推到要报的第一局前面（更早的不管了），报完再往后推：中途出错也只会重看没报的
        self._history_seen(puuid, min([g["gameId"] for g in todo] + [g["gameId"] for g in fresh if busy(g["gameId"])]
                                      + [max(g["gameId"] for g in fresh) + 1]) - 1)
        for g in todo:
            self._send_from_list(g, full_id(g), puuid)
        left = [g["gameId"] for g in fresh if busy(g["gameId"])]
        left += [g["gameId"] for g in todo if not self.already_sent(g["gameId"]) and (puuid, g["gameId"]) not in self.not_mine]
        self._history_seen(puuid, min(left + [max(g["gameId"] for g in fresh) + 1]) - 1)

    def _history_seen(self, puuid: str, game_id: int) -> None:
        """这个号的战绩列表看到 game_id 为止了。只往前推"""
        last = self.config["last_game_ids"].get(puuid)
        if not isinstance(last, int) or game_id > last:
            self.config["last_game_ids"][puuid] = game_id
            self.save()

    def _send_from_list(self, summary: dict, full_id: str, puuid: str) -> None:
        game_id = summary["gameId"]
        logger.info(f"发现新比赛 {full_id}（{summary.get('gameMode')} / queue {summary.get('queueId')}），获取详情...")
        if game_id not in self.eog_cache:
            self.collect_eog()   # 插件启动前刚打完的那局，结算数据可能还在
        try:
            game = self.lcu.game_details(game_id)
        except HttpError as e:
            logger.debug(f"比赛 {game_id} 详情暂时查不到 ({e.status})")
            return
        if not game.get("participantIdentities"):
            logger.warning("比赛详情尚不完整，稍后重试。")
            return
        self.send_game(game, full_id.rsplit("_", 1)[0], puuid)

    def send_game(self, game: dict, platform: str, puuid: str = "") -> None:
        """puuid：打这局的是哪个号；没给就用开局时记下的那个（打完马上换号登录的话，现在登录的不是他）"""
        game_id = game["gameId"]
        platform = (platform or game.get("platformId") or "").upper()
        match_id = f"{platform}_{game_id}"
        eog_stats = self.eog_cache.get(game_id) or {}
        logger.info(f"上报比赛 {match_id}（{game.get('gameMode')} / queue {game.get('queueId')}，"
                    f"赛后统计{'已附带' if eog_stats else '缺失'}）...")
        payload = {
            "protocol": PROTOCOL_VERSION,
            "companion_version": VERSION,
            "puuid": puuid or self.game_owner.get(game_id) or self.summoner.get("puuid", ""),
            "platformId": platform,
            "game": game,
            "champions": self.champions,
            "eog_stats": eog_stats,
        }
        if self.args.dump_dir:
            dump = Path(self.args.dump_dir) / f"{match_id}.json"
            dump.parent.mkdir(parents=True, exist_ok=True)
            dump.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            logger.info(f"已保存比赛数据到 {dump}")
        if time.time() < self.bot_down_until:
            outcome = "down"                        # 刚刚才等过它一次：直接排队，别每局都再等 60 秒
        else:
            outcome = self.upload(payload, match_id)
            if outcome == "unauthorized" and self.reauthorize():
                outcome = self.upload(payload, match_id)
        if outcome == "partial":
            # 绑在好几个服务器的人：收下的那边已经在播了，别的服务器等他进语音。照样排着，但不算「没报完」（见 update_due）
            self.partial_ids.add(game_id)
            self.retry_uploads[game_id] = (payload, match_id, time.time() + RETRY_WINDOW_SECONDS)
            logger.info(f"比赛 {match_id} 已经报上去了；你还绑在别的服务器，{RETRY_WINDOW_SECONDS // 60} 分钟内进那边的语音会自动补播。")
        elif outcome == "retry":
            # 还没进语音频道: 30 分钟内每分钟重试一次，进了语音就会补播
            self.retry_uploads[game_id] = (payload, match_id, time.time() + RETRY_WINDOW_SECONDS)
            logger.info(f"比赛 {match_id} 暂未播报（不在语音频道），{RETRY_WINDOW_SECONDS // 60} 分钟内进语音频道会自动补报。")
        elif outcome == "unauthorized":
            # 令牌被拒、还没拿到新的（或者新的也被拒）：以前这里说成「不在语音频道」，照着查不出问题；
            # 换了令牌还被拒的那种以前甚至直接记成「已上报」，这局就再也不报了
            self.retry_uploads[game_id] = (payload, match_id, time.time() + FAIL_RETRY_WINDOW_SECONDS)
            logger.warning(f"比赛 {match_id} 没报上去：机器人不认现在的令牌。在黑框里粘贴新令牌（Discord 输入 /插件令牌 查看）后，"
                           f"{FAIL_RETRY_WINDOW_SECONDS // 3600} 小时内会自动补报。")
        elif outcome == "busy":
            # 机器人暂时判断不了（刚重启、数据库或 Riot 接口不通）：原因 upload 里已经说了
            self.retry_uploads[game_id] = (payload, match_id, time.time() + FAIL_RETRY_WINDOW_SECONDS)
            logger.info(f"比赛 {match_id} 先排着，{FAIL_RETRY_WINDOW_SECONDS // 3600} 小时内机器人缓过来会自动补报。")
        elif outcome == "not_mine":
            # 不记成已上报：打这局的号下次登录时，战绩列表那条路会再报
            self.not_mine.add((payload["puuid"], game_id))
        elif outcome in (False, "down"):
            # 机器人没响应（重启 / 网络）：不在这里睡着等，进补报队列，2 小时内每分钟试一次
            self.retry_uploads[game_id] = (payload, match_id, time.time() + FAIL_RETRY_WINDOW_SECONDS)
            logger.warning(f"比赛 {match_id} 暂时发不出去，{FAIL_RETRY_WINDOW_SECONDS // 3600} 小时内会自动重试。")
        else:
            self.mark_sent(game_id, payload.get("puuid"))

    def process_retries(self) -> None:
        if not self.retry_uploads or time.time() < self.next_retry_check:
            return
        try:
            self._process_retries()
        finally:
            self.next_retry_check = time.time() + RETRY_INTERVAL_SECONDS      # 从这一轮结束算起：机器人慢的时候不会一轮接一轮

    def _process_retries(self) -> None:
        for game_id, (payload, match_id, deadline) in list(self.retry_uploads.items()):
            if time.time() > deadline:
                if game_id not in self.partial_ids:
                    logger.info(f"比赛 {match_id} 超过补报时限，放弃。")
                self._retry_done(game_id)
                self.mark_sent(game_id, payload.get("puuid"))     # 记在打这局的那个号名下（现在登录的可能已经是另一个号）
        for game_id, (payload, match_id, deadline) in list(self.retry_uploads.items()):
            outcome = self.upload(payload, match_id, quiet=True)
            if outcome == "unauthorized":
                if not self.reauthorize():
                    continue          # 没给新令牌：留在补报队列里下次再试
                outcome = self.upload(payload, match_id, quiet=True)
            if outcome == "partial":
                self.partial_ids.add(game_id)
            if outcome == "down":
                # 机器人连不上 / 不回应：后面的也一样，这一轮不试了（主循环还要看有没有开新的一局）。
                # 这局挪到最后，免得每一轮都卡在它上面
                self.retry_uploads[game_id] = self.retry_uploads.pop(game_id)
                return
            if outcome in ("retry", "partial", "busy", "unauthorized", False):
                continue          # 还不在语音 / 机器人还判断不了 / 新令牌也被拒 / 机器人出错：留在队列里下次再试，到期再放弃
            self._retry_done(game_id)
            if outcome == "not_mine":
                self.not_mine.add((payload.get("puuid"), game_id))
            else:
                self.mark_sent(game_id, payload.get("puuid"))

    def _retry_done(self, game_id: int) -> None:
        self.retry_uploads.pop(game_id, None)
        self.partial_ids.discard(game_id)

    def upload(self, payload: dict, match_id: str, quiet: bool = False):
        """返回 True=已完成, "retry"=机器人因不在语音频道跳过, "partial"=有的服务器收下了、别的还没进语音,
        "busy"=机器人暂时判断不了（503）, "unauthorized"=令牌被拒, "not_mine"=这个号不在这局里,
        "down"=机器人连不上或者一直不回应, False=机器人出错。
        quiet：补报。只试一次、等得也短——这里等着的时候主循环看不到新开的一局"""
        tries = 1 if quiet else 2
        for attempt in range(1, tries + 1):
            down = False
            try:
                resp = self.bot.post_match(payload, timeout=RETRY_POST_TIMEOUT) if quiet else self.bot.post_match(payload)
            except HttpError as e:
                self.bot_down_until = 0.0
                if e.status == 401:
                    return "unauthorized"
                if e.status == 422:
                    logger.warning(f"机器人：这个账号没有绑定，忽略比赛 {match_id}。")
                    return True
                if e.status == 400:
                    logger.error(f"机器人拒绝了数据: {e.body[:300]}")
                    return True
                if e.status == 503:
                    # 机器人刚重启、数据库或 Riot 接口暂时不通：不是终态，进补报队列过会儿再发
                    (logger.debug if quiet else logger.info)(f"机器人暂时判断不了这局（{e.body[:80]}），稍后自动重试。")
                    return "busy"
                logger.warning(f"上报失败（第 {attempt} 次）: {e}")
            except Exception as e:
                down = True
                logger.warning(f"上报失败（第 {attempt} 次）: {e}")
                if _timed_out(e):
                    break         # 已经等满一次了，不再等第二次：交给补报队列
            else:
                self.bot_down_until = 0.0
                if self.account_issue and resp.get("guilds"):
                    self.recheck_binding()        # 收下了 = 这个号绑着：红字该收起来了
                return self.report(resp, match_id, quiet)
            if attempt < tries:
                time.sleep(2)     # 只快速重试一次；再不行就交给补报队列，别在这里睡几十秒不看对局
        if down:
            self.bot_down_until = time.time() + RETRY_INTERVAL_SECONDS
            return "down"
        return False

    @staticmethod
    def report(resp: dict, match_id: str, quiet: bool = False):
        status = resp.get("status")
        mode = resp.get("game_mode")
        queue = resp.get("queue_id")
        if status == "ignored_mode":
            logger.info(f"机器人忽略了 {match_id}（模式 {mode}/{queue} 不在播报范围内）")
            return True
        if status == "puuid_not_in_match":
            logger.warning(f"机器人：上报的账号不在比赛 {match_id} 里，先跳过；打这局的号下次登录时会再报。")
            return "not_mine"
        guilds = resp.get("guilds") or []
        if not guilds:
            logger.info(f"机器人已接收 {match_id}，但没有需要播报的服务器。")
            return True
        statuses = []
        for g in guilds:
            st = g.get("status")
            statuses.append(st)
            text = {
                "accepted": "✅ 机器人已接收，正在播报",
                "broadcast": "✅ 已播报",
                "already_processed": "已处理过（可能 API 已播报）",
                "not_in_voice": "你不在语音频道，未播报",
                "analyze_failed": "分析失败",
                "error": f"出错: {g.get('error')}",
            }.get(st, str(st))
            if not quiet or st != "not_in_voice":
                logger.info(f"[{g.get('guild_name')}] {match_id} ({mode}/{queue}): {text}")
        if any(s in ("accepted", "broadcast") for s in statuses):
            count_broadcast()
        if statuses and any(s == "not_in_voice" for s in statuses):
            # 有一个服务器还没进语音就继续补报；已经播过的服务器会回 already_processed，无害
            return "partial" if any(s in ("accepted", "broadcast", "already_processed") for s in statuses) else "retry"
        return True

    # --- 让位：退出前把没报完的战绩交给接班的自己——拿到管理员权限时另开的那个（见 ensure_elevated），或者更新后重启的新版本 ---
    def hand_over(self) -> None:
        """更新后的新版本已经开出来了，这个进程马上退出：没报完的存下来给它。它刚启动的 HANDOVER_WATCH_SECONDS 秒里一直会来看"""
        try:
            self.save_handover()
        except Exception as e:
            logger.debug(f"退出前存战绩出错: {e}")

    def save_handover(self) -> int:
        """把只在内存里、退出就丢的东西存下来：配置、补报队列、还在等战绩的对局（连同已经拿到的赛后统计）。
        申请权限时是在另一条线上调用的，主循环可能正在改这些表，所以每样都先抄一份再用。返回存了几局"""
        try:
            save_config(self.config)                # 窗口上的开关是「先改内存、后台再存」
        except Exception:
            pass
        retries = {str(g): [payload, match_id, deadline]
                   for g, (payload, match_id, deadline) in list(dict(self.retry_uploads).items())}
        pending = [g for g in list(self.pending_game_ids) if str(g) not in retries]
        if not retries and not pending:
            return 0
        eog_cache = dict(self.eog_cache)
        owner = dict(self.game_owner)
        data = {"saved_at": time.time(), "version": VERSION, "retries": retries,
                "partial": [g for g in list(self.partial_ids) if str(g) in retries],
                "pending": [[g, owner.get(g, "")] for g in pending],      # v1.17.6 及以前只有编号，没有是哪个号打的
                "eog_cache": {str(g): eog_cache[g] for g in pending if g in eog_cache},
                "post_game_deadline": self.post_game_deadline, "eog_wait_until": self.eog_wait_until}
        tmp = HANDOVER_PATH.with_suffix(".json.tmp")  # 管理员身份的那个用的是同一个文件夹（提权时带过去的，见 carry_args）
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, HANDOVER_PATH)
        logger.info(f"还有 {len(retries) + len(pending)} 局战绩没报完，已经存下来，由重新打开的插件接着报")
        return len(retries) + len(pending)

    def take_handover(self) -> int:
        """接手另一个自己留下来的战绩（它让位退出前存的）。返回接手了几局"""
        try:
            if not HANDOVER_PATH.exists():
                return 0
            with open(HANDOVER_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            HANDOVER_PATH.unlink()
        except Exception as e:
            logger.debug(f"读 {HANDOVER_PATH} 出错: {e}")
            try:
                HANDOVER_PATH.unlink()
            except OSError:
                pass
            return 0
        if not isinstance(data, dict):
            return 0
        taken, now = 0, time.time()
        for g, item in (data.get("retries") or {}).items():
            try:
                game_id, (payload, match_id, deadline) = int(g), item
                deadline = float(deadline)
            except (TypeError, ValueError):
                continue
            if deadline > now and not self.already_sent(game_id) and game_id not in self.retry_uploads:
                self.retry_uploads[game_id] = (payload, match_id, deadline)
                if game_id in (data.get("partial") or []):
                    self.partial_ids.add(game_id)
                self.next_retry_check = 0.0
                taken += 1
        if now - float(data.get("saved_at") or 0) <= POST_GAME_WINDOW_SECONDS:    # 太久以前留下的：等战绩的那几局早过了时限
            for item in data.get("pending") or []:
                g, puuid = item if isinstance(item, list) and len(item) == 2 else (item, "")
                if puuid and isinstance(g, int):
                    self.game_owner.setdefault(g, str(puuid))
                if not isinstance(g, int) or self.already_sent(g) or g in self.pending_game_ids or g in self.retry_uploads:
                    continue
                self.pending_game_ids.append(g)
                taken += 1
                stats = (data.get("eog_cache") or {}).get(str(g))
                if stats and g not in self.eog_cache:
                    self.eog_cache[g] = stats
            if data.get("pending"):
                self.post_game_deadline = max(self.post_game_deadline, float(data.get("post_game_deadline") or 0))
                self.eog_wait_until = max(self.eog_wait_until, float(data.get("eog_wait_until") or 0))
                self.next_history_check = 0.0
        if taken:
            logger.info(f"接手了 {taken} 局没报完的战绩（上一个插件退出前留下的），接着报")
        return taken

    def update_due(self, now: float, phase: str) -> bool:
        """现在该不该去看有没有新版本。两个时机：刚打完一局（战绩报完以后），或者闲着满了 UPDATE_CHECK_SECONDS。
        忙的时候不看——更新要重启插件：选人时侧栏会没掉，对局中标注会没掉；战绩还没报完的话重启会把它丢了。
        排队时可以更新，但开着「自动接受对局」的人不行（重启那几秒正好排到就接不上了）"""
        # 只差别的服务器没进语音的（partial_ids）不算没报完：绑在好几个服务器的人连着打，这种局一直有，以前一晚上都不更新
        if phase in UPDATE_BUSY_PHASES or self.pending_game_ids or any(g not in self.partial_ids for g in self.retry_uploads):
            return False
        if elevation_pending():
            return False                # 管理员权限的确认框还挂着：先不看，也不把这次机会用掉，等它有了结果马上看
        if phase == "Matchmaking" and getattr(getattr(self, "accepter", None), "enabled", False):
            return False
        return self.update_after_game or now >= self.next_update_check

    # --- 主循环 ---
    def run(self) -> None:
        """主循环。里面哪一步出了没想到的错都不能让它停：以前有一处没兜住（开头的补报），一出错这条线就结束了，
        窗口发现主循环没了跟着把自己关掉，进程正常退出、什么提示都没有，玩家只看到插件自己消失。
        现在出错记进日志（同一种错只完整记一次）、歇几秒接着跑。只有换了新版本才真的返回"""
        while True:
            try:
                self._run()
                return
            except Exception as e:
                what = f"{type(e).__name__}: {e}"
                if what != self.loop_error:
                    self.loop_error = what
                    logger.error(f"主循环出了意外，{LOOP_RESTART_SECONDS} 秒后接着跑（战绩上报不受影响；一直这样的话把 companion.log 发给作者）: {what}",
                                 exc_info=True)
                else:
                    logger.debug(f"主循环又出了同样的意外: {what}")
                time.sleep(LOOP_RESTART_SECONDS)

    def _run(self) -> None:
        interval = max(15, int(self.args.interval))
        while True:
            now = time.time()
            if now < self.handover_until:
                try:
                    self.take_handover()
                except Exception as e:
                    logger.debug(f"接手战绩出错: {e}")
            try:
                self.process_retries()      # 补报不依赖客户端：打完就关客户端的人，进语音后照样能补播
            except Exception as e:
                logger.warning(f"补报这一轮出错，下一轮再试: {e}")
            if self.lcu is None:
                if not self.connect_lcu():
                    # 客户端没开的时候也照样看有没有新版本：以前这时候检查被整个跳过了，插件一直开着、游戏关着的人
                    # 要等到下次开游戏才更新——而那时候往往马上就排队、选人，又没空更新了
                    if self.update_due(now, ""):
                        self.next_update_check, self.update_after_game = now + UPDATE_CHECK_SECONDS, False
                        if check_for_update(not self.args.no_update, self.bot):
                            self.hand_over()
                            return
                    time.sleep(10)
                    continue
            try:
                phase = self.lcu.gameflow_phase()
                self.phase_errors = 0
            except Exception as e:
                # 客户端只是答得慢（读条、刚进游戏时常见）不算断开：连着三次都超时才算。
                # 以前一次超时就断开重连，重连后要重新走一遍开局通知，海克斯助手这期间也跟着停摆
                self.phase_errors += 1
                if "timed out" in str(e).lower() and self.phase_errors < 3:
                    logger.debug(f"客户端答得慢（第 {self.phase_errors} 次超时），先不当成断开")
                    time.sleep(2)
                    continue
                self.phase_errors = 0
                self.disconnect_lcu(f"{e}")
                time.sleep(5)
                continue

            if self.account_issue and now >= self.next_binding_check:
                self.recheck_binding()          # 红字挂着：看看是不是已经去 Discord 绑好了

            if phase in IN_GAME_PHASES:
                self.lcu.hold_own_list()        # 对局中也不让客户端查自己的战绩列表：它记 5 分钟，快打完时查的那份会盖住新的一局
            if phase in IN_GAME_PHASES and self.current_game_id is None:
                try:
                    self.current_game_id = self.lcu.current_game_id()
                    if self.current_game_id:
                        logger.info(f"对局进行中: gameId {self.current_game_id}")
                        if self.summoner.get("puuid"):
                            self.game_owner[self.current_game_id] = self.summoner["puuid"]
                            for old in list(self.game_owner)[:-30]:
                                self.game_owner.pop(old, None)
                        # last_phase 是 None（插件刚起来）或本来就在对局里 = 中途接上的，不是亲眼看到开局
                        seen_start = self.last_phase is not None and self.last_phase not in IN_GAME_PHASES
                        self.start_retry = None
                        if not self.notify_game_start(self.current_game_id, seen_start):
                            # 这一下没发出去（客户端读条时忙、机器人正好在重启），或者人还没进语音：以前就算了，这局不开盘、也不对黑名单。
                            # 现在接下来几分钟里隔一会儿再发，直到发出去；开盘开不开由机器人按游戏内时间定
                            self.start_retry = (self.current_game_id, seen_start, now + START_RETRY_SECONDS,
                                                now + START_RETRY_EVERY)
                except Exception as e:
                    logger.debug(f"读取对局信息失败: {e}")
            elif self.start_retry:
                gid, seen_start, until, at = self.start_retry
                if gid != self.current_game_id or phase not in IN_GAME_PHASES or now > until:
                    self.start_retry = None
                elif now >= at:
                    logger.debug("再发一次开局通知…")
                    ok = self.notify_game_start(gid, seen_start)
                    self.start_retry = None if ok else (gid, seen_start, until, time.time() + START_RETRY_EVERY)

            if phase != self.last_phase:
                if self.last_phase is not None:
                    logger.info(f"客户端状态: {self.last_phase} -> {phase}")
                if self.last_phase in IN_GAME_PHASES and phase not in IN_GAME_PHASES:
                    logger.info("检测到游戏结束，开始等待战绩生成...")
                    if self.current_game_id and self.current_game_id not in self.pending_game_ids:
                        self.pending_game_ids.append(self.current_game_id)
                    self.current_game_id = None
                    self.loading_game = None                 # 不等这局的读条结束了
                    self.update_after_game = True
                    self.post_game_deadline = now + POST_GAME_WINDOW_SECONDS
                    self.eog_wait_until = now + EOG_WAIT_SECONDS
                    self.next_history_check = now + POST_GAME_FAST_POLL_SECONDS
                    self.lcu.hold_own_list()
                    self.lcu.__dict__.pop("_own_latest", None)      # 打完了：手里那份「最新一局」是开打前的
                if phase in EOG_PHASES and self.pending_game_ids:
                    self.collect_eog()
                self.last_phase = phase
            elif phase in EOG_PHASES and self.pending_game_ids and \
                    any(g not in self.eog_cache for g in self.pending_game_ids):
                self.collect_eog()
            # 已经离开结算界面（点了再来一局 / 回大厅）还没拿到赛后统计，它不会再出现了：
            # 以前要干等满 EOG_WAIT_SECONDS 才上报，播报晚 2 分多钟
            if self.pending_game_ids and self.eog_wait_until > now and \
                    phase not in EOG_PHASES and phase not in IN_GAME_PHASES:
                self.eog_wait_until = now
                self.next_history_check = min(self.next_history_check, now)

            if self.update_due(now, phase):
                self.next_update_check, self.update_after_game = now + UPDATE_CHECK_SECONDS, False
                if check_for_update(not self.args.no_update, self.bot):
                    self.hand_over()
                    return  # 已切换到新版本，本进程退出

            if now >= self.next_history_check:
                try:
                    # 账号切换检测
                    current = self.lcu.current_summoner()
                    if current.get("puuid") and current.get("puuid") != self.summoner.get("puuid"):
                        self.summoner = current
                        logger.info(f"账号已切换为 {current.get('gameName')}#{current.get('tagLine')}")
                        self.account_issue = ""             # 那是上一个号的
                        self.recheck_binding()
                    self.check_new_game()
                    self.process_retries()
                except HttpError as e:
                    logger.debug(f"查询战绩失败: {e}")
                except Exception as e:
                    # 客户端只是答得慢（读条、刚进游戏、刚打完时常见）不算断开，下次再问。v1.17.1 只给战绩列表那一处加了这个，
                    # 同一段里问「现在登录的是谁」和按编号查一局详情超时了还是会断开重连：重连要重读英雄表、再连一次机器人、
                    # 重发开局通知，正在打的那局还会被放进待报队列白白查 15 分钟。客户端真没了的话，上面问阶段那里会发现
                    if _timed_out(e):
                        logger.debug(f"查战绩这一轮客户端没答上来（{_why(e)}），下次再问")
                    else:
                        self.disconnect_lcu(f"{e}")
                        time.sleep(RECONNECT_WAIT_SECONDS)      # 别马上重连：出的是每次都一样的错的话，会不停地断开、重连
                        continue
                fast = now < self.post_game_deadline
                self.next_history_check = time.time() + (POST_GAME_FAST_POLL_SECONDS if fast else interval)

            time.sleep(PHASE_POLL_SECONDS)


def setup_console_utf8() -> None:
    """Windows 控制台默认代码页可能不是 UTF-8，切到 65001 以正确显示中文。"""
    if IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
            ctypes.windll.kernel32.SetConsoleTitleW(f"{APP_NAME} v{VERSION}")
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def setup_logging(verbose: bool) -> None:
    setup_console_utf8()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)
    try:
        fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        root.addHandler(fh)
    except Exception:
        pass


# ----------------------------------------------------------------------------
# 批量导入黑名单（把文件拖到 exe 上）
# ----------------------------------------------------------------------------
IMPORT_BATCH = 25


def load_blacklist_file(path: Path) -> list[dict]:
    """认两种文件：League Akari 的标记玩家导出（只有客户端 puuid + 备注），
    或者已经带 riot_id 的列表 [{"riot_id": "名字#tag", "reason": "…"}]"""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, dict):
        data = data.get("data") or data.get("entries") or []
    if not isinstance(data, list):
        raise ValueError("文件里没有记录列表")
    out = []
    for e in data:
        if not isinstance(e, dict):
            continue
        rid = str(e.get("riot_id") or e.get("riotId") or "").strip()
        reason = str(e.get("reason") or e.get("tag") or e.get("note") or "").strip()
        puuid = str(e.get("lcu_puuid") or e.get("puuid") or "").strip()
        if rid or puuid:
            out.append({"riot_id": rid, "reason": reason, "lcu_puuid": puuid})
    return out


def run_blacklist_import(path: Path, companion: "Companion", bot: "BotAPI") -> int:
    print()
    print("=" * 60)
    print(f"批量导入黑名单：{path}")
    print("=" * 60)
    try:
        entries = load_blacklist_file(path)
    except Exception as e:
        logger.error(f"读不了这个文件: {e}")
        return 2
    if not entries:
        logger.error("文件里没有任何记录。")
        return 2
    # 同一个人可能被多个账号标记过：按 puuid / 名字去重，备注合并
    merged: dict[str, dict] = {}
    for e in entries:
        key = (e["lcu_puuid"] or e["riot_id"]).lower()
        m = merged.setdefault(key, {"riot_id": e["riot_id"], "reason": "", "lcu_puuid": e["lcu_puuid"]})
        if e["reason"] and e["reason"] not in m["reason"].split("；"):
            m["reason"] = (m["reason"] + "；" + e["reason"]).strip("；")
        if e["riot_id"] and not m["riot_id"]:
            m["riot_id"] = e["riot_id"]
    entries = list(merged.values())
    need_names = [e for e in entries if not e["riot_id"]]
    logger.info(f"读到 {len(entries)} 个玩家，其中 {len(need_names)} 个只有客户端 puuid，要通过客户端查名字")

    # 名字要靠客户端查：等客户端登录
    if need_names:
        waited = 0
        while companion.lcu is None:
            if companion.connect_lcu():
                break
            if waited == 0:
                logger.info("请打开并登录英雄联盟客户端，最多等 3 分钟…")
            time.sleep(5)
            waited += 5
            if waited >= 180:
                logger.error("一直没等到客户端，放弃。")
                return 2
        failed_names = []
        for i, e in enumerate(need_names, 1):
            try:
                summ = companion.lcu.summoner_by_puuid(e["lcu_puuid"])
                name, tag = summ.get("gameName"), summ.get("tagLine")
            except HttpError as err:
                name, tag = None, f"HTTP {err.status}"
            except Exception as err:
                name, tag = None, str(err)[:60]
            if name and tag:
                e["riot_id"] = f"{name}#{tag}"
                print(f"  [{i}/{len(need_names)}] {name}#{tag}  ← {e['reason'] or '无备注'}")
            else:
                failed_names.append((e["lcu_puuid"], tag))
            time.sleep(0.15)
        if failed_names:
            logger.warning(f"{len(failed_names)} 个玩家在客户端查不到（多半是账号已注销或改区），跳过：")
            for p, why in failed_names:
                print(f"    {p}  {why}")
        entries = [e for e in entries if e["riot_id"]]
    if not entries:
        logger.error("没有一条能用的记录。")
        return 2

    # 选服务器：从机器人拿这个令牌绑定过的服务器
    try:
        info = bot.ping()
    except Exception as e:
        logger.error(f"连不上机器人: {e}")
        return 1
    guilds: dict[str, str] = {}
    for b in info.get("bindings") or []:
        if b.get("guild_id") and b.get("guild_name"):
            guilds.setdefault(str(b["guild_id"]), b["guild_name"])
    if not guilds:
        logger.error("你在机器人上还没绑定任何服务器，先在 Discord 里输入 /绑定。")
        return 2
    ids = list(guilds)
    print()
    print("导入到哪个服务器？（只有你是管理员的服务器才会成功）")
    for i, gid in enumerate(ids, 1):
        print(f"  [{i}] {guilds[gid]}")
    print("  [a] 全部")
    choice = prompt("输入编号（多个用空格分开）或 a，直接回车取消: ").lower()
    if not choice:
        logger.info("已取消。")
        return 0
    if choice == "a":
        chosen = ids
    else:
        chosen = []
        for tok in choice.replace(",", " ").split():
            if tok.isdigit() and 1 <= int(tok) <= len(ids):
                chosen.append(ids[int(tok) - 1])
        if not chosen:
            logger.error("没选中任何服务器。")
            return 2
    logger.info(f"导入到：{'、'.join(guilds[g] for g in chosen)}；共 {len(entries)} 条，分 "
                f"{(len(entries) + IMPORT_BATCH - 1) // IMPORT_BATCH} 批发送（新名字每条要 1.3 秒，已有的很快）")

    totals: dict[str, dict] = {}
    failed: list = []
    denied: list = []
    for start in range(0, len(entries), IMPORT_BATCH):
        batch = entries[start:start + IMPORT_BATCH]
        try:
            resp = bot.post_blacklist_import({"guild_ids": chosen, "entries": batch})
        except HttpError as e:
            try:
                detail = json.loads(e.body)
            except Exception:
                detail = {}
            if detail.get("error") == "no_permission":
                logger.error("机器人拒绝了：你不是所选服务器的管理员。")
                for d in detail.get("denied") or []:
                    print(f"    {d.get('guild_name') or d.get('guild_id')}：{d.get('why')}")
                return 3
            logger.error(f"第 {start // IMPORT_BATCH + 1} 批失败: {e}")
            return 1
        except Exception as e:
            logger.error(f"第 {start // IMPORT_BATCH + 1} 批失败: {e}")
            return 1
        for g in resp.get("guilds") or []:
            t = totals.setdefault(g["guild_id"], {"name": g["guild_name"], "added": 0, "updated": 0, "total": 0})
            t["added"] += int(g.get("added") or 0)
            t["updated"] += int(g.get("updated") or 0)
            t["total"] = int(g.get("total") or t["total"])
        failed.extend(resp.get("failed") or [])
        denied = resp.get("denied") or denied
        print(f"  已发送 {min(start + IMPORT_BATCH, len(entries))}/{len(entries)}")
    print()
    for t in totals.values():
        logger.info(f"{t['name']}：新增 {t['added']}，更新 {t['updated']}，黑名单现在共 {t['total']} 人")
    for d in denied:
        logger.warning(f"{d.get('guild_name') or d.get('guild_id')}：{d.get('why')}")
    if failed:
        logger.warning(f"{len(failed)} 条没导进去：")
        for f in failed:
            print(f"    {f.get('riot_id')}：{f.get('why')}")
    return 0


# ----------------------------------------------------------------------------
# 简中汉化：改 Riot 的语言设置文件，文字和语音都变成简体中文
# ----------------------------------------------------------------------------
ZH_LOCALE = "zh_CN"
LOCALE_CHECK_SECONDS = 3
_LOCALE_RE = re.compile(r'^(settings:[ \t]*\r?\n(?:[ \t]+.*\r?\n)*?[ \t]+locale:[ \t]*)"?([A-Za-z_]*)"?', re.M)
_DEFAULT_LOCALE_RE = re.compile(r'^[ \t]+default_locale:[ \t]*"?([A-Za-z_]+)"?', re.M)
# locale_data 下面那份「这个区服认可的语言」名单：一行一个  - "en_AU"
_AVAILABLE_RE = re.compile(r'^[ \t]+available_locales:[ \t]*\r?\n((?:[ \t]*-[ \t]*"?[A-Za-z_]+"?[ \t]*\r?\n)+)', re.M)
_AVAILABLE_ITEM_RE = re.compile(r'^([ \t]*-[ \t]*)"?([A-Za-z_]+)"?[ \t]*(\r?\n)$')


def lol_settings_path() -> Path:
    base = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
    return (Path(base) / "Riot Games" / "Metadata" / "league_of_legends.live"
            / "league_of_legends.live.product_settings.yaml")


def tft_settings_path() -> Path:
    """云顶之弈的语言设置。云顶现在是单独装的一个客户端（Riot Games\\Teamfight Tactics），
    语言记在它自己这份文件里，和英雄联盟那份互不相干：只改英雄联盟的，云顶还是原来的语言"""
    base = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
    return (Path(base) / "Riot Games" / "Metadata" / "teamfighttactics.live"
            / "teamfighttactics.live.product_settings.yaml")


def read_game_locale(path: Path | None = None) -> str | None:
    """现在游戏用的语言（zh_CN / en_AU …）；没装游戏或读不出来是 None"""
    try:
        m = _LOCALE_RE.search((path or lol_settings_path()).read_bytes().decode("utf-8"))
        return m.group(2) if m else None
    except Exception:
        return None


def default_game_locale(path: Path | None = None) -> str:
    """这个区服本来的语言（关掉汉化时退回它）"""
    try:
        m = _DEFAULT_LOCALE_RE.search((path or lol_settings_path()).read_bytes().decode("utf-8"))
        return m.group(1) if m else "en_US"
    except Exception:
        return "en_US"


def listed_game_locales(raw: str) -> list | None:
    """语言设置文件里「这个区服认可的语言」名单；文件里没有这份名单返回 None"""
    m = _AVAILABLE_RE.search(raw)
    if not m:
        return None
    return [i.group(2) for i in map(_AVAILABLE_ITEM_RE.match, m.group(1).splitlines(keepends=True)) if i]


def _list_game_locale(raw: str, locale: str, present: bool) -> str:
    """把 locale 加进（present=True）或者拿出（False）那份认可的语言名单，其余原样保留。没有名单就不动"""
    m = _AVAILABLE_RE.search(raw)
    if not m:
        return raw
    lines = m.group(1).splitlines(keepends=True)
    items = [_AVAILABLE_ITEM_RE.match(ln) for ln in lines]
    has = any(i and i.group(2) == locale for i in items)
    if present and not has and items[-1]:
        lines.append(f'{items[-1].group(1)}"{locale}"{items[-1].group(3)}')          # 照最后一行的缩进和换行来写
    elif not present and has:
        lines = [ln for ln, i in zip(lines, items) if not (i and i.group(2) == locale)]
    return raw[:m.start(1)] + "".join(lines) + raw[m.end(1):]


# 「禁止写入」：给 SYSTEM / Administrators / Users 各加一条拒绝（写内容、追加、写扩展属性、改属性），
# 和在文件「属性 → 安全」里把「写入」勾成拒绝是同一回事。只读属性 Riot 客户端自己就能去掉、接着把文件整个换掉；
# 加了这条它连只读都去不掉，文件也就换不掉、删不掉（实测 Riot 客户端日志里是 Failed to remove existing product settings file: Error code 5）
_LOCK_SIDS = ("*S-1-5-18", "*S-1-5-32-544", "*S-1-5-32-545")
_LOCK_RIGHTS = "(WD,AD,WEA,WA)"
LOCK_RETRY_SECONDS = 600        # 加不上（插件不是管理员身份、文件又不是这个用户的）时隔这么久再试，不每 3 秒起一次 icacls
_lock_retry_at: dict = {}       # 文件路径 -> 这之前不再试


def write_denied(path: Path) -> bool | None:
    """这个文件现在是不是「禁止写入」（连属性都不让改）。只是试着以「改属性」的方式打开一下，不动文件。
    只读属性不影响这样打开，所以能和「只是只读」分开。不是 Windows / 看不出来是 None"""
    if not IS_WINDOWS:
        return None
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                    ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        # FILE_WRITE_ATTRIBUTES，别人读写删都不拦，OPEN_EXISTING
        handle = k32.CreateFileW(str(path), 0x100, 0x1 | 0x2 | 0x4, None, 3, 0, None)
        if handle and handle != ctypes.c_void_p(-1).value:
            k32.CloseHandle(handle)
            return False
        return True if ctypes.get_last_error() == 5 else None
    except Exception:
        return None


def set_write_denied(path: Path, deny: bool) -> bool:
    """给文件加上（deny=True）或者去掉「禁止写入」。用系统自带的 icacls；改权限要是文件的所有者或者管理员身份。
    去掉时这三个组名下的拒绝都去掉，玩家自己手动勾的也算——不去掉就改不了语言"""
    if not IS_WINDOWS:
        return False
    exe = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "icacls.exe")
    if deny:
        args = [x for sid in _LOCK_SIDS for x in ("/deny", sid + ":" + _LOCK_RIGHTS)]
    else:
        args = ["/remove:d", *_LOCK_SIDS]
    try:
        proc = subprocess.run([exe, str(path), *args], capture_output=True, timeout=15, creationflags=0x08000000)
        return proc.returncode == 0 and write_denied(path) is deny
    except Exception as e:
        logger.debug(f"改语言设置文件的权限失败: {e}")
        return False


# 「禁止写入」的代价：Riot 客户端别的东西也存不进这个文件，其中要紧的是 dependencies 那一段——
# 游戏要的运行库（DirectX、VC++ 运行库…）装好以后记在这里。Riot 哪天多要一个运行库，它每次启动都装一遍、
# 装完记不进去（日志里是 DependencyUpdate → UpToDate → Failed saving product settings: Error code 5），
# 下次启动又当没装：按钮先显示 Update，点了等十几秒才变成 Play（作者电脑上手动锁了三个月的那份就是这样）。
# 所以锁着的时候插件替它记：Riot 客户端自己说「没有要更新的」、游戏也已经开起来了，就把它要的运行库照它的写法记成装好了
_DEPS_BLOCK_RE = re.compile(r'^dependencies:[ \t]*(\r?\n)((?:[ \t]+.*\r?\n)*)', re.M)
_DEP_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 _.+()-]*$')      # 名字里有别的符号的不碰（怕写出来的不是合法的 yaml）
_DEP_HASH_RE = re.compile(r'^[0-9A-Fa-f]{16,}$')
_DEP_VERSION_RE = re.compile(r'^[0-9A-Za-z._-]+$')
DEPS_CHECK_SECONDS = 30         # 锁着的时候隔这么久问一次 Riot 客户端；连着两次都是「装好了、没记上」才写
DEPS_RETRY_SECONDS = 600        # 想记但文件的权限去不掉（不是管理员身份）时，隔这么久再试


def _dependency_entries(block: str) -> list | None:
    """dependencies 那一段切成一条条：[[名字, [这一条的几行]], …]。认不出来的写法返回 None"""
    entries, base = [], None
    for ln in block.splitlines(keepends=True):
        indent = len(ln) - len(ln.lstrip(" \t"))
        if not ln.strip():
            return None
        if base is None or indent == base:
            base = indent
            entries.append([ln.strip().partition(":")[0].strip().strip('"'), [ln]])
        elif indent > base:
            entries[-1][1].append(ln)
        else:
            return None
    return entries or None


def recorded_dependencies(raw: str) -> dict | None:
    """设置文件里记着的运行库：{名字: {"hash": …, "phase": …, "version": …}}。没有这一段 / 认不出来是 None"""
    m = _DEPS_BLOCK_RE.search(raw)
    entries = _dependency_entries(m.group(2)) if m else None
    if entries is None:
        return None
    out = {}
    for name, lines in entries:
        out[name] = {k.strip(): v.strip().strip('"') for k, _, v in (ln.strip().partition(":") for ln in lines[1:])}
    return out


def missing_dependencies(raw: str, required: list) -> list:
    """required（Riot 客户端说这个游戏要的运行库）里，设置文件还没记成「装好了」的那几个：[{"id","hash","version"}]。
    没有安装包的（vanguard：hash 是空的）不算；名字、版本里有怪字符的也不算"""
    have = recorded_dependencies(raw)
    if have is None:
        return []
    out = []
    for dep in required or []:
        if not isinstance(dep, dict):
            continue
        name, digest, version = str(dep.get("id") or ""), str(dep.get("hash") or ""), str(dep.get("version") or "")
        if not (_DEP_ID_RE.match(name) and _DEP_HASH_RE.match(digest) and _DEP_VERSION_RE.match(version)):
            continue
        rec = have.get(name) or {}
        if rec.get("phase") == "Succeeded" and rec.get("version") == version:
            continue            # 同一个版本已经记着装好了：Riot 客户端认这个（安装包的 hash 变了它也不重装）
        out.append({"id": name, "hash": digest, "version": version})
    return out


def _record_dependencies(raw: str, required: list) -> str:
    """把 required 里还没记上的运行库记成装好了，写法照 Riot 客户端自己的（名字一行，下面 hash / phase / version 各一行，
    按名字排着放）。其余原样保留；没有 dependencies 这一段或者认不出来就不动"""
    missing = missing_dependencies(raw, required)
    m = _DEPS_BLOCK_RE.search(raw)
    entries = _dependency_entries(m.group(2)) if m else None
    if not missing or entries is None:
        return raw
    eol = m.group(1)
    first = entries[0][1][0]
    pad = first[:len(first) - len(first.lstrip(" \t"))]
    inner = next((ln[:len(ln) - len(ln.lstrip(" \t"))] for _, lines in entries for ln in lines[1:]), pad * 2)
    for dep in missing:
        lines = [f'{pad}{dep["id"]}:{eol}', f'{inner}hash: "{dep["hash"]}"{eol}',
                 f'{inner}phase: "Succeeded"{eol}', f'{inner}version: "{dep["version"]}"{eol}']
        entries = [e for e in entries if e[0] != dep["id"]]
        at = next((i for i, e in enumerate(entries) if e[0] > dep["id"]), len(entries))
        entries.insert(at, [dep["id"], lines])
    return raw[:m.start(2)] + "".join(ln for _, lines in entries for ln in lines) + raw[m.end(2):]


def riot_client_api():
    """Riot 客户端（启动器，不是英雄联盟的大厅）在这台电脑上的接口，和大厅那个一样用。它没开是 None"""
    base = os.environ.get("LOCALAPPDATA")
    found = parse_lockfile(Path(base) / "Riot Games" / "Riot Client" / "Config" / "lockfile") if base else None
    return LCU(*found) if found else None


def installed_dependencies(product: str, raw: str) -> list:
    """Riot 客户端这次已经装好、设置文件 raw 里却没记上的运行库（可以替它记了）；说不准的时候是空的。
    三样都对才算：① 它要的运行库里有文件没记上的；② 它自己说这个游戏没有要更新的（缺运行库时这里是「有更新」）；
    ③ 这个游戏现在开着——运行库不齐 Riot 客户端不让开，开得起来就是这次已经装齐了。
    只看 ② 不够：Riot 客户端刚启动的头几秒、连不上网的时候，它还没对过运行库，也说「没有要更新的」"""
    api = riot_client_api()
    if api is None:
        return []
    meta = api.get(f"/product-metadata/v2/products/{product}/patchlines/live", timeout=4) or {}
    missing = missing_dependencies(raw, meta.get("dependencies") if isinstance(meta, dict) else None)
    if not missing:
        return []
    status = api.get(f"/product-integration-deps/v1/app-update/statuses/products/{product}/patchlines/live", timeout=4) or {}
    if status.get("updateAvailable") is not False or status.get("updateRequired") is not False:
        return []
    sessions = api.get("/product-session/v1/external-sessions", timeout=4) or {}
    if not any(isinstance(s, dict) and s.get("productId") == product for s in sessions.values()):
        return []
    return missing


def write_game_locale(locale: str, path: Path | None = None, pin: bool = False, unlist: str = "",
                      deps: list | None = None) -> set:
    """把 settings 下面的 locale 改成 locale。只改要改的那几行，其余原样保留；第一次改之前备份一份。
    pin=True（开着汉化时）：再把 locale 加进认可的语言名单，把文件设成只读，并加上「禁止写入」的权限——
    这个区服的名单里没有 zh_CN，不这样的话 Riot 客户端每次启动都把语言改回去、把语言包换回去，
    我们再改回来，下次启动它又得把简体中文的语言包重新下一遍。
    只设只读不够：Riot 客户端会自己把只读去掉再把文件整个换掉（v1.9.7 ~ v1.17.2 只做到只读，
    云顶上实测每次启动都被换掉；英雄联盟在作者电脑上一直没事，是因为那份文件早就手动勾过「拒绝写入」）。
    pin=False：文件恢复成可写，「禁止写入」也去掉。unlist：顺便把这个语言从名单里拿掉（只拿我们自己加进去的）。
    deps（只在 pin 时用）：Riot 客户端这次装好、因为文件锁着没记上的运行库，替它记进去（见 installed_dependencies）。
    返回做了哪几样：{"locale", "listed", "readonly", "writable", "locked", "unlocked", "lock_failed", "deps", "deps_failed"}，
    什么都没动是空的"""
    path = path or lol_settings_path()
    raw = path.read_bytes().decode("utf-8")
    new, n = _LOCALE_RE.subn(lambda m: f'{m.group(1)}"{locale}"', raw, count=1)
    if not n:
        raise RuntimeError("语言设置文件里没找到 settings.locale")
    did = {"locale"} if new != raw else set()
    listed = _list_game_locale(new, locale, True) if pin else new
    if unlist and unlist != locale:
        listed = _list_game_locale(listed, unlist, False)
    if listed != new:
        did.add("listed")
        new = listed
    plain = new                      # 不算补记运行库时要写成什么样
    if pin and deps:
        new = _record_dependencies(new, deps)
        if new != plain:
            did.add("deps")
    denied = write_denied(path)
    writable = bool(os.stat(path).st_mode & 0o200)
    if denied and (new != raw or writable == pin or not pin):
        # 要动这个文件（换内容、改只读）或者不该再锁着：先把「禁止写入」去掉，不然自己也改不动
        if set_write_denied(path, False):
            denied = False
            if not pin:
                did.add("unlocked")
        elif "deps" in did and plain == raw and writable != pin:
            # 只是想补记运行库、权限又去不掉：语言本身没问题，不当成出错，这次不记
            did = {"deps_failed"}
            new = raw
        elif new != raw or writable == pin:
            raise PermissionError("语言设置文件被设成了「禁止写入」，插件去不掉（用管理员身份打开插件再试）")
    if new != raw:
        backup = path.with_name(path.name + ".tuoz1.bak")
        if not backup.exists():
            backup.write_bytes(raw.encode("utf-8"))
        try:
            os.chmod(path, 0o666)    # 只读的文件换不掉，先改成可写
        except Exception:
            pass
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(new.encode("utf-8"))
        os.replace(tmp, path)
        denied = write_denied(path)  # 换上去的是新文件，权限是从文件夹继承来的
        writable = bool(os.stat(path).st_mode & 0o200)
    if writable == pin:              # 固定时要只读，不固定时要可写
        os.chmod(path, 0o444 if pin else 0o666)
        did.add("readonly" if pin else "writable")
    if pin and denied is False:
        key = str(path)
        if did or time.time() >= _lock_retry_at.get(key, 0.0):       # 文件刚动过就马上试；一直加不上的隔一阵再试
            if set_write_denied(path, True):
                _lock_retry_at.pop(key, None)
                did.add("locked")
            else:
                _lock_retry_at[key] = time.time() + LOCK_RETRY_SECONDS
                did.add("lock_failed")
    return did


def locale_file_state(path: Path | None = None) -> dict:
    """语言设置文件现在什么样：{"locale": 语言, "listed": 名单里有没有简体中文, "readonly": 是不是只读, "locked": 有没有禁止写入}。
    读不出来的那一项是 None"""
    path = path or lol_settings_path()
    state = {"locale": None, "listed": None, "readonly": None, "locked": None}
    try:
        raw = path.read_bytes().decode("utf-8")
        m = _LOCALE_RE.search(raw)
        state["locale"] = m.group(2) if m else None
        names = listed_game_locales(raw)
        state["listed"] = None if names is None else ZH_LOCALE in names
        state["readonly"] = not bool(os.stat(path).st_mode & 0o200)
        state["locked"] = write_denied(path)
    except Exception:
        pass
    return state


class FolderWatch:
    """等一个文件夹里有文件变动（Windows 的变更通知）：有变动 wait() 马上返回 True，不用一直去读文件。
    这台电脑用不了（不是 Windows、文件夹不在）的话，wait() 就是普通地等那么久"""

    def __init__(self, folder: Path):
        self.handle = None
        if not IS_WINDOWS:
            return
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.FindFirstChangeNotificationW.restype = ctypes.c_void_p
            k32.FindFirstChangeNotificationW.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32]
            k32.FindNextChangeNotification.argtypes = [ctypes.c_void_p]
            k32.WaitForSingleObject.restype = ctypes.c_uint32
            k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            # 文件名变了（删掉再改名换上去）、属性变了、大小变了、内容写过：这几样都算
            handle = k32.FindFirstChangeNotificationW(str(folder), 0, 0x1 | 0x4 | 0x8 | 0x10)
            if handle and handle != ctypes.c_void_p(-1).value:
                self.handle, self._k32 = handle, k32
        except Exception:
            self.handle = None

    def wait(self, seconds: float) -> bool:
        if self.handle is None:
            time.sleep(seconds)
            return False
        got = self._k32.WaitForSingleObject(self.handle, int(seconds * 1000))
        if got == 0:
            self._k32.FindNextChangeNotification(self.handle)      # 接着等下一次
            return True
        if got != 0x102:                 # 不是「等够了」：这个通知坏了，之后老老实实地等
            self.handle = None
            time.sleep(seconds)
        return False


def find_riot_client() -> Path | None:
    """RiotClientServices.exe 在哪：先看 Riot 自己记的安装信息，再看游戏装在哪"""
    base = Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "Riot Games"
    try:
        info = json.loads((base / "RiotClientInstalls.json").read_text(encoding="utf-8"))
        for key in ("rc_default", "rc_live"):
            if info.get(key) and Path(info[key]).is_file():
                return Path(info[key])
        for p in (info.get("associated_client") or {}).values():
            if p and Path(p).is_file():
                return Path(p)
    except Exception:
        pass
    try:
        m = re.search(r'^product_install_root:[ \t]*"?([^"\r\n]+)"?', lol_settings_path().read_text(encoding="utf-8"), re.M)
        if m:
            p = Path(m.group(1)) / "Riot Client" / "RiotClientServices.exe"
            if p.is_file():
                return p
    except Exception:
        pass
    return None


def launch_lol() -> str:
    """拉起英雄联盟（和桌面快捷方式一样的参数）。返回给窗口看的一句话"""
    exe = find_riot_client()
    if exe is None:
        return "没找到 Riot 客户端，请用平时的方式打开游戏"
    cmd = [str(exe), "--launch-product=league_of_legends", "--launch-patchline=live"]
    # 插件现在通常是管理员身份：游戏不要跟着变成管理员身份，用普通权限去开；这条路走不通再照老办法开
    plain = bool(IS_WINDOWS and process_elevated(os.getpid()) is True and spawn_unelevated(cmd))
    if not plain:
        flags = 0x00000008 | 0x00000200 if IS_WINDOWS else 0   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(cmd, close_fds=True, creationflags=flags)
    logger.info(f"英雄联盟，启动！（{exe}）")
    return "正在打开英雄联盟…"


def league_client_running() -> bool:
    """英雄联盟客户端（大厅）现在开着没有。看进程，不看插件连没连上：
    插件刚启动、还没连上客户端时改了语言，也得知道「这次要重开客户端才生效」"""
    if not IS_WINDOWS:
        return False
    tasklist = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "tasklist.exe")
    if not os.path.exists(tasklist):
        return False
    out = _run_hidden([tasklist, "/FI", "IMAGENAME eq LeagueClientUx.exe", "/NH", "/FO", "CSV"], timeout=10)
    return "leagueclientux.exe" in out.lower()


LOCALE_FLIP_LIMIT = 12          # 一分钟里被改回去这么多次，说明在和 Riot 客户端来回抢，先歇一分钟


class LocaleKeeper:
    """汉化开着的时候让游戏语言保持 zh_CN。两种做法，配置文件里的 "zh_locale_mode" 选：
    - 固定（默认，"pin"）：把 zh_CN 加进认可的语言名单、设置文件设成只读并加上「禁止写入」的权限（见 write_game_locale 的 pin）。
      Riot 客户端每次启动都想把语言改回去，这样它改不动。代价是它别的设置也存不进这个文件；
      其中要紧的是「运行库装好了」的记录，插件替它记（见 installed_dependencies），不然每次启动都要先点一次 Update。
      权限加不上的电脑（插件不是管理员身份）退回到只读 + 被改就马上改回来，抢得太凶就歇一分钟。
    - 监视（"watch"）：文件不设只读，盯着它所在的文件夹，Riot 客户端一把语言改回去就马上改回来（几十毫秒）。
      LOLauncher（https://github.com/ChenglongMa/LOLauncher）就是这个思路；有的电脑上「固定」不管用、每次开游戏都要更新，换这个试。
    不管哪种，文件夹一有变动就马上看一眼，另外每 3 秒也看一眼。
    改的那一刻客户端开着的话，这次不生效、要重开客户端：窗口上一直提示，直到客户端关掉"""

    def __init__(self, config: dict):
        self.config = config
        self.changed_while_client_open = False
        self.last_error = ""
        self._reported = False          # 这次运行里说过一次「设置文件现在什么样」没有
        self._pinned = False            # 这次运行里已经固定住过一次：之后还被改，就是固定不管用
        self._pin_broken = False
        self._flips: list = []          # 监视方式：最近几次把语言改回来的时间
        self._quiet_until = 0.0
        self._tft_reported = False      # 云顶之弈那份设置：同样的三个记号，各记各的
        self._tft_pinned = False
        self._tft_pin_broken = False
        self._tft_changed = False
        self._tft_error = ""
        self._lock_warned: set = set()  # 「禁止写入加不上」每份文件只说一次（之后每 10 分钟、每次被改回去都会再试，不再说）
        self._deps_next: dict = {}      # 补记运行库：每份文件下次什么时候再问 Riot 客户端
        self._deps_seen: dict = {}      # 上一次问到的「装好了、没记上」的那几个；连着两次一样才写
        self._deps_warned: set = set()
        self._lock = threading.Lock()
        threading.Thread(target=self._loop, args=(lol_settings_path,), daemon=True, name="locale").start()
        threading.Thread(target=self._loop, args=(tft_settings_path,), daemon=True, name="locale-tft").start()

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("zh_locale"))

    def set_enabled(self, on: bool) -> None:
        with self._lock:
            cur = read_game_locale()
            self.config["zh_locale"] = bool(on)
            if on:
                if cur and cur != ZH_LOCALE and not self.config.get("locale_before"):
                    self.config["locale_before"] = cur      # 关掉汉化时还原成它
                self._apply()
            else:
                back = self.config.pop("locale_before", None) or default_game_locale()
                ours = ZH_LOCALE if self.config.pop("locale_listed", None) else ""    # 名单里的 zh_CN 是我们加的才拿掉
                try:
                    if cur and write_game_locale(back, unlist=ours):
                        logger.info(f"已关闭简中汉化，游戏语言恢复成 {back}")
                        self.changed_while_client_open = league_client_running()
                    self.last_error = ""
                except Exception as e:
                    self.last_error = f"恢复语言失败：{e}"
                    logger.warning(self.last_error)
                self._restore_tft()
            save_config(self.config)

    def _restore_tft(self) -> None:
        """关掉汉化：云顶之弈那份也还原。语言是我们改的才改回去，名单里的 zh_CN 是我们加的才拿掉；
        这两样都不是我们动的（它本来就是简体中文），就只把只读去掉"""
        path = tft_settings_path()
        back = self.config.pop("tft_locale_before", None)
        ours = ZH_LOCALE if self.config.pop("tft_locale_listed", None) else ""
        self._tft_pinned = self._tft_pin_broken = self._tft_changed = False     # 再勾上时从头说起
        cur = read_game_locale(path)
        if cur is None:
            return
        target = back or (default_game_locale(path) if ours else cur)
        try:
            did = write_game_locale(target, path, unlist=ours)
            if "locale" in did:
                logger.info(f"已关闭简中汉化，云顶之弈的语言恢复成 {target}")
            self._tft_error = ""
        except Exception as e:
            logger.warning(f"恢复云顶之弈的语言失败：{e}")

    @property
    def watching(self) -> bool:
        """用的是不是「监视」那种做法（配置文件里 "zh_locale_mode": "watch"）"""
        return self.config.get("zh_locale_mode") == "watch"

    def ensure(self) -> None:
        if self.enabled and time.time() >= self._quiet_until:
            with self._lock:
                # 拿到锁以后再看一次：两条线几乎同时到点，排在后面的那条等锁的工夫玩家可能刚好把汉化关了，
                # 不再看的话它会在「关」做完以后又把语言写回简体中文、设成只读，而窗口显示的是已关闭
                if self.enabled and time.time() >= self._quiet_until:
                    self._apply()

    def _note_flip(self) -> None:
        """记一次「语言被改回去、我们又改回来」。英雄联盟和云顶之弈的算在一起。
        两种做法都记：固定不住的时候（权限加不上）Riot 客户端一看到 zh_CN 就改回去、我们一看到被改又改回来，
        实测一秒三四次、停不下来，语言包也跟着每次重下"""
        now = time.time()
        self._flips = [t for t in self._flips if now - t < 60] + [now]
        if len(self._flips) > LOCALE_FLIP_LIMIT:
            self._flips, self._quiet_until = [], now + 60
            logger.warning(f"简中汉化：一分钟里语言被改回去 {LOCALE_FLIP_LIMIT} 次以上，是在和 Riot 客户端来回抢，先歇一分钟。"
                           "用管理员身份打开插件，让它把语言设置文件固定住，就不会这样了")

    def _deps_to_record(self, key: str, product: str, path: Path) -> list:
        """这份设置文件锁着的时候，Riot 客户端装好却记不进去的运行库（见 installed_dependencies）。
        每 30 秒问一次，连着两次问到的都一样才交出去写：只凭一次怕正好撞上 Riot 客户端自己还没对完的那一刻"""
        now = time.time()
        if now < self._deps_next.get(key, 0.0):
            return []
        self._deps_next[key] = now + DEPS_CHECK_SECONDS
        try:
            found = installed_dependencies(product, path.read_bytes().decode("utf-8"))
        except Exception as e:
            logger.debug(f"问 Riot 客户端运行库的情况失败: {e}")
            found = []
        names = tuple(d["id"] for d in found)
        if not names or self._deps_seen.get(key) != names:
            self._deps_seen[key] = names
            return []
        return found

    def _deps_done(self, key: str, game: str, did: set, deps: list) -> None:
        names = "、".join(d["id"] for d in deps)
        if "deps" in did:
            self._deps_seen.pop(key, None)
            logger.info(f"简中汉化（{game}）：Riot 客户端这次装好的运行库（{names}）它自己记不进锁着的设置文件，插件替它记上了，"
                        "下次启动不会再先让你点一次 Update")
        elif "deps_failed" in did:
            self._deps_next[key] = time.time() + DEPS_RETRY_SECONDS
            if key not in self._deps_warned:
                self._deps_warned.add(key)
                logger.warning(f"简中汉化（{game}）：Riot 客户端装好的运行库（{names}）记不进设置文件（文件禁止写入，插件又去不掉这个权限），"
                               "所以每次启动都要先点一次 Update。用管理员身份打开一次插件，它会把记录补上")

    def _apply_tft(self) -> None:
        """云顶之弈那份语言设置也保持 zh_CN，做法和英雄联盟那份一样（固定或监视）。没装云顶就什么都不做。
        汉化早就开着、云顶是后来才装上的也要管，所以原来的语言在第一次改的时候记，不是在勾选的时候记"""
        path = tft_settings_path()
        try:
            if not path.is_file():
                return
            before = locale_file_state(path)
            cur = before["locale"]
            if cur is None:
                return
            watch = self.watching
            if not self._tft_reported:
                self._tft_reported = True
                yes_no = {True: "是", False: "否", None: "读不出来"}
                logger.info(f"简中汉化（云顶之弈）：游戏语言={cur}，设置文件只读={yes_no[before['readonly']]}，"
                            f"禁止写入={yes_no[before['locked']]}，认可的语言名单里有简体中文={yes_no[before['listed']]}")
            if cur != ZH_LOCALE and not self.config.get("tft_locale_before"):
                self.config["tft_locale_before"] = cur       # 关掉汉化时还原成它
                save_config(self.config)
            deps = self._deps_to_record("tft", "teamfighttactics", path) if before["locked"] and not watch else []
            did = write_game_locale(ZH_LOCALE, path, pin=not watch, deps=deps)
            self._deps_done("tft", "云顶之弈", did, deps)
            if "listed" in did and not self.config.get("tft_locale_listed"):
                self.config["tft_locale_listed"] = True
                save_config(self.config)
            if "locale" in did and not self._tft_changed:
                self._tft_changed = True    # 只说第一次；之后被改回去再改回来，不一遍遍说
                logger.info(f"云顶之弈的语言 {cur} → {ZH_LOCALE}（简体中文）。云顶或 Riot 客户端开着的话，都关掉重开一次后生效；"
                            "第一次 Riot 客户端会给云顶下载简体中文的语言包")
            if watch:
                if "locale" in did:
                    self._note_flip()
            else:
                if "locked" in did and "deps" not in did:
                    logger.info("简中汉化（云顶之弈）：语言设置已经固定住（设成只读并禁止写入），Riot 客户端改不回去，简体中文的语言包下一次就够了")
                if "lock_failed" in did and "tft" not in self._lock_warned:
                    self._lock_warned.add("tft")
                    logger.warning("简中汉化（云顶之弈）：没能给语言设置文件加上「禁止写入」（插件不是管理员身份？）。"
                                   "这样 Riot 客户端每次启动都会把云顶的语言改回去、重新下载语言包；用管理员身份打开一次插件就好")
                if self._tft_pinned and "locale" in did:
                    self._note_flip()
                    if not self._tft_pin_broken:
                        self._tft_pin_broken = True
                        logger.warning(f"简中汉化（云顶之弈）：语言设置被 Riot 客户端改掉了（语言变成了 {cur}），插件已经改回来")
                self._tft_pinned = True
            self._tft_error = ""
        except Exception as e:
            msg = f"改云顶之弈的语言失败：{e}"
            if msg != self._tft_error:
                logger.warning(msg)
            self._tft_error = msg

    def _apply(self) -> None:
        self._apply_tft()               # 云顶之弈是另一份设置，英雄联盟那份没找到也照样管
        try:
            before = locale_file_state()
            cur = before["locale"]
            if cur is None:
                self.last_error = "没找到英雄联盟的语言设置（游戏装了吗？）"
                return
            watch = self.watching
            if not self._reported:      # 每次运行说一次现在什么样：有人说汉化不对时，看这一行就知道是哪种情况
                self._reported = True
                yes_no = {True: "是", False: "否", None: "读不出来"}
                logger.info(f"简中汉化：做法={'监视' if watch else '固定'}，游戏语言={cur}，设置文件只读={yes_no[before['readonly']]}，"
                            f"禁止写入={yes_no[before['locked']]}，认可的语言名单里有简体中文={yes_no[before['listed']]}")
            deps = self._deps_to_record("lol", "league_of_legends", lol_settings_path()) if before["locked"] and not watch else []
            did = write_game_locale(ZH_LOCALE, pin=not watch, deps=deps)
            self._deps_done("lol", "英雄联盟", did, deps)
            if "listed" in did and not self.config.get("locale_listed"):
                self.config["locale_listed"] = True          # 关掉汉化时把它从名单里拿掉
                save_config(self.config)
            if "locale" in did:
                self.changed_while_client_open = league_client_running()
                logger.info(f"游戏语言 {cur} → {ZH_LOCALE}（简体中文文字和语音）"
                            + ("，客户端开着，重开一次客户端后生效" if self.changed_while_client_open else ""))
            if watch:
                if did & {"writable", "unlocked"}:
                    logger.info("简中汉化（监视）：语言设置文件不再设成只读、不再禁止写入，Riot 客户端可以正常保存它自己的设置；"
                                "语言被改回去的时候插件会马上改回来")
                if "locale" in did:
                    self._note_flip()
            else:
                if "locked" in did and "deps" not in did:
                    logger.info("简中汉化：已经把语言设置固定住（简体中文加进了游戏认可的语言名单，设置文件设成只读并禁止写入），"
                                "Riot 客户端启动时不会再把语言改回去，简体中文的语言包也就不用每次重新下载了")
                if "lock_failed" in did and "lol" not in self._lock_warned:
                    self._lock_warned.add("lol")
                    logger.warning("简中汉化：没能给语言设置文件加上「禁止写入」（插件不是管理员身份？）。只读拦不住 Riot 客户端，"
                                   "它每次启动都可能把语言改回去、重新下载语言包；用管理员身份打开一次插件就好")
                # 已经固定过了还被改：权限没加上，Riot 客户端把只读去掉、把这个文件整个还原了。
                # 这时靠 _loop 里的「文件一变马上改回来」顶着，抢得太凶 _note_flip 会让它歇一分钟
                if self._pinned and "locale" in did:
                    self._note_flip()
                    if not self._pin_broken:
                        self._pin_broken = True
                        logger.warning(f"简中汉化：语言设置被 Riot 客户端改掉了（语言变成了 {cur}），插件已经改回来")
                self._pinned = True
            self.last_error = ""
        except Exception as e:
            msg = f"改语言失败：{e}"
            if msg != self.last_error:
                logger.warning(msg)
            self.last_error = msg

    def _loop(self, settings_path=lol_settings_path) -> None:
        """英雄联盟、云顶之弈的设置文件各在各的文件夹里，一个文件夹一个线程盯着；哪边有变动，两份都看一眼"""
        watch = None                    # 盯着设置文件所在的文件夹：有变动马上看，不用干等 3 秒
        while True:
            try:
                self.ensure()
                # 客户端关掉了：下次打开读的就是新语言，「要重开」的提示可以撤了
                if self.changed_while_client_open and not league_client_running():
                    self.changed_while_client_open = False
                if watch is None and self.enabled and settings_path().parent.is_dir():
                    watch = FolderWatch(settings_path().parent)
            except Exception:
                pass
            if watch is not None and self.enabled:
                if watch.wait(LOCALE_CHECK_SECONDS):
                    time.sleep(0.01)    # Riot 客户端换文件是「写新的、删旧的、改名」三步，稍等它做完再看（每一步都会再叫醒一次）
            else:
                time.sleep(LOCALE_CHECK_SECONDS)

    def status(self) -> str:
        if self.last_error:
            return self.last_error
        cur = read_game_locale()
        if cur is None:
            return "没找到英雄联盟的语言设置（游戏装了吗？）"
        if self.enabled:
            if self.changed_while_client_open:
                return "已改成简体中文，客户端重开一次后生效"
            return "游戏语言：简体中文（第一次会提示下载语音包）" if cur == ZH_LOCALE else "正在改成简体中文…"
        if self.changed_while_client_open:
            return f"已恢复成 {cur}，客户端重开一次后生效"
        return f"游戏语言：{cur}（未汉化）"


# ----------------------------------------------------------------------------
ACCEPT_POLL_SECONDS = 1       # 找到对局的确认框只有 10 秒左右，主循环 3 秒一次太慢，单独一个线程每秒看一眼
ACCEPT_INGAME_SECONDS = 5     # 对局中隔这么久才看一眼（见 AutoAccepter._loop）


class AutoAccepter:
    """自动接受对局：找到对局弹出确认框时替玩家点「接受」。用的是客户端自己的接口（和手点一样），
    已经点过接受 / 拒绝的不再动；关掉开关立刻停"""

    def __init__(self, config: dict, companion):
        self.config, self.companion = config, companion
        self.last_try = 0.0
        self.last_look = 0.0
        threading.Thread(target=self._loop, daemon=True, name="auto-accept").start()

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("auto_accept"))

    def set_enabled(self, on: bool) -> None:
        self.config["auto_accept"] = bool(on)
        save_config(self.config)
        logger.info("自动接受对局：已开启" if on else "自动接受对局：已关闭")

    def _loop(self):
        while True:
            time.sleep(ACCEPT_POLL_SECONDS)
            lcu = self.companion.lcu
            if not self.enabled or lcu is None:
                continue
            # 对局中（含读条）不会弹确认框，客户端这时候又最忙：不用每秒问，隔 ACCEPT_INGAME_SECONDS 秒看一眼就行。
            # 还是要看：「对局中」是主循环记的，它正忙着别的（比如上报）时会晚一点才知道对局结束了
            now = time.time()
            busy = self.companion.current_game_id and self.companion.last_phase in IN_GAME_PHASES
            if busy and now - self.last_look < ACCEPT_INGAME_SECONDS:
                continue
            self.last_look = now
            try:
                self.check(lcu)
            except Exception as e:
                logger.debug(f"自动接受对局：{e}")

    def check(self, lcu) -> bool:
        """确认框开着、自己还没点（接受 / 拒绝都没点）→ 马上替他点接受。点完 3 秒内不重复点"""
        if time.time() - self.last_try < 3:
            return False
        rc = lcu.get("/lol-matchmaking/v1/ready-check", timeout=3) or {}
        if rc.get("state") != "InProgress" or rc.get("playerResponse") != "None":
            return False
        self.last_try = time.time()
        lcu.post("/lol-matchmaking/v1/ready-check/accept", timeout=5)
        logger.info("找到对局，已自动接受")
        return True


# ----------------------------------------------------------------------------
# 海克斯助手（v1.8.0）：海克斯大乱斗三选一出来时（自动发现，或者按热键），截下三张卡的标题发给机器人认，
# 机器人回每张卡的梯队和排名，窗口那边把它标在卡片上方（AramOverlay）。
# 找游戏窗口、标题位置的比例参考了 Nyx0ra/lol-aram-mayhem-hextech-helper（MIT）的 window_layout.py
# ----------------------------------------------------------------------------
ARAM_MODES = {"KIWI", "KIWI_JADE"}          # 海克斯大乱斗的模式名
ARAM_QUEUES = {2400, 2410, 3270}            # 和机器人那边认的一样（config.py 的 QUEUE_LABELS）。3270 在 OC1 实际见过
ARAM_MODE_WAIT = 120                        # 客户端没给模式名、队列编号也不认识：每 5 秒再读一次，最多读这么久
ARAM_HOTKEY_DEFAULT = "F6"
ARAM_HOTKEYS = {f"F{n}": 0x6F + n for n in range(1, 13)}        # 配置文件里 aram_hotkey 可以改成 F1–F12
# 三张卡的中线 ÷ 画面宽（按 16:9 的画面算）。标题在卡片里的高低，不同版本 / 分辨率下差着 1% 屏高左右
# （hextech-helper 的截图里标题中心在 40.0% 屏高，Riot 客户端 16.22 实测在 41.1%），
# 所以不截固定的一窄条，而是截高一点的一条（37.2%–45.8%），在里面自己找标题那一行
ARAM_CARD_CENTERS = (0.3115, 0.5, 0.6885)
# 四张卡的中线（v1.13.0）。嘉宾是「音乐大师 烬」的局里每次都是四选一：卡片大小、间距、上下位置和三张时一样，
# 只是多了一张，整组仍然左右居中。数是从一张裁过的视频截图上量的（拿底部那个蓝色按钮当尺子，和 1080p 的三选一对比），
# 误差约 ±0.3% 画面宽，比 13.5% 宽的标题条小得多
ARAM_CARD_CENTERS_4 = (0.214, 0.405, 0.595, 0.786)
ARAM_CARD_COUNTS = (3, 4)                   # 卡片可能有几张；先试的排前面
ARAM_COUNT_WORDS = {3: "三", 4: "四"}
ARAM_BAND_TOP, ARAM_BAND_W, ARAM_BAND_H = 0.372, 0.135, 0.086
ARAM_COOLDOWN = 0.7                         # 两次手动识别最少隔这么久（按住不放、连按）
ARAM_SCAN_SECONDS = 0.35                    # 自动识别：对局中每隔这么久看一眼三张卡标题的位置
ARAM_RECHECK_SECONDS = 1.5                  # 两次上传最少隔这么久（重掷、鼠标悬停都会让画面变）
_ARAM_WIN = None


def _aram_win():
    """这一节用到的 Windows 接口。单独开一份 user32 / gdi32 并声明参数类型：
    64 位系统上窗口句柄不声明会被截成 32 位；也不影响文件里其它地方对 ctypes.windll 的调用"""
    global _ARAM_WIN
    if _ARAM_WIN is None:
        import ctypes
        from ctypes import wintypes
        import types
        u, g = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32", use_last_error=True)

        def bind(dll, name, res, *args):
            fn = getattr(dll, name)
            fn.restype, fn.argtypes = res, list(args)
            return fn

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]
        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]
        ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        H, B, I, U = wintypes.HWND, wintypes.BOOL, ctypes.c_int, wintypes.UINT
        HDC = wintypes.HDC
        _ARAM_WIN = types.SimpleNamespace(
            ctypes=ctypes, wintypes=wintypes, BITMAPINFOHEADER=BITMAPINFOHEADER,
            FindWindowW=bind(u, "FindWindowW", H, wintypes.LPCWSTR, wintypes.LPCWSTR),
            GetForegroundWindow=bind(u, "GetForegroundWindow", H),
            GetAsyncKeyState=bind(u, "GetAsyncKeyState", ctypes.c_short, I),
            IsIconic=bind(u, "IsIconic", B, H), IsWindowVisible=bind(u, "IsWindowVisible", B, H),
            GetClientRect=bind(u, "GetClientRect", B, H, ctypes.POINTER(wintypes.RECT)),
            ClientToScreen=bind(u, "ClientToScreen", B, H, ctypes.POINTER(wintypes.POINT)),
            GetDC=bind(u, "GetDC", HDC, H), ReleaseDC=bind(u, "ReleaseDC", I, H, HDC),
            RegisterHotKey=bind(u, "RegisterHotKey", B, H, I, U, U),
            UnregisterHotKey=bind(u, "UnregisterHotKey", B, H, I),
            PeekMessageW=bind(u, "PeekMessageW", B, ctypes.POINTER(wintypes.MSG), H, U, U, U),
            GetAncestor=bind(u, "GetAncestor", H, H, U),
            GetWindowRect=bind(u, "GetWindowRect", B, H, ctypes.POINTER(wintypes.RECT)),
            GetClassNameW=bind(u, "GetClassNameW", I, H, wintypes.LPWSTR, I),
            ENUMPROC=ENUMPROC, EnumWindows=bind(u, "EnumWindows", B, ENUMPROC, wintypes.LPARAM),
            MonitorFromRect=bind(u, "MonitorFromRect", wintypes.HANDLE, ctypes.POINTER(wintypes.RECT), wintypes.DWORD),
            GetMonitorInfoW=bind(u, "GetMonitorInfoW", B, wintypes.HANDLE, ctypes.c_void_p), MONITORINFO=MONITORINFO,
            GetWindowLongW=bind(u, "GetWindowLongW", wintypes.LONG, H, I),
            SetWindowLongW=bind(u, "SetWindowLongW", wintypes.LONG, H, I, wintypes.LONG),
            SetWindowPos=bind(u, "SetWindowPos", B, H, H, I, I, I, I, U),
            CreateCompatibleDC=bind(g, "CreateCompatibleDC", HDC, HDC),
            CreateCompatibleBitmap=bind(g, "CreateCompatibleBitmap", wintypes.HBITMAP, HDC, I, I),
            SelectObject=bind(g, "SelectObject", wintypes.HGDIOBJ, HDC, wintypes.HGDIOBJ),
            BitBlt=bind(g, "BitBlt", B, HDC, I, I, I, I, HDC, I, I, wintypes.DWORD),
            GetDIBits=bind(g, "GetDIBits", I, HDC, wintypes.HBITMAP, U, U, ctypes.c_void_p, ctypes.c_void_p, U),
            DeleteObject=bind(g, "DeleteObject", B, wintypes.HGDIOBJ), DeleteDC=bind(g, "DeleteDC", B, HDC))
    return _ARAM_WIN


def process_elevated(pid: int) -> bool | None:
    """这个进程是不是以管理员身份在跑。True / False；查不了（多半就是因为它权限比我们高）返回 None"""
    import ctypes
    from ctypes import wintypes
    k, a = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    k.OpenProcess.restype, k.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    a.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    a.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    handle = k.OpenProcess(0x1000, False, int(pid))           # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        token = wintypes.HANDLE()
        if not a.OpenProcessToken(handle, 0x0008, ctypes.byref(token)):      # TOKEN_QUERY
            return None
        try:
            value, size = wintypes.DWORD(0), wintypes.DWORD(0)
            if not a.GetTokenInformation(token, 20, ctypes.byref(value), 4, ctypes.byref(size)):   # TokenElevation
                return None
            return bool(value.value)
        finally:
            k.CloseHandle(token)
    finally:
        k.CloseHandle(handle)


def game_blocks_keys() -> bool:
    """游戏是不是以比插件高的权限在跑。是的话，游戏窗口在最前面时系统不让插件看到按键（按住 Tab 就没反应）"""
    try:
        import ctypes
        from ctypes import wintypes
        hwnd = find_game_window()
        if not hwnd or process_elevated(os.getpid()) is not False:
            return False                                  # 没在对局里，或者插件自己就是管理员权限：没这个问题
        pid = wintypes.DWORD(0)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        # 只在确定是管理员身份时才算：反作弊护着游戏进程，常常查不了（None），查不了不等于它权限比我们高。
        # 查不了的情况由侧栏看实际情况来判断（AramPanel._watch_input）
        return bool(pid.value) and process_elevated(pid.value) is True
    except Exception:
        return False


def find_game_window() -> int:
    """对局的游戏窗口（不是大厅）。没在对局里就是 0"""
    return int(_aram_win().FindWindowW("RiotWindowClass", "League of Legends (TM) Client") or 0)


def game_layout() -> dict | None:
    """游戏窗口在最前面时，返回它画面在屏幕上的位置：
    {"hwnd", "client": (左, 上, 宽, 高), "content": 同样四个数，超宽屏上是中间那块 16:9}。
    不在最前面、最小化了、没开游戏都返回 None——这时既截不到卡片，标注也没地方放"""
    w = _aram_win()
    hwnd = find_game_window()
    if not hwnd or hwnd != int(w.GetForegroundWindow() or 0) or w.IsIconic(hwnd) or not w.IsWindowVisible(hwnd):
        return None
    rect = w.wintypes.RECT()
    if not w.GetClientRect(hwnd, w.ctypes.byref(rect)):
        return None
    a, b = w.wintypes.POINT(rect.left, rect.top), w.wintypes.POINT(rect.right, rect.bottom)
    if not (w.ClientToScreen(hwnd, w.ctypes.byref(a)) and w.ClientToScreen(hwnd, w.ctypes.byref(b))):
        return None
    width, height = b.x - a.x, b.y - a.y
    if width < 320 or height < 200:
        return None
    cw = min(width, round(height * 16 / 9))
    return {"hwnd": hwnd, "client": (a.x, a.y, width, height), "content": (a.x + (width - cw) // 2, a.y, cw, height)}


def aram_centers(count: int = 3) -> tuple:
    """一共 count 张卡时，每张卡的中线 ÷ 画面宽"""
    return ARAM_CARD_CENTERS_4 if count == 4 else ARAM_CARD_CENTERS


def aram_band_rect(layout: dict, slot: int, count: int = 3) -> tuple[int, int, int, int]:
    """一共 count 张卡时，第 slot 张（从 0 数）标题所在的那一条在屏幕上的位置 (左, 上, 宽, 高)。
    比标题本身高，里面还会有标题下面的小标签"""
    left, top, cw, ch = layout["content"]
    width = max(8, int(cw * ARAM_BAND_W))
    return (left + int(cw * aram_centers(count)[slot]) - width // 2, top + int(ch * ARAM_BAND_TOP),
            width, max(8, int(ch * ARAM_BAND_H)))


def aram_find_title(bgra: bytes, width: int, height: int) -> tuple[int, int] | None:
    """在一条截图里找标题那一行，返回 (上, 下) 两个行号；找不到返回 None。
    卡片里从上到下是：标题（大字）、一排小标签（「伤害」「功能」）、说明文字。标题是这一条里最靠上的、够高的一行亮字"""
    gray = bgra[1::4]
    step = max(1, width // 160)
    rows = [gray[y * width:(y + 1) * width:step] for y in range(height)]
    sample = b"".join(rows[::max(1, height // 40)])
    order = sorted(sample)
    bg, hi = order[len(order) // 2], order[len(order) - 1 - len(order) // 200]
    if hi - bg < 60 or bg > 80:
        return None
    table = bytes(1 if v > bg + (hi - bg) * 0.55 else 0 for v in range(256))
    masks = [r.translate(table) for r in rows]
    sw = len(masks[0])
    # 这一条的两边可能带进卡片的亮边框：从上到下一直亮着的那些列不是字，先去掉（不然每一行都「有亮点」）
    column = [sum(m[x] for m in masks) for x in range(sw)]
    keep = bytes(0 if column[x] > height * 0.6 else 1 for x in range(sw))
    need = max(2, sw // 60)
    on = [sum(a & b for a, b in zip(m, keep)) >= need for m in masks]
    runs, start = [], None
    for y in range(height + 1):
        lit = y < height and on[y]
        if lit and start is None:
            start = y
        elif not lit and start is not None:
            if runs and start - runs[-1][1] <= max(1, height // 45):      # 一个字上下两半之间断了一两行：算同一行
                runs[-1][1] = y
            else:
                runs.append([start, y])
            start = None
    for top, bottom in runs:
        if height * 0.13 <= bottom - top <= height * 0.45:               # 标题字高约占这一条的四分之一；小标签更矮
            return top, bottom
    return None


def aram_title_shots(layout: dict, counts=(3,)) -> dict:
    """把 counts 里每种排法（三张 / 四张）的标题都截下来：{张数: ([(像素, 宽, 高)], 每条的指纹, 有几条看着像卡片标题)}。
    各种排法的标题条都在同一个高度上，所以只截一次（一整条横幅），再按位置切开：三张和四张都要看时也不多截"""
    rects = {n: [aram_band_rect(layout, slot, n) for slot in range(n)] for n in counts}
    every = [r for rs in rects.values() for r in rs]
    left, right = min(r[0] for r in every), max(r[0] + r[2] for r in every)
    top, height = every[0][1], every[0][3]
    strip, stride = grab_screen(left, top, right - left, height), (right - left) * 4
    out = {}
    for n, rs in rects.items():
        shots, bits, looks = [], [], 0
        for x, _, width, _ in rs:
            x0 = (x - left) * 4
            raw = b"".join(strip[y * stride + x0:y * stride + x0 + width * 4] for y in range(height))
            shot, ok, sig = aram_title_cut(raw, width, height)
            shots.append(shot)
            bits.append(sig)
            looks += bool(ok)
        out[n] = (shots, tuple(bits), looks)
    return out


def aram_title_shot(layout: dict, slot: int, count: int = 3) -> tuple[tuple, bool, tuple]:
    """只截一张卡的标题：返回 ((像素, 宽, 高), 像不像卡片标题, 指纹)"""
    left, top, width, height = aram_band_rect(layout, slot, count)
    return aram_title_cut(grab_screen(left, top, width, height), width, height)


def aram_title_cut(raw: bytes, width: int, height: int) -> tuple[tuple, bool, tuple]:
    """一条截好的标题条：返回 ((像素, 宽, 高), 像不像卡片标题, 指纹)。
    找到标题行就只留那一行（上下各留一点边），发给机器人的也只是这一行；找不到就整条算作「不像」"""
    found = aram_find_title(raw, width, height)
    if found is None:
        looks, sig = aram_fingerprint(raw, width, height)
        return (raw, width, height), False, sig
    pad = max(2, int((found[1] - found[0]) * 0.4))
    y0, y1 = max(0, found[0] - pad), min(height, found[1] + pad)
    crop = raw[y0 * width * 4:y1 * width * 4]
    looks, sig = aram_fingerprint(crop, width, y1 - y0)
    return (crop, width, y1 - y0), looks, sig


def grab_screen(left: int, top: int, width: int, height: int) -> bytes:
    """截屏幕上一块，返回 BGRA 像素（从上到下）。只用系统自带的 GDI，游戏要是无边框 / 窗口模式才截得到"""
    w = _aram_win()
    screen = w.GetDC(None)
    mem = w.CreateCompatibleDC(screen)
    bmp = w.CreateCompatibleBitmap(screen, width, height)
    old = w.SelectObject(mem, bmp)
    try:
        if not w.BitBlt(mem, 0, 0, width, height, screen, left, top, 0x00CC0020 | 0x40000000):   # SRCCOPY | CAPTUREBLT
            raise OSError("截屏失败")
        w.SelectObject(mem, old)                 # GetDIBits 要求位图没被选进任何 DC
        hdr = w.BITMAPINFOHEADER(w.ctypes.sizeof(w.BITMAPINFOHEADER), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = w.ctypes.create_string_buffer(width * height * 4)
        if w.GetDIBits(mem, bmp, 0, height, buf, w.ctypes.byref(hdr), 0) != height:
            raise OSError("读取截屏失败")
        return buf.raw
    finally:
        w.SelectObject(mem, old)
        w.DeleteObject(bmp)
        w.DeleteDC(mem)
        w.ReleaseDC(None, screen)


def png_gray(bgra: bytes, width: int, height: int) -> bytes:
    """BGRA 像素 -> 灰度 PNG（只取绿色通道，认字够用，一条标题才几 KB）"""
    import struct
    import zlib
    gray = bgra[1::4]
    rows = b"".join(b"\x00" + gray[y * width:(y + 1) * width] for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


def aram_fingerprint(bgra: bytes, width: int, height: int) -> tuple[bool, tuple]:
    """一条标题截图的「指纹」：(看着像不像卡片标题, (亮点图, 亮点个数))。
    卡片标题的样子很固定：一大片很暗的卡片底色，正中间一行亮的字。只用来在本机便宜地判断
    「三选一是不是出来了 / 字换没换」，真正认字还是交给机器人。纯 Python，一条不到 1 毫秒"""
    gray = bgra[1::4]
    step = max(1, width // 120)                      # 缩到宽 120 左右再算
    rows = [gray[y * width:(y + 1) * width:step] for y in range(0, height, step)]
    small = b"".join(rows)
    n, sw, sh = len(small), len(rows[0]), len(rows)
    if n < 64:
        return False, (b"", 0)
    order = sorted(small)
    bg, hi = order[n // 2], order[n - 1 - n // 100]  # 底色（中位数）、字的亮度（最亮的 1%）
    thr = bg + (hi - bg) * 0.5
    mask = small.translate(bytes(1 if v > thr else 0 for v in range(256)))      # 每个点：比阈值亮是 1
    total = sum(mask)
    near_bg = sum(small.translate(bytes(1 if abs(v - bg) <= 22 else 0 for v in range(256)))) / n
    looks = hi - bg >= 60 and bg <= 80 and 0.012 <= total / n <= 0.42 and near_bg >= 0.5
    if looks:
        # 标题是居中的一行字：亮点的重心在正中间，最上最下各 1/8 的行基本没有亮点。
        # 地形、技能特效这些亮点位置是随机的。用真实截图校准：标题 12/12 通过，游戏画面别处的误判从 29% 降到 1% 左右
        col_sums = [sum(mask[x::sw]) for x in range(sw)]
        row_sums = [sum(mask[y * sw:(y + 1) * sw]) for y in range(sh)]
        cx = sum(i * c for i, c in enumerate(col_sums)) / total / max(1, sw - 1)
        cy = sum(i * c for i, c in enumerate(row_sums)) / total / max(1, sh - 1)
        k = max(1, sh // 8)
        margin = (sum(row_sums[:k]) + sum(row_sums[-k:])) / total
        looks = 0.38 <= cx <= 0.62 and 0.3 <= cy <= 0.7 and margin <= 0.12
    return looks, (mask, total)


# ----------------------------------------------------------------------------
# 本机认字：三选一的卡片标题在自己电脑上认，不用把截图传给机器人，也不用等网络
# ----------------------------------------------------------------------------
ARAM_OCR_MODEL = "assets/ocr/ch_PP-OCRv4_rec_infer.onnx"
ARAM_LOCAL_RECHECK = 0.3        # 本机认一次只要几十毫秒：两次之间隔这么久就够了
ARAM_TIER_ORDER = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4}
_ARAM_NORM_RE = re.compile(r"[\s·•:：!！?？\-—_'’`\".,，。、()（）\[\]【】<>《》/\\|]+")


def resource_path(rel: str) -> Path:
    """随插件带着的文件在哪：打包成 exe 时在解包目录里，用源码跑时在脚本旁边"""
    return Path(getattr(sys, "_MEIPASS", "") or Path(__file__).resolve().parent) / rel


class LocalOcr:
    """PP-OCRv4 的文字识别模型（中英文），用 onnxruntime 在 CPU 上跑。输入一行字的图，输出是哪些字。
    需要 numpy 和 onnxruntime 两个库：打包好的 exe 里自带；用源码跑要自己 pip install。
    库或模型不在时 ready 一直是 False，插件照旧把截图交给机器人认"""

    def __init__(self):
        self.session = None
        self.error = ""
        self.lock = threading.Lock()
        self.np = None
        self.input = ""
        self.chars: list = []

    @property
    def ready(self) -> bool:
        return self.session is not None

    def load(self) -> bool:
        """加载模型（要零点几秒，别在界面线程里调）。成功返回 True；失败记下原因，以后不再试"""
        with self.lock:
            if self.session is not None:
                return True
            if self.error:
                return False
            try:
                import numpy as np
                import onnxruntime as ort
                path = resource_path(ARAM_OCR_MODEL)
                if not path.exists():
                    raise FileNotFoundError(f"没有模型文件 {path.name}")
                ort.set_default_logger_severity(3)
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 2        # 只认三小条，别和游戏抢 CPU
                opts.inter_op_num_threads = 1
                session = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
                chars = session.get_modelmeta().custom_metadata_map.get("character", "").splitlines()
                if len(chars) < 100:
                    raise RuntimeError("识别模型里没有字表")
                self.np, self.input, self.chars = np, session.get_inputs()[0].name, ["", *chars, " "]   # 0 号是空白
                self.session = session
                return True
            except Exception as e:
                self.error = f"{type(e).__name__} {str(e)[:160]}"
                return False

    def _resize(self, gray, out_w: int):
        """把一行字缩放到高 48、宽 out_w。缩小时按缩小的倍数把取样范围放宽（不然 4K 屏上的字缩下来会缺笔画）"""
        np = self.np

        def weights(src: int, dst: int):
            scale = src / dst
            support = max(1.0, scale)
            centers = (np.arange(dst, dtype=np.float32) + 0.5) * scale
            w = 1.0 - np.abs((np.arange(src, dtype=np.float32)[None, :] + 0.5 - centers[:, None]) / support)
            w = np.clip(w, 0.0, None)
            return w / w.sum(axis=1, keepdims=True)
        h, w = gray.shape
        return weights(h, 48) @ gray.astype(np.float32) @ weights(w, out_w).T

    def line(self, gray) -> tuple[str, float]:
        """gray：二维 uint8 数组，一行字。返回 (文字, 平均把握)"""
        np = self.np
        h, w = gray.shape
        if h < 4 or w < 4:
            return "", 0.0
        rw = max(8, min(1600, int(math.ceil(48 * w / h))))
        img = (self._resize(gray, rw) / 255.0 - 0.5) / 0.5
        canvas = np.zeros((1, 3, 48, max(320, rw)), dtype=np.float32)     # 右边补黑到至少 320 宽，和训练时一样
        canvas[0, :, :, :rw] = img
        probs = self.session.run(None, {self.input: canvas})[0][0]          # (时间步, 字表大小)
        idx, conf = probs.argmax(axis=1).tolist(), probs.max(axis=1).tolist()
        out, scores, prev = [], [], 0
        for i, p_ in zip(idx, conf):
            if i != prev and i != 0:                 # 相邻重复的合并，空白的去掉
                out.append(self.chars[i] if i < len(self.chars) else "")
                scores.append(p_)
            prev = i
        return "".join(out).strip(), (sum(scores) / len(scores) if scores else 0.0)

    def text_lines(self, gray) -> list:
        """把标题条里有字的那几行框出来：字是亮的、卡片底是暗的。返回 [(上, 下, 左, 右)]，从上到下"""
        np = self.np
        h, w = gray.shape
        bg, hi = float(np.median(gray)), float(np.percentile(gray, 99.5))
        if hi - bg < 45:                              # 整条差不多一个颜色：没有字
            return []
        mask = gray > bg + (hi - bg) * 0.5
        rows = mask.sum(axis=1) >= max(2, w // 200)
        runs, start = [], None
        for y in range(h + 1):
            on = y < h and bool(rows[y])
            if on and start is None:
                start = y
            elif not on and start is not None:
                runs.append((start, y))
                start = None
        if not runs:
            return []
        merged = [list(runs[0])]
        for a, b in runs[1:]:                         # 一个字的上下两半中间断一两行，并回去
            if a - merged[-1][1] <= max(1, h // 40):
                merged[-1][1] = b
            else:
                merged.append([a, b])
        tall = max(b - a for a, b in merged)
        boxes = []
        for a, b in merged:
            if b - a < max(6, tall * 0.55):           # 比最高那行矮很多的是杂点、边框
                continue
            cols = np.where(mask[a:b].sum(axis=0) > 0)[0]
            if len(cols) < 4:
                continue
            pad_y, pad_x = max(2, (b - a) // 4), max(4, (b - a) // 2)
            boxes.append((max(0, a - pad_y), min(h, b + pad_y), max(0, int(cols[0]) - pad_x), min(w, int(cols[-1]) + 1 + pad_x)))
        return boxes[:3]

    def read(self, bgra: bytes, width: int, height: int, enough=None) -> list:
        """一条标题截图（BGRA 像素）-> 几种读法 [(文字, 把握)]：按行框出来读的、整条直接读的。哪种对得上名字用哪种。
        enough(文字)：按行读出来的已经够用了（比如和某个名字一字不差）就返回 True，整条那一遍就不读了，省一半时间"""
        np = self.np
        if width < 8 or height < 8 or len(bgra) < width * height * 4:
            return []
        # 只取绿色通道，和传给机器人时一样
        gray = np.ascontiguousarray(np.frombuffer(bgra, dtype=np.uint8, count=width * height * 4).reshape(height, width, 4)[:, :, 1])
        reads = []
        boxes = self.text_lines(gray)
        if boxes:
            parts = [self.line(np.ascontiguousarray(gray[t:b, l:r])) for t, b, l, r in boxes]
            parts = [x for x in parts if x[0]]
            if parts:
                reads.append(("".join(x[0] for x in parts), sum(x[1] for x in parts) / len(parts)))
                if len(parts) > 1:                    # 英文名字折成两行时中间要有空格
                    reads.append((" ".join(x[0] for x in parts), sum(x[1] for x in parts) / len(parts)))
                if enough is not None and any(enough(text) for text, _ in reads):
                    return reads
        whole = self.line(gray)
        if whole[0]:
            reads.append(whole)
        return reads


LOCAL_OCR = LocalOcr()


def ocr_selftest() -> int:
    """--ocr-selftest：打包以后检查认字模型和运行库是不是都带上了、能不能跑。能跑返回 0"""
    started = time.time()
    if not LOCAL_OCR.load():
        print(f"OCR FAIL: {LOCAL_OCR.error}")
        return 1
    reads = LOCAL_OCR.read(bytes(260 * 92 * 4), 260, 92)       # 一条全黑的图：应该什么都读不到
    print(f"OCR OK: {len(LOCAL_OCR.chars)} chars, load {time.time() - started:.2f}s, blank -> {reads}")
    return 0 if not reads else 1


def net_selftest() -> int:
    """--net-selftest：打包以后检查连机器人的 HTTPS 走不走得通（v1.17.5）。只问首页，不带令牌、不读配置。
    两样都试：平时的证书设置（系统的根证书 + 自带的两张）；只靠自带的两张（一台系统里没有 Let's Encrypt 根证书的电脑就是这样）。
    平时的那样通了就返回 0——对面回什么状态码都算通（证书验过了、话传到了）；只靠自带的不通只提醒，
    机器人哪天换了别家的证书就会这样。打包机的控制台不是 UTF-8，所以只打英文"""
    def ask(label: str, context) -> bool:
        started = time.time()
        opener = _make_opener({}, context)               # 直连，不看系统代理
        req = urllib.request.Request(SERVER_URL + "/", headers={"User-Agent": f"tuoz1-companion/{VERSION}"})
        try:
            with opener.open(req, timeout=20) as resp:
                status = resp.status
        except urllib.error.HTTPError as e:
            status = e.code
        except Exception as e:
            why = f"{type(e).__name__}: {getattr(e, 'reason', e)}".encode("ascii", "replace").decode()[:300]
            print(f"NET FAIL ({label}): {SERVER_URL} -> {why}")
            return False
        url = urllib.parse.urlsplit(SERVER_URL)
        addr = _GOOD_ADDR.get((url.hostname, url.port or 443))
        family = "IPv6" if addr and ":" in str(addr[0]) else "IPv4" if addr else "?"
        print(f"NET OK ({label}): {SERVER_URL} -> HTTP {status}, {family}, {time.time() - started:.2f}s")
        return True

    print(f"python {sys.version.split()[0]}, {ssl.OPENSSL_VERSION}")
    normal = ask("system + bundled roots", _tls_context())
    only = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    only.load_verify_locations(cadata=EXTRA_ROOTS_PEM)
    if not ask("bundled roots only", only):
        print("NET WARN: the bot's certificate does not chain to the bundled roots any more")
    return 0 if normal else 1


def aram_norm(text) -> str:
    return _ARAM_NORM_RE.sub("", str(text or "")).lower()


def aram_table_index(table: dict, local_names: dict | None = None) -> dict:
    """把机器人给的整张海克斯表整理成认名字用的样子。
    names：[(海克斯编号, "zh" / "en" / "local", 去掉标点的名字, 原样去空格的名字)]；exact：去掉标点的名字 -> names 里的下标。
    local_names：{海克斯编号: 玩家自己客户端里的名字}。机器人只有大陆简体和英文两套名字，别的语言是另一套译名
    （马来西亚简体的「钝击」就是大陆的「大力」），得照玩家客户端里的叫法才对得上；显示时也用这个叫法"""
    cards = {str(k): v for k, v in (table.get("cards") or {}).items() if isinstance(v, dict)}
    names, exact, local = [], {}, {}

    def add(aid, lang, name):
        norm = aram_norm(name)
        if norm:
            exact.setdefault(norm, []).append(len(names))
            names.append((aid, lang, norm, "".join(str(name).split()).lower()))
    for aid, card in cards.items():
        add(aid, "zh", card.get("name_zh"))
        add(aid, "en", card.get("name_en"))
        mine = str((local_names or {}).get(aid) or "").strip()
        if mine and aram_norm(mine) not in (aram_norm(card.get("name_zh")), aram_norm(card.get("name_en"))):
            local[aid] = mine
            add(aid, "local", mine)
    floor = table.get("min_score")
    return {"cards": cards, "names": names, "exact": exact, "local": local,
            "prefer": {aid for aid, card in cards.items() if card.get("source") == "champion"},
            "min_score": float(floor) if isinstance(floor, (int, float)) else 0.6}


def aram_match(text: str, index: dict) -> tuple:
    """读到的字是哪个海克斯：(编号, 相似度, "zh" / "en")；对不上是 (None, 分数, "")。和机器人上是同一套规则"""
    t = aram_norm(text)
    raw = "".join(str(text or "").split()).lower()
    if not t:
        return None, 0.0, ""
    prefer, best = index["prefer"], (None, 0.0, "")
    hits = index["exact"].get(t)
    if hits:                                          # 一字不差（绝大多数时候走这里）
        for i in hits:
            aid, lang, _, name_raw = index["names"][i]
            # 「罪恶快感」和「罪恶快感！」是两个海克斯，去掉标点后一样：连标点都一样的那个优先
            score = 1.0 + (0.01 if name_raw == raw else 0.0) + (0.015 if aid in prefer else 0.0)
            if score > best[1]:
                best = (aid, score, lang)
        return best[0], min(best[1], 1.0), best[2]
    if len(t) < 2:
        return None, 0.0, ""                          # 只读到一个字：不猜
    matcher = difflib.SequenceMatcher()
    matcher.set_seq2(t)
    for aid, lang, norm, _ in index["names"]:
        matcher.set_seq1(norm)
        score = 0.0
        if matcher.real_quick_ratio() >= 0.5 and matcher.quick_ratio() >= 0.5:
            score = matcher.ratio()
        if len(norm) >= 3 and norm in t and len(norm) / len(t) >= 0.5:
            score = max(score, 0.92)                  # 多读了旁边的字（标签、边框当成了字）：名字整个包含在里面就算对上
        if score <= 0:
            continue
        if aid in prefer:
            score += 0.015
        if score > best[1]:
            best = (aid, score, lang)
    if best[1] < index["min_score"]:
        return None, best[1], ""
    return best[0], min(best[1], 1.0), best[2]


def aram_local_cards(reads_per_card: list, index: dict) -> list:
    """三张卡各自的几种读法 -> 和机器人回的一样格式的三张卡的结果（并标出推荐的那张）"""
    cards = []
    for slot, reads in enumerate(reads_per_card):
        card = {"slot": slot, "matched": False, "text": ""}
        if not reads:
            card["error"] = "no_text"
            cards.append(card)
            continue
        best = (None, 0.0, "", "")
        for text, _conf in reads:
            aid, score, lang = aram_match(text, index)
            if aid and score > best[1]:
                best = (aid, score, lang, text)
        card["text"] = (best[3] or reads[0][0])[:40]
        if not best[0]:
            card["error"] = "unknown_name"
            cards.append(card)
            continue
        data = dict(index["cards"][best[0]])
        if best[2] == "en":                           # 卡片是英文的：名字和天胡搭档都用英文
            data["name"] = data.get("name_en") or data.get("name")
            if data.get("combos"):
                data["combos"] = [{**c, "with": c.get("with_en") or c.get("with")} for c in data["combos"] if isinstance(c, dict)]
        elif best[2] == "local":                      # 对上的是玩家客户端里的叫法：名字和天胡搭档都用这套叫法
            local = index.get("local") or {}
            data["name"] = local.get(best[0]) or data.get("name")
            if data.get("combos"):
                data["combos"] = [{**c, "with": local.get(str(c.get("with_id"))) or c.get("with")} for c in data["combos"] if isinstance(c, dict)]
        card.update({"matched": True, "score": round(best[1], 3), **data})
        cards.append(card)

    def order(c):
        # 先比梯队；梯队一样时这个英雄自己的数据优先，再比排名
        tier = ARAM_TIER_ORDER.get(str(c.get("tier") or "").upper(), len(ARAM_TIER_ORDER))
        src = {"champion": 0, "global": 1}.get(c.get("source"), 2)
        return tier, src, c["rank"] if isinstance(c.get("rank"), (int, float)) else 10 ** 6
    ranked = sorted((c for c in cards if c["matched"] and c.get("source") != "none"), key=order)
    for c in cards:
        c["best"] = bool(ranked) and c is ranked[0]
        if c["best"]:
            c["trap"] = False                          # 三张里最好的那张不再标陷阱
    return cards


def aram_same(a, b) -> bool:
    """两次截的三条标题是不是同样的字：每一条亮点位置不一样的地方都不到亮点数的四分之一。
    故意比得细：重掷只换一张卡、新旧名字长短差不多时也要看得出来；宁可多重认一次，也不能留着旧的标注"""
    if a is None or b is None or len(a) != len(b):
        return False
    for (mask_a, n_a), (mask_b, n_b) in zip(a, b):
        if len(mask_a) != len(mask_b):
            return False
        diff = bin(int.from_bytes(mask_a, "big") ^ int.from_bytes(mask_b, "big")).count("1")
        if diff > 0.25 * max(1.0, (n_a + n_b) / 2):
            return False
    return True


ARAM_PANEL_HIDE_AT = 40         # 游戏内时间到了这么多秒，攻略侧栏收起（读条可能只有十来秒，AI 还没写完，进了游戏接着看）
ARAM_PEEK_VK = 0x09             # 收起以后按住这个键（Tab，也就是游戏里看计分板的键）再看一眼攻略侧栏
# 海克斯什么时候能选（用来判断「现在有没有待选的」。等级和死没死都从游戏自己的本地只读接口读）：
# - 按等级：第一次开局就能选，之后升到 7、11、15 级各解锁一次；「世界赛」嘉宾把等级上限提到 21 级，21 级再多一次
# - 不按等级：「KDA」嘉宾集满四张卡以后，下一次死亡后可以额外再选一个
# - 一局只会有一个嘉宾，所以一局最多选五次
# - 「音乐大师 烬」嘉宾（2026-11）：这一局每次都是四选一，不是三选一（卡片的位置见 ARAM_CARD_CENTERS_4）。
#   它改不改「一局能选几次」还不知道，下面两个数先不动
# - 卡片什么时候出来：解锁以后要等到死亡才出来；或者复活后人还在泉水时正好升到那一级，也会出来。
#   所以会攒着，死一回连选两个（比如 7 级和 11 级的一起选）
# 所以卡片只可能在这几种时候出现在屏幕上，插件只在这些时候才截图去找（见 AramAssistant._may_pick）：
#   开局头几分钟、第一次还没选；人死着，以及复活后一小会儿（还在泉水）；刚升到解锁的那一级；
#   标注过的卡片刚消失不久（可能只是收起来了，或者马上出攒着的下一组）。
# 别的时候卡片不可能在屏幕上，完全不截图。问不到等级 / 死活时退回老办法（一直截），手动按热键随时可用
ARAM_PICK_LEVELS = (1, 7, 11, 15, 21)
ARAM_PICK_MAX = 5               # 一局最多能选几次：普通的四次 + 嘉宾带来的一次（21 级那次，或者 KDA 额外的那次）
ARAM_FOUNTAIN_GRACE = 30        # 复活以后这么多秒内当作人还在泉水（这时升到对应等级，卡片也会出来）
ARAM_LOADED_AT = 1.0            # 游戏里的时间走到这么多秒才算读条结束（自己加载完、等别人的时候时间停在 0）
ARAM_LOAD_SILENT_MAX = 120      # 连续这么多秒问不到游戏里的时间、游戏的日志也没用上：不等了，当作读条已经结束（不然战绩标签会整局挂在游戏画面上）
ARAM_LOADED_CHECK = 5           # 「读条结束」的消息发出去这么多秒后，看一眼窗口那边处理了没有（没处理就在日志里说一声）
ARAM_GUIDE_MIN_ENEMIES = 3      # 对面至少这么多人才写 AI 建议（和机器人那边的规矩一样）：一个人的自定义对局没有阵容可分析
ARAM_INPUT_KEYS = (0x01, 0x02, 0x09, 0x20, 0x51, 0x57, 0x45, 0x52, 0x44, 0x46)   # 鼠标左右键、Tab、空格、Q W E R D F
ARAM_INPUT_QUIET_SECONDS = 120  # 对局里游戏在最前面累计这么久、上面这些键一次都没看到：多半是系统不让插件看按键
ARAM_CARD_RETRY_WAITS = (4, 10, 20, 40)    # 英雄攻略卡没取到（机器人刚重启时很慢、会超时）：隔这么多秒再试，一共试 5 次
ARAM_PICK_CONFIRM_SECONDS = 60  # 标注过的卡片消失了这么久才算「这一次选完了」（玩家可以把卡片收起来再打开，消失不等于选完）
ARAM_FIRST_PICK_SECONDS = 180   # 开局第一次：从这局第一次问到等级算起，这么久内只要还没选就一直找（之后还没认到过，就不再为它一直截了）
# 海克斯助手下面的细项开关：(配置文件里的键, 窗口上的字)。都默认开；总开关关掉时全部不工作
ARAM_OPTIONS = (("aram_auto", "海克斯选择推荐"),
                ("aram_panel", "选人和读条时的攻略侧栏"),
                ("aram_ai_guide", "AI 开局攻略"))
# 全屏时自动改成无边框不放进细项：默认就开着，只能在配置文件里用 "aram_borderless": false 关
ARAM_PLAYER_GAMES = DIRECT_GAMES    # 十人战绩：每人最多看最近这么多局（让客户端代查时只拿得到 HISTORY_GAMES 局）
ARAM_PREMADE_SHARED = 3         # 两个人最近的对局里有这么多局是同一局、还在同一队，就算一起开黑的
ARAM_BOSS_MIN_GAMES, ARAM_BOSS_MIN_WIN = 5, 0.55


def live_clock(lcu, note: dict | None = None) -> float | None:
    """游戏里已经过了多少秒（游戏进程自己的接口，端口 2999）。读条时游戏还没开，问不到，返回 None。
    note：问不到的时候把原因记在 note["why"] 里（给日志用）"""
    try:
        data = _http_json("GET", "https://127.0.0.1:2999/liveclientdata/gamestats", {}, timeout=1.5,
                          ssl_context=getattr(lcu, "ctx", None))
        seconds = (data or {}).get("gameTime")
        if isinstance(seconds, (int, float)):
            return float(seconds)
        if note is not None:
            note["why"] = "游戏有回应，但回应里没有时间"
        return None
    except Exception as e:
        if note is not None:
            note["why"] = _why(e)
        return None


# 游戏自己的日志里，所有人都加载完、游戏开始的那一刻先后写下这两行（实测三局，2026-11）：
#   FLOW| Switching Game State from GAMESTATE_SPAWN to GAMESTATE_GAMELOOP for reason Received Game Start Packet.
#   FLOW| Requesting State Transition: Popping LoadingScreen Current Topmost State: LoadingScreen
# 自己加载完、还在等别人的时候写的是「Loading Ended」，不是这两行
GAME_LOG_STARTED = (b"to GAMESTATE_GAMELOOP", b"Popping LoadingScreen")
GAME_LOG_READ_MAX = 4 * 1024 * 1024     # 一次最多读这么多（读条阶段的日志只有十几 KB）
_INSTALL_PATH_RE = re.compile(r'^product_install_full_path:\s*"?([^"\r\n]+?)"?\s*$', re.M)


def game_install_dirs(lcu=None) -> list:
    """英雄联盟可能装在哪几个文件夹，最可信的在前（不保证都存在）：
    Riot 客户端自己记的安装位置 → 英雄联盟客户端报的 → 常见的几个位置"""
    found = []

    def add(text) -> None:
        if isinstance(text, str) and text.strip():
            path = Path(text.strip())
            if path not in found:
                found.append(path)
    try:
        meta = Path(os.environ.get("ProgramData") or r"C:\ProgramData") / "Riot Games" / "Metadata"
        for file in sorted(meta.glob("league_of_legends.*/*.product_settings.yaml")):
            m = _INSTALL_PATH_RE.search(file.read_text(encoding="utf-8", errors="ignore"))
            if m:
                add(m.group(1))
    except Exception:
        pass
    try:
        if lcu is not None:
            add(lcu.get("/data-store/v1/install-dir", timeout=3))
    except Exception:
        pass
    for drive in "CDEFG":
        add(f"{drive}:\\Riot Games\\League of Legends")
    return found


class GameLog:
    """这一局游戏自己写的日志（<安装目录>\\Logs\\GameLogs\\<开局时间>\\<开局时间>_r3dlog.txt）。
    只读这一个本机文件：不联网，不碰游戏进程。用它知道读条结束了没有——以前只靠问游戏的接口（端口 2999），
    有的电脑上那个接口问不到，战绩标签就一直挂在游戏画面上。
    哪份日志是这一局的：日志开头有一行 GameStartData::GameID=对局编号，对得上才用"""

    def __init__(self, lcu, game_id):
        self.lcu, self.game_id = lcu, game_id
        self.path = None                # 这一局的日志文件；None = 还没找到
        self.why = "还没开始找"          # 没用上的原因（给日志用）
        self.next_find = 0.0

    def _find(self):
        folders = [d / "Logs" / "GameLogs" for d in game_install_dirs(self.lcu)]
        folders = [d for d in folders if d.is_dir()]
        if not folders:
            self.why = "没找到游戏放日志的文件夹"
            return None
        mark = re.compile(rb"GameStartData::GameID=%d(?!\d)" % int(self.game_id))
        self.why = "游戏的日志里还没有这一局"
        for folder in folders:
            # 文件夹的名字就是开局时间（2026-11-12T18-35-25），按名字倒着排 = 最新的在前。掉线重进会多出一份，也是取新的
            for name in sorted((p.name for p in folder.iterdir() if p.is_dir()), reverse=True)[:3]:
                path = folder / name / f"{name}_r3dlog.txt"
                try:
                    with open(path, "rb") as f:
                        head = f.read(256 * 1024)
                except OSError as e:
                    self.why = f"游戏的日志打不开（{_why(e)}）"
                    continue
                if mark.search(head):
                    return path
        return None

    def started(self) -> bool | None:
        """True = 日志里写了「所有人加载完，游戏开始」；False = 还没写；None = 这份日志现在用不上（原因在 self.why）"""
        try:
            if self.path is None:
                if time.time() < self.next_find:
                    return None
                self.next_find = time.time() + 2      # 游戏进程起来才有这份日志，没找到就过两秒再找
                self.path = self._find()
                if self.path is None:
                    return None
            with open(self.path, "rb") as f:
                text = f.read(GAME_LOG_READ_MAX)
            self.why = ""
            return any(mark in text for mark in GAME_LOG_STARTED)
        except Exception as e:
            self.why = f"游戏的日志读不了（{_why(e)}）"
            return None

    def age(self) -> float | None:
        """日志里写的「游戏开始」离现在多少秒（游戏的接口问不到时间时用）。每行开头是日志建好以后过了几秒，
        加上日志文件是什么时候建的，就是那一行写下的时刻。还没开始、算出来不像话都返回 None"""
        try:
            with open(self.path, "rb") as f:
                line = next((ln for ln in f.read(GAME_LOG_READ_MAX).splitlines() if any(mark in ln for mark in GAME_LOG_STARTED)), b"")
            info = os.stat(self.path)
            born = getattr(info, "st_birthtime", None) or info.st_ctime         # Windows 上这两个都是文件建好的时间
            seconds = time.time() - born - float(line.split(b"|", 1)[0])
            return max(0.0, seconds) if -5 <= seconds < 7200 else None
        except Exception:
            return None


def live_me(lcu) -> dict | None:
    """我现在的状态 {"level": 几级, "dead": 死没死（不知道是 None）}（游戏进程自己的接口，端口 2999）。问不到返回 None"""
    ctx = getattr(lcu, "ctx", None)
    try:
        me = _http_json("GET", "https://127.0.0.1:2999/liveclientdata/activeplayer", {}, timeout=1.5, ssl_context=ctx) or {}
    except Exception:
        return None
    level = me.get("level")
    if not isinstance(level, (int, float)) or level <= 0:
        return None
    dead = None
    try:
        players = _http_json("GET", "https://127.0.0.1:2999/liveclientdata/playerlist", {}, timeout=1.5, ssl_context=ctx)
        dead = live_is_dead(me, players)
    except Exception:
        pass
    return {"level": int(level), "dead": dead}


def live_is_dead(me: dict, players) -> bool | None:
    """在对局名单里找到我自己那一行，看死没死。名单里找不到我（名字对不上）返回 None"""
    mine = {str(me.get(k)).strip().lower() for k in ("riotId", "summonerName", "riotIdGameName") if me.get(k)}
    for row in players if isinstance(players, list) else []:
        if not isinstance(row, dict):
            continue
        theirs = {str(row.get(k)).strip().lower() for k in ("riotId", "summonerName", "riotIdGameName") if row.get(k)}
        if mine & theirs:
            return bool(row.get("isDead")) if isinstance(row.get("isDead"), bool) else None
    return None


def live_level(lcu) -> int | None:
    """我现在几级。问不到返回 None"""
    me = live_me(lcu)
    return me["level"] if me else None


def parse_champ_select(session: dict) -> dict:
    """选人界面的状态：我现在拿的英雄、候选席上有哪些英雄"""
    session = session if isinstance(session, dict) else {}
    local, mine = session.get("localPlayerCellId"), 0
    for m in session.get("myTeam") or []:
        if isinstance(m, dict) and m.get("cellId") == local:
            cid = m.get("championId") or m.get("championPickIntent") or 0
            mine = cid if isinstance(cid, int) else 0
    bench = [b.get("championId") for b in session.get("benchChampions") or []
             if isinstance(b, dict) and isinstance(b.get("championId"), int) and b.get("championId") > 0]
    return {"champion_id": mine, "bench": bench}


def summarize_player(games: list, puuid: str, skip_game_id=None) -> dict:
    """一个人最近的对局 -> 局数、胜率、KDA、每分钟伤害，外加（对局编号, 哪一队）（用来看谁和谁一起打过）。
    带上哪一队：看的局数多了（20 局），人少的服里碰巧又排到同一局的也多了，但开黑的一定在同一队"""
    n = wins = kills = deaths = assists = damage = seconds = 0
    ids = set()
    for g in games or []:
        if not isinstance(g, dict) or g.get("gameId") == skip_game_id:
            continue
        parts = g.get("participants") or []
        idents = g.get("participantIdentities") or []
        pid = next((i.get("participantId") for i in idents if ((i.get("player") or {}).get("puuid")) == puuid), None)
        part = next((x for x in parts if x.get("participantId") == pid), parts[0] if parts else None)
        if not part:
            continue
        st = part.get("stats") or {}
        n += 1
        wins += 1 if st.get("win") else 0
        kills += int(st.get("kills") or 0)
        deaths += int(st.get("deaths") or 0)
        assists += int(st.get("assists") or 0)
        damage += int(st.get("totalDamageDealtToChampions") or 0)
        seconds += int(g.get("gameDuration") or 0)
        if g.get("gameId"):
            ids.add((g["gameId"], part.get("teamId")))
        if n >= ARAM_PLAYER_GAMES:
            break
    return {"games": n, "wins": wins, "win_rate": round(wins / n, 3) if n else None,
            "kda": round((kills + assists) / max(1, deaths), 1) if n else None,
            "dpm": round(damage / (seconds / 60)) if seconds > 0 else None, "game_ids": ids}


def player_stat_rows(done: list) -> list:
    """已经查到的那几个人 -> 可以显示的行（开黑、「大哥」在已经查到的人里算；后面的人查到了会再算一遍）。
    done 里每一项带着 team、slot（在自己队里排第几，按读条界面的顺序）和 game_ids"""
    rows = [dict(r) for r in done]
    for team in (1, 2):
        mates = [r for r in rows if r["team"] == team]
        # 开黑：一起打过够多局的连成一组（甲和乙、乙和丙一起打过，三个人就是一组）
        group = list(range(len(mates)))
        for i in range(len(mates)):
            for j in range(i + 1, len(mates)):
                if len(mates[i]["game_ids"] & mates[j]["game_ids"]) >= ARAM_PREMADE_SHARED:
                    old, new = group[j], group[i]
                    group = [new if x == old else x for x in group]
        for i, r in enumerate(mates):
            size = group.count(group[i])
            r["premade"] = size if size >= 2 else 0
        strong = [r for r in mates if r["games"] >= ARAM_BOSS_MIN_GAMES and (r["win_rate"] or 0) >= ARAM_BOSS_MIN_WIN and r["dpm"]]
        boss = max(strong, key=lambda r: r["dpm"], default=None)
        for r in mates:
            r["boss"] = r is boss
    for r in rows:
        r.pop("game_ids", None)
    return sorted(rows, key=lambda r: (r["team"], r["slot"]))


def collect_player_stats(lcu, teams: list, game_id=None, on_update=None) -> list:
    """双方十个人的近期战绩，顺序和客户端给的一样（读条界面的卡片也是这个顺序）。
    每人一行：{"team", "slot", "is_me", "champion_id", "games", "win_rate", "kda", "premade", "boss"}。
    premade = 和他一起开黑的一共几个人（0 = 单排）；boss = 这一队里近期打得最凶的那个（「大哥」）。
    只读客户端的战绩接口，和点开别人的战绩页是同一个接口。

    客户端查得慢（一个一个来，每人好几秒），十个人都等齐读条早结束了：给了 on_update 的话，
    每查到一个人就把「到现在查到的这些人」交给它一次（读条界面上查到一个贴一个）"""
    from concurrent.futures import ThreadPoolExecutor
    counts = {1: 0, 2: 0}
    jobs = []
    for p in teams:                                   # 每个人在自己队里排第几：按名单的顺序定，和谁先查到无关
        jobs.append((p, counts.get(p["team"], 0)))
        counts[p["team"]] = counts.get(p["team"], 0) + 1
    done, guard = [], threading.Lock()

    def fetch(job) -> None:
        p, slot = job
        stats = {"games": 0, "wins": 0, "win_rate": None, "kda": None, "dpm": None, "game_ids": set()}
        if p.get("puuid"):
            try:
                stats = summarize_player(lcu.match_history(p["puuid"]), p["puuid"], game_id)
            except Exception as e:
                logger.debug(f"十人战绩：查 {p['puuid'][:8]} 失败: {e}")
        row = {"team": p["team"], "slot": slot, "is_me": bool(p.get("is_me")), "champion_id": p.get("champion_id") or 0, **stats}
        with guard:
            done.append(row)
            if on_update is not None and len(done) < len(jobs):
                try:
                    on_update(player_stat_rows(done))
                except Exception as e:
                    logger.debug(f"十人战绩：{e}")
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(fetch, jobs))
    return player_stat_rows(done)


# ----------------------------------------------------------------------------
# 彩蛋功能：头像墙
# ----------------------------------------------------------------------------
# avatar_wall/ 里是一个本来单独运行的小工具：从客户端自带的头像里挑一个换上（包括没拥有的），被客户端改回去就再设一次。
# 界面是网页，用电脑自带的 Edge 开成独立窗口。插件只在点了「彩蛋功能」时才加载它；
# 上次挑过头像、又开着「被改回就重设」的，插件启动时在后台接着重设（不开窗口）。
# 它会改客户端里的东西（聊天资料里的头像；自己有的头像连账号头像），所以放在彩蛋里、默认什么都不做。
# 独立版还能改 Riot ID，那是真的改账号，插件这一份不带（avatar_wall/ 是独立版去掉改名以后生成的，不要直接改这里）
_wall = {"obj": None, "module": None, "tried": False}
_WALL_GUARD = threading.Lock()


def avatar_wall_dir() -> Path:
    return DATA_DIR / "avatar_wall"


def avatar_wall(companion=None):
    """头像墙（第一次用的时候才加载）。加载不了返回 None，原因记在日志里"""
    with _WALL_GUARD:
        if _wall["obj"] is None and not _wall["tried"]:
            _wall["tried"] = True
            try:
                from avatar_wall import avatar_picker
                avatar_picker.set_data_dir(avatar_wall_dir())
                _wall["module"], _wall["obj"] = avatar_picker, avatar_picker.Wall()
            except Exception as e:
                logger.warning(f"头像墙加载不了: {type(e).__name__}: {e}")
        if _wall["module"] is not None and companion is not None:
            # 客户端在哪由插件告诉它：插件本来就盯着客户端
            _wall["module"].find_client = lambda: companion.lcu_found if companion.lcu is not None else None
        return _wall["obj"]


def open_avatar_wall(companion) -> str:
    """点了「彩蛋功能」：起头像墙的后台并开窗口。返回给人看的一句话"""
    wall = avatar_wall(companion)
    if wall is None:
        return "头像墙打不开：这个版本里没带上它"
    problem = wall.open()
    if problem:
        logger.info(f"头像墙打不开：{problem}")
        return f"头像墙打不开：{problem}"
    logger.info("头像墙已打开（彩蛋功能）。关掉它的窗口不影响已经换上的头像，插件开着就会一直重设")
    return "头像墙开了，在另一个窗口里"


def resume_avatar_wall(companion) -> None:
    """插件启动时：上次在头像墙里挑过头像、又开着「被改回就重设」，就在后台接着重设。没用过头像墙的人这里什么都不做"""
    try:
        cfg_path = avatar_wall_dir() / "config.json"
        if not cfg_path.is_file():
            return
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict) or not isinstance(cfg.get("desired"), int) or cfg.get("auto") is False:
            return
        wall = avatar_wall(companion)
        if wall is None:
            return
        problem = wall.start()
        if problem:
            logger.info(f"头像墙：没能接着重设上次挑的头像（{problem}）")
        else:
            logger.info(f"头像墙：接着用上次挑的 {cfg['desired']} 号头像，被客户端改回会自动重设（在「彩蛋功能」里可以换回自己的）")
    except Exception as e:
        logger.debug(f"头像墙：{e}")


def avatar_wall_selftest() -> int:
    """--avatar-wall-selftest：打包以后检查头像墙的程序和界面文件是不是都带上了。都在返回 0"""
    try:
        from avatar_wall import avatar_picker
    except Exception as e:
        print(f"AVATAR WALL FAIL: import {type(e).__name__}: {e}")
        return 1
    missing = [n for n in ("index.html", "app.css", "app.js", "app.json", "icon.svg") if not (avatar_picker.WEB / n).is_file()]
    if missing:
        print(f"AVATAR WALL FAIL: missing {missing} in {avatar_picker.WEB}")
        return 1
    if b"{{KEY}}" not in (avatar_picker.WEB / "index.html").read_bytes() or not hasattr(avatar_picker, "Wall"):
        print("AVATAR WALL FAIL: unexpected files")
        return 1
    print(f"AVATAR WALL OK: {avatar_picker.WEB}")
    return 0


def history_test() -> int:
    """--history-test：量一下查别人的战绩有多快——直连 Riot 的战绩服务器，和让客户端代查，各用几秒；再对一下两边给的数据一不一样。
    从自己最近几局里找别的玩家来查。日志里只有人数、局数和秒数，没有名字，也没有通行证。
    客户端没开返回 2，找不到别的玩家返回 1"""
    from concurrent.futures import ThreadPoolExecutor
    found = find_lcu()
    if not found:
        logger.error("查战绩测速：没找到英雄联盟客户端，先把客户端开到大厅再试")
        return 2
    lcu = LCU(*found)
    me = str(lcu.current_summoner().get("puuid") or "")
    own = lcu.get(f"/lol-match-history/v1/products/lol/current-summoner/matches?begIndex=0&endIndex={OWN_HISTORY_GAMES - 1}",
                  timeout=HISTORY_TIMEOUT) or {}
    people: list = []
    for g in ((own.get("games") or {}).get("games")) or []:
        try:
            idents = (lcu.game_details(g.get("gameId")) or {}).get("participantIdentities") or []
        except Exception as e:
            logger.debug(f"查战绩测速：查对局详情失败: {type(e).__name__}")
            continue
        for i in idents:
            puuid = str((i.get("player") or {}).get("puuid") or "")
            if len(puuid) >= 30 and not puuid.startswith("00000000") and puuid != me and puuid not in people:
                people.append(puuid)
        if len(people) >= 26:
            break
    if len(people) < 2:
        logger.error("查战绩测速：自己最近的对局里找不到别的玩家，没法测")
        return 1
    logger.info(f"查战绩测速：从自己最近的对局里找到 {len(people)} 个别的玩家")

    def direct(puuid: str, count: int):
        started = time.time()
        games = lcu.sgp_history(puuid, count, force=True)
        return time.time() - started, games

    def proxied(puuid: str, count: int):
        started = time.time()
        try:
            data = lcu.get(f"/lol-match-history/v1/products/lol/{puuid}/matches?begIndex=0&endIndex={count - 1}",
                           timeout=HISTORY_TIMEOUT) or {}
            games = ((data.get("games") or {}).get("games")) or []
        except Exception as e:
            logger.debug(f"查战绩测速：客户端代查失败: {type(e).__name__}")
            games = None
        return time.time() - started, games

    def together(ask, batch: list, count: int) -> str:
        started = time.time()
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            got = list(pool.map(lambda p: ask(p, count), batch))
        ok = sum(1 for _, games in got if games)
        return f"{len(batch)} 个人一起查近 {count} 局：{ok} 个查到，全部回来用了 {time.time() - started:.1f} 秒"

    # 1) 直连：先查一个人，看这条路通不通
    seconds, games = direct(people[0], 20)
    if games:
        sizes = sorted({len(g["participants"]) for g in games})
        logger.info(f"查战绩测速：直连，一个人近 20 局：{seconds:.1f} 秒，给回来 {len(games)} 局，每局带着 {sizes} 个人的数据")
        logger.info("查战绩测速：直连，" + together(direct, people[1:11], 10))
        logger.info("查战绩测速：直连，" + together(direct, people[1:11], 20))
        # 2) 同一个人两边各查一次，对一下数据
        _, theirs = proxied(people[0], 10)
        mine = {g["gameId"]: summarize_player([g], people[0]) for g in games}
        same = diff = 0
        for g in theirs or []:
            if g.get("gameId") in mine:
                a, b = mine[g["gameId"]], summarize_player([g], people[0])
                same, diff = (same + 1, diff) if all(a[k] == b[k] for k in ("wins", "kda", "dpm")) else (same, diff + 1)
        logger.info(f"查战绩测速：同一个人两边都查到的对局里，{same} 局数据一样、{diff} 局不一样"
                    f"（客户端给了 {len(theirs or [])} 局，其中 {len(theirs or []) - same - diff} 局直连那边没有）")
    else:
        logger.warning(f"查战绩测速：直连走不通（{_sgp['error'] or '不知道为什么'}），这台电脑上插件会一直让客户端代查")
    # 3) 客户端代查：换一批这次没查过的人（客户端查过的人会记着，再查就很快，不准）
    batch = people[11:16] if len(people) >= 16 else people[-5:]
    logger.info("查战绩测速：客户端代查，" + together(proxied, batch, HISTORY_GAMES) + "（读条时查对面五个人就是这样）")
    logger.info(f"查战绩测速：完成。结果也记在日志里：{LOG_PATH}")
    return 0


class AramAssistant:
    """海克斯助手的后台部分。只在海克斯大乱斗对局里工作：
    - 自动：每 0.35 秒截一下三张卡标题的位置，在本机判断像不像卡片标题；连着两次都像、画面也稳住了，
      才把这三小条发给机器人认。认出来就显示，之后一直盯着：换了卡（重掷）就重认，卡片没了就收掉
    - 手动：热键（默认 F6）立刻认一次，自动没认出来时用
    结果放进 events 交给窗口线程去画。不读游戏内存，不向游戏发任何按键"""

    def __init__(self, config: dict, companion, bot):
        import queue
        self.config, self.companion, self.bot = config, companion, bot
        self.events = queue.Queue()        # ("busy", layout) / ("cards", layout, [卡片]) / ("msg", layout, 文字) / ("clear",)
        self.info: dict = {}               # 这一局：game_id、模式、队列、我的英雄
        self.info_retry_at = 0.0
        self.info_since = (None, 0.0)      # (哪一局, 第一次读是什么时候)：模式名一直是空的，读到 ARAM_MODE_WAIT 秒为止
        self.mode_said = None              # 哪一局已经在日志里说过是不是海克斯大乱斗
        self.registered_vk = 0
        self.register_failed = ""          # 热键被别的程序占了：只提示一次
        self.last_press = 0.0
        self.busy = False
        self.next_scan = 0.0
        self.prev_bits = None              # 上一次扫到的指纹：和这次差不多才算「画面稳住了」
        self.shown_bits = None             # 正显示着的那组卡的指纹；None = 现在没在显示
        self.shown_count = 3               # 正显示着的那组卡是几张
        self.card_count = None             # 这一局每次出几张卡（3，或者嘉宾是「音乐大师 烬」时 4）；None = 这一局还没认出来过
        self.miss = 0                      # 显示着的时候连着几次不像卡片了
        self.neg_bits = None               # 发上去机器人说不是卡片的那个画面：一样的画面不再发
        self.neg_until = 0.0
        self.neg_streak = 0                # 连着几次白发：越多，下次发得越晚
        # 按等级判断有没有待选的海克斯（见 ARAM_PICK_LEVELS）
        self.slot_game = None              # 下面几个数是哪一局的
        self.level = None                  # 我现在几级；None = 还没问到（那就不按等级卡，照老样子识别）
        self.level_at = 0.0
        self.next_level = 0.0
        self.level_busy = False
        self.unlocked_seen = 0             # 已经解锁到第几次了（只用来写日志）
        self.picks_done = 0                # 已经选完几次
        self.cards_gone_at = None          # 标注过的卡片是什么时候消失的；满 ARAM_PICK_CONFIRM_SECONDS 没再出来才算选完一次
        self.pick_names: set = set()       # 这一次待选的三张叫什么。下次认出来的三张和它一张都不重样 = 上一次已经选掉了，这是新的一次
        self.dead = None                   # 我现在是不是死着（None = 不知道）
        self.fountain_until = 0.0          # 死着、以及复活后一小会儿，都当作在泉水：这段时间一律照常识别
        self.slot_since = 0.0              # 这一局第一次问到等级是什么时候（开局第一次三选一的窗口从这儿算）
        self.unlock_until = 0.0            # 刚升到解锁的那一级：到这个时刻之前都去找卡片（人可能正在泉水）
        self.next_upload = 0.0
        self.same_streak = 0               # 重认了几次结果都没变（鼠标悬停让画面一直在动）：越多，下次重认越晚
        self.auto_off_until = 0.0          # 机器人不支持 / 限流时，自动识别先歇一会儿
        self.last_names: tuple = ()
        self.next_borderless = 0.0         # 下次检查游戏是不是全屏
        self.borderless_warned = False
        self.select_state = None           # 选人界面：我的英雄 + 候选席（变了才通知窗口）
        self.select_mayhem = None          # 这次选人是不是海克斯大乱斗（None = 还没问）
        self.next_select = 0.0
        self.next_prefetch = 0.0           # 选人时提前查队友战绩：下次什么时候再看一眼名单
        self.prefetched: set = set()       # 已经提前查过（或者正在查）的人
        self.prefetching = False
        self.prepared_game = None          # 已经为哪一局准备过读条数据（十人战绩、攻略）
        self.prepared_mayhem = False       # ……准备的时候知道它是海克斯大乱斗了没有
        self.pregame_data: dict = {}       # 这一局给窗口的读条数据（几条线一起往里填）
        self._icons: dict = {}             # 英雄编号 -> 头像图的原始内容（从本机客户端读的，一次开机每个英雄只读一回）
        self._icons_busy: set = set()      # 正在读的
        self._icons_retry: dict = {}       # 没读到的：英雄编号 -> 什么时候可以再试
        self._icon_tables: dict = {}       # "item" / "aug" -> {编号: 图标在客户端里的地址}
        self.tables: dict = {}             # 英雄编号 -> 这个英雄的整张海克斯表（本机认字时查它）
        self._client_names: dict | None = None     # {海克斯编号: 玩家自己客户端里的名字}；None = 还没读到
        self.table_off_until = 0.0         # 机器人不支持整表接口（旧版本）：这之前别再问
        self._icons_lock = threading.Lock()
        self._report_timer = None          # 开关变了以后，过几秒向机器人补报一次的定时器
        self._report_lock = threading.Lock()
        self.guide_off_until = 0.0
        self.started_game = None           # 哪一局已经确认开打了
        self.overlay_alive = False         # 有没有窗口在收 events 里的消息（没有界面时没人收）
        self.loaded_handled = None         # 窗口那边已经处理了哪一局的「读条结束」
        self.next_clock = 0.0
        self._tiers: dict = {}
        self._tiers_at = self._tiers_retry = 0.0
        self._cards: dict = {}             # 英雄 id -> (时刻, 攻略卡)
        threading.Thread(target=self._loop, daemon=True, name="aram-hotkey").start()

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("aram_helper", True))

    def set_enabled(self, on: bool) -> None:
        self.config["aram_helper"] = bool(on)
        save_config(self.config)
        logger.info("海克斯助手：已开启（海克斯大乱斗里三选一时自动标出推荐）" if on else "海克斯助手：已关闭")
        self._report_soon()

    def _report_soon(self) -> None:
        """开关变了：5 秒后告诉机器人一声（连着点几下只报最后一次）。报不上也没关系，下次连机器人时还会报"""
        with self._report_lock:
            if self._report_timer is not None:
                self._report_timer.cancel()

            def work():
                try:
                    self.bot.ping()
                except Exception as e:
                    logger.debug(f"开关状态没报上: {e}")
            self._report_timer = threading.Timer(5.0, work)
            self._report_timer.daemon = True
            self._report_timer.start()

    def option(self, key: str) -> bool:
        """细项开关：没写过就是开"""
        return self.config.get(key, True) is not False

    def set_option(self, key: str, on: bool) -> None:
        self.config[key] = bool(on)
        save_config(self.config)
        label = dict(ARAM_OPTIONS).get(key, key)
        logger.info(f"海克斯助手：「{label}」已{'开启' if on else '关闭'}")
        self._report_soon()

    @property
    def hotkey_name(self) -> str:
        name = str(self.config.get("aram_hotkey") or ARAM_HOTKEY_DEFAULT).upper()
        return name if name in ARAM_HOTKEYS else ARAM_HOTKEY_DEFAULT

    # --- 这一局是不是海克斯大乱斗、我用的什么英雄 ---
    def game_info(self) -> dict | None:
        c = self.companion
        game_id, lcu = c.current_game_id, c.lcu
        if not game_id or lcu is None:        # current_game_id 一进对局就有、对局结束 / 断开就清掉，不用再看阶段：
            return None                       # 阶段要等主循环发完开局通知才更新，那可能要好几秒
        if self.info_since[0] != game_id:
            self.info_since = (game_id, time.time())
        waiting = time.time() - self.info_since[1] < ARAM_MODE_WAIT       # 模式名还是空的话，还等不等它
        if self.info.get("game_id") == game_id and (
                time.time() < self.info_retry_at
                or self.info.get("champion_id") and (self.info.get("game_mode") or self.is_mayhem(self.info) or not waiting)):
            self._say_mode(self.info, waiting)
            return self.info
        self.info_retry_at = time.time() + 5          # 没读到（客户端忙）就 5 秒后再读，别每轮都问
        info = {"game_id": game_id, "game_mode": "", "queue_id": None, "champion_id": 0, "teams": []}
        try:
            data = (lcu.get("/lol-gameflow/v1/session", timeout=4) or {}).get("gameData") or {}
            queue = data.get("queue") or {}
            info["game_mode"] = str(queue.get("gameMode") or "").upper()
            info["queue_id"] = queue.get("id") if isinstance(queue.get("id"), int) else None
            puuid = c.summoner.get("puuid")
            members = []
            for team_no, team in enumerate((data.get("teamOne") or [], data.get("teamTwo") or []), 1):
                for t in team:
                    if isinstance(t, dict):
                        cid = t.get("championId") if isinstance(t.get("championId"), int) else 0
                        members.append({"puuid": str(t.get("puuid") or ""), "champion_id": cid, "team": team_no,
                                        "is_me": bool(puuid) and t.get("puuid") == puuid})
            # 读条界面上卡片的左右顺序不是 teamOne / teamTwo 的顺序，而是 playerChampionSelections 的顺序
            # （实测一局：这份名单和读条界面、和战绩里的参赛者编号完全一致）。上排是 teamOne，下排是 teamTwo
            # 两队名单里少的人从这份名单里找回来（v1.17.4，见 roster_extras）：以前少了人，这局读条界面的战绩标签就对不上位置
            raw_picks = [x for x in data.get("playerChampionSelections") or [] if isinstance(x, dict)]
            per_team = queue.get("numPlayersPerTeam")
            per_team = per_team if isinstance(per_team, int) and not isinstance(per_team, bool) and per_team > 0 else None
            extras, _ = roster_extras([[t for t in data.get(side) or [] if isinstance(t, dict)] for side in ("teamOne", "teamTwo")],
                                      raw_picks, per_team)
            for team_no, added in enumerate(extras, 1):
                for t in added:
                    cid = t.get("championId") if isinstance(t.get("championId"), int) else 0
                    members.append({"puuid": t["puuid"], "champion_id": cid, "team": team_no,
                                    "is_me": bool(puuid) and t["puuid"] == puuid})
            by_puuid = {mb["puuid"]: mb for mb in members if mb["puuid"]}
            # 没有 puuid 的（电脑玩家）记成空串：以前是 None，下面排序时 None 和字符串比不了，整段报错，这一局就一直读不到队伍和英雄
            picks = [str(x.get("puuid") or "") for x in data.get("playerChampionSelections") or [] if isinstance(x, dict)]
            if len(by_puuid) == len(members) and sorted(picks) == sorted(by_puuid):
                members = [by_puuid[x] for x in picks]
            info["teams"] = sorted(members, key=lambda mb: mb["team"])        # 稳定排序：队内顺序保持上面排好的
            info["champion_id"] = next((mb["champion_id"] for mb in members if mb["is_me"] and mb["champion_id"]), 0)
        except Exception as e:
            logger.debug(f"海克斯助手：读对局信息失败: {e}")
        if self.info.get("game_id") != game_id or (
                (info["game_mode"] or info["champion_id"]) and (info["champion_id"] or not self.info.get("champion_id"))):
            self.info = info                              # 再读的时候没读全（客户端忙）：留着原来那份
        self._say_mode(self.info, waiting)
        return self.info

    def _say_mode(self, info: dict, waiting: bool) -> None:
        """日志里说一声这局是不是海克斯大乱斗，一局一次。模式名还是空的、还在等它的时候先不说「不启用」"""
        if self.mode_said == info["game_id"] or not self.enabled:
            return
        if self.is_mayhem(info):
            self.mode_said = info["game_id"]
            logger.info(f"海克斯助手：这局是海克斯大乱斗，三选一时会自动标出推荐（游戏要用无边框模式；"
                        f"没出来可以按 {self.hotkey_name}）")
        elif info["game_mode"] or (info["queue_id"] is not None and not waiting):
            # 说清楚为什么这局没动静（自定义对局报上来的模式名可能和匹配的不一样，看这行就知道）
            self.mode_said = info["game_id"]
            logger.info(f"海克斯助手：这局的模式是 {info['game_mode'] or '（空）'}、队列 {info['queue_id']}，"
                        f"不是海克斯大乱斗，这局不启用")

    @staticmethod
    def is_mayhem(info: dict | None) -> bool:
        return bool(info) and (info.get("game_mode") in ARAM_MODES or info.get("queue_id") in ARAM_QUEUES)

    # --- 主循环：管热键（注册和等消息必须在同一个线程），顺带定时自动扫描 ---
    def _loop(self) -> None:
        w = _aram_win()
        msg = w.wintypes.MSG()
        while True:
            want = 0
            try:
                info = self.game_info()
                want = ARAM_HOTKEYS[self.hotkey_name] if self.enabled and self.is_mayhem(info) else 0
                if want:
                    self._tick_level(info)
                if want != self.registered_vk and not (want and self.register_failed == self.hotkey_name):
                    if self.registered_vk:
                        w.UnregisterHotKey(None, 1)
                        self.registered_vk = 0
                    if want:
                        if w.RegisterHotKey(None, 1, 0x4000, want):          # MOD_NOREPEAT：按住不放只算一次
                            self.registered_vk = want
                        else:
                            self.register_failed = self.hotkey_name          # 这个键这次别再试了；自动识别不受影响
                            logger.info(f"海克斯助手：{self.hotkey_name} 被别的程序占用了，手动识别用不了（自动的照常）。"
                                        f"可以在 companion_config.json 里把 aram_hotkey 改成别的键（F1–F12）")
                if not want:
                    self.register_failed = ""
                    if self.shown_bits is not None or self.prev_bits is not None:
                        self._gone()                                         # 对局结束 / 关掉了开关：收掉标注
                        self.prev_bits = None
                while w.PeekMessageW(w.ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == 0x0312 and msg.wParam == 1:            # WM_HOTKEY
                        self.press()
                if want and time.time() >= self.next_scan:
                    self.next_scan = time.time() + ARAM_SCAN_SECONDS
                    self._scan()
                self._tick_extras()
            except Exception as e:
                logger.debug(f"海克斯助手：{e}")
            time.sleep(0.05 if want else 0.5)

    # ------------------------------------------------------------------------
    # 选人梯队、英雄攻略、AI 开局攻略、十人战绩、无边框检查：都是「准备数据 → 放进 events 给窗口线程显示」
    # ------------------------------------------------------------------------
    def _tick_extras(self) -> None:
        """主循环每圈调用一次，里面各自按自己的节奏干活"""
        c = self.companion
        lcu, phase, now = c.lcu, c.last_phase, time.time()
        if lcu is None:
            if self.select_state is not None or self.prepared_game is not None:
                self.select_state, self.prepared_game, self.select_mayhem = None, None, None
                self.events.put(("select", None))
                self.events.put(("pregame", None))
            return
        # 十人战绩不分模式、有自己的开关；其余几样（无边框、选人梯队、攻略）都算海克斯助手的一部分
        if self.enabled and now >= self.next_borderless and phase not in IN_GAME_PHASES:
            self.next_borderless = now + 60
            threading.Thread(target=self.ensure_borderless, args=(lcu,), daemon=True, name="aram-borderless").start()
        if phase == "ChampSelect" and not c.current_game_id and self.enabled and self.option("aram_panel"):
            if now >= self.next_select:
                self.next_select = now + 1.0
                self._poll_select(lcu)
        elif self.select_state is not None or self.select_mayhem is not None:
            self.select_state, self.select_mayhem = None, None
            self.events.put(("select", None))
        if (phase == "ChampSelect" and not c.current_game_id and now >= self.next_prefetch and not self.prefetching
                and self.config.get("player_stats", True) is not False):
            self.next_prefetch = now + 5
            self.prefetching = True
            threading.Thread(target=self._prefetch_team, args=(lcu,), daemon=True, name="aram-prefetch").start()
        info = self.game_info()
        if info and info.get("teams") and info.get("game_id") != self.prepared_game:
            self.prepared_game, self.prepared_mayhem = info["game_id"], self.is_mayhem(info)
            threading.Thread(target=self._prepare_game, args=(lcu, dict(info)), daemon=True, name="aram-pregame").start()
        elif info and info.get("game_id") == self.prepared_game and not self.prepared_mayhem and self.is_mayhem(info):
            # 准备的时候客户端还没给模式名，现在知道是海克斯大乱斗了：把攻略和海克斯表补上（十人战绩、盯时钟的已经在跑）
            self.prepared_mayhem = True
            threading.Thread(target=self._prepare_game, args=(lcu, dict(info), True), daemon=True, name="aram-pregame2").start()
        elif not info and self.prepared_game is not None:
            self.prepared_game = None
            self.events.put(("pregame", None))

    # --- 选人时提前查队友的战绩 ---
    def _prefetch_team(self, lcu) -> None:
        """客户端查一个人的战绩要五六秒、还得一个一个来，十个人全留到读条再查根本来不及。
        队友在选人时就知道是谁了：这时先查好存着，读条时只剩对面五个人要查。
        只在五个人一队的模式里做（和十人战绩一样）；看不到队友是谁的模式（单双排）名单里没有 puuid，自然就跳过"""
        try:
            session = lcu.get("/lol-champ-select/v1/session", timeout=4) or {}
            team = [m for m in session.get("myTeam") or [] if isinstance(m, dict)]
            if len(team) != 5:
                return
            if len(self.prefetched) > 60:
                self.prefetched.clear()
            for m in team:
                puuid = str(m.get("puuid") or "")
                if len(puuid) < 30 or puuid.startswith("00000000") or puuid in self.prefetched:
                    continue
                self.prefetched.add(puuid)
                try:
                    started = time.time()
                    lcu.match_history(puuid)
                    logger.debug(f"十人战绩：选人时先查好了一个队友（{time.time() - started:.1f} 秒）")
                except Exception as e:
                    self.prefetched.discard(puuid)                # 没查成：下一轮再试
                    logger.debug(f"十人战绩：选人时查队友失败: {e}")
                if self.companion.last_phase != "ChampSelect":
                    return                                        # 已经进游戏了：剩下的交给读条时那一轮
        except Exception as e:
            logger.debug(f"十人战绩：选人时读名单失败: {e}")
        finally:
            self.prefetching = False

    # --- 无边框 ---
    def ensure_borderless(self, lcu) -> str:
        """海克斯标注盖不到独占全屏的游戏上，截图也截不到：发现游戏设成了全屏，就通过客户端把它改成无边框
        （下一局生效）。窗口模式不动。配置文件里 "aram_borderless": false 可以关掉这个检查。
        返回做了什么（给日志和测试看）：off / unknown / ok / changed / failed"""
        if not self.option("aram_borderless"):
            return "off"
        try:
            settings = lcu.get("/lol-game-settings/v1/game-settings", timeout=5) or {}
            general = settings.get("General") if isinstance(settings, dict) else None
            mode = general.get("WindowMode") if isinstance(general, dict) else None
            if not isinstance(mode, int) or isinstance(mode, bool):
                logger.debug("海克斯助手：没读到游戏的显示模式，不动它")
                return "unknown"                  # 客户端返回的结构和预期不一样：宁可不改
            if mode != 0:                         # 0 全屏 / 1 窗口 / 2 无边框
                return "ok"
            lcu.patch("/lol-game-settings/v1/game-settings", {"General": {"WindowMode": 2}}, timeout=5)
            try:
                lcu.post("/lol-game-settings/v1/save", timeout=5)
            except Exception as e:
                logger.debug(f"海克斯助手：保存游戏设置时出错: {e}")
            after = ((lcu.get("/lol-game-settings/v1/game-settings", timeout=5) or {}).get("General") or {}).get("WindowMode")
            if after == 2:
                logger.info("海克斯助手：游戏原来是全屏模式，已经改成无边框（下一局生效）。全屏下标注盖不上去。"
                            "不想让插件改：在 companion_config.json 里加一行 \"aram_borderless\": false")
                return "changed"
            if not self.borderless_warned:
                self.borderless_warned = True
                logger.warning("海克斯助手：游戏是全屏模式，自动改成无边框没成功。请在游戏里按 Esc → 视频 → 窗口模式选「无边框」，"
                               "不然海克斯标注显示不出来")
            return "failed"
        except Exception as e:
            logger.debug(f"海克斯助手：检查显示模式失败: {e}")
            return "failed"

    # --- 机器人那边的数据（梯队表、英雄攻略卡），取一次存着 ---
    def tiers(self) -> dict:
        """全英雄梯队 {英雄 id（字符串）: {"tier", "rank", "win_rate"}}；拿不到返回空表，10 分钟后再试"""
        now = time.time()
        if self._tiers and now - self._tiers_at < 6 * 3600:
            return self._tiers
        if now < self._tiers_retry:
            return self._tiers
        self._tiers_retry = now + 600
        try:
            resp = self.bot.get_aram_tiers()
            if isinstance(resp.get("champions"), dict) and resp["champions"]:
                self._tiers, self._tiers_at = resp["champions"], now
        except Exception as e:
            logger.debug(f"海克斯助手：梯队表没拿到: {e}")
        return self._tiers

    def champion_card(self, champion_id: int) -> dict | None:
        """一个英雄的攻略卡（技能加点、召唤师技能、出装、最强的海克斯）。每个英雄每小时最多问一次机器人"""
        hit = self._cards.get(champion_id)
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
        try:
            card = self.bot.get_aram_champion(champion_id)
        except Exception as e:
            logger.debug(f"海克斯助手：英雄 {champion_id} 的攻略没拿到: {e}")
            card = None
        if not (isinstance(card, dict) and card.get("ok")):
            card = None
        self._cards[champion_id] = (time.time() if card else time.time() - 3540, card)      # 没拿到的 1 分钟后可以再试
        if len(self._cards) > 60:
            self._cards.pop(next(iter(self._cards)))
        return card

    # --- 选人阶段：我现在的英雄和候选席上每个英雄的梯队 ---
    def _poll_select(self, lcu) -> None:
        try:
            if self.select_mayhem is None:            # 这次选人是不是海克斯大乱斗：问一次就够
                queue = ((lcu.get("/lol-gameflow/v1/session", timeout=3) or {}).get("gameData") or {}).get("queue") or {}
                self.select_mayhem = self.is_mayhem({"game_mode": str(queue.get("gameMode") or "").upper(),
                                                     "queue_id": queue.get("id")})
            if not self.select_mayhem:
                return
            session = lcu.get("/lol-champ-select/v1/session", timeout=3) or {}
        except Exception as e:
            logger.debug(f"海克斯助手：读选人信息失败: {e}")
            return
        state = parse_champ_select(session)
        if state == self.select_state:
            return
        changed_mine = (self.select_state or {}).get("champion_id") != state["champion_id"]
        self.select_state = state
        tiers = self.tiers()

        def tag(cid: int) -> dict:
            row = tiers.get(str(cid)) or {}
            return {"champion_id": cid, "name": self.champion_name(cid), "tier": row.get("tier"), "rank": row.get("rank"),
                    "win_rate": row.get("win_rate")}
        view = {"mine": tag(state["champion_id"]) if state["champion_id"] else None,
                "bench": sorted((tag(i) for i in state["bench"]), key=lambda t: t["rank"] if isinstance(t["rank"], (int, float)) else 999),
                "card": None}
        hit = self._cards.get(state["champion_id"])
        if hit and hit[1]:
            view["card"] = hit[1]
        self.events.put(("select", view))
        if state["champion_id"] and changed_mine and not view["card"]:
            def work(cid=state["champion_id"], base=view):
                card = self.champion_card(cid)
                if card and (self.select_state or {}).get("champion_id") == cid:     # 这会儿没又换英雄
                    self.events.put(("select", {**base, "card": card}))
            threading.Thread(target=work, daemon=True, name="aram-card").start()

    def icon_bytes(self, key) -> bytes | None:
        """一张图标（PNG 原始内容）。key：英雄编号，或者 ("item", 装备编号) / ("aug", 海克斯编号)。
        还没读到就是 None，先调 want_icons 去读"""
        return self._icons.get(key)

    @staticmethod
    def _icon_key_ok(key) -> bool:
        if isinstance(key, int):
            return key > 0
        return isinstance(key, tuple) and len(key) == 2 and key[0] in ("item", "aug") and isinstance(key[1], int) and key[1] > 0

    def _icon_path(self, lcu, key) -> str | None:
        """这张图标在客户端里的地址。装备和海克斯要先各读一次总表，查出每个编号对应哪张图"""
        if isinstance(key, int):
            return f"/lol-game-data/assets/v1/champion-icons/{key}.png"
        kind, ident = key
        table = self._icon_tables.get(kind)
        if table is None:
            path, field = (("/lol-game-data/assets/v1/items.json", "iconPath") if kind == "item"
                           else ("/lol-game-data/assets/v1/cherry-augments.json", "augmentSmallIconPath"))
            rows = lcu.get(path, timeout=8) or []
            table = {r.get("id"): r.get(field) for r in rows
                     if isinstance(r, dict) and str(r.get(field) or "").startswith("/lol-game-data/assets/")}
            self._icon_tables[kind] = table
        return table.get(ident)

    def want_icons(self, keys) -> None:
        """后台去客户端读这些图标（客户端自带的图，不联网）。读到了发一个 ("icons",) 事件，侧栏把占位换成图"""
        now = time.time()
        with self._icons_lock:
            todo = [k for k in dict.fromkeys(keys) if self._icon_key_ok(k) and k not in self._icons
                    and k not in self._icons_busy and now >= self._icons_retry.get(k, 0)]
            self._icons_busy.update(todo)
        if not todo:
            return

        def work():
            got = False
            for key in todo:
                try:
                    lcu = getattr(self.companion, "lcu", None)
                    path = self._icon_path(lcu, key) if lcu else None
                    raw = lcu.get_bytes(path) if path else None
                    if raw:
                        self._icons[key] = raw
                        got = True
                    else:
                        self._icons_retry[key] = time.time() + (20 if lcu else 5)
                except Exception as e:
                    self._icons_retry[key] = time.time() + 20
                    logger.debug(f"图标 {key}：{e}")
                finally:
                    with self._icons_lock:
                        self._icons_busy.discard(key)
            if got:
                self.events.put(("icons",))
        threading.Thread(target=work, daemon=True, name="aram-icons").start()

    def champion_name(self, champion_id) -> str:
        """英雄的名字：梯队表里带中文名；表还没拿到时用客户端给的英文代号"""
        name = (self._tiers.get(str(champion_id)) or {}).get("name")
        return name or (getattr(self.companion, "champions", None) or {}).get(str(champion_id), "")

    # --- 进入对局（读条）：十人战绩，海克斯大乱斗再加攻略卡和 AI 攻略 ---
    def _prepare_game(self, lcu, info: dict, late: bool = False) -> None:
        """进对局（读条开始）时准备数据。十人战绩、攻略卡 + AI 攻略各用一条线同时去取，谁先好谁先显示；
        这条线自己留下来盯游戏里的时钟：一有时间了 = 读条结束（收掉读条界面上的战绩标签），
        到 ARAM_PANEL_HIDE_AT 秒再收攻略侧栏。
        late：这一局已经准备过一次、那时还不知道是海克斯大乱斗，这次只补攻略和海克斯表"""
        game_id, teams = info["game_id"], info.get("teams") or []
        mine = next((p["team"] for p in teams if p.get("is_me")), None)
        allies = [p["champion_id"] for p in teams if p["team"] == mine and p["champion_id"]]
        enemies = [p["champion_id"] for p in teams if p["team"] != mine and p["champion_id"]]
        want_panel = bool(self.is_mayhem(info) and info.get("champion_id") and self.enabled and self.option("aram_panel"))
        want_guide = want_panel and self.option("aram_ai_guide") and time.time() >= self.guide_off_until
        if want_guide and len(enemies) < ARAM_GUIDE_MIN_ENEMIES:
            want_guide = False
            logger.info(f"海克斯助手：对面不到 {ARAM_GUIDE_MIN_ENEMIES} 个人（自定义 / 练习），这局不写 AI 建议；出装、加点和三选一的标注照常")
        # guide_failed：这局不会有 AI 建议（不写，或者没写成）——侧栏就不显示「AI 分析中」的占位条
        data = {"game_id": game_id, "mayhem": self.is_mayhem(info), "champion_id": info.get("champion_id"), "game_mode": info.get("game_mode") or ("KIWI" if self.is_mayhem(info) else ""),
                "players": None, "card": None, "guide": None, "guide_failed": not want_guide}
        if late and self.pregame_data.get("game_id") == game_id:
            shared = self.pregame_data              # 接着用上次那份：十人战绩可能已经在里面、或者还在往里填
            shared.update({k: data[k] for k in ("mayhem", "champion_id", "game_mode", "guide_failed")})
            data = shared
        self.pregame_data = data

        def publish():
            if self.prepared_game == game_id:         # 这会儿还是这一局
                self.events.put(("pregame", dict(data)))

        def players():
            try:
                sizes = [sum(1 for p in teams if p["team"] == n) for n in (1, 2)]
                if sizes == [5, 5] and self.config.get("player_stats", True) is not False:
                    started = time.time()

                    def partly(rows):                 # 查到一个贴一个
                        data["players"] = rows
                        publish()
                    data["players"] = collect_player_stats(lcu, teams, game_id, partly)
                    publish()
                    got = sum(1 for r in data["players"] if r.get("games"))
                    logger.info(f"十人战绩：{got} / {len(teams)} 个人查到了，用了 {time.time() - started:.0f} 秒"
                                + ("（客户端查别人的战绩是一个一个来的，没查过的每人要五六秒）" if time.time() - started > 20 else ""))
            except Exception as e:
                logger.debug(f"十人战绩：{e}")

        def guide():
            try:
                # 一局只问这一次（prepared_game 记着这局问过了，切出去再切回来不会重问）；
                # 机器人那边同一局同一个英雄也只让 AI 写一次，再问给的是存着的那份，不再花钱
                started = time.time()
                resp = self.bot.post_aram_guide({
                    "companion_version": VERSION, "game_id": game_id, "champion_id": info["champion_id"],
                    "allies": allies, "enemies": enemies})
                if resp.get("ok") and resp.get("lines"):
                    data["guide"] = resp["lines"]
                    publish()
                    logger.info(f"海克斯攻略（{time.time() - started:.1f} 秒）：" + "；".join(f"{ln.get('label')}：{ln.get('text')}" for ln in resp["lines"]))
            except HttpError as e:
                if e.status in (404, 503):            # 机器人不支持 / AI 没开 / 超了上限：这次开机别每局都问了
                    self.guide_off_until = time.time() + (3600 if e.status == 404 else 600)
                logger.debug(f"海克斯攻略：机器人回 {e.status}")
            except Exception as e:
                logger.debug(f"海克斯攻略：{e}")
            if not data["guide"]:
                data["guide_failed"] = True           # 让窗口别再显示「AI 分析中」的占位条
                publish()

        def card():
            # 以前只取一次：机器人刚重启时慢、请求超时，这一局的侧栏就整局都没内容，按住 Tab 也没反应
            champion_id = info["champion_id"]
            for attempt, wait in enumerate((0, *ARAM_CARD_RETRY_WAITS)):
                if wait:
                    time.sleep(wait)
                    self._cards.pop(champion_id, None)      # 上一次没取到的记录清掉，不然一分钟内不会真的去问
                if self.prepared_game != game_id:
                    return                                  # 这局已经结束了
                try:
                    got = self.champion_card(champion_id)
                except Exception as e:
                    logger.debug(f"英雄攻略：{e}")
                    got = None
                if got:
                    data["card"] = got
                    publish()
                    if attempt:
                        logger.info(f"海克斯助手：英雄攻略取到了（第 {attempt + 1} 次才成功），侧栏和按住 Tab 可以用了")
                    return
            data["card_failed"] = True
            publish()
            logger.info("海克斯助手：这局的英雄攻略一直没取到（机器人没回应），侧栏和按住 Tab 这局没有内容可显示；三选一的标注不受影响")

        if not late:
            threading.Thread(target=players, daemon=True, name="aram-players").start()
        if data["mayhem"] and info.get("champion_id") and self.enabled and self.option("aram_local_ocr"):
            threading.Thread(target=self._prepare_local, args=(info["champion_id"], game_id), daemon=True,
                             name="aram-table").start()
        if want_guide:
            threading.Thread(target=guide, daemon=True, name="aram-guide").start()     # AI 最慢，最先出发
        if want_panel:
            threading.Thread(target=card, daemon=True, name="aram-card").start()
        if late:
            return
        loaded, answered, deadline = False, None, time.time() + 900
        silent_since, note = time.time(), {}
        game_log, log_said, loaded_at, checked = GameLog(lcu, game_id), False, 0.0, False
        while self.prepared_game == game_id and time.time() < deadline:
            # 「读条结束」有两个互不相干的信号，谁先到算谁的：游戏的接口报的游戏内时间，和游戏自己写的日志。
            # 问接口一次最长要等 1.5 秒，所以问之前、问之后各看一眼日志
            if not loaded and not log_said:
                log_said = bool(game_log.started())
            seconds = live_clock(lcu, note)
            if not loaded and not log_said:
                log_said = bool(game_log.started())
            now = time.time()
            if seconds is not None:
                silent_since = now
                if answered is None:
                    answered = now                    # 游戏的接口开始有回应了 = 我这台电脑加载完了（别人可能还没）
            if not loaded:
                # 游戏的接口有回应不等于读条结束：自己加载完了、还在等别人的时候它就有回应了，只是游戏里的时间还停在 0。
                # 以前一有回应就当读条结束，电脑快的人战绩标签闪一下就没了。要等游戏里的时间真的走起来才算
                if seconds is not None and seconds >= ARAM_LOADED_AT:
                    loaded = True
                    logger.info(f"读条结束，游戏开始了（游戏内时间 {seconds:.0f} 秒；自己加载完以后又等了别人 {now - answered:.0f} 秒）")
                elif log_said:
                    loaded = True
                    logger.info("读条结束，游戏开始了（从游戏自己的日志里看到的"
                                + ("" if seconds is not None else f"；游戏的接口这会儿问不到：{note.get('why') or '不知道原因'}") + "）")
                elif seconds is None and now - silent_since >= ARAM_LOAD_SILENT_MAX:
                    # 两个信号都没有：接口一直问不到，日志也没用上。等够了就当作读条已经结束，并把原因写下来
                    loaded = True
                    logger.warning(f"读条界面的战绩标签：已经连续 {ARAM_LOAD_SILENT_MAX} 秒问不到游戏里的时间"
                                   f"（原因：{note.get('why') or '不知道'}），游戏自己的日志也没用上（{game_log.why or '里面还没写游戏开始'}），"
                                   f"没法知道读条结束了没有，先把标签收起来，免得一直挡着游戏画面")
                if loaded:
                    loaded_at = now
                    self.events.put(("loaded", game_id))
            elif not checked and now - loaded_at >= ARAM_LOADED_CHECK:
                # 消息发出去了，窗口那边收没收到？没收到的话标签还挂着，问题就不在「不知道读条结束」，而在窗口
                checked = True
                if self.overlay_alive and self.loaded_handled != game_id:
                    logger.warning(f"读条结束的消息发出去 {ARAM_LOADED_CHECK} 秒了，插件的窗口还没处理（界面卡住了？），"
                                   f"战绩标签可能还挂在游戏画面上")
            # 游戏的接口问不到时，按「读条结束后过了多久」来算
            if (seconds is not None and seconds >= ARAM_PANEL_HIDE_AT) or (
                    seconds is None and loaded and now - loaded_at >= ARAM_PANEL_HIDE_AT):
                self.started_game = game_id
                self.events.put(("started", game_id))
                return
            time.sleep(1.0 if loaded else 0.7)

    def client_augment_names(self) -> dict:
        """玩家自己客户端里每个海克斯叫什么（客户端当前语言）。读不到返回空表，下一局再试"""
        if self._client_names is not None:
            return self._client_names
        try:
            lcu = getattr(self.companion, "lcu", None)
            rows = lcu.get("/lol-game-data/assets/v1/cherry-augments.json", timeout=8) if lcu else None
            names = {str(r.get("id")): str(r.get("nameTRA")).strip() for r in rows or []
                     if isinstance(r, dict) and isinstance(r.get("id"), int) and r.get("nameTRA")}
            if names:
                self._client_names = names
                return names
        except Exception as e:
            logger.debug(f"海克斯助手：没读到客户端里的海克斯名字（{e}）")
        return {}

    def _prepare_local(self, champion_id: int, game_id) -> None:
        """为本机认字做准备（读条时做，三选一出来时就都齐了）：加载认字模型，取这个英雄的整张海克斯表。
        哪样没成都没关系：到时候照旧把截图交给机器人认"""
        try:
            if not LOCAL_OCR.load():
                logger.debug(f"海克斯助手：本机认字用不了（{LOCAL_OCR.error}），照旧交给机器人认")
                return
            if time.time() < self.table_off_until:
                return
            # 每局都重新取一次：版本更新后梯队会变，机器人也靠这个请求数有多少局在用。取不到就接着用上次的
            resp = self.bot.get_aram_table(champion_id, game_id)
            if resp.get("ok") and resp.get("cards"):
                if champion_id not in self.tables and len(self.tables) > 8:
                    self.tables.pop(next(iter(self.tables)))
                index = aram_table_index(resp, self.client_augment_names())
                self.tables[champion_id] = index
                extra = f"（另有 {len(index['local'])} 个按你客户端里的叫法来认）" if index["local"] else ""
                logger.info("海克斯助手：这局在本机认卡片，不用上传截图" + extra)
        except HttpError as e:
            if e.status == 404:                       # 机器人还是旧版本，没有这个接口
                self.table_off_until = time.time() + 3600
            logger.debug(f"海克斯助手：没取到整张海克斯表（机器人回 {e.status}），{self._table_fallback(champion_id)}")
        except Exception as e:
            logger.debug(f"海克斯助手：没取到整张海克斯表（{e}），{self._table_fallback(champion_id)}")

    def _table_fallback(self, champion_id: int) -> str:
        return "接着用上次取的那份" if champion_id in self.tables else "照旧交给机器人认"

    def local_index(self, champion_id=None) -> dict | None:
        """这局能不能在本机认：模型加载好了、这个英雄的表也取到了，就返回那张表；否则 None"""
        if not LOCAL_OCR.ready or not self.option("aram_local_ocr"):
            return None
        if champion_id is None:
            champion_id = (self.game_info() or {}).get("champion_id")
        return self.tables.get(champion_id)

    @staticmethod
    def _shoot(layout: dict, counts=(3,)) -> dict:
        """截卡片的标题，counts 里每种排法（三张 / 四张）各一份：
        {张数: ([(像素, 宽, 高)], 每条的指纹, 有几条看着像卡片标题)}"""
        return aram_title_shots(layout, counts)

    def _gone(self) -> None:
        if self.shown_bits is not None:
            self.events.put(("clear",))
            if self.cards_gone_at is None:
                self.cards_gone_at = time.time()      # 标注过的卡片没了：可能是选完了，也可能只是收起来了，先记下时刻
        self.shown_bits, self.miss, self.last_names, self.same_streak = None, 0, (), 0

    def _tick_level(self, info: dict | None) -> None:
        """对局中每秒问一次等级和死没死（另起一条线去问，问不到也不卡热键和扫描）"""
        now, game_id = time.time(), (info or {}).get("game_id")
        if game_id != self.slot_game:                 # 换了一局：从头数
            self.slot_game, self.level, self.level_at = game_id, None, 0.0
            self.unlocked_seen, self.picks_done, self.cards_gone_at = 0, 0, None
            self.pick_names, self.dead, self.fountain_until = set(), None, 0.0
            self.slot_since, self.unlock_until = 0.0, 0.0
            self.card_count = None                    # 嘉宾每局不一样：三张还是四张重新认
        if now < self.next_level or self.level_busy:
            return
        self.next_level, self.level_busy = now + 1.0, True

        def work():
            try:
                me = live_me(getattr(self.companion, "lcu", None))
                if me is not None and self.slot_game == game_id:
                    level = me["level"]
                    self.level, self.level_at = level, time.time()
                    if not self.slot_since:
                        self.slot_since = self.level_at
                    self.dead = me["dead"]
                    if self.dead:
                        self.fountain_until = self.level_at + ARAM_FOUNTAIN_GRACE
                    unlocked = sum(1 for lv in ARAM_PICK_LEVELS if level >= lv)
                    if unlocked > self.unlocked_seen:
                        if self.unlocked_seen:        # 开局那一次不用说
                            logger.info(f"海克斯助手：升到 {level} 级，第 {unlocked} 次海克斯可以选了")
                            self.unlock_until = self.level_at + ARAM_FOUNTAIN_GRACE
                        self.unlocked_seen = unlocked
            finally:
                self.level_busy = False
        threading.Thread(target=work, daemon=True, name="aram-level").start()

    def _pick_done(self, why: str) -> None:
        """记一次「选完了」。最多记到一局的上限，数错了也不会越记越多"""
        self.picks_done = min(self.picks_done + 1, ARAM_PICK_MAX)
        self.cards_gone_at, self.pick_names = None, set()
        logger.debug(f"海克斯助手：第 {self.picks_done} 次海克斯算选完了（{why}）")

    def _note_cards(self, cards: list) -> None:
        """认出一组卡片时调用：判断这是不是新的一次三选一。
        重掷只换一张，收起来再打开一张都不变；三张全换了，就是上一次已经选掉、接着选攒下的下一个"""
        names = {str(c.get("name")) for c in cards if c.get("matched") and c.get("name")}
        if not names:
            return
        if self.pick_names and not (names & self.pick_names):
            self._pick_done("换了一组新的卡")
        self.pick_names = names
        self.cards_gone_at = None                     # 卡片还在：这一次还没选完

    def _may_pick(self, now: float) -> bool:
        """这会儿三选一的卡片有没有可能在屏幕上（标注没显示着的时候才问）。False = 不可能，不用截图。
        规则见 ARAM_PICK_LEVELS 上面那段说明。拿不准的一律算「有可能」"""
        if self.cards_gone_at is not None:
            if now - self.cards_gone_at < ARAM_PICK_CONFIRM_SECONDS:
                return True                           # 标注过的卡片刚消失：可能只是收起来了，或者马上出攒着的下一组
            self._pick_done("卡片消失够久了")
        if self.level is None or now - self.level_at > 15:
            return True                               # 读条中，或者游戏的接口问不到：退回老办法
        if self.dead is None:                         # 等级问得到、死没死问不到：只能按等级数还欠不欠
            return sum(1 for lv in ARAM_PICK_LEVELS if self.level >= lv) > self.picks_done
        if self.dead or now < self.fountain_until or now < self.unlock_until:
            return True                               # 死着 / 刚复活还在泉水 / 刚升到解锁的那一级
        return self.picks_done == 0 and now - self.slot_since < ARAM_FIRST_PICK_SECONDS     # 开局第一次

    def _scan(self) -> None:
        """自动识别的一步"""
        layout = game_layout()
        if layout is None:                    # 切出去了：标注对不上位置，收掉；回来以后重新认
            self._gone()
            self.prev_bits = None
            return
        if _aram_win().GetAsyncKeyState(ARAM_PEEK_VK) & 0x8000:
            # 按着 Tab：计分板盖在画面上，上面的数字会被当成卡片标题。这会儿不截也不认，已经显示的标注原样留着
            self.prev_bits = None
            return
        now = time.time()
        if self.shown_bits is None and not self._may_pick(now):
            self.prev_bits = None                 # 这会儿卡片不可能在屏幕上（人活着在外面，也没有刚解锁的）：不截图
            return
        if self.shown_bits is not None:
            # 正显示着：按显示着的那种排法盯着。只要还有「张数减一」张像卡片就留着（鼠标悬停的那张会发光、变样）；
            # 连着两次都不像了才是选完了
            n = self.shown_count
            shots, bits, looks = self._shoot(layout, (n,))[n]
            stable = aram_same(bits, self.prev_bits)
            self.prev_bits = bits
            if looks < n - 1:
                self.miss += 1
                if self.miss >= 2:
                    self._gone()
                return
            self.miss = 0
            if stable and not aram_same(bits, self.shown_bits) and now >= self.next_upload and not self.busy:
                self._start(layout, [(n, shots, bits)], auto=True)    # 重掷换了卡：重认一次，认出来之前旧的标注先留着
            return
        # 还没显示。卡片是三张还是四张（嘉宾是「音乐大师 烬」的局每次都是四张）：这一局认出来过就只看那一种，
        # 还没认出来过就两种位置都看——每张卡的标题条都像标题的那种才去认
        counts = (self.card_count,) if self.card_count else ARAM_CARD_COUNTS
        taken = self._shoot(layout, counts)
        seen = tuple(sig for n in counts for sig in taken[n][1])
        stable = aram_same(seen, self.prev_bits)
        self.prev_bits = seen
        if not self.option("aram_auto"):
            return                                # 自动标注关了：只有按热键才认（认出来以后上面那段照样盯着卡片）
        local = self.local_index() is not None
        full = [(n, taken[n][0], taken[n][1]) for n in counts if taken[n][2] >= n]
        # 交给机器人认的时候要等画面停稳了再发（一来一回不便宜）；本机认只要几十毫秒，卡片还在翻就可以先认着，
        # 不过没停稳时要每一张都认出来才显示（见 _recognize 的 strict）
        if not full or (not stable and not local) or self.busy or now < self.next_upload or now < self.auto_off_until:
            return
        if self.neg_bits is not None and now < self.neg_until and aram_same(seen, self.neg_bits):
            return                                # 这个画面刚认过，不是卡片
        self._start(layout, full, auto=True, strict=not stable, seen=seen)

    def press(self) -> None:
        """热键：马上认一次"""
        now = time.time()
        if self.busy or now - self.last_press < ARAM_COOLDOWN:
            return
        self.last_press = now
        layout = game_layout()
        if layout is None:
            logger.info(f"海克斯助手：按了 {self.hotkey_name}，但游戏窗口不在最前面，没法识别")
            return                            # 游戏不在最前面：截不到，也没地方显示
        # 手动的不管这一局认定过几张，三张和四张的位置都截：万一认定错了，按一下热键就能改过来。
        # 先试标题条更像标题的那种；一样像时先试这一局认定过的，再不然先试三张
        taken = self._shoot(layout, ARAM_CARD_COUNTS)
        order = sorted(ARAM_CARD_COUNTS, key=lambda n: (-taken[n][2] / n, n != self.card_count, n))
        logger.info(f"海克斯助手：按了 {self.hotkey_name}，" + "、".join(
            f"按{ARAM_COUNT_WORDS[n]}张的位置看有 {taken[n][2]} 张像标题" for n in ARAM_CARD_COUNTS) + "，正在识别")
        self._start(layout, [(n, taken[n][0], taken[n][1]) for n in order], auto=False)

    def _start(self, layout: dict, variants: list, auto: bool, strict: bool = False, seen=None) -> None:
        self.busy = True
        self.next_upload = time.time() + (ARAM_LOCAL_RECHECK if self.local_index() is not None else ARAM_RECHECK_SECONDS)
        threading.Thread(target=self._recognize, args=(layout, variants, auto, strict, seen), daemon=True,
                         name="aram-recognize").start()

    def _read_cards(self, info: dict, layout: dict, shots: list, index, auto: bool) -> tuple[list, bool]:
        """认一组标题：能在本机认就在本机认，否则发给机器人。返回 (每张卡的结果, 是不是本机认的)"""
        if index is not None:
            try:
                exact = index["exact"]
                return aram_local_cards([LOCAL_OCR.read(raw, width, height, lambda text: aram_norm(text) in exact)
                                         for raw, width, height in shots], index), True
            except Exception as e:                    # 本机认出了岔子：这一次交给机器人
                logger.debug(f"海克斯助手：本机认字出错（{e}），这次交给机器人")
        images = [base64.b64encode(png_gray(raw, width, height)).decode() for raw, width, height in shots]
        resp = self.bot.post_aram_augments({
            "companion_version": VERSION, "game_id": info.get("game_id"), "champion_id": info["champion_id"],
            "game_mode": info.get("game_mode"), "queue_id": info.get("queue_id"),
            "screen": list(layout["client"][2:]), "auto": auto, "images": images})
        return [c for c in resp.get("cards") or [] if isinstance(c, dict)], False

    def _recognize(self, layout: dict, variants: list, auto: bool, strict: bool = False, seen=None) -> None:
        """认卡片的标题。variants：[(张数, [(像素, 宽, 高)], 指纹)]，一般只有一种排法；还分不清是三张还是四张时
        两种都在里面，先试排在前面的，对上的名字不够多再试后面的，取对上名字多的那种。
        auto=True 是自动扫到的：认不出来就悄悄算了，不在游戏画面上弹提示。
        strict=True 是画面还没停稳时认的：每一张都认出来才显示，免得翻到一半的卡标成「没认出来」。
        seen：自动扫到时那一眼的全部指纹（认不出来时记下「这个画面不是卡片」用）"""
        failed = 0                                    # 交给机器人认、被它退回来的那一次是几张
        try:
            info = self.game_info() or {}
            if not info.get("champion_id"):
                if not auto:
                    self.events.put(("msg", layout, "还没读到你这局的英雄，过几秒再按"))
                return
            if not auto:
                self.events.put(("busy", layout))
            started = time.time()
            index, best, error = self.local_index(info["champion_id"]), None, None
            for count, shots, bits in variants:
                try:
                    got, by_local = self._read_cards(info, layout, shots, index, auto)
                except Exception as e:
                    if error is None:
                        error, failed = e, count
                    continue                          # 这种排法没认成（比如老版本的机器人不收四张）：接着试另一种
                hit = sum(1 for c in got if c.get("matched"))
                if best is None or hit > best[0]:
                    best = (hit, count, got, bits, by_local)
                if hit >= max(2, count - 1):
                    break                             # 已经够明确了：不用再试另一种排法
            if best is None:
                raise error if error is not None else RuntimeError("没有可认的标题")
            matched, count, cards, bits, local = best
            where, word = "本机" if local else "机器人", ARAM_COUNT_WORDS.get(count, str(count))
            if matched >= (count if auto and strict else 2 if auto else 1):
                self.events.put(("cards", layout, cards, count))
                self.shown_bits, self.shown_count, self.miss = bits, count, 0
                if matched >= 2 and count != self.card_count:
                    # 嘉宾一局不变：是「音乐大师 烬」就每次四张，不是就每次三张。认定以后这一局只看这一种位置
                    if count == 4 or self.card_count:
                        logger.info(f"海克斯助手：这一局每次是{word}张卡，标注按{word}张来摆")
                    self.card_count = count
                self._note_cards(cards)               # 还是同一次（重掷、收起又打开），还是已经换成下一次了
                self.neg_bits, self.neg_streak = None, 0
                names = tuple(aram_card_line(c) for c in cards)
                if names != self.last_names:
                    self.last_names, self.same_streak = names, 0
                    logger.info("海克斯：" + " / ".join(names) + f"（{where} {int((time.time() - started) * 1000)} 毫秒）")
                else:                                     # 画面动了但卡没换（多半是鼠标悬停）：下次重认往后推，最多隔 6 秒（本机认的 1.5 秒）
                    self.same_streak += 1
                    self.next_upload = time.time() + (min(1.5, ARAM_LOCAL_RECHECK * 2 ** min(self.same_streak, 3)) if local
                                                      else min(6.0, ARAM_RECHECK_SECONDS * 2 ** min(self.same_streak, 3)))
            elif auto:
                logger.debug(f"海克斯助手：自动认了一次（{where}），没对上名字：" + " / ".join(str(c.get("text") or "") for c in cards))
                # 本机觉得像、机器人认不出名字：多半不是海克斯三选一（或者卡片还在翻）。记下这个画面，越是连着白发越晚再发。
                # 都读到了字、却一张都对不上的，是别的三选一（属性碎片）或商店：这个画面一分钟内不再问，别的画面也多等一会儿
                wrong = matched == 0 and sum(1 for c in cards if c.get("text")) >= 2
                seen = bits if seen is None else seen     # 记的是扫描时那一眼的全部指纹（两种排法都看时是七条）
                if local:
                    # 本机认的不花网络：只记住「这个画面不是」，别的画面马上可以再认（卡片翻到一半时就是这样，下一眼就认出来了）
                    self.neg_bits, self.neg_until = seen, time.time() + (60 if wrong else 3)
                    self.next_upload = time.time() + ARAM_LOCAL_RECHECK
                else:
                    self.neg_bits, self.neg_until = seen, time.time() + (60 if wrong else 30)
                    self.neg_streak += 2 if wrong else 1
                    self.next_upload = time.time() + min(15.0, ARAM_RECHECK_SECONDS * 2 ** min(self.neg_streak, 4))
            elif matched == 0 and sum(1 for c in cards if c.get("text")) >= 2:
                logger.info(f"海克斯助手：这{word}张不是海克斯（读到的是 " + " / ".join(str(c.get("text") or "") for c in cards) + "）")
                self.events.put(("msg", layout, f"这{word}张不是海克斯，没有推荐"))
            elif any(c.get("text") for c in cards):
                logger.info("海克斯助手：读到了字但对不上海克斯的名字：" + " / ".join(str(c.get("text") or "") for c in cards))
                self.events.put(("cards", layout, cards, count))      # 读到字了但对不上：把读到的显示出来
                self.shown_bits, self.shown_count, self.miss = bits, count, 0
            else:
                logger.info("海克斯助手：没在截图里读到字")
                self.events.put(("msg", layout, "没看到海克斯卡片，等卡片翻开再按一次"))
        except HttpError as e:
            text = {401: "令牌失效了，看插件窗口的提示", 404: "机器人还不支持海克斯助手",
                    429: "识别得太频繁了，等几秒", 503: "机器人暂时认不了，稍后再试"}.get(e.status, f"机器人出错（{e.status}）")
            old_bot = e.status == 400 and failed == 4     # 2026-11-20.4 之前的机器人最多收三张图，四张会退回来
            if old_bot:
                text = "机器人还认不了四张卡的，要等它更新"
            if auto:
                # 自动的不往游戏画面上弹错误；这类错误短时间内再试也一样，歇一会儿（期间按热键仍然可以手动试）
                pause = 600 if e.status in (401, 404) or old_bot else 20
                if time.time() >= self.auto_off_until:
                    logger.info(f"海克斯助手：{text}，自动识别先停 {pause} 秒")
                self.auto_off_until = time.time() + pause
            else:
                logger.info(f"海克斯助手：{text}")
                self.events.put(("msg", layout, text))
        except Exception as e:
            if auto:
                logger.debug(f"海克斯助手：没连上机器人（{e}）")
                self.auto_off_until = time.time() + 10
            else:
                logger.info(f"海克斯助手：没连上机器人（{e}）")
                self.events.put(("msg", layout, "没连上机器人，稍后再按"))
        finally:
            self.busy = False


def aram_card_text(card: dict) -> str:
    """一张卡在标注条上的字（梯队字母另外用大字显示）"""
    if not card.get("matched"):
        text = str(card.get("text") or "").strip()
        return f"{text[:8]} · 没有数据" if text else "没认出来"
    rank, rarity_rank = card.get("rank"), card.get("rarity_rank")
    if not isinstance(rank, (int, float)):
        return "没有统计数据"
    text = ("总第 " if card.get("source") == "champion" else "全英雄第 ") + str(int(rank))
    if isinstance(rarity_rank, (int, float)) and card.get("rarity_label"):
        text += f" · {card['rarity_label']}第 {int(rarity_rank)}"
    return text


def decode_png(raw: bytes):
    """把 8 位、不隔行的 RGB / RGBA PNG 解成 (宽, 高, 每像素几个字节, 像素)。别的格式返回 None。
    客户端的英雄头像、装备图标、海克斯图标都是这种；用它是因为 Tk 自己读图拿不到透明度"""
    import struct
    import zlib
    if raw[:8] != bytes([137, 80, 78, 71, 13, 10, 26, 10]):
        return None
    pos, idat, head = 8, [], None
    while pos + 8 <= len(raw):
        length, kind = struct.unpack(">I4s", raw[pos:pos + 8])
        body = raw[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
        pos += 12 + length
    if not head:
        return None
    width, height, depth, ctype, _, _, interlace = head
    if depth != 8 or ctype not in (2, 6) or interlace or not 0 < width <= 512 or not 0 < height <= 512:
        return None
    bpp = 3 if ctype == 2 else 4
    data, stride = zlib.decompress(b"".join(idat)), width * bpp
    if len(data) < height * (stride + 1):
        return None
    out, prev, p = bytearray(height * stride), bytearray(stride), 0
    for y in range(height):
        kind, line = data[p], bytearray(data[p + 1:p + 1 + stride])
        p += 1 + stride
        if kind == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif kind == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif kind == 3:
            for i in range(stride):
                line[i] = (line[i] + (((line[i - bpp] if i >= bpp else 0) + prev[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                a, b, c = (line[i - bpp] if i >= bpp else 0), prev[i], (prev[i - bpp] if i >= bpp else 0)
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return width, height, bpp, bytes(out)


def shrink_icon(raw: bytes, size: int, cut: float = 0.0, bg: str = "#0A1428"):
    """把一张图标缩成 size 像素见方，返回可以直接喂给 Tk 的一行行颜色；解不了返回 None。
    cut：四周各裁掉多少（英雄头像有一圈黑边）；透明的地方垫上 bg。按块取平均，不会有锯齿"""
    decoded = decode_png(raw)
    if not decoded:
        return None
    width, height, bpp, px = decoded
    edge = int(min(width, height) * cut)
    x0, y0, sw, sh = edge, edge, width - 2 * edge, height - 2 * edge
    if sw <= 0 or sh <= 0:
        return None
    br, bgc, bb = int(bg[1:3], 16), int(bg[3:5], 16), int(bg[5:7], 16)
    rows = []
    for dy in range(size):
        ya, yb = y0 + dy * sh // size, y0 + max(dy * sh // size + 1, (dy + 1) * sh // size)
        line = []
        for dx in range(size):
            xa, xb = x0 + dx * sw // size, x0 + max(dx * sw // size + 1, (dx + 1) * sw // size)
            r = g = b = alpha = 0
            for y in range(ya, yb):
                base = (y * width + xa) * bpp
                for i in range(base, base + (xb - xa) * bpp, bpp):
                    a = px[i + 3] if bpp == 4 else 255
                    r, g, b, alpha = r + px[i] * a, g + px[i + 1] * a, b + px[i + 2] * a, alpha + a
            full = (yb - ya) * (xb - xa) * 255
            rest = full - alpha
            line.append(f"#{(r + br * rest) // full:02x}{(g + bgc * rest) // full:02x}{(b + bb * rest) // full:02x}")
        rows.append("{" + " ".join(line) + "}")
    return rows


def aram_card_title(card: dict) -> str:
    """标注条第一行：认出来的海克斯名字（玩家能和卡片对一眼，认错了看得出来）。没认出来的照旧写读到了什么"""
    if card.get("matched") and card.get("name"):
        return str(card["name"])
    return aram_card_text(card)


def aram_card_stats(card: dict, short: bool = False) -> tuple[str, str]:
    """标注条第二行：排名、胜率、比这个英雄的平均高低多少、场次。返回 (文字, 颜色)；没认出来返回 ("", "")。
    short=True 省掉「比平均」三个字（放不下时用）"""
    if not card.get("matched"):
        return "", ""
    win, games, delta, rank = card.get("win_rate"), card.get("games"), card.get("delta"), card.get("rank")
    world = card.get("source") == "global"      # 这个英雄没有这张的数据，用的是全英雄的统计：和英雄自己的胜率不是一把尺子，要写明白
    parts = []
    if isinstance(rank, (int, float)):
        parts.append(("全英雄第 " if world else "第 ") + str(int(rank)))
    if isinstance(win, (int, float)):
        parts.append(f"胜率 {win * 100:.1f}%")
    if isinstance(delta, (int, float)):
        parts.append(("" if short else "比平均 ") + f"{delta * 100:+.1f}%")
    if isinstance(games, (int, float)) and games > 0:
        parts.append(f"{games / 10000:.1f} 万场" if games >= 10000 else f"{int(games)} 场")
    if card.get("low_sample"):
        parts.append("样本少")
    if not parts:
        return "没有统计数据", HEX["muted"]
    color = HEX["muted"]
    if isinstance(delta, (int, float)) and not card.get("low_sample"):
        color = HEX["ok"] if delta >= 0.02 else HEX["bad"] if delta <= -0.02 else HEX["muted"]
    return " · ".join(parts), color


def aram_card_combo(card: dict, short: bool = False) -> str:
    """标注条第三行：这张和哪张一起拿是天胡组合。short=True 不带场次（长名字放不下时用）"""
    combos = [c for c in card.get("combos") or [] if isinstance(c, dict) and c.get("with")]
    if not card.get("matched") or not combos:
        return ""
    best = combos[0]
    text = f"天胡 + {best['with']}"
    if isinstance(best.get("win_rate"), (int, float)):
        text += f" {best['win_rate'] * 100:.1f}%"
    if not short and isinstance(best.get("games"), (int, float)):
        text += f"（{int(best['games'])} 场）"
    return text


def aram_card_line(card: dict) -> str:
    """日志里的一张卡"""
    if not card.get("matched"):
        return f"？{card.get('text') or ''}"
    return f"{card.get('name')} {card.get('tier') or '-'}" + ("（推荐）" if card.get("best") else "（陷阱）" if card.get("trap") else "")


# 窗口：海克斯金色主题。插件本身照常在后台线程里跑，窗口只负责显示和启动游戏
# ----------------------------------------------------------------------------
HEX = {"bg": "#0A1428", "title": "#010A13", "gold": "#C8AA6E", "gold_hi": "#F0E6D2", "text": "#F0E6D2",
       "muted": "#A09B8C", "btn": "#1E2328", "btn_hover": "#1E282D", "btn_down": "#111820", "line": "#3C3C41",
       "ok": "#0AC8B9", "bad": "#E84057", "log": "#8C8B85"}
UI_FONT = "Microsoft YaHei UI"
LOG_LINES = 300


def _mix(a: str, b: str, t: float) -> str:
    """两个 #RRGGBB 颜色之间按比例取一个：t=0 是 a，t=1 是 b（Tk 的字没有透明度，渐变只能一帧一帧换颜色）"""
    t = min(1.0, max(0.0, t))
    return "#" + "".join(f"{round(int(a[i:i + 2], 16) + (int(b[i:i + 2], 16) - int(a[i:i + 2], 16)) * t):02X}" for i in (1, 3, 5))


class _UiLogHandler(logging.Handler):
    def __init__(self, q):
        super().__init__(logging.INFO)
        self.q = q
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M"))

    def emit(self, record):
        try:
            self.q.put(self.format(record))
        except Exception:
            pass


ARAM_KEY_COLOR = "#FE01FD"        # 悬浮层的「透明色」：这个颜色的地方看得见后面的游戏
ARAM_TIER_COLORS = {"S": "#F0C75E", "A": HEX["ok"], "B": HEX["text"]}
ARAM_BAR_BG, ARAM_BAR_EDGE = HEX["title"], "#785A28"
ARAM_SHOW_MS, ARAM_MSG_MS = 60000, 3000     # 标注平时由后台盯着卡片、卡片没了就收；60 秒只是保险
ARAM_DROP = (-8, -4, -2, -1, 0)   # 标注条落下来的位移（像素，先快后慢），每 30 毫秒一步


class AramOverlay:
    """海克斯助手的标注：盖在游戏画面上的一层透明窗口，鼠标点得穿、不抢焦点，
    三张卡片上方各一条深色金边的标注（梯队字母 + 认出来的海克斯名字），推荐的那条描边变亮、带「推荐」角标。
    下面一行小字（排名、胜率、比这个英雄的平均高低多少、场次）；这张能凑天胡组合的再多一行金字；
    选的人多却掉胜率的是「陷阱」，描边和角标是红的。行数多的条往上长，下沿始终贴着卡片。
    过程：三选一出来、后台认出三张卡 → 三条标注从左到右各隔 60 毫秒落下 8 像素到位 → 最后推荐的那条亮起来
    → 一直留到选完（后台发现卡片没了就收掉）；重掷换了卡时原地换字，不重放动画；
    游戏窗口移动、切走时立刻消失。按热键手动识别时，先在中间那张卡上方显示「识别中」和三个依次亮起的小点"""

    def __init__(self, root, assistant: AramAssistant):
        import tkinter as tk
        self.tk, self.root, self.assistant = tk, root, assistant
        self.layout = None
        self.jobs: list = []            # 排着队的动画步骤，换画面时要全部取消
        self.cards_on = False           # 现在显示的是不是一组卡的结果（不是「识别中」或提示）
        self.data: dict = {}            # 后台准备好的选人 / 读条数据
        self.panel = None               # 攻略侧栏（AramPanel），由 CompanionWindow 接上
        self.badges = None              # 读条界面上的十人战绩标签（LoadingBadges）
        self.dot_step = 0
        win = self.win = tk.Toplevel(root)
        win.withdraw()
        win.overrideredirect(True)
        win.config(bg=ARAM_KEY_COLOR)
        win.attributes("-topmost", True)
        win.attributes("-transparentcolor", ARAM_KEY_COLOR)
        win.geometry("1x1+0+0")
        # Tk 这边只在这里显示一次，之后的显示 / 隐藏都直接用系统接口（带「不激活」）：
        # Tk 自己的 deiconify 会把窗口激活，对局中一激活游戏就丢了焦点
        win.deiconify()
        win.update_idletasks()
        w = _aram_win()
        self.hwnd = int(w.GetAncestor(win.winfo_id(), 2) or 0)          # GA_ROOT
        # 分层 | 鼠标穿透 | 不抢焦点 | 不进任务栏
        w.SetWindowLongW(self.hwnd, -20, w.GetWindowLongW(self.hwnd, -20) | 0x80000 | 0x20 | 0x08000000 | 0x80)
        self._hide_window()
        self.bars = [self._make_bar() for _ in range(max(ARAM_CARD_COUNTS))]
        self.cards_count = 3            # 现在显示着的那组卡是几张
        assistant.overlay_alive = True
        root.after(40, self._poll)

    def _hide_window(self) -> None:
        # SWP_HIDEWINDOW | NOSIZE | NOMOVE | NOZORDER | NOACTIVATE
        _aram_win().SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x0080 | 0x0001 | 0x0002 | 0x0004 | 0x0010)

    def _make_bar(self) -> dict:
        tk = self.tk
        edge = tk.Frame(self.win, bg=ARAM_BAR_EDGE)
        body = tk.Frame(edge, bg=ARAM_BAR_BG)
        tier = tk.Label(body, bg=ARAM_BAR_BG, fg=HEX["text"], padx=0, pady=0)
        text = tk.Label(body, bg=ARAM_BAR_BG, fg=HEX["muted"], padx=0, pady=0, anchor="w")
        tag = tk.Label(body, bg=HEX["gold"], fg=HEX["title"], text="推荐", padx=0, pady=0)
        sub = tk.Label(body, bg=ARAM_BAR_BG, fg=HEX["muted"], padx=0, pady=0, anchor="w")      # 胜率 · 比平均 · 场次
        combo = tk.Label(body, bg=ARAM_BAR_BG, fg="#F0C75E", padx=0, pady=0, anchor="w")       # 天胡 + 另一张
        dots = [tk.Label(body, bg=ARAM_BAR_BG, fg=HEX["line"], text="●", padx=0, pady=0) for _ in range(3)]
        return {"edge": edge, "body": body, "tier": tier, "text": text, "tag": tag, "sub": sub, "combo": combo,
                "dots": dots, "x": 0, "y": 0, "extra": 0}

    # --- 摆放 ---
    def _geometry(self, layout: dict, slot: int, count: int = 3) -> tuple[int, int, int, int]:
        """一共 count 张卡时，第 slot 条标注在悬浮层里的位置：横向对准卡片中线，贴在卡片上沿的上方。
        四张时相邻两张卡的中线隔 19% 画面宽，条宽 15.5%，不会互相压住"""
        left, top, cw, ch = layout["content"]
        width, height = int(cw * 0.155), max(22, int(ch * 0.043))
        cx = left + cw * aram_centers(count)[slot]
        return int(cx - width / 2) - layout["client"][0], int(top + ch * 0.118) - layout["client"][1], width, height

    def _show_window(self, layout: dict) -> bool:
        if self.layout != layout:
            left, top, width, height = layout["client"]
            # HWND_TOPMOST，SWP_NOACTIVATE | SWP_SHOWWINDOW：用系统接口摆位置，副屏在左边（坐标是负数）时也对
            if not _aram_win().SetWindowPos(self.hwnd, -1, left, top, width, height, 0x0010 | 0x0040):
                return False
            self.layout = layout
            self.win.update_idletasks()               # 让 Tk 知道窗口变大了，下面按新尺寸摆标注条
        self.win.attributes("-alpha", 1.0)
        return True

    def _style(self, bar: dict, layout: dict, *, bright: bool, trap: bool = False) -> None:
        ch = layout["content"][3]
        px = max(11, int(ch * 0.0165))
        bar["tier"].config(font=(UI_FONT, -int(px * 1.35), "bold"))
        bar["text"].config(font=(UI_FONT, -px))
        bar["tag"].config(font=(UI_FONT, -max(10, px - 2)), padx=max(3, px // 3))
        small = max(10, px - 3)
        bar["sub"].config(font=(UI_FONT, -small))
        bar["combo"].config(font=(UI_FONT, -small, "bold"))
        for d in bar["dots"]:
            d.config(font=(UI_FONT, -max(8, px - 4)))
        edge = 2 if bright else 1
        bar["edge"].config(bg=HEX["gold_hi"] if bright else HEX["bad"] if trap else ARAM_BAR_EDGE)
        bar["body"].place(x=edge, y=edge, relwidth=1, relheight=1, width=-2 * edge, height=-2 * edge)
        bar["extra"] = 0

    def _fill(self, bar: dict, layout: dict, card: dict, *, bright: bool) -> None:
        """把一张卡的结果摆进标注条。第一行：左边梯队大字，中间排名，右边「推荐」或「陷阱」角标；
        第二行（有数据才有）：胜率 · 比平均 · 场次；第三行（能凑天胡才有）：天胡 + 另一张。
        多出来的行高记在 bar["extra"] 里，摆放时整条往上长这么多"""
        trap = bool(card.get("trap") and card.get("matched")) and not bright
        self._style(bar, layout, bright=bright, trap=trap)
        _, _, width, base = self._geometry(layout, 0)
        pad = max(6, int(layout["content"][3] * 0.008))
        for wdg in (bar["tier"], bar["text"], bar["tag"], bar["sub"], bar["combo"], *bar["dots"]):
            wdg.place_forget()
        tier = str(card.get("tier") or "") if card.get("matched") else ""
        mid = base // 2 - 1                        # 第一行的中线（条变高以后不能再用「整条的一半」）
        x = pad
        if tier:
            bar["tier"].config(text=tier, fg=ARAM_TIER_COLORS.get(tier, HEX["muted"]))
            bar["tier"].place(x=x, y=mid, anchor="w")
            bar["tier"].update_idletasks()
            x += bar["tier"].winfo_reqwidth() + pad
        strong = bright or (card.get("matched") and tier in ("S", "A"))
        bar["text"].config(text=aram_card_title(card), fg=HEX["text"] if strong or card.get("matched") else HEX["muted"])
        bar["text"].place(x=x, y=mid, anchor="w")
        if bright or trap:
            bar["tag"].config(text="推荐" if bright else "陷阱", bg=HEX["gold"] if bright else HEX["bad"],
                              fg=HEX["title"] if bright else "#FFFFFF")
            bar["tag"].place(relx=1.0, x=-pad, y=mid, anchor="e")
        line = max(16, int(layout["content"][3] * 0.0235))
        extra = 0
        stats, color = aram_card_stats(card)
        if stats:
            bar["sub"].config(text=stats, fg=color)
            bar["sub"].update_idletasks()
            if bar["sub"].winfo_reqwidth() > width - 2 * pad:             # 放不下：省掉「比平均」三个字
                bar["sub"].config(text=aram_card_stats(card, short=True)[0])
            bar["sub"].place(x=pad, y=base - 4 + extra + line // 2, anchor="w")
            extra += line
        combo = aram_card_combo(card)
        if combo:
            bar["combo"].config(text=combo)
            bar["combo"].update_idletasks()
            if bar["combo"].winfo_reqwidth() > width - 2 * pad:           # 另一张的名字太长：不带场次
                bar["combo"].config(text=aram_card_combo(card, short=True))
            bar["combo"].place(x=pad, y=base - 4 + extra + line // 2, anchor="w")
            extra += line
        bar["extra"] = extra

    # --- 三种画面 ---
    def show_busy(self, layout: dict) -> None:
        self.clear(keep_window=True)
        if not self._show_window(layout):
            return
        bar = self.bars[1]
        self._style(bar, layout, bright=False)
        pad = max(6, int(layout["content"][3] * 0.008))
        bar["text"].config(text="识别中", fg=HEX["text"])
        bar["text"].place(x=pad, rely=0.5, anchor="w")
        bar["text"].update_idletasks()
        x = pad + bar["text"].winfo_reqwidth() + pad
        for d in bar["dots"]:
            d.config(fg=HEX["line"])
            d.place(x=x, rely=0.5, anchor="w")
            x += d.winfo_reqwidth() + 2
        bx, by, bw, bh = self._geometry(layout, 1)
        bar["edge"].place(x=bx, y=by, width=bw, height=bh)
        self.dot_step = 0
        self._tick_dots()
        self._later(6000, self.clear)                 # 机器人一直没回：别让「识别中」挂在那儿
        self._watch()

    def _tick_dots(self) -> None:
        """三个小点依次亮起，亮满后全灭再来"""
        dots = self.bars[1]["dots"]
        lit = self.dot_step % 4
        for i, d in enumerate(dots):
            d.config(fg=HEX["gold"] if i < lit else HEX["line"])
        self.dot_step += 1
        self._later(220, self._tick_dots)

    def show_cards(self, layout: dict, cards: list, count: int = 3) -> None:
        """count：这一组是几张卡（3，或者四选一时 4）。标注条按这个张数对准每张卡"""
        count = count if count in ARAM_CARD_COUNTS else 3
        # 已经显示着一组卡（重掷后重认、鼠标悬停引起的重认）：原地换字，不再重放落下的动画，免得一闪一闪
        animate = not (self.cards_on and self.layout == layout and self.cards_count == count)
        self.clear(keep_window=True)
        if not self._show_window(layout):
            return
        self.cards_count = count
        by_slot = {c.get("slot"): c for c in cards if isinstance(c.get("slot"), int)}
        best = None
        for slot in range(count):
            card = by_slot.get(slot)
            if card is None:
                continue
            bar = self.bars[slot]
            is_best = bool(card.get("best") and card.get("matched"))
            bx, by, bw, bh = self._geometry(layout, slot, count)
            self._fill(bar, layout, card, bright=is_best and not animate)   # 有动画时先都按普通样子落下来，推荐的最后再亮
            by, bh = by - bar["extra"], bh + bar["extra"]                    # 行数多的条往上长，下沿不动
            if animate:
                for step, dy in enumerate(ARAM_DROP):
                    self._later(slot * 60 + step * 30, lambda b=bar, x=bx, y=by + dy, w=bw, h=bh: b["edge"].place(x=x, y=y, width=w, height=h))
                if is_best:
                    best = (bar, card)
            else:
                bar["edge"].place(x=bx, y=by, width=bw, height=bh)
        if best:
            # 最后一条落到位以后再亮（三张时是 240 毫秒，四张时多一条、多 60 毫秒）
            self._later((count - 1) * 60 + (len(ARAM_DROP) - 1) * 30 + 80, lambda: self._fill(best[0], layout, best[1], bright=True))
        self.cards_on = True
        if self.panel is not None:
            self.panel.set_picking(True)              # 侧栏换到海克斯那一页
        self._later(ARAM_SHOW_MS, self._fade_out)
        self._watch()

    def show_message(self, layout: dict, text: str) -> None:
        self.clear(keep_window=True)
        if not self._show_window(layout):
            return
        bar = self.bars[1]
        self._style(bar, layout, bright=False)
        bar["text"].config(text=text, fg=HEX["text"])
        bar["text"].update_idletasks()
        pad = max(6, int(layout["content"][3] * 0.008))
        bar["text"].place(x=pad, rely=0.5, anchor="w")
        bx, by, bw, bh = self._geometry(layout, 1)
        need = bar["text"].winfo_reqwidth() + 2 * pad + 4        # 提示的字比排名长：条跟着变宽，仍然居中
        if need > bw:
            bx, bw = bx - (need - bw) // 2, need
        bar["edge"].place(x=bx, y=by, width=bw, height=bh)
        self._later(ARAM_MSG_MS, self._fade_out)
        self._watch()

    # --- 收尾 ---
    def _fade_out(self, step: int = 0) -> None:
        """整层 150 毫秒淡出（透明色抠掉的部分一直是透的，淡的是标注条）"""
        if step >= 5:
            self.clear()
            return
        try:
            self.win.attributes("-alpha", 1.0 - (step + 1) * 0.2)
        except Exception:
            pass
        self._later(30, lambda: self._fade_out(step + 1))

    def clear(self, keep_window: bool = False) -> None:
        for job in self.jobs:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self.jobs.clear()
        self.cards_on = False
        for bar in self.bars:
            bar["edge"].place_forget()
            for wdg in (bar["tier"], bar["text"], bar["tag"], bar["sub"], bar["combo"], *bar["dots"]):
                wdg.place_forget()
        if not keep_window:
            self.layout = None
            self._hide_window()
            self.win.attributes("-alpha", 1.0)
            if self.panel is not None:
                self.panel.set_picking(False)

    def _later(self, ms: int, fn) -> None:
        self.jobs.append(self.root.after(ms, fn))

    def _watch(self) -> None:
        """显示着的时候每 200 毫秒看一眼：游戏窗口挪了、切走了，标注就对不上位置了，马上收掉"""
        if self.layout is None:
            return
        if game_layout() != self.layout:
            self.clear()
            return
        self._later(200, self._watch)

    def _poll(self) -> None:
        try:
            while True:
                ev = self.assistant.events.get_nowait()
                if ev[0] in ("select", "pregame", "started", "loaded"):
                    self.data[ev[0]] = ev[1]           # 选人梯队 / 读条数据（十人战绩、攻略）/ 读完条了 / 开打一阵了
                    if self.badges is not None:
                        if ev[0] == "pregame":
                            self.badges.set_pregame(ev[1])
                        elif ev[0] == "loaded":
                            self.badges.set_loaded(ev[1])
                    if ev[0] == "loaded":
                        self.assistant.loaded_handled = ev[1]      # 后台那条线过几秒会来看：窗口处理了没有
                    if self.panel is not None:
                        if ev[0] == "select":
                            self.panel.set_select(ev[1])
                        elif ev[0] == "pregame":
                            self.panel.set_pregame(ev[1])
                        elif ev[0] == "started":
                            self.panel.set_game_started(ev[1])
                        elif ev[0] == "loaded":
                            self.panel.set_loaded(ev[1])
                elif ev[0] == "icons":
                    if self.panel is not None:
                        self.panel.fill_icons()            # 英雄头像读到了：把占位换成头像
                elif ev[0] == "clear":
                    self.clear()
                elif game_layout() != ev[1]:
                    self.clear()                       # 等机器人回话的工夫窗口变了：这次结果不画
                elif ev[0] == "busy":
                    self.show_busy(ev[1])
                elif ev[0] == "cards":
                    self.show_cards(ev[1], ev[2], ev[3] if len(ev) > 3 else 3)
                elif ev[0] == "msg":
                    self.show_message(ev[1], ev[2])
        except Exception as e:
            if type(e).__name__ != "Empty":
                logger.debug(f"海克斯标注出错: {e}")
                try:
                    self.clear()
                except Exception:
                    pass
        self.root.after(40, self._poll)


_client_hwnd = 0


ARAM_LOAD_CENTERS = (0.1911, 0.3453, 0.4995, 0.6536, 0.8078)   # 读条界面每排五张卡的中线 ÷ 画面宽（1080p 实测）
ARAM_LOAD_BOTTOMS = (0.4889, 0.9741)                            # 上排、下排卡片的下沿 ÷ 画面高


# 按近期 KDA 分的档：(KDA 至少多少, 叫什么)。都不到的是「牛马」；一队里的「大哥」不看 KDA，直接是「精品上等马」。
# 两套线：大乱斗一类的模式助攻多、KDA 普遍高一截，线也高；其它模式（召唤师峡谷等）用低一档的线。
# 用哪套看的是「现在这一局」的模式
HORSE_ARAM_MODES = {"ARAM", "KIWI", "KIWI_JADE"}
HORSE_LINES_ARAM = ((4.5, "上等马"), (3.2, "中等马"), (2.2, "下等马"))
HORSE_LINES_OTHER = ((3.5, "上等马"), (2.5, "中等马"), (1.8, "下等马"))


def player_horse(row: dict, game_mode: str = "") -> tuple[str, str]:
    """一个人是什么马：(叫法, 颜色)。没有战绩的不评。game_mode 是现在这一局的模式名"""
    kda = row.get("kda")
    if not row.get("games") or kda is None:
        return "", ""
    if row.get("boss"):
        return "精品上等马", "#F0C75E"
    lines = HORSE_LINES_ARAM if str(game_mode or "").upper() in HORSE_ARAM_MODES else HORSE_LINES_OTHER
    name = next((label for floor, label in lines if kda >= floor), "牛马")
    return name, {"上等马": HEX["ok"], "中等马": HEX["text"], "下等马": HEX["muted"], "牛马": HEX["bad"]}[name]


def player_badge(row: dict, game_mode: str = "") -> tuple[str, str, str, str, str]:
    """一个人的战绩标签：(主文字, 主文字颜色, 开黑, 是什么马, 马的颜色)。胜率高的青色、低的红色"""
    games, rate, kda = row.get("games") or 0, row.get("win_rate"), row.get("kda")
    if not games or rate is None:
        return "没有近期战绩", HEX["muted"], "", "", ""
    text = f"胜率 {rate * 100:.0f}%"
    if kda is not None:
        text += f" · KDA {kda:g}"
    color = HEX["ok"] if rate >= 0.55 else HEX["bad"] if rate <= 0.45 else HEX["text"]
    size = row.get("premade") or 0
    premade = {2: "双排", 3: "三排", 4: "四排", 5: "五排"}.get(size, "开黑") if size >= 2 else ""
    horse, horse_color = player_horse(row, game_mode)
    return text, color, premade, horse, horse_color


class LoadingBadges:
    """读条界面上的十人战绩：每张英雄卡片的底边贴一条小标签（近 20 局胜率 · KDA，开黑的标「双排 / 三排」，
    再按 KDA 评个「上等马 / 中等马 / 下等马 / 牛马」，一队里近期打得最凶的那个是「精品上等马」）。透明、鼠标点得穿、不抢焦点，和 AramOverlay 是同一种窗口。
    过程：有人的战绩查到了、游戏窗口也出来了 → 已经查到的那几条 150 毫秒淡入，之后查到一个贴一个 → 读条结束（游戏里开始走时间）→ 淡出。
    卡片从左到右的顺序用的是客户端的选英雄记录，上排是蓝色方、下排是红色方"""

    def __init__(self, root, assistant: AramAssistant):
        import tkinter as tk
        self.tk, self.root = tk, root
        self.rows = None              # 十个人的战绩；None = 没有要显示的
        self.game_id = None
        self.game_mode = ""           # 这一局的模式名：决定「马」用哪套分档线
        self.loaded_game = None       # 哪一局已经读完条了
        self.layout = None            # 现在摆在哪个画面上；None = 没显示
        self.fading = False
        win = self.win = tk.Toplevel(root)
        win.withdraw()
        win.overrideredirect(True)
        win.config(bg=ARAM_KEY_COLOR)
        win.attributes("-topmost", True)
        win.attributes("-transparentcolor", ARAM_KEY_COLOR)
        win.attributes("-alpha", 0.0)
        win.geometry("1x1+0+0")
        win.deiconify()               # 只在这里用 Tk 显示一次，之后都用系统接口（不激活）
        win.update_idletasks()
        w = _aram_win()
        self.hwnd = int(w.GetAncestor(win.winfo_id(), 2) or 0)
        w.SetWindowLongW(self.hwnd, -20, w.GetWindowLongW(self.hwnd, -20) | 0x80000 | 0x20 | 0x08000000 | 0x80)
        self._hide_now()
        self.bars = []
        for _ in range(10):
            edge = tk.Frame(win, bg=ARAM_BAR_EDGE)
            body = tk.Frame(edge, bg=ARAM_BAR_BG)
            body.place(x=1, y=1, relwidth=1, relheight=1, width=-2, height=-2)
            main = tk.Label(body, bg=ARAM_BAR_BG, fg=HEX["text"], padx=0, pady=0)
            team = tk.Label(body, bg=ARAM_BAR_BG, fg=HEX["gold"], padx=0, pady=0)        # 双排 / 三排
            tag = tk.Label(body, bg=ARAM_BAR_BG, fg=HEX["gold"], padx=0, pady=0)         # 上等马 / 牛马 …
            self.bars.append((edge, main, team, tag))
        root.after(250, self._watch)

    def set_pregame(self, data: dict | None) -> None:
        if data is None:
            self.rows, self.game_id = None, None
        elif data.get("players"):
            self.rows, self.game_id, self.game_mode = data["players"], data.get("game_id"), data.get("game_mode") or ""
        self._update()

    def set_loaded(self, game_id) -> None:
        self.loaded_game = game_id
        self._update()

    def _hide_now(self) -> None:
        _aram_win().SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x0080 | 0x0001 | 0x0002 | 0x0004 | 0x0010)
        self.layout, self.fading = None, False

    def _fade(self, step: int, out: bool) -> None:
        if out and not self.fading:
            return
        if step > 5:
            if out:
                self._hide_now()
            return
        try:
            self.win.attributes("-alpha", (5 - step) / 5 if out else step / 5)
        except Exception:
            pass
        self.root.after(30, lambda: self._fade(step + 1, out))

    def _update(self) -> None:
        want = self.rows is not None and self.game_id != self.loaded_game
        layout = game_layout() if want else None
        if layout is None:
            if self.layout is not None and not self.fading:
                self.fading = True
                self._fade(1, True)
            return
        if layout == self.layout and not self.fading:
            self._fill(layout)                    # 位置没变：只更新文字（数据可能刚补齐）
            return
        first = self.layout is None or self.fading
        self.fading = False
        left, top, width, height = layout["client"]
        if not _aram_win().SetWindowPos(self.hwnd, -1, left, top, width, height, 0x0010 | 0x0040):
            return
        self.layout = layout
        self.win.update_idletasks()
        self._fill(layout)
        if first:
            self._fade(0, False)
        else:
            self.win.attributes("-alpha", 1.0)

    def _fill(self, layout: dict) -> None:
        left, top, cw, ch = layout["content"]
        ox, oy = left - layout["client"][0], top - layout["client"][1]
        # 和卡片差不多宽（1080p 上 250x18），正好盖住名字下面那行称号；左边胜率和 KDA，右边开黑和「马」
        bw, bh = int(cw * 0.1305), max(15, int(ch * 0.0172))
        px = max(9, int(ch * 0.0118))
        pad = max(4, int(ch * 0.005))
        used = set()
        for row in self.rows or []:
            team_no, slot = row.get("team"), row.get("slot")
            if team_no not in (1, 2) or not isinstance(slot, int) or not 0 <= slot < 5:
                continue
            index = (team_no - 1) * 5 + slot
            used.add(index)
            edge, main, team, tag = self.bars[index]
            text, color, premade, horse, horse_color = player_badge(row, self.game_mode)
            main.config(text=text, fg=color, font=(UI_FONT, -px, "bold"))
            x = ox + int(cw * ARAM_LOAD_CENTERS[slot]) - bw // 2
            y = oy + int(ch * ARAM_LOAD_BOTTOMS[team_no - 1]) - bh - 1
            team.place_forget()
            tag.place_forget()
            if not horse and not premade:
                main.place(relx=0.5, rely=0.5, anchor="center")
            else:
                main.place(x=pad, rely=0.5, anchor="w")
                right = -pad
                if horse:
                    tag.config(text=horse, fg=horse_color, font=(UI_FONT, -px, "bold"))
                    tag.place(relx=1.0, x=right, rely=0.5, anchor="e")
                    tag.update_idletasks()
                    right -= tag.winfo_reqwidth() + pad
                if premade:
                    team.config(text=premade, fg=HEX["gold"], font=(UI_FONT, -px))
                    team.place(relx=1.0, x=right, rely=0.5, anchor="e")
            edge.config(bg=HEX["gold_hi"] if row.get("is_me") else ARAM_BAR_EDGE)
            edge.place(x=x, y=y, width=bw, height=bh)
        for i, bar in enumerate(self.bars):
            if i not in used:
                bar[0].place_forget()

    def _watch(self) -> None:
        """每 250 毫秒看一眼：游戏窗口出来了 / 挪了 / 切走了，标签跟着出现、移动、收起"""
        try:
            want = self.rows is not None and self.game_id != self.loaded_game
            if want or self.layout is not None:
                if (game_layout() if want else None) != self.layout:
                    self._update()
                elif self.layout is not None and not self.fading:
                    # 位置没变也把自己重新放到最上面一次（不动位置、不抢焦点）：读条刚开始时游戏窗口还在初始化，
                    # 可能把自己提到我们上面，标签就被盖住了
                    _aram_win().SetWindowPos(self.hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        except Exception as e:
            logger.debug(f"战绩标签出错: {e}")
        self.root.after(250, self._watch)


def find_client_window() -> int:
    """英雄联盟客户端（大厅 / 选人界面）的窗口。没开就是 0。
    客户端有十来个同类名的窗口，只有一个是看得见的大窗口，其余是 198x56 的隐藏小窗口，所以不能随便拿第一个：
    把同类名的都过一遍，取看得见的里面最大的。找到后记住，窗口还在就不用每次重找"""
    global _client_hwnd
    w = _aram_win()
    cls = w.ctypes.create_unicode_buffer(32)
    if _client_hwnd and w.IsWindowVisible(_client_hwnd) and w.GetClassNameW(_client_hwnd, cls, 32) and cls.value == "RCLIENT":
        return _client_hwnd
    best = [0, 0]

    def visit(hwnd, _):
        if w.GetClassNameW(hwnd, cls, 32) and cls.value == "RCLIENT" and w.IsWindowVisible(hwnd):
            rect = w.wintypes.RECT()
            if w.GetWindowRect(hwnd, w.ctypes.byref(rect)):
                area = (rect.right - rect.left) * (rect.bottom - rect.top)
                if rect.right - rect.left >= 600 and area > best[1]:
                    best[0], best[1] = int(hwnd or 0), area
        return True
    w.EnumWindows(w.ENUMPROC(visit), 0)
    _client_hwnd = best[0]
    return _client_hwnd


def client_window_rect() -> tuple[int, int, int, int] | None:
    """客户端窗口在最前面时，返回它在屏幕上的位置 (左, 上, 右, 下)；切走了、最小化了返回 None"""
    w = _aram_win()
    hwnd = find_client_window()
    if not hwnd or hwnd != int(w.GetForegroundWindow() or 0) or w.IsIconic(hwnd) or not w.IsWindowVisible(hwnd):
        return None
    rect = w.wintypes.RECT()
    if not w.GetWindowRect(hwnd, w.ctypes.byref(rect)) or rect.right - rect.left < 400:
        return None
    return rect.left, rect.top, rect.right, rect.bottom


def monitor_work_area(left: int, top: int, right: int, bottom: int) -> tuple[int, int, int, int]:
    """这块区域所在那台显示器的可用范围（去掉任务栏）。查不到就当作只有这块区域"""
    w = _aram_win()
    try:
        rect = w.wintypes.RECT(left, top, right, bottom)
        info = w.MONITORINFO()
        info.cbSize = w.ctypes.sizeof(w.MONITORINFO)
        if w.GetMonitorInfoW(w.MonitorFromRect(w.ctypes.byref(rect), 2), w.ctypes.byref(info)):     # MONITOR_DEFAULTTONEAREST
            return info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom
    except Exception:
        pass
    return left, top, right, bottom


class AramPanel:
    """选人梯队 + 英雄攻略的侧栏：一条窄窗口，鼠标点得穿、不抢焦点。
    - 选人时贴在客户端右边（右边放不下就贴左边，两边都放不下就压在客户端右侧里面），跟着客户端移动；
      显示我现在的英雄的梯队、候选席上每个英雄的梯队（按强到弱排）、这个英雄的技能加点 / 召唤师技能 / 出装 / 最强海克斯
    - 对局里贴在游戏画面右侧，每个时刻只显示当下用得上的一页（所以每页都短，游戏占满屏幕也放得下）：
      读条和刚开局 = AI 按这局阵容写的建议 + 出装 + 加点，开局 40 秒后自己收起；
      三选一的标注显示着 = 这个英雄的天胡组合、陷阱、最强海克斯，选完跟着收起；
      按住 Tab = 出装（核心 / 出门 / 后续 / 另一套）。装备和海克斯都带图标（客户端自带的图）
    - 收起以后，这一局里按住 Tab（看计分板的键）侧栏跟着出来，松开就收起。只是看一眼按键状态，不拦截，游戏照样收到 Tab
    - 标题左边是我这个英雄的头像，候选席每个英雄前面也有小头像。图是从本机客户端读的（不联网），
      还没读到时先放一块同样大小的深色方块占位，读到了原地换上，版面不动
    过程：出现时从右边滑进来 12 像素、同时 150 毫秒淡入；攻略还没取到时先显示几条灰色占位条（一明一暗地闪），
    取到了原地换成内容；换英雄时标题马上换，下面先变回占位条再填上；离开选人界面 / 切到别的窗口时淡出"""

    def __init__(self, root, assistant: AramAssistant, px: float = 1.0):
        import tkinter as tk
        self.tk, self.root, self.assistant, self.px = tk, root, assistant, max(1.0, px)
        self.select = None            # 选人界面的数据（None = 不在选人）
        self.pregame = None           # 读条的数据（None = 不在对局）
        self.started_game = None      # 哪一局已经开打了：那一局的侧栏收起
        self.loaded_game = None       # 哪一局已经读完条、进了游戏
        self.inside = False           # 这次是不是压在游戏画面里面（游戏占满屏幕，外面没地方放）
        self.pregame_at = 0.0         # 这一局的读条数据是什么时候来的（太久了也收起，防止一直挂着）
        self.peek = False             # 现在是不是按着 Tab（收起以后按住再看一眼）
        self.picking = False          # 三选一的标注现在是不是显示着（是的话侧栏显示海克斯那一页）
        self.tab_noted = None         # 哪一局已经在日志里说过「按了 Tab」了（一局只说一次）
        self.keys_checked = None      # 哪一局已经查过「游戏的权限是不是比插件高」了
        self.keys_warned = None       # 哪一局已经提示过「系统不让插件看到按键」了
        self.input_game = None        # 下面三样是哪一局的
        self.input_seen = False       # 这一局看到过按键 / 鼠标点击没有（看到过 = 没被挡）
        self.input_quiet = 0.0        # 这一局游戏在最前面、却什么按键都没看到，累计多少秒了
        self.input_at = 0.0
        self.icons: dict = {}         # (英雄编号, 边长) -> 缩好的头像图；None = 这张图解不开，不再试
        self.icon_slots: list = []    # 现在画面上还在等头像的位置：(英雄编号, 边长, 那个 Label)
        self.show_gen = 0             # 第几次「滑进来」：收起 / 淡出以后，上一次滑进来剩下的几步就不走了
        self.pad = int(12 * max(1.0, px))
        self.shown = None             # 现在摆在哪：(模式, 目标矩形)；None = 没显示
        self.rendered = None          # 现在画的是哪份内容（没变就不重画）
        self.fading = False
        self.jobs: list = []
        self.pulse_on = False
        self.skeletons: list = []
        self.full_width = int(300 * self.px)
        self.width = self.full_width  # 这次显示用多宽（游戏占满屏幕时只能放进读条界面右侧的空白，会窄一些）
        win = self.win = tk.Toplevel(root)
        win.withdraw()
        win.overrideredirect(True)
        win.config(bg=ARAM_BAR_EDGE)
        win.attributes("-topmost", True)
        win.attributes("-alpha", 0.0)
        win.geometry(f"{self.width}x100+0+0")
        self.body = tk.Frame(win, bg=HEX["bg"])
        self.body.place(x=1, y=1, relwidth=1, relheight=1, width=-2, height=-2)
        win.deiconify()               # 只在这里用 Tk 显示一次，之后都用系统接口（不激活），理由同 AramOverlay
        win.update_idletasks()
        w = _aram_win()
        self.hwnd = int(w.GetAncestor(win.winfo_id(), 2) or 0)
        w.SetWindowLongW(self.hwnd, -20, w.GetWindowLongW(self.hwnd, -20) | 0x80000 | 0x20 | 0x08000000 | 0x80)
        self._hide_now()
        root.after(200, self._watch)
        root.after(300, self._watch_key)

    # --- 后台送来的数据 ---
    def set_select(self, view: dict | None) -> None:
        self.select = view
        self._update()

    def set_pregame(self, data: dict | None) -> None:
        if data is not None and (self.pregame or {}).get("game_id") != data.get("game_id"):
            self.pregame_at = time.time()
        self.pregame = data
        self._update()

    def set_game_started(self, game_id) -> None:
        self.started_game = game_id
        self._update()

    def set_loaded(self, game_id) -> None:
        self.loaded_game = game_id
        self._update()

    def set_picking(self, on: bool) -> None:
        if self.picking != bool(on):
            self.picking = bool(on)
            self._update()

    def _page(self, mode: str) -> str:
        """对局里这会儿该显示哪一页：augments = 海克斯（三选一显示着）/ build = 出装（按着 Tab）/ plan = 怎么打"""
        if mode != "game":
            return "select"
        return "augments" if self.picking else "build" if self.peek else "plan"

    def _compact(self, mode: str) -> bool:
        """压在游戏画面里、而且已经进了游戏：右下角有队友头像和小地图，侧栏要短，只留 AI 建议和最要紧的几行"""
        return mode == "game" and self.inside and (self.pregame or {}).get("game_id") == self.loaded_game

    # --- 该不该显示、摆在哪 ---
    def _has_guide(self) -> bool:
        """现在这一局有没有攻略可看（海克斯大乱斗、攻略卡或 AI 建议至少到了一样）"""
        p = self.pregame
        return bool(p and p.get("mayhem") and (p.get("card") or p.get("guide")))

    def _target(self):
        """返回 (模式, 贴靠的矩形 (左, 上, 右, 下))；现在不该显示就返回 None"""
        if self._has_guide() and (self.peek or self.picking or (self.pregame.get("game_id") != self.started_game
                                                and time.time() - self.pregame_at < 240)):
            layout = game_layout()
            if layout:
                left, top, width, height = layout["client"]
                return "game", (left, top, left + width, top + height)
            return None
        if self.select and (self.select.get("mine") or self.select.get("bench")):
            rect = client_window_rect()
            if rect:
                return "select", rect
        return None

    def _place(self, mode: str, rect: tuple, height: int) -> tuple[int, int]:
        left, top, right, bottom = rect
        gap = int(8 * self.px)
        wl, wt, wr, wb = monitor_work_area(*rect)
        if right + gap + self.width <= wr:
            x = right + gap
        elif left - gap - self.width >= wl:
            x = left - gap - self.width
        elif mode == "game":          # 游戏占满了屏幕：压在画面里，靠右、偏上（读条界面最右边一列卡片的右侧是空的）
            return right - self.width - int(6 * self.px), top + int((bottom - top) * 0.14)
        else:
            x = right - self.width - gap
        return x, max(wt, min(top, wb - height))

    def _width_for(self, mode: str, rect: tuple) -> int:
        """这次侧栏用多宽。能贴在窗口外面就用正常宽度；游戏占满屏幕时只有读条界面右边那条空白（画面宽的 12.6%）"""
        left, top, right, bottom = rect
        gap = int(8 * self.px)
        wl, wt, wr, wb = monitor_work_area(*rect)
        if mode == "select" or right + gap + self.full_width <= wr or left - gap - self.full_width >= wl:
            self.inside = False
            return self.full_width
        self.inside = True
        width, height = right - left, bottom - top
        content = min(width, round(height * 16 / 9))
        margin = (width - content) / 2 + content * 0.126
        return min(self.full_width, max(int(margin - 8 * self.px), int(170 * self.px)))

    def _update(self) -> None:
        target = self._target()
        if target is None:
            if self.shown is not None and not self.fading:
                self._fade_out()
            return
        mode, rect = target
        self.width = self._width_for(mode, rect)
        content = self._content(mode)
        if content != self.rendered or self.shown is None:
            self._render(mode, content)
            self.rendered = content
        self.body.update_idletasks()
        # 选人：和客户端一样高；读条：画面的 76%；全屏对局中：到 66% 屏高为止（再往下是队友头像和小地图）
        limit = (rect[3] - rect[1]) if mode == "select" else int((rect[3] - rect[1]) * (0.52 if self._compact(mode) else 0.76))
        height = max(int(60 * self.px), min(limit, self.inner.winfo_reqheight() + 2 * self.pad + 2))
        x, y = self._place(mode, rect, height)
        first = self.shown is None
        self.shown = (mode, rect)
        self._cancel_fade()
        w = _aram_win()
        if first:                     # 从右边滑进来 12 像素，同时淡入
            slide = int(12 * self.px)
            self.show_gen += 1
            for step in range(6):
                self._later(step * 30, lambda s=step, gen=self.show_gen: gen == self.show_gen and not self.fading and (
                    w.SetWindowPos(self.hwnd, -1, x + slide - slide * s // 5, y, self.width, height, 0x0010 | 0x0040),
                    self.win.attributes("-alpha", s / 5)))
        else:
            w.SetWindowPos(self.hwnd, -1, x, y, self.width, height, 0x0010 | 0x0040)
            self.win.attributes("-alpha", 1.0)       # 完全不透：留一点透明度的话，后面窗口的字会隐约透出来

    # --- 英雄头像 ---
    def _icon(self, key, size: int):
        """这张图标缩到 size 像素见方的样子；图还没读到返回 None。key 同 AramAssistant.icon_bytes。
        英雄头像四周有一圈黑边，各裁掉十二分之一；装备和海克斯图标不裁。海克斯图标是透明底的，垫上侧栏的底色"""
        cache_key = (key, size)
        if cache_key in self.icons:
            return self.icons[cache_key]
        raw = getattr(self.assistant, "icon_bytes", lambda c: None)(key)
        if not raw:
            return None
        try:
            rows = shrink_icon(raw, size, cut=1 / 12 if isinstance(key, int) else 0.0, bg=HEX["bg"])
            if rows is None:
                rows = self._icon_rows_tk(raw, size)       # 不是常见格式的 PNG：让 Tk 自己读（拿不到透明度）
            out = self.tk.PhotoImage(width=size, height=size)
            out.put(" ".join(rows))
            self.icons[cache_key] = out
        except Exception as e:
            logger.debug(f"图标 {key} 解不开: {e}")
            self.icons[cache_key] = None
        return self.icons[cache_key]

    def _icon_rows_tk(self, raw: bytes, size: int) -> list:
        call, split = self.root.tk.call, self.root.tk.splitlist
        src = self.tk.PhotoImage(data=base64.b64encode(raw))
        px = [[(int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)) for c in split(r)] for r in split(call(src.name, "data"))]
        sw, sh = len(px[0]), len(px)
        rows = []
        for dy in range(size):
            y0, y1 = dy * sh // size, max(dy * sh // size + 1, (dy + 1) * sh // size)
            line = []
            for dx in range(size):
                x0, x1 = dx * sw // size, max(dx * sw // size + 1, (dx + 1) * sw // size)
                n = (y1 - y0) * (x1 - x0)
                r = g = b = 0
                for y in range(y0, y1):
                    for cr, cg, cb in px[y][x0:x1]:
                        r, g, b = r + cr, g + cg, b + cb
                line.append(f"#{r // n:02x}{g // n:02x}{b // n:02x}")
            rows.append("{" + " ".join(line) + "}")
        return rows

    def _icon_slot(self, parent, key, size: int, bg: str):
        """放图标的位置：一个固定大小的方块。图没到时是一块深色占位，到了由 fill_icons 原地换上"""
        slot = self.tk.Label(parent, bg=bg, bd=0, padx=0, pady=0, image=self._blank(size), width=size, height=size)
        if (isinstance(key, int) and key > 0) or (isinstance(key, tuple) and len(key) == 2 and isinstance(key[1], int) and key[1] > 0):
            self.icon_slots.append((key, size, slot))
        return slot

    def _blank(self, size: int):
        key = ("blank", size)
        if key not in self.icons:
            self.icons[key] = self.tk.PhotoImage(width=size, height=size)
        return self.icons[key]

    def fill_icons(self) -> None:
        """把已经读到的头像放进画面上等着的位置；还没读到的，让后台去读"""
        waiting, missing = [], []
        for champion_id, size, slot in self.icon_slots:
            try:
                image = self._icon(champion_id, size)
                if image is not None:
                    slot.config(image=image)
                elif (champion_id, size) not in self.icons:
                    waiting.append((champion_id, size, slot))
                    missing.append(champion_id)
            except Exception:
                pass                  # 这个位置已经随着重画没了
        self.icon_slots = waiting
        if missing and hasattr(self.assistant, "want_icons"):
            self.assistant.want_icons(missing)

    # --- 内容 ---
    def _content(self, mode: str) -> tuple:
        """这次该画什么：整理成一个能比较的元组，没变就不重画"""
        if mode == "game":
            card, guide = self.pregame.get("card"), self.pregame.get("guide")
            champ = (card or {}).get("champion") or {}
            mine = {"name": champ.get("name"), "tier": champ.get("tier"), "rank": champ.get("rank"), "win_rate": champ.get("win_rate"),
                    "champion_id": self.pregame.get("champion_id")}
            bench, waiting = (), guide is None and not self.pregame.get("guide_failed")
        else:
            card, guide, waiting = self.select.get("card"), None, False
            mine = self.select.get("mine") or {}
            bench = tuple((b.get("name"), b.get("tier"), b.get("rank"), b.get("champion_id")) for b in self.select.get("bench") or [])
        return (mode, json.dumps(mine, sort_keys=True, ensure_ascii=False), bench,
                json.dumps(card, sort_keys=True, ensure_ascii=False) if card else None,
                json.dumps(guide, ensure_ascii=False) if guide else None, waiting, self.width, self._compact(mode),
                self._page(mode))

    def _render(self, mode: str, content: tuple) -> None:
        tk = self.tk
        for job in self.jobs:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self.jobs.clear()
        self.fading = False
        self.skeletons = []
        self.icon_slots = []
        for child in self.body.winfo_children():
            child.destroy()
        pad = self.pad
        wrap = self.width - 2 * pad - 2
        inner = self.inner = tk.Frame(self.body, bg=HEX["bg"])
        inner.pack(fill="x", padx=pad, pady=(pad, pad))
        mine = json.loads(content[1])
        compact = bool(content[7])
        card = json.loads(content[3]) if content[3] else None
        guide = json.loads(content[4]) if content[4] else None

        def text(s, color=HEX["text"], size=10, bold=False, top=0):
            tk.Label(inner, text=s, bg=HEX["bg"], fg=color, font=(UI_FONT, size, "bold" if bold else "normal"),
                     wraplength=wrap, justify="left", anchor="w").pack(fill="x", pady=(int(top * self.px), 0))

        def section(title, extra=""):
            """一段的小标题；extra 是靠右的一句灰色说明"""
            row = tk.Frame(inner, bg=HEX["bg"])
            row.pack(fill="x", pady=(int(10 * self.px), 0))
            tk.Label(row, text=title, bg=HEX["bg"], fg=HEX["gold"], font=(UI_FONT, 9), anchor="w").pack(side="left")
            if extra:
                tk.Label(row, text=extra, bg=HEX["bg"], fg=HEX["line"], font=(UI_FONT, 8), anchor="e").pack(side="right")

        def skeleton(widths):
            for frac in widths:
                bar = tk.Frame(inner, bg=HEX["btn"], height=int(12 * self.px), width=int(wrap * frac))
                bar.pack(anchor="w", pady=(int(8 * self.px), 0))
                self.skeletons.append(bar)

        # 标题：头像 + 梯队大字 + 英雄名，名字下面是排名胜率
        top = tk.Frame(inner, bg=HEX["bg"])
        top.pack(fill="x")
        mine_id = mine.get("champion_id")
        if isinstance(mine_id, int) and mine_id > 0:
            frame = tk.Frame(top, bg=HEX["gold"])                 # 头像外面一圈细金边
            frame.pack(side="left", padx=(0, int(10 * self.px)))
            self._icon_slot(frame, mine_id, int(44 * self.px), HEX["btn"]).pack(padx=1, pady=1)
        right = tk.Frame(top, bg=HEX["bg"])
        right.pack(side="left", fill="x", expand=True)
        head = tk.Frame(right, bg=HEX["bg"])
        head.pack(fill="x")
        tier = str(mine.get("tier") or "")
        if tier:
            tk.Label(head, text=tier, bg=HEX["bg"], fg=ARAM_TIER_COLORS.get(tier, HEX["muted"]),
                     font=(UI_FONT, 18, "bold")).pack(side="left", padx=(0, int(8 * self.px)))
        tk.Label(head, text=mine.get("name") or "还没选英雄", bg=HEX["bg"], fg=HEX["text"], font=(UI_FONT, 12, "bold")).pack(side="left")
        bits = []
        if isinstance(mine.get("rank"), (int, float)):
            bits.append(f"第 {int(mine['rank'])}")
        if isinstance(mine.get("win_rate"), (int, float)):
            bits.append(f"胜率 {mine['win_rate'] * 100:.1f}%")
        if bits:
            tk.Label(right, text=" · ".join(bits), bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9), anchor="w").pack(fill="x")
        page = content[8]
        if mode == "game":            # 放在最上面：全屏对局里侧栏限高，放最下面会被裁掉
            text({"augments": "选海克斯时自动显示 · 选完收起", "build": "出装 · 松开 Tab 收起"}.get(
                page, f"开局 {ARAM_PANEL_HIDE_AT} 秒后收起 · 按住 Tab 看出装"), HEX["gold"], 8, top=2)
        # 「大乱斗调整」（伤害 +5% 之类）不显示：那是普通大乱斗的平衡补丁，海克斯大乱斗里不生效

        if content[2]:                # 候选席：按强到弱；梯队比我手上这个高的描边亮起来
            section("候选席")
            flow = tk.Frame(inner, bg=HEX["bg"])
            flow.pack(fill="x", pady=(int(2 * self.px), 0))
            order = "SABCD"
            my_tier = order.find(str(mine.get("tier") or "?")) if str(mine.get("tier") or "?") in order else len(order)
            line, used = None, wrap + 1
            for name, btier, brank, bid in content[2][:10]:
                better = str(btier or "?") in order and order.find(str(btier)) < my_tier     # 梯队比我手上这个高才亮
                chip = tk.Frame(flow, bg=HEX["gold_hi"] if better else HEX["line"])
                box = tk.Frame(chip, bg=HEX["title"])
                box.pack(padx=1, pady=1)
                if isinstance(bid, int) and bid > 0:              # 小头像贴着左边，和这一格一样高
                    self._icon_slot(box, bid, int(22 * self.px), HEX["btn"]).pack(side="left")
                if btier:
                    tk.Label(box, text=btier, bg=HEX["title"], fg=ARAM_TIER_COLORS.get(btier, HEX["muted"]),
                             font=(UI_FONT, 9, "bold")).pack(side="left", padx=(int(5 * self.px), 0))
                tk.Label(box, text=name or "？", bg=HEX["title"], fg=HEX["text"] if better else HEX["muted"],
                         font=(UI_FONT, 9)).pack(side="left", padx=int(5 * self.px))
                chip.update_idletasks()
                need = chip.winfo_reqwidth() + int(5 * self.px)
                if line is None or used + need > wrap:          # 这一行放不下了：另起一行
                    line = tk.Frame(flow, bg=HEX["bg"])
                    line.pack(fill="x", pady=(0, int(4 * self.px)))
                    used = 0
                chip.pack(in_=line, side="left", padx=(0, int(5 * self.px)))
                chip.lift()
                used += need

        big, mid, small = int(26 * self.px), int(22 * self.px), int(20 * self.px)
        gap = int(5 * self.px)

        def icon_row(keys, size, arrows=False, label="", parent=None):
            """一排图标；arrows=True 时中间放箭头（出装的先后顺序）"""
            row = parent or tk.Frame(inner, bg=HEX["bg"])
            if parent is None:
                row.pack(fill="x", pady=(gap, 0))
            if label:
                tk.Label(row, text=label, bg=HEX["bg"], fg=HEX["line"], font=(UI_FONT, 8)).pack(side="left", padx=(0, gap))
            for n, key in enumerate(keys):
                if arrows and n:
                    tk.Label(row, text="→", bg=HEX["bg"], fg=HEX["line"], font=(UI_FONT, 9)).pack(side="left", padx=int(3 * self.px))
                frame = tk.Frame(row, bg=HEX["line"])
                frame.pack(side="left", padx=(0, 0 if arrows else int(3 * self.px)))
                self._icon_slot(frame, key, size, HEX["btn"]).pack(padx=1, pady=1)
            return row

        def ai_block(limit=5):
            if guide:
                section("这局怎么打（AI）")
                for ln in guide[:limit]:
                    text(f"{ln.get('label')}：{ln.get('text')}", top=3)
            elif content[5]:
                section("这局怎么打（AI 分析中）")
                skeleton((0.9, 0.7))

        def build_block(build, title, extras):
            """一套出装：核心几件的图标（带先后顺序）+ 名字；extras=True 时再加出门装和后续装"""
            names = [n for n in build.get("items") or [] if n]
            if not names:
                return
            ids = [i for i in build.get("item_ids") or [] if isinstance(i, int)]
            label, pick = str(build.get("type_label") or ""), build.get("type_pick_rate")
            share = f"{pick * 100:.0f}% 的人出" if isinstance(pick, (int, float)) and pick >= 0.01 else ""
            section(title, " · ".join(x for x in (label, share) if x))
            if ids:
                icon_row([("item", i) for i in ids[:4]], big, arrows=True)
            text(" → ".join(names), HEX["text"] if not ids else HEX["muted"], 10 if not ids else 9, top=3)
            if not extras:
                return
            starter_ids = [i for i in build.get("starter_ids") or [] if isinstance(i, int)]
            late_ids = [x.get("id") for x in card.get("late_items") or [] if isinstance(x.get("id"), int)]
            if starter_ids or late_ids:
                row = tk.Frame(inner, bg=HEX["bg"])
                row.pack(fill="x", pady=(gap + 2, 0))
                if starter_ids:
                    icon_row([("item", i) for i in starter_ids[:3]], small, label="出门", parent=row)
                if late_ids:
                    if starter_ids and wrap < int(250 * self.px):      # 侧栏窄（压在游戏画面里）时一行放不下两组：后续另起一行
                        row = tk.Frame(inner, bg=HEX["bg"])
                        row.pack(fill="x", pady=(gap, 0))
                    elif starter_ids:
                        tk.Frame(row, bg=HEX["bg"], width=int(8 * self.px)).pack(side="left")
                    icon_row([("item", i) for i in late_ids[:3]], small, label="后续", parent=row)
            else:                                     # 旧机器人没给编号：照老样子写名字
                if build.get("starter"):
                    text("出门：" + "、".join(build["starter"]), HEX["muted"], 9)
                late = [x.get("name") for x in card.get("late_items") or [] if x.get("name")]
                if late:
                    text("后续：" + "、".join(late), HEX["muted"], 9)

        def number(row, main, color, sub=""):
            box = tk.Frame(row, bg=HEX["bg"])
            box.pack(side="right")
            tk.Label(box, text=main, bg=HEX["bg"], fg=color, font=(UI_FONT, 10, "bold"), pady=0).pack(anchor="e")
            if sub:
                tk.Label(box, text=sub, bg=HEX["bg"], fg=HEX["line"], font=(UI_FONT, 8), pady=0).pack(anchor="e")

        def aug_icon(row, aug):
            self._icon_slot(row, ("aug", aug.get("id")) if isinstance(aug.get("id"), int) else None, mid, HEX["btn"]).pack(side="left")

        def combo_rows(limit):
            combos = [c for c in card.get("combos") or [] if len(c.get("augments") or []) == 2]
            if not combos:
                return
            section("天胡组合", "两张一起拿")
            for c in combos[:limit]:
                a, b = c["augments"]
                row = tk.Frame(inner, bg=HEX["bg"])
                row.pack(fill="x", pady=(gap, 0))
                games = c.get("games") or 0
                number(row, f"{(c.get('win_rate') or 0) * 100:.1f}%", HEX["ok"], f"{games / 10000:.1f} 万场" if games >= 10000 else f"{games} 场")
                aug_icon(row, a)
                tk.Label(row, text="+", bg=HEX["bg"], fg=HEX["line"], font=(UI_FONT, 8)).pack(side="left", padx=int(2 * self.px))
                aug_icon(row, b)
                tk.Label(row, text=f"{a.get('name')} + {b.get('name')}", bg=HEX["bg"], fg=HEX["text"], font=(UI_FONT, 9), justify="left",
                         anchor="w", wraplength=max(60, wrap - 2 * mid - int(78 * self.px))).pack(side="left", padx=(gap, 0))

        def trap_rows(limit):
            traps = [t for t in card.get("traps") or [] if t.get("name")]
            if not traps:
                return
            section("陷阱", "选的人多但掉胜率")
            for t in traps[:limit]:
                row = tk.Frame(inner, bg=HEX["bg"])
                row.pack(fill="x", pady=(gap, 0))
                number(row, f"{(t.get('delta') or 0) * 100:+.1f}%", HEX["bad"])
                aug_icon(row, t)
                tk.Label(row, text=t["name"], bg=HEX["bg"], fg=HEX["text"], font=(UI_FONT, 9), anchor="w").pack(side="left", padx=(gap, 0))

        def top_rows(limit):
            augs = card.get("augments") or []
            if not augs:
                return
            section("最强海克斯")
            for a in augs[:limit]:
                row = tk.Frame(inner, bg=HEX["bg"])
                row.pack(fill="x", pady=(gap, 0))
                if isinstance(a.get("win_rate"), (int, float)):
                    number(row, f"{a['win_rate'] * 100:.1f}%", HEX["text"])
                aug_icon(row, a)
                tk.Label(row, text=str(a.get("tier") or "-"), bg=HEX["bg"], fg=ARAM_TIER_COLORS.get(a.get("tier"), HEX["muted"]),
                         font=(UI_FONT, 9, "bold")).pack(side="left", padx=(gap, 0))
                tk.Label(row, text=a.get("name") or "", bg=HEX["bg"], fg=HEX["text"], font=(UI_FONT, 9), anchor="w").pack(side="left", padx=(gap, 0))

        def skill_block():
            skills = card.get("skills") or []
            if skills:
                section("技能加点")
                text(str(skills[0].get("order") or "").replace(">", " > "), size=11)
                for extra in skills[1:2] if not compact else []:
                    text(f"{extra.get('label')}：{str(extra.get('order') or '').replace('>', ' > ')}", HEX["muted"], 9)
            summ = card.get("summoners") or []
            if summ and summ[0].get("spells"):
                section("召唤师技能")
                text(" + ".join(summ[0]["spells"]))

        builds = [b for b in (card or {}).get("builds") or [] if b.get("items")]
        if page == "plan":            # 读条和刚开局：AI 按这局阵容写的建议放最前面，下面是出装和加点
            ai_block()
        if mine.get("name") and not card:
            skeleton((0.5, 0.75, 0.6, 0.85))              # 攻略还在路上：先放占位条
        elif card and page == "plan":
            if builds:
                build_block(builds[0], "出装", extras=False)
            skill_block()
        elif card and page == "augments":                 # 三选一显示着：这个英雄该凑什么、该躲什么
            combo_rows(3)
            trap_rows(3)
            top_rows(3)
        elif card and page == "build":                    # 按着 Tab：出装看全
            if builds:
                build_block(builds[0], "出装", extras=True)
            if len(builds) > 1:
                build_block(builds[1], "另一套", extras=False)
            ai_block(2)
        elif card:                                        # 选人界面：地方够，都列出来
            skill_block()
            if builds:
                build_block(builds[0], "出装", extras=True)
            combo_rows(2)
            top_rows(3)
        if not compact:
            text("数据：ARAMKit", HEX["line"], 8, top=10)
        self.fill_icons()
        if self.skeletons:
            self._pulse()

    def _pulse(self) -> None:
        """占位条一明一暗，表示内容正在路上"""
        self.pulse_on = not self.pulse_on
        for bar in self.skeletons:
            try:
                bar.config(bg=HEX["line"] if self.pulse_on else HEX["btn"])
            except Exception:
                pass
        if self.skeletons:
            self._later(450, self._pulse)

    # --- 显示 / 收起 ---
    def _later(self, ms: int, fn) -> None:
        self.jobs.append(self.root.after(ms, fn))

    def _hide_now(self) -> None:
        _aram_win().SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x0080 | 0x0001 | 0x0002 | 0x0004 | 0x0010)
        self.shown, self.fading = None, False
        self.show_gen += 1

    def _cancel_fade(self) -> None:
        self.fading = False

    def _fade_out(self, step: int = 0) -> None:
        if step == 0:
            self.fading = True
        if not self.fading:
            return                    # 淡到一半又该显示了
        if step >= 4:
            self._hide_now()
            self.win.attributes("-alpha", 0.0)
            return
        self.win.attributes("-alpha", max(0.0, 1.0 - (step + 1) * 0.25))
        self.root.after(30, lambda: self._fade_out(step + 1))

    def _watch(self) -> None:
        """每 200 毫秒看一眼：客户端 / 游戏窗口挪了就跟过去，切走了就收起，回来了再出来"""
        try:
            target = self._target()
            if target != self.shown and not (target is None and self.shown is None):
                self._update()
        except Exception as e:
            logger.debug(f"攻略侧栏出错: {e}")
        self.root.after(200, self._watch)

    def _watch_input(self, w, game) -> None:
        """系统让不让插件看到按键，看实际情况最准：进了游戏、游戏窗口在最前面，累计 ARAM_INPUT_QUIET_SECONDS 秒
        一次按键、一次鼠标点击都没看到 → 多半是被挡了（游戏的权限比插件高），在日志里说一次；
        只要看到过一次，这一局就不用再查。读条时不算（那时本来就没人按）"""
        now = time.time()
        if game != self.input_game:
            self.input_game, self.input_seen, self.input_quiet, self.input_at = game, False, 0.0, now
        step, self.input_at = min(max(now - self.input_at, 0.0), 0.2), now
        if self.input_seen or self.keys_warned == game or game != self.loaded_game:
            return
        hwnd = find_game_window()
        if not hwnd or hwnd != int(w.GetForegroundWindow() or 0):
            return
        if any(w.GetAsyncKeyState(vk) for vk in ARAM_INPUT_KEYS):
            self.input_seen = True
            return
        self.input_quiet += step
        if self.input_quiet >= ARAM_INPUT_QUIET_SECONDS:
            self.keys_warned = game
            logger.warning(f"海克斯助手：进游戏后游戏窗口在最前面已经 {ARAM_INPUT_QUIET_SECONDS // 60} 分钟，插件一次按键和鼠标点击都没看到。"
                           "多半是游戏以管理员身份运行、插件是普通权限，系统不让插件看按键：按住 Tab 看出装会没有反应，"
                           "右键插件选「以管理员身份运行」就可以了。如果这段时间你确实没碰键盘鼠标，不用管这条")

    def _watch_key(self) -> None:
        """海克斯大乱斗对局里，每 40 毫秒看一眼 Tab 是不是按着：按下去侧栏出来，松开收起。
        同时按着 Alt 的不算（那是在切窗口）；游戏不在最前面时 _target 本来就不让显示"""
        wait = 300
        try:
            peek = False
            game = (self.pregame or {}).get("game_id") if (self.pregame or {}).get("mayhem") else None
            if game is not None:
                wait = 40
                w = _aram_win()
                down = bool(w.GetAsyncKeyState(ARAM_PEEK_VK) & 0x8000) and not w.GetAsyncKeyState(0x12) & 0x8000
                if game != self.keys_checked and find_game_window():
                    self.keys_checked = game
                    if game_blocks_keys():
                        self.keys_warned = game
                        logger.warning("海克斯助手：游戏是用管理员身份运行的，插件是普通权限，系统不让插件看到按键："
                                       "按住 Tab 看出装会没有反应。右键插件选「以管理员身份运行」就可以了（三选一的标注和侧栏不受影响）")
                self._watch_input(w, game)
                if down and game != self.tab_noted and game_layout():
                    self.tab_noted = game             # 这一局第一次在游戏里按 Tab：记一行，出了问题好查
                    if self._has_guide():
                        logger.info("海克斯助手：按住 Tab，显示出装页（松开收起）")
                    elif self.pregame.get("card_failed"):
                        logger.info("海克斯助手：按了 Tab，但这局的英雄攻略没取到，没有内容可显示")
                    else:
                        logger.info("海克斯助手：按了 Tab，但这局的英雄攻略还没取到（或者攻略侧栏在细项里关掉了），没有内容可显示")
                peek = down and self._has_guide()
            if peek != self.peek:
                self.peek = peek
                self._update()
        except Exception as e:
            logger.debug(f"攻略侧栏（Tab）出错: {e}")
        self.root.after(wait, self._watch_key)


# 微信交流群的二维码
# 微信群的二维码 7 天就过期，不能放在安装包里。官网公告的配图就是当前有效的那张（管理员过期前会换新的），
# 所以插件每次启动从官网取一次、存在配置文件夹里，主窗口点「微信交流群」时显示；
# 插件开了很久（超过 GROUP_QR_STALE 秒）或者上次没取到，点开的时候再取一次。没联网时显示上次存下来的那张
SITE_URL = "https://tuoz1bot.com"
GROUP_QR_MAX_BYTES = 8 * 1024 * 1024        # 官网上传时限制 5 MB，这里留点余量
GROUP_QR_STALE = 6 * 3600
GROUP_QR_KINDS = ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"), (b"GIF8", ".gif"), (b"BM", ".bmp"))


class GroupQrError(Exception):
    """没取到二维码，原因是可以直接说给玩家听的一句话"""


class GroupQr:
    def __init__(self, folder: Path):
        self.folder = folder
        self.meta_path = folder / "wechat_qr.json"
        self.busy = False               # 正在取
        self.error = ""                 # 最近一次没取到的原因；取到了是空的
        self.file, self.at, self.url = None, 0.0, ""      # 存下来的那张图、什么时候取的、官网上的地址
        try:
            meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
            name = str(meta.get("file") or "")
            if re.fullmatch(r"wechat_qr\.(jpg|png|gif|bmp)", name) and (folder / name).is_file():
                self.file, self.at, self.url = folder / name, float(meta.get("at") or 0), str(meta.get("url") or "")
        except Exception:
            pass

    def refresh(self) -> None:
        """在后台取一次；已经在取就不重复"""
        if self.busy:
            return
        self.busy = True
        threading.Thread(target=self._work, daemon=True, name="group-qr").start()

    def _work(self) -> None:
        try:
            self._fetch()
            self.error = ""
            logger.debug(f"微信交流群的二维码已从官网取到: {self.url}")
        except Exception as e:
            if isinstance(e, GroupQrError):
                self.error = str(e)
            elif isinstance(e, (HttpError, urllib.error.HTTPError)):       # 官网连上了，但它没给
                self.error = f"官网没给（HTTP {getattr(e, 'status', None) or getattr(e, 'code', '?')}）"
            else:
                self.error = f"连不上官网（{_why(e)}）"
            logger.debug(f"微信交流群的二维码没取到: {self.error}")
        finally:
            self.busy = False

    def _fetch(self) -> None:
        data = _http_json("GET", f"{SITE_URL}/api/data/announcement", {}, timeout=15)
        note = data.get("announcement") if isinstance(data, dict) else None
        url = str((note or {}).get("image_url") or "").strip()
        if not url:
            raise GroupQrError("官网公告里现在没有二维码")
        if not url.lower().startswith("https://"):
            raise GroupQrError("官网公告里的图片地址不对")
        req = urllib.request.Request(url, headers={"User-Agent": f"tuoz1-companion/{VERSION}"})
        with _open(req, 30) as resp:
            raw = resp.read(GROUP_QR_MAX_BYTES + 1)
        if len(raw) > GROUP_QR_MAX_BYTES:
            raise GroupQrError("官网公告里的图片太大")
        ext = next((e for magic, e in GROUP_QR_KINDS if raw.startswith(magic)), "")
        if not ext:
            raise GroupQrError("官网公告里的配图不是 JPG / PNG，这里显示不了")
        self.folder.mkdir(parents=True, exist_ok=True)
        dest = self.folder / f"wechat_qr{ext}"
        tmp = self.folder / "wechat_qr.tmp"
        tmp.write_bytes(raw)
        for attempt in range(3):                    # 窗口正好在读旧的那张时换不进去，稍等再换
            try:
                os.replace(tmp, dest)
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(0.3)
        for _, other in GROUP_QR_KINDS:             # 上次是另一种格式的：旧的那张不留
            if other != ext:
                try:
                    (self.folder / f"wechat_qr{other}").unlink()
                except OSError:
                    pass
        at = time.time()
        self.meta_path.write_text(json.dumps({"file": dest.name, "at": at, "url": url}), encoding="utf-8")
        self.file, self.at, self.url = dest, at, url


GROUP_QR = GroupQr(DATA_DIR)


def fit_image_png(src: Path, dest: Path, max_w: int, max_h: int) -> tuple[int, int]:
    """把一张图（JPG / PNG / GIF / BMP）按比例缩到 max_w × max_h 以内（小图不放大），存成 PNG，返回缩完的宽高。
    Tk 自己只认 PNG 和 GIF、也不会缩放；这里用 Windows 自带的 GDI+ 读图和缩图，不用另外装库"""
    import ctypes
    import uuid
    from ctypes import wintypes

    class StartupInput(ctypes.Structure):
        _fields_ = [("GdiplusVersion", ctypes.c_uint32), ("DebugEventCallback", ctypes.c_void_p),
                    ("SuppressBackgroundThread", wintypes.BOOL), ("SuppressExternalCodecs", wintypes.BOOL)]
    g = ctypes.windll.gdiplus
    token = ctypes.c_size_t()
    if g.GdiplusStartup(ctypes.byref(token), ctypes.byref(StartupInput(1, None, False, False)), None) != 0:
        raise RuntimeError("系统的图片组件（GDI+）起不来")
    image, bitmap, canvas = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if g.GdipLoadImageFromFile(ctypes.c_wchar_p(str(src)), ctypes.byref(image)) != 0:
            raise RuntimeError("这张图片读不出来")
        w, h = ctypes.c_uint(), ctypes.c_uint()
        g.GdipGetImageWidth(image, ctypes.byref(w))
        g.GdipGetImageHeight(image, ctypes.byref(h))
        if not w.value or not h.value:
            raise RuntimeError("这张图片是空的")
        scale = min(max_w / w.value, max_h / h.value, 1.0)
        nw, nh = max(1, int(round(w.value * scale))), max(1, int(round(h.value * scale)))
        if g.GdipCreateBitmapFromScan0(nw, nh, 0, 0x21808, None, ctypes.byref(bitmap)) != 0:      # 24 位 RGB
            raise RuntimeError("缩图时内存不够")
        if g.GdipGetImageGraphicsContext(bitmap, ctypes.byref(canvas)) != 0:
            raise RuntimeError("缩图失败")
        g.GdipGraphicsClear(canvas, ctypes.c_uint32(0xFFFFFFFF))
        g.GdipSetInterpolationMode(canvas, 7)       # 高质量双三次：二维码缩小以后边缘还是清楚的
        g.GdipSetPixelOffsetMode(canvas, 2)
        if g.GdipDrawImageRectI(canvas, image, 0, 0, nw, nh) != 0:
            raise RuntimeError("缩图失败")
        png = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("{557CF406-1A04-11D3-9A73-0000F81EF32E}").bytes_le)
        if g.GdipSaveImageToFile(bitmap, ctypes.c_wchar_p(str(dest)), png, None) != 0:
            raise RuntimeError("缩好的图存不下来")
        return nw, nh
    finally:
        if canvas:
            g.GdipDeleteGraphics(canvas)
        if bitmap:
            g.GdipDisposeImage(bitmap)
        if image:
            g.GdipDisposeImage(image)
        g.GdiplusShutdown(token)


def _when(at: float) -> str:
    """一个时刻怎么说：今天的只说几点几分，别的日子带上几月几日"""
    t = time.localtime(at)
    clock = time.strftime("%H:%M", t)
    return f"今天 {clock}" if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d") else f"{t.tm_mon} 月 {t.tm_mday} 日 {clock}"


# 主窗口有两套皮肤，点窗口里的「换皮肤」来回切，选了哪套记在配置文件的 skin 里（没有这一项就是警帽猫）：
#   cat      警帽猫：奶油底、棕色描边，左上角是吉祥物和气泡（CompanionWindow，v1.15.0 起的样子）
#   classic  经典：深蓝底、金色字、勾选框（ClassicWindow，v1.14.0 及以前的样子，嫌警帽猫花哨的可以换回它）
# 两套共用同一个窗口：换的时候只把窗口里面拆掉重画，窗口本身和海克斯助手的悬浮层都不动，对局中换也不影响标注
SKIN_NAMES = {"cat": "警帽猫", "classic": "经典"}


class _MainWindow:
    """两套皮肤共用的部分：窗口本身、图标、悬浮层、定时器、换皮肤，还有和长相无关的几个动作。
    每套皮肤自己要有：_setup（画界面）、_add_logs、_tick_logs、_tick_state、_egg_say、_refresh_egg、_notice、_look"""
    SKIN = ""

    def __init__(self, companion, keeper: LocaleKeeper, worker: threading.Thread, log_q, old=None, note=""):
        """old：换皮肤时是换之前的那一套（接着用它的窗口、悬浮层和已经显示的日志）；头一次打开是 None。
        note：换完以后先说的一句话"""
        import tkinter as tk
        from tkinter import messagebox
        self.tk, self.messagebox = tk, messagebox
        self.companion, self.keeper, self.worker, self.log_q = companion, keeper, worker, log_q
        self.accepter = getattr(companion, "accepter", None)
        self.aram = getattr(companion, "aram", None)
        self.launch_until = 0.0
        self.btn_mode = "launch"          # launch：没开客户端 / show：大厅开着，点了切过去 / ingame：对局中，点了没反应
        self.hint_override = ("", 0.0)    # 临时要说的一句话：(说什么, 说到什么时候)。警帽猫是气泡说，经典是「简中汉化」下面那行说
        self.egg_busy = False
        self.wake_seen = UI_STATE.get("wake", 0.0)     # 上一次处理的「又打开了一次插件」是哪一次
        self.wake_at = 0.0                # 状态那一行正显示着「已经开着了」：从什么时候开始的；0 = 没在显示
        self.alive = True                 # 这一套界面还在不在（换走以后是 False）
        self.jobs = set()                 # 这一套界面排着的定时器
        self.content = None               # 这一套界面最外面那个控件：拆的时候拆它
        self.win_h = 0                    # 这一套界面要的窗口高度（屏幕像素）
        self.panel = None                 # 「微信交流群」「换令牌」的面板：开着的时候是那块盖在主界面上的框
        if old is None:
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(1)     # 高分屏上字不发虚
            except Exception:
                pass
            self.root = root = tk.Tk()
            root.withdraw()               # 画好了再露面，免得先闪一下空窗口
            self.overlay = None
        else:
            self.root, self.overlay = old.root, old.overlay
            root = self.root
        self.px = max(1.0, root.winfo_fpixels("1i") / 96)
        try:
            self._setup()
        except Exception:
            if old is None:
                root.destroy()
            elif self.content is not None:
                self.content.destroy()
            raise
        root.title(f"托子的小警察 v{VERSION}")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        UI_STATE["window"] = self
        if old is None:
            self._set_icon()
            root.deiconify()
            if self.aram is not None:
                try:
                    self.overlay = AramOverlay(root, self.aram)        # 海克斯助手的标注层（平时看不见）
                    self.overlay.panel = AramPanel(root, self.aram, self.px)   # 选人梯队 + 英雄攻略的侧栏
                    self.overlay.badges = LoadingBadges(root, self.aram)       # 读条界面上的十人战绩标签
                except Exception as e:
                    logger.warning(f"海克斯助手的标注层打不开，这次用不了: {e}")
            self._after(100, self._tick_logs)
            self._after(300, self._tick_state)
        else:
            self._add_logs(old.kept_logs)
            self._keep_on_screen()
            if note:
                self._notice(note, 5)
            self._tick_logs()
            self._tick_state()

    def _after(self, ms, fn):
        """过一会儿做一件事。换了皮肤以后，旧界面排着的事就不做了（它要动的控件已经拆掉）"""
        box = []

        def run():
            self.jobs.discard(box[0])
            if self.alive:
                fn()
        box.append(self.root.after(ms, run))
        self.jobs.add(box[0])
        return box[0]

    def _work_rect(self):
        """窗口所在那块屏幕去掉任务栏以后的区域（左, 上, 右, 下）；问不到就当是整块主屏幕"""
        try:
            import ctypes
            from ctypes import wintypes

            class MonitorInfo(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                            ("dwFlags", wintypes.DWORD)]
            u = ctypes.windll.user32
            u.MonitorFromWindow.restype = ctypes.c_void_p
            hwnd = u.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            info = MonitorInfo()
            info.cbSize = ctypes.sizeof(MonitorInfo)
            monitor = u.MonitorFromWindow(wintypes.HWND(hwnd), 1)          # 1 = 找不到就用主屏幕
            if monitor and u.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info)):
                r = info.rcWork
                return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def _pick_scale(self):
        """窗口多大：两套皮肤一样大，都按警帽猫的版面算（宽 UI_W，高是从吉祥物到最下面一行小字加起来）。
        警帽猫的图片只备了固定几种缩放：挑不超过屏幕缩放、窗口又放得进屏幕的最大一种（超过 2 倍的屏幕拿小一号的图整数放大）"""
        _, top, _, bottom = self._work_rect()
        self.avail = bottom - top - int(44 * self.px)   # 屏幕去掉任务栏，再去掉标题栏和窗口边框
        self.rows = 3 if self.aram is not None else 2   # 设置框里几行：简中汉化、自动接受、（海克斯助手）
        self.card_h = 72 + UI_ROW * (self.rows - 1)
        self.y_btn = UI_CARD_Y + self.card_h + 10
        self.y_log = self.y_btn + UI_BTN_H + 8
        self.y_foot = self.y_log + UI_LOG_H
        self.base_h = self.y_foot + UI_FOOT_H
        best = (1.0, 1)
        for zoom in (1, 2):
            for base in UI_SCALES:
                if base * zoom <= self.px + 0.01 and self.base_h * base * zoom <= self.avail and base * zoom > best[0] * best[1]:
                    best = (base, zoom)
        self.img_scale, self.img_zoom = best
        self.s = best[0] * best[1]

    def _keep_on_screen(self):
        """换完皮肤窗口可能变高了：下沿伸到屏幕外面的话，整个窗口往上挪到刚好放得下（左右不动）"""
        root = self.root
        root.update_idletasks()
        _, top, _, bottom = self._work_rect()
        x, y = root.winfo_x(), root.winfo_y()
        frame = max(0, root.winfo_rooty() - y) + int(8 * self.px)      # 标题栏 + 下边框
        over = y + frame + self.win_h - bottom
        if over > 0 and y > top:
            root.geometry(f"+{x}+{max(top, y - over)}")

    def _set_icon(self):
        """标题栏 / 任务栏图标：和 exe 同一个 tuoz1.ico（打包时 --add-data 带进去）；找不到就画一个简化版，换掉 Tk 默认的羽毛"""
        try:
            ico = Path(getattr(sys, "_MEIPASS", "") or Path(__file__).resolve().parent) / "tuoz1.ico"
            if ico.is_file():
                self.root.iconbitmap(default=str(ico))
                return
        except Exception:
            pass
        try:
            n = 32
            img = self.tk.PhotoImage(width=n, height=n)
            c, R, w = (n - 1) / 2, 15.0, 2.6
            rows = []
            for y in range(n):
                row = []
                for x in range(n):
                    dx, dy = abs(x - c), abs(y - c)
                    d = max(dx * 0.866 + dy * 0.5, dy)       # 尖朝上的正六边形「半径」
                    if d <= R - w:
                        row.append(HEX["title"] if d > R - w - 2.2 else HEX["bg"])
                    elif d <= R:
                        row.append(HEX["gold"])
                    else:
                        row.append(HEX["bg"])
                rows.append("{" + " ".join(row) + "}")
            img.put(" ".join(rows))
            for y in range(n):                                # 中间一颗金色的点
                for x in range(n):
                    if (x - c) ** 2 + (y - c) ** 2 <= 20:
                        img.put(HEX["gold_hi"], (x, y))
            self._icon = img
            self.root.iconphoto(True, img)
        except Exception:
            pass

    def _animated(self) -> bool:
        """系统设置里「显示动画」开没开；关了就不滑不弹，直接到位"""
        try:
            import ctypes
            on = ctypes.c_int(1)
            ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
            return bool(on.value)
        except Exception:
            return True

    # --- 换皮肤 ---
    # 过程：点「换皮肤」→ 等这一下点击处理完 → 旧界面的定时器全部取消、界面拆掉 → 在同一个窗口里画另一套：
    # 窗口左上角不动、大小也不动（两套一样大；经典被拉大过就回到原来的大小，下沿伸出屏幕就整个往上挪），标题栏跟着换颜色，
    # 已经显示的日志原样带过去，展开着的细项收起来 → 新皮肤说一句「换好了，怎么换回去」。没有渐变（Tk 做不了整窗淡入淡出），
    # 整个过程一两百毫秒。另一套画不出来（比如警帽猫的图片没带上）就把原来那套重新画回来，并在日志里说明
    def switch_skin(self):
        if self.alive and not UI_STATE.get("switching"):      # 正在换的那一下再点不算
            self.root.after(1, self._switch)

    def _switch(self):
        if not self.alive or UI_STATE.get("switching"):
            return
        name = next(n for n in SKIN_CLASSES if n != self.SKIN)
        root = self.root
        if root.state() == "zoomed":            # 经典皮肤能最大化：先还原，新皮肤按自己的大小来
            root.state("normal")
        UI_STATE["switching"] = True
        self._close()
        args = (self.companion, self.keeper, self.worker, self.log_q)
        try:
            SKIN_CLASSES[name](*args, old=self, note="换好啦\n想换回去再点「换皮肤」")
        except Exception as e:
            logger.warning(f"「{SKIN_NAMES[name]}」皮肤打不开（{e}），还用「{SKIN_NAMES[self.SKIN]}」")
            try:
                type(self)(*args, old=self, note=f"「{SKIN_NAMES[name]}」皮肤打不开\n原因写在日志里了")
            except Exception as e2:             # 原来那套也画不回来：窗口不要了，回到命令行（见 run_with_window）
                logger.error(f"主窗口画不出来了（{e2}），改用命令行")
                UI_STATE["window_lost"] = True
                root.destroy()
            return
        finally:
            UI_STATE["switching"] = False
        config = self.companion.config
        config["skin"] = name
        threading.Thread(target=save_config, args=(config,), daemon=True).start()
        logger.info(f"主窗口换成了「{SKIN_NAMES[name]}」皮肤")

    def _close(self):
        """拆掉这一套界面，窗口本身留着。已经显示的日志先记下来，给接手的那一套"""
        self.alive = False
        for job in list(self.jobs):
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self.jobs.clear()
        try:
            text = self.log.get("1.0", "end-1c")
        except Exception:
            text = ""
        self.kept_logs = [ln for ln in text.split("\n") if ln]
        if self.panel is not None:
            self.root.unbind("<Escape>")
            self.panel.destroy()
            self.panel = None
        if self.content is not None:
            self.content.destroy()

    # --- 微信交流群 ---
    # 点「微信交流群」：一块和窗口一样大的面板从窗口底部升上来，盖住主界面（约 130 毫秒、6 步，先快后慢；系统关了动画就直接出现）。
    # 面板从上到下：标题「微信交流群」和右上角的「关闭」/ 一句说明 / 二维码 / 一行小字（这张是什么时候从官网取的）和「重新获取」。
    # 上面两行和下面两行的位置是固定的，中间全给二维码，按窗口现在的大小缩到放得下。
    # 二维码还没取到时，图的位置是一块空框，写着「正在从官网取二维码…」；取到了原地换成图，上下的字不动。
    # 点「关闭」或按 Esc：面板滑下去，露出主界面。面板开着时后面的主界面照常刷新，只是点不到
    PANEL_STEPS = (0.42, 0.7, 0.86, 0.95, 0.99, 1.0)

    def _new_panel(self, title):
        """盖在主界面上的一块面板：上面一行标题和「关闭」，别的由调用的人往里放，放好了用 _show_panel 升上来。
        返回 (面板, 按比例换算尺寸的 P, 取字体的 font, 做可点小字的 link)"""
        tk, look = self.tk, self._look()
        u, bg = look["u"], look["bg"]

        def P(n):
            return int(round(n * u))

        def font(size, bold=False):
            return (UI_FONT, -max(1, P(size)), "bold") if bold else (UI_FONT, -max(1, P(size)))

        def link(parent, text, command):
            lbl = tk.Label(parent, text=text, bg=bg, fg=look["muted"], font=font(13), cursor="hand2")
            lbl.bind("<Button-1>", lambda e: command())
            lbl.bind("<Enter>", lambda e: lbl.config(fg=look["hover"]))
            lbl.bind("<Leave>", lambda e: lbl.config(fg=look["muted"]))
            return lbl
        self.root.update_idletasks()
        panel = self.panel = tk.Frame(self.root, bg=bg)
        head = tk.Frame(panel, bg=bg)
        head.pack(side="top", fill="x", padx=P(20), pady=(P(16), 0))
        tk.Label(head, text=title, bg=bg, fg=look["title"], font=font(17, True)).pack(side="left")
        link(head, "关闭", self.close_panel).pack(side="right", pady=(P(4), 0))
        return panel, P, font, link

    def _show_panel(self, panel):
        """面板从窗口底部升上来盖住主界面；Esc 关掉"""
        height = self.root.winfo_height()
        self.root.bind("<Escape>", lambda e: self.close_panel())
        steps = self.PANEL_STEPS if self._animated() else (1.0,)

        def rise(i):
            if self.panel is not panel:
                return
            panel.place(x=0, y=int(round(height * (1 - steps[i]))), relwidth=1, relheight=1)
            panel.lift()
            if i + 1 < len(steps):
                self._after(22, lambda: rise(i + 1))
        rise(0)

    def open_group(self):
        if self.panel is not None or not self.alive:
            return
        tk, root, look = self.tk, self.root, self._look()
        bg = look["bg"]
        panel, P, font, link = self._new_panel("微信交流群")
        width, height = root.winfo_width(), root.winfo_height()
        tk.Label(panel, text="用微信扫一扫进群：反馈问题、组队开黑", bg=bg, fg=look["muted"], font=font(12),
                 anchor="w").pack(side="top", fill="x", padx=P(20), pady=(P(4), 0))
        foot = tk.Frame(panel, bg=bg)
        foot.pack(side="bottom", fill="x", padx=P(20), pady=(0, P(14)))
        link(foot, "重新获取", self._group_again).pack(side="bottom", anchor="w", pady=(P(4), 0))
        self.qr_note = tk.Label(foot, text="", bg=bg, fg=look["muted"], font=font(12), anchor="nw", justify="left",
                                wraplength=width - P(40), height=2)
        self.qr_note.pack(side="bottom", fill="x")
        holder = tk.Frame(panel, bg=bg)
        holder.pack(side="top", fill="both", expand=True, pady=P(12))
        edge = look["edge_w"]
        self.qr_room = (width - P(40) - 2 * edge, max(P(120), height - P(16 + 26 + 4 + 18 + 12 + 12 + 40 + 24 + 14) - 2 * edge))
        blank_w = min(self.qr_room[0], int(self.qr_room[1] * 0.69))        # 还没有图时空框的大小：按手机截图的长宽比
        self.qr_lbl = tk.Label(holder, bg=look["box"], fg=look["muted"], font=font(13), text="", bd=0,
                               highlightthickness=edge, highlightbackground=look["edge"], highlightcolor=look["edge"])
        self.qr_lbl.place(relx=0.5, rely=0.5, anchor="center", width=blank_w + 2 * edge, height=int(blank_w / 0.69) + 2 * edge)
        self.qr_lbl.bind("<Button-1>", lambda e: self._group_open_file())
        self.qr_img, self.qr_shown, self.qr_broken = None, None, False
        qr = GROUP_QR
        if qr.file is None or qr.error or time.time() - qr.at > GROUP_QR_STALE:
            qr.refresh()
        self._group_tick(panel)
        self._show_panel(panel)

    def close_panel(self):
        panel = self.panel
        if panel is None:
            return
        self.panel = None
        self.root.unbind("<Escape>")
        height = self.root.winfo_height()
        steps = self.PANEL_STEPS if self._animated() else (1.0,)

        def sink(i):
            if i < len(steps) - 1:
                panel.place(x=0, y=int(round(height * steps[i])), relwidth=1, relheight=1)
                self._after(22, lambda: sink(i + 1))
            else:
                panel.destroy()
        sink(0)

    # --- 换令牌 ---
    # 账号红字（没绑定 / 令牌是别人的）右边的「换令牌」：一块面板从窗口底部升上来盖住主界面，动作和「微信交流群」一样，光标已经在输入框里。
    # 从上到下：标题和「关闭」/ 去哪儿拿令牌 / 输入框（只显示圆点，不怕直播、截图露出来）和「粘贴」/「换上」按钮 / 一行回话。
    # 点「换上」或按回车：按钮变成「正在问机器人…」，点不动；机器人认了 → 回话写「令牌换好了」，停 1.2 秒面板自己滑下去；
    # 不认、或者连不上 → 回话用红字写原因，按钮恢复，填的内容留着，原来的令牌没动。面板中途关掉不影响后台那一下
    TOKEN_DONE_MS = 1200

    def open_token(self):
        if self.panel is not None or not self.alive:
            return
        tk, look = self.tk, self._look()
        bg = look["bg"]
        panel, P, font, link = self._new_panel("换令牌")
        wrap = self.root.winfo_width() - P(40)
        tk.Label(panel, text="用你自己的 Discord 账号输入 /插件令牌，\n把机器人私下回给你的那一串粘贴到这里。",
                 bg=bg, fg=look["text"], font=font(13), anchor="w", justify="left").pack(side="top", fill="x", padx=P(20), pady=(P(14), 0))
        tk.Label(panel, text="令牌不能共用：用朋友的，你打的比赛报不上去。", bg=bg, fg=look["muted"], font=font(12),
                 anchor="w", justify="left", wraplength=wrap).pack(side="top", fill="x", padx=P(20), pady=(P(6), 0))
        row = tk.Frame(panel, bg=bg)
        row.pack(side="top", fill="x", padx=P(20), pady=(P(18), 0))
        edge = look["edge_w"]
        box = tk.Frame(row, bg=look["box"], highlightthickness=edge, highlightbackground=look["muted"], highlightcolor=look["edge"])
        entry = tk.Entry(box, show="●", bg=look["box"], fg=look["text"], font=font(14), relief="flat", bd=0, highlightthickness=0,
                         insertbackground=look["text"], selectbackground=look["title"], selectforeground=bg)
        entry.pack(fill="x", expand=True, padx=P(10), pady=P(8))
        entry.bind("<FocusIn>", lambda e: box.config(highlightbackground=look["edge"]))
        entry.bind("<FocusOut>", lambda e: box.config(highlightbackground=look["muted"]))
        box.bind("<Button-1>", lambda e: entry.focus_set())

        def paste():
            try:
                text = self.root.clipboard_get().strip()
            except Exception:                             # 剪贴板是空的，或者里面是图片
                text = ""
            if text:
                entry.delete(0, "end")
                entry.insert(0, text)
            tell("" if text else "剪贴板里没有文字，先去 Discord 复制令牌", not text)
            entry.focus_set()
        link(row, "粘贴", paste).pack(side="right", padx=(P(12), 0))
        box.pack(side="left", fill="x", expand=True)
        btn = tk.Label(panel, text="换上", bg=look["btn"], fg=look["btn_fg"], font=font(15, True), pady=P(9), cursor="hand2",
                       takefocus=1, highlightthickness=max(1, P(2)), highlightbackground=bg, highlightcolor=look["focus"])
        btn.pack(side="top", fill="x", padx=P(20), pady=(P(14), 0))
        note = tk.Label(panel, text="", bg=bg, fg=look["muted"], font=font(13), anchor="nw", justify="left")
        note.pack(side="top", fill="x", padx=P(20), pady=(P(10), 0))
        state = {"busy": False, "done": False, "answer": None}

        def tell(text, bad=False):
            # 在哪儿换行是写死的：Tk 的标签只会在空格处折行，一长串汉字折不了
            note.config(text=re.sub(r"([，：。])(?=.)", r"\1\n", text, count=1) if len(text) > 22 else text,
                        fg=look["bad"] if bad else look["text"])

        def paint(hover=False):
            busy = state["busy"]
            if state["done"]:
                return
            btn.config(text="正在问机器人…" if busy else "换上", cursor="arrow" if busy else "hand2",
                       bg=look["btn_off"] if busy else look["btn_hover"] if hover else look["btn"],
                       fg=look["btn_off_fg"] if busy else look["btn_fg"])

        def submit(e=None):
            if state["busy"]:
                return "break"
            token = entry.get()
            state.update(busy=True, answer=None)
            tell("")
            paint()

            def work():                                   # 机器人最长要等 90 秒，不能卡着窗口
                try:
                    state["answer"] = self.companion.try_token(token)
                except Exception as err:
                    logger.warning(f"换令牌出错: {type(err).__name__}")
                    state["answer"] = (False, "没换成，过一会儿再试")
            threading.Thread(target=work, daemon=True, name="token").start()
            self._after(100, wait)
            return "break"

        def wait():
            if self.panel is not panel:
                return
            if state["answer"] is None:
                self._after(100, wait)
                return
            ok, text = state["answer"]
            tell(text, not ok)
            if ok:
                state["done"] = True
                btn.config(text="换好了")
                self._after(self.TOKEN_DONE_MS, lambda: self.close_panel() if self.panel is panel else None)
            else:
                state["busy"] = False
                paint()
                entry.focus_set()
        btn.bind("<Button-1>", submit)
        btn.bind("<Enter>", lambda e: paint(True))
        btn.bind("<Leave>", lambda e: paint())
        for key in ("<Return>", "<KP_Enter>"):
            entry.bind(key, submit)
            btn.bind(key, submit)
        btn.bind("<space>", submit)
        self._show_panel(panel)
        entry.focus_set()

    def _group_again(self):
        GROUP_QR.refresh()
        self._group_show()

    def _group_open_file(self):
        """面板里显示不出来的图：点一下，交给电脑上的看图软件打开"""
        if self.qr_broken and GROUP_QR.file is not None:
            try:
                os.startfile(str(GROUP_QR.file))
            except Exception as e:
                logger.info(f"二维码图片打不开: {e}")

    def _group_tick(self, panel):
        """每 250 毫秒刷新一次面板。panel：这条刷新链是给哪一块面板开的——那块关了就停。
        以前只看「现在有没有面板」，关掉后 250 毫秒内又打开的话，旧的那条看到新面板接着跑，每这样点一次多一条"""
        if self.panel is not panel:
            return
        try:
            self._group_show()
        except Exception as e:
            logger.debug(f"微信交流群面板刷新出错: {e}")
        self._after(250, lambda: self._group_tick(panel))

    def _group_show(self):
        """按现在的情况刷新面板：有图就显示图（换了新图就重画），下面那行小字说这张是什么时候取的、或者为什么没取到"""
        qr, look = GROUP_QR, self._look()
        edge = look["edge_w"]
        key = (str(qr.file), qr.at)
        if qr.file is not None and key != self.qr_shown:
            self.qr_shown = key
            try:
                view = qr.folder / "wechat_qr_view.png"
                fit_image_png(qr.file, view, *self.qr_room)
                img = self.tk.PhotoImage(file=str(view))
                self.qr_img, self.qr_broken = img, False
                self.qr_lbl.config(image=img, text="", cursor="", bg="#FFFFFF")
                self.qr_lbl.place_configure(width=img.width() + 2 * edge, height=img.height() + 2 * edge)
            except Exception as e:
                logger.info(f"二维码图片在窗口里显示不出来（{e}）")
                self.qr_img, self.qr_broken = None, True
                self.qr_lbl.config(image="", text="这张图在这里显示不出来\n点这里用看图软件打开", cursor="hand2", bg=look["box"])
        if qr.file is None:
            self.qr_lbl.config(text="正在从官网取二维码…" if qr.busy else "没有二维码")
        # 这行小字最多两行，在哪儿换行是写死的：Tk 的标签只会在空格处折行，一长串汉字折不了
        why = qr.error if len(qr.error) <= 30 else qr.error[:29] + "…"
        if qr.busy:
            note, bad = ("正在从官网取最新的二维码…" if qr.file is not None else "第一次取要几秒钟"), False
        elif qr.file is None:
            note, bad = f"没取到：{why or '还没取'}\n点「重新获取」再试，或者到官网 tuoz1bot.com 看公告", True
        elif qr.error:
            note, bad = f"刚才没取到新的：{why}\n这张是 {_when(qr.at)} 取的，可能已经过期", True
        else:
            note, bad = f"{_when(qr.at)} 从官网取的\n群二维码 7 天换一张，扫出来说过期了就点「重新获取」", False
        self.qr_note.config(text=note, fg=look["bad"] if bad else look["muted"])

    # --- 和长相无关的动作 ---
    def show_client(self):
        """客户端已经开着：让它自己把大厅窗口调到前面（最小化了也会还原），不再重复启动"""
        lcu = self.companion.lcu

        def work():
            try:
                lcu.post("/riotclient/ux-show", timeout=5)
                msg = "已切到游戏大厅"
            except Exception as e:
                msg = "没切过去，请在任务栏点英雄联盟"
                logger.info(f"切到游戏大厅失败: {e}")
            self.hint_override = (msg, time.time() + 4)
        if lcu is not None:
            threading.Thread(target=work, daemon=True).start()

    def open_egg(self):
        """点了「彩蛋功能」：在另一个窗口里开头像墙。加载和开浏览器放后台，这边先回一句话"""
        if self.egg_busy:
            return
        self.egg_busy = True
        self._egg_say("正在打开头像墙…", 20)
        self._refresh_egg()

        def work():
            try:
                msg = open_avatar_wall(self.companion)
            except Exception as e:
                msg = f"头像墙打不开：{type(e).__name__}"
                logger.warning(f"{msg}: {e}")
            self._egg_say(msg, 6, "打不开" in msg)      # 窗口那条线下一次刷新时显示
            self.egg_busy = False
        threading.Thread(target=work, daemon=True).start()

    def toggle_console(self):
        show_console(UI_STATE["console_hidden"])

    def on_close(self):
        if self.messagebox.askokcancel("退出小警察", "退出后不再上报战绩和开局情报，简中汉化也不会再自动保持。\n确定退出吗？",
                                       parent=self.root):
            self.root.destroy()

    def _issue(self) -> str:
        c = self.companion
        return getattr(c, "account_issue", "") if c.lcu is not None else ""

    def run(self):
        self.root.mainloop()


# 警帽猫皮肤：奶油底、棕色描边。形状（圆角框、键帽、开关、吉祥物、卡通字）是 assets/ui/ 里的图片，
# 由 tools/make_ui_sprites.py 生成；会变的字（状态、提示、日志）还是 Tk 自己画。悬浮层仍然用上面那套海克斯金色
UI = {"bg": "#FFF3EA", "ink": "#5B3529", "muted": "#7F5B4F", "line": "#F4E6DB", "bad": "#C2412D", "dim": "#A8958A", "hi": "#B4530A"}
UI_SCALES = (1.0, 1.25, 1.5, 1.75, 2.0)     # assets/ui/ 里备了这几种屏幕缩放的图
UI_W = 400                                  # 下面这些数都是 96 DPI 下的像素
UI_CARD_Y, UI_ROW1, UI_ROW, UI_OPT = 172, 58, 52, 40      # 设置框的上沿、第一行高、其余每行高、细项每行高
UI_BTN_H, UI_LOG_H, UI_FOOT_H = 81, 135, 36               # 启动按钮那块（含上面冒出来的键帽）、值班记录、最下面一行小字
UI_SAY = {"launch": "say_idle", "busy": "say_busy", "show": "say_lobby", "ingame": "say_game"}
UI_BTN_TEXT = {"launch": "t_launch", "busy": "t_busy", "show": "t_show", "ingame": "t_game"}


class CompanionWindow(_MainWindow):
    SKIN = "cat"

    def _setup(self):
        root = self.root
        root.configure(bg=UI["bg"])
        root.minsize(1, 1)
        root.resizable(False, False)
        self._pick_scale()
        self._load_images()
        self._build()
        self._title_bar()

    # --- 图片 ---
    def _load_images(self):
        folder = Path(getattr(sys, "_MEIPASS", "") or Path(__file__).resolve().parent) / "assets" / "ui" / str(int(self.img_scale * 100))
        self.img = {}
        for f in folder.glob("*.png"):
            im = self.tk.PhotoImage(file=str(f))
            self.img[f.stem] = im.zoom(self.img_zoom) if self.img_zoom > 1 else im
        missing = [n for n in ("mascot", "card3", "card3x", "card2", "btn", "logbox", "sw_on", "knob") if n not in self.img]
        if missing:
            raise RuntimeError(f"界面图片不全（{folder}）")

    def _title_bar(self):
        """Windows 11：标题栏染成和窗口一样的奶油色、字用棕色。Windows 10 不支持，就是系统默认的浅色标题栏"""
        try:
            import ctypes
            self.root.update()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            off = ctypes.c_int(0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(off), ctypes.sizeof(off))     # 经典皮肤开过的深色标题栏
            for attr, color in ((35, UI["bg"]), (36, UI["ink"])):      # DWMWA_CAPTION_COLOR / DWMWA_TEXT_COLOR，值是 0x00BBGGRR
                v = ctypes.c_int(int(color[5:7] + color[3:5] + color[1:3], 16))
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
        except Exception:
            pass

    def _p(self, n):
        return int(round(n * self.s))

    def _f(self, size, bold=False):
        return (UI_FONT, -max(1, int(round(size * self.s))), "bold") if bold else (UI_FONT, -max(1, int(round(size * self.s))))

    def _clip(self, text, size, width, lines=1):
        """一行（或几行）放不下的字截短、末尾加省略号。width 是 96 DPI 下的像素"""
        font = self._fonts.get(size)
        if font is None:
            from tkinter import font as tkfont
            font = self._fonts[size] = tkfont.Font(font=self._f(size))
        limit = self._p(width) * lines - (lines - 1) * self._p(size)
        if font.measure(text) <= limit:
            return text
        while text and font.measure(text + "…") > limit:
            text = text[:-1]
        return text + "…"

    # --- 画界面 ---
    # 整个窗口是一张画布。从上到下：吉祥物 + 标题 + 气泡 / 状态一行 /（账号有问题时的一行红字）/ 设置框 / 启动按钮 / 值班记录 / 一行小字。
    # 下面三组会整体上下挪：m1 = 设置框和它下面的全部（红字出现时让位）；m2 = 启动按钮和它下面的（细项展开时让位）；
    # m3 = 最下面一行小字（屏幕放不下、展开细项时先把值班记录收起来，这一行跟着上移）
    def _build(self):
        tk, P = self.tk, self._p
        self._fonts = {}
        self.d = {"m1": 0, "m2": 0, "m3": 0}          # 三组各自该挪多少（96 DPI 下的像素）
        self.shift = {"m1": 0, "m2": 0, "m3": 0}      # 现在实际挪了多少（屏幕像素）
        self.slide_id = 0
        self.cur_h = P(self.base_h)
        self.aram_open = False
        self.issue_shown = False
        self.hover = self.pressed = None
        self.sw = {}
        self.say_now = self.dot_now = None
        cv = self.cv = tk.Canvas(self.root, width=P(UI_W), height=self.cur_h, bg=UI["bg"], highlightthickness=0, bd=0)
        cv.pack(fill="both", expand=True)
        self.content = cv
        self.win_h = self.cur_h
        self.root.geometry(f"{P(UI_W)}x{self.cur_h}")

        def img(name, x, y, *tags):
            return cv.create_image(P(x), P(y), image=self.img[name], anchor="nw", tags=tags)

        def txt(x, y, text, size, color, anchor="w", tags=(), **kw):
            return cv.create_text(P(x), P(y), text=text, font=self._f(size), fill=color, anchor=anchor, tags=tags, **kw)

        # 两边空白处的小装饰
        img("spark", 2, 182, "m1")
        img("gem", 383, 300, "m1")
        img("ping", 2, self.y_log + 12, "m1", "m2", "log")

        # 吉祥物、标题、气泡
        self.mascot = img("mascot", 18, 14)
        img("title", 164, 22)
        txt(380, 37, f"v{VERSION}", 12, UI["muted"], "e")
        img("bubble", 166, 58)
        self.say = img(UI_SAY["launch"], 180, 75)
        self.say_txt = txt(180, 87, "", 13, UI["ink"], width=P(188), state="hidden")

        # 状态一行，和账号有问题时才出现的一行红字（详细说明在下面的值班记录里）
        self.dot = img("ward", 20, 146)
        self.state_txt = txt(42, 154, "已连上机器人", 13, UI["muted"])
        self.count_txt = txt(380, 154, "", 13, UI["muted"], "e")
        self.issue_txt = txt(20, 175, "", 12, UI["bad"], state="hidden")
        self.token_txt = txt(380, 175, "换令牌", 13, UI["hi"], "e", state="hidden")      # 红字右边：点了粘贴自己的令牌

        # 设置框：每行左边是名字，右边是开关
        self.card = img(f"card{self.rows}", 20, UI_CARD_Y, "m1")
        r = UI_CARD_Y + 6
        line_w = max(1, int(round(1.5 * self.s)))
        txt(38, r + 19, "简中汉化（文字 + 语音）", 16, UI["ink"], tags=("m1",))
        self.hint_txt = txt(38, r + 41, "", 12, UI["muted"], tags=("m1",))
        self._add_switch("zh", r + 29, self.keeper.enabled)
        cv.create_line(P(38), P(r + UI_ROW1), P(362), P(r + UI_ROW1), fill=UI["line"], width=line_w, tags=("m1",))
        txt(38, r + UI_ROW1 + 26, "自动接受对局", 16, UI["ink"], tags=("m1",))
        self._add_switch("acc", r + UI_ROW1 + 26, bool(self.accepter and self.accepter.enabled))
        self.more_txt = self.chev = None
        self.opt_items = {}
        if self.aram is not None:
            y3 = r + UI_ROW1 + UI_ROW
            cv.create_line(P(38), P(y3), P(362), P(y3), fill=UI["line"], width=line_w, tags=("m1",))
            txt(38, y3 + 26, "海克斯助手", 16, UI["ink"], tags=("m1",))
            # 细项：点一下在下面展开几个小勾选框，再点收起；窗口跟着变高 / 变矮
            self.more_txt = txt(284, y3 + 26, "细项", 13, UI["muted"], "e", tags=("m1",))
            self.chev = img("chev_r", 288, y3 + 20, "m1")
            self._add_switch("hx", y3 + 26, self.aram.enabled)
            for i, (key, label) in enumerate(ARAM_OPTIONS):
                oy = y3 + UI_ROW + UI_OPT * i
                box = img("cb_off", 40, oy + 9, "m1", "opts")
                lbl = txt(72, oy + 20, label, 14, UI["ink"], tags=("m1", "opts"))
                self.opt_items[key] = (box, lbl)
            cv.itemconfigure("opts", state="hidden")
            self._refresh_aram_sub()

        # 启动按钮：一个大键帽，上面冒出 Q W E R 和 D F。鼠标移上去变亮一点；按下去陷进去；点完 8 秒内显示「启动中…」
        img("keys", 20, self.y_btn, "m1", "m2")
        self.btn_img = img("btn", 20, self.y_btn + 20, "m1", "m2")
        self.btn_txt = img("t_launch", 88, self.y_btn + 32, "m1", "m2")

        # 值班记录：框是图片，里面的字是一个没有边的文本框（滚轮能往回翻）
        # 文本框的高度正好是 4 行（行距按字体实际量出来的算），这样不会有哪一行只露出半截
        img("logbox", 20, self.y_log, "m1", "m2", "log")
        from tkinter import font as tkfont
        log_font = tkfont.Font(font=self._f(12))
        gap = P(3)
        while gap > 0 and (log_font.metrics("linespace") + gap) * 4 > P(84):
            gap -= 1
        self.log = tk.Text(cv, bg="#FFFFFF", fg=UI["muted"], font=self._f(12), relief="flat", borderwidth=0, highlightthickness=0,
                           wrap="char", cursor="arrow", state="disabled", selectbackground=UI["line"], selectforeground=UI["ink"],
                           spacing1=gap, spacing2=gap, padx=0, pady=0)
        cv.create_window(P(34), P(self.y_log + 48), window=self.log, anchor="nw", width=P(331),
                         height=(log_font.metrics("linespace") + gap) * 4, tags=("m1", "m2", "log"))
        self.log.tag_configure("ln", lmargin2=log_font.measure("00:00  "))

        # 最下面一行小字：左边「彩蛋功能」（点了以后的回话由气泡说）和「微信交流群」，右边「换皮肤」和「完整日志」
        self.egg_txt = txt(22, self.y_foot + 16, "彩蛋功能", 13, UI["muted"], tags=("m1", "m2", "m3"))
        self.group_txt = txt(92, self.y_foot + 16, "微信交流群", 13, UI["muted"], tags=("m1", "m2", "m3"))
        self.logbtn_txt = None
        if console_is_ours():
            self.logbtn_txt = txt(378, self.y_foot + 16, "完整日志", 13, UI["muted"], "e", tags=("m1", "m2", "m3"))
        self.skin_x = 310 if self.logbtn_txt is not None else 378          # 「换皮肤」右边缘在哪
        self.skin_txt = txt(self.skin_x, self.y_foot + 16, "换皮肤", 13, UI["muted"], "e", tags=("m1", "m2", "m3"))

        cv.bind("<Motion>", lambda e: self._set_hover(self._hit(e)))
        cv.bind("<Leave>", lambda e: self._set_hover(None))
        cv.bind("<ButtonPress-1>", self._on_press)
        cv.bind("<ButtonRelease-1>", self._on_release)
        cv.bind("<MouseWheel>", lambda e: self.log.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self._refresh_zh()
        self._show_status()

    def _add_switch(self, name, cy, on):
        """一个开关：椭圆轨道 + 白色圆钮。cy 是这一行的中线"""
        x, y = 310, cy - 15
        track = self.cv.create_image(self._p(x), self._p(y), image=self.img["sw_on" if on else "sw_off"], anchor="nw", tags=("m1",))
        knob = self.cv.create_image(0, 0, image=self.img["knob"], anchor="nw", tags=("m1",))
        self.sw[name] = {"track": track, "knob": knob, "on": bool(on), "pos": 28.0 if on else 0.0, "job": None, "hold": 0.0}
        self._place_knob(self.sw[name])

    def _place_knob(self, sw):
        tx, ty = self.cv.coords(sw["track"])
        self.cv.coords(sw["knob"], tx + int(round((5.5 + sw["pos"]) * self.s)), ty + int(round(5.5 * self.s)))

    def _set_switch(self, name, on, clicked=False):
        """拨开关。过程：底色马上换；圆钮用 350 毫秒滑到另一头，快到时冲过头一点再弹回来。
        clicked=True 是玩家自己点的：之后 1.5 秒内不跟后台的状态对表（真正改设置在后台线程里，慢一两百毫秒）"""
        sw = self.sw.get(name)
        if sw is None:
            return
        now = time.time()
        if clicked:
            sw["hold"] = now + 1.5
        elif now < sw["hold"]:
            return
        if sw["on"] == bool(on):
            return
        sw["on"] = bool(on)
        self.cv.itemconfigure(sw["track"], image=self.img["sw_on" if on else "sw_off"])
        sw["from"], sw["to"], sw["t0"] = sw["pos"], (28.0 if on else 0.0), now
        if not self._animated():
            sw["pos"] = sw["to"]
            self._place_knob(sw)
        elif sw["job"] is None:
            self._step_switch(name)

    def _step_switch(self, name):
        sw = self.sw[name]
        t = min(1.0, (time.time() - sw["t0"]) / 0.35)
        back = 1.3
        ease = 1 + (back + 1) * (t - 1) ** 3 + back * (t - 1) ** 2
        sw["pos"] = sw["from"] + (sw["to"] - sw["from"]) * ease
        self._place_knob(sw)
        sw["job"] = self._after(16, lambda: self._step_switch(name)) if t < 1 else None

    # --- 鼠标 ---
    def _regions(self):
        """现在哪些地方点得动：[(名字, 左, 上, 右, 下)]，排在前面的优先"""
        o1 = self.d["m1"]
        o2 = o1 + self.d["m2"]
        o3 = o2 + self.d["m3"]
        r = UI_CARD_Y + 6 + o1
        out = [("zh", 24, r, 376, r + UI_ROW1), ("acc", 24, r + UI_ROW1, 376, r + UI_ROW1 + UI_ROW)]
        if self.aram is not None:
            y3 = r + UI_ROW1 + UI_ROW
            out += [("more", 244, y3 + 4, 304, y3 + UI_ROW - 4), ("hx", 24, y3, 376, y3 + UI_ROW)]
            if self.aram_open:
                out += [("opt:" + key, 30, y3 + UI_ROW + UI_OPT * i, 370, y3 + UI_ROW + UI_OPT * (i + 1))
                        for i, (key, _) in enumerate(ARAM_OPTIONS)]
        if self.issue_shown:
            out.insert(0, ("token", 330, 165, 390, 187))
        out.append(("btn", 20, self.y_btn + o2 + 20, 380, self.y_btn + o2 + UI_BTN_H))
        yf = self.y_foot + o3
        out.append(("egg", 14, yf + 2, 84, yf + 30))
        out.append(("group", 84, yf + 2, 166, yf + 30))
        out.append(("skin", self.skin_x - 48, yf + 2, self.skin_x + 6, yf + 30))
        if self.logbtn_txt is not None:
            out.append(("logbtn", 316, yf + 2, 386, yf + 30))
        return out

    def _hit(self, e):
        x, y = e.x / self.s, e.y / self.s
        for name, x1, y1, x2, y2 in self._regions():
            if x1 <= x < x2 and y1 <= y < y2:
                return name
        return None

    def _btn_dead(self) -> bool:
        return self.btn_mode == "ingame" or time.time() < self.launch_until

    def _set_hover(self, name):
        """鼠标移到能点的地方：指针变成手；小字（细项 / 彩蛋功能 / 微信交流群 / 换皮肤 / 完整日志）从灰变深，启动按钮亮一点"""
        self.hover = name
        cv = self.cv
        cv.config(cursor="hand2" if name and not (name == "btn" and self._btn_dead()) else "")
        if self.more_txt is not None:
            on = name == "more"
            cv.itemconfigure(self.more_txt, fill=UI["ink"] if on else UI["muted"])
            cv.itemconfigure(self.chev, image=self.img[("chev_d" if self.aram_open else "chev_r") + ("_h" if on else "")])
        cv.itemconfigure(self.token_txt, fill=UI["ink"] if name == "token" else UI["hi"])
        cv.itemconfigure(self.egg_txt, fill=UI["ink"] if name == "egg" else UI["muted"])
        cv.itemconfigure(self.group_txt, fill=UI["ink"] if name == "group" else UI["muted"])
        cv.itemconfigure(self.skin_txt, fill=UI["ink"] if name == "skin" else UI["muted"])
        if self.logbtn_txt is not None:
            cv.itemconfigure(self.logbtn_txt, fill=UI["ink"] if name == "logbtn" else UI["muted"])
        self._btn_look()

    def _btn_look(self):
        """启动按钮现在该是哪个样子：对局中压灰；启动中陷下去不弹回；按住陷下去；鼠标在上面亮一点；平时粉色"""
        busy = time.time() < self.launch_until
        if busy:
            look, dy = "btn_down", 4
        elif self.btn_mode == "ingame":
            look, dy = "btn_off", 4
        elif self.pressed == "btn" and self.hover == "btn":
            look, dy = "btn_down", 4
        elif self.hover == "btn":
            look, dy = "btn_hover", 0
        else:
            look, dy = "btn", 0
        cv = self.cv
        cv.itemconfigure(self.btn_img, image=self.img[look])
        cv.itemconfigure(self.btn_txt, image=self.img[UI_BTN_TEXT["busy" if busy else (self.btn_mode or "launch")]])
        cv.coords(self.btn_txt, self._p(88), self._p(self.y_btn + 32 + dy) + self.shift["m1"] + self.shift["m2"])

    def _on_press(self, e):
        self.pressed = self._hit(e)
        self._btn_look()

    def _on_release(self, e):
        name, self.pressed = self.pressed, None
        hit = self._hit(e)
        self._set_hover(hit)
        if not name or name != hit:
            return
        if name == "btn":
            if time.time() >= self.launch_until:
                if self.btn_mode == "show":
                    self.show_client()
                elif self.btn_mode == "ingame":
                    self._say("正在对局中，打完再切回大厅", 4)
                else:
                    self.start_game()
        elif name.startswith("opt:"):
            self.toggle_aram_option(name[4:])
        else:
            {"zh": self.toggle_zh, "acc": self.toggle_accept, "hx": self.toggle_aram, "more": self.toggle_aram_menu,
             "egg": self.open_egg, "group": self.open_group, "token": self.open_token, "skin": self.switch_skin, "logbtn": self.toggle_console}[name]()

    # --- 吉祥物和气泡 ---
    def _egg_say(self, msg, seconds, bad=False):
        self.hint_override = (msg, time.time() + seconds)      # 彩蛋功能的回话：这套皮肤里由气泡说

    def _refresh_egg(self):
        self._refresh_say()

    def _notice(self, msg, seconds):
        self._say(msg, seconds)

    def _look(self):
        """「微信交流群」「换令牌」面板在这套皮肤里的颜色和大小：奶油底、棕色字，图外面一圈棕色的边"""
        return {"bg": UI["bg"], "title": UI["ink"], "text": UI["ink"], "muted": UI["muted"], "hover": UI["ink"], "bad": UI["bad"],
                "box": "#FFFFFF", "edge": UI["ink"], "edge_w": max(1, int(round(2 * self.s))), "u": self.s,
                "btn": UI["ink"], "btn_fg": UI["bg"], "btn_hover": _mix(UI["ink"], UI["muted"], 0.4), "focus": UI["hi"],
                "btn_off": UI["line"], "btn_off_fg": UI["muted"]}

    def _say(self, msg, seconds):
        """让吉祥物的气泡说一句临时的话；到点后换回平时那句"""
        self.hint_override = (msg, time.time() + seconds)
        self._refresh_say()

    def _refresh_say(self):
        msg, until = self.hint_override
        busy = time.time() < self.launch_until
        want = ("msg", msg) if msg and time.time() < until else ("pic", UI_SAY["busy" if busy else (self.btn_mode or "launch")])
        if want == self.say_now:
            return
        self.say_now = want
        cv = self.cv
        if want[0] == "msg":
            cv.itemconfigure(self.say, state="hidden")
            cv.itemconfigure(self.say_txt, text=self._clip(want[1], 13, 186, lines=2), state="normal")
        else:
            cv.itemconfigure(self.say_txt, state="hidden")
            cv.itemconfigure(self.say, image=self.img[want[1]], state="normal")

    def _hop(self, i=0):
        """点了启动：吉祥物原地跳一下（先高后低两下，一共约 300 毫秒）"""
        steps = (-4, -7, -9, -7, -4, 0, -2, -3, -2, 0)
        self.cv.coords(self.mascot, self._p(18), self._p(14 + steps[i]))
        if i + 1 < len(steps):
            self._after(30, lambda: self._hop(i + 1))

    # --- 整块上下挪 ---
    def _slide(self):
        """把三组挪到 self.d 说的位置，窗口高度跟着变。过程：约 120 毫秒、分 4 步，先快后慢；关了系统动画就一步到位。
        挪完以后按当前状态收拾：细项收起时才把框换回矮的、把细项藏起来（这样收起的过程中下面的按钮是盖着它们上来的）"""
        self.slide_id += 1
        sid = self.slide_id
        P = self._p
        start, goal = dict(self.shift), {k: P(v) for k, v in self.d.items()}
        h0, h1 = self.cur_h, P(self.base_h) + sum(goal.values())
        frames = (0.45, 0.75, 0.92, 1.0) if self._animated() else (1.0,)

        def step(i):
            if sid != self.slide_id:
                return
            f = frames[i]
            for tag in ("m1", "m2", "m3"):
                want = int(round(start[tag] + (goal[tag] - start[tag]) * f))
                if want != self.shift[tag]:
                    self.cv.move(tag, 0, want - self.shift[tag])
                    self.shift[tag] = want
            self.cur_h = int(round(h0 + (h1 - h0) * f))
            self.cv.config(height=self.cur_h)
            self.root.geometry(f"{P(UI_W)}x{self.cur_h}")
            if i + 1 < len(frames):
                self._after(30, lambda: step(i + 1))
            else:
                self._settle()
        step(0)

    def _settle(self):
        if self.aram is not None and not self.aram_open:
            self.cv.itemconfigure(self.card, image=self.img["card3"])
            self.cv.itemconfigure("opts", state="hidden")
            self.cv.itemconfigure("log", state="normal")

    # --- 交互 ---
    def start_game(self):
        self.launch_until = time.time() + 8
        self._btn_look()
        self._set_hover(self.hover)
        self._refresh_say()
        if self._animated():
            self._hop()

        def work():
            try:
                self.keeper.ensure()
                msg = launch_lol()
            except Exception as e:
                msg = f"启动失败：{e}"
                logger.warning(msg)
            self.hint_override = (msg, time.time() + 6)
        threading.Thread(target=work, daemon=True).start()

    def toggle_accept(self):
        on = not self.accepter.enabled
        self._set_switch("acc", on, clicked=True)
        threading.Thread(target=self.accepter.set_enabled, args=(on,), daemon=True).start()

    def _refresh_aram_sub(self):
        """细项的勾和颜色：总开关关着时细项都变灰（勾还留着，表示重新打开后会恢复成这样）"""
        master = self.aram.enabled
        for key, (box, lbl) in self.opt_items.items():
            on = self.aram.option(key)
            self.cv.itemconfigure(box, image=self.img[("cb_on" if on else "cb_off") + ("" if master else "_dim")])
            self.cv.itemconfigure(lbl, fill=UI["ink"] if master else UI["dim"])

    def toggle_aram_option(self, key):
        if not self.aram.enabled:
            self._say("先把上面的「海克斯助手」打开", 3)
            return
        on = not self.aram.option(key)
        self.aram.config[key] = on                    # 先改内存里的，勾马上变；写文件放后台
        self._refresh_aram_sub()
        threading.Thread(target=self.aram.set_option, args=(key, on), daemon=True).start()

    def toggle_aram_menu(self):
        """展开 / 收起细项。展开：框马上换成高的、细项马上出现，下面的按钮和值班记录往下让开，窗口同时变高。
        屏幕放不下变高以后的窗口时，展开期间先把值班记录收起来。收起是反过来：下面的先上来，到位以后框才换回矮的"""
        self.aram_open = opening = not self.aram_open
        grow = UI_OPT * len(ARAM_OPTIONS) + 6
        hide_log = opening and self._p(self.base_h + self.d["m1"] + grow) > self.avail
        if opening:
            self.cv.itemconfigure(self.card, image=self.img["card3x"])
            self.cv.itemconfigure("opts", state="normal")
            if hide_log:
                self.cv.itemconfigure("log", state="hidden")
        self.d["m2"] = grow if opening else 0
        self.d["m3"] = -UI_LOG_H if hide_log else 0
        self._set_hover(self.hover)
        self._slide()

    def toggle_aram(self):
        on = not self.aram.enabled
        self._set_switch("hx", on, clicked=True)
        self.aram.config["aram_helper"] = on          # 细项的灰 / 亮马上跟着变
        self._refresh_aram_sub()
        self._say(f"游戏要用无边框模式；没自动出来可以按 {self.aram.hotkey_name}" if on else "海克斯助手已关闭", 5)
        threading.Thread(target=self.aram.set_enabled, args=(on,), daemon=True).start()

    def toggle_zh(self):
        """开关马上变，改文件和查客户端进程放后台（查进程要一两百毫秒，别让窗口卡一下）"""
        on = not self.keeper.enabled
        self._set_switch("zh", on, clicked=True)
        self._say("正在改成简体中文…" if on else "正在恢复原来的语言…", 1)
        threading.Thread(target=self.keeper.set_enabled, args=(on,), daemon=True).start()

    def _refresh_zh(self):
        self._set_switch("zh", self.keeper.enabled)
        self.cv.itemconfigure(self.hint_txt, text=self._clip(self.keeper.status(), 12, 264),
                              fill=UI["bad"] if self.keeper.last_error else UI["muted"])

    # --- 定时刷新 ---
    def _add_logs(self, lines):
        if not lines:
            return
        self.log.config(state="normal")
        for ln in lines:                              # 换行加在前面：最后一行后面不留空行，4 行都用来显示字
            self.log.insert("end", ("\n" if self.log.index("end-1c") != "1.0" else "") + ln, "ln")
        over = int(self.log.index("end-1c").split(".")[0]) - LOG_LINES
        if over > 0:
            self.log.delete("1.0", f"{over + 1}.0")
        self.log.see("end")
        self.log.config(state="disabled")

    def _tick_logs(self):
        lines = []
        try:
            while True:
                lines.append(self.log_q.get_nowait())
        except Exception:
            pass
        self._add_logs(lines)
        if UI_STATE.get("wake", 0.0) != self.wake_seen:
            self.wake_seen = UI_STATE.get("wake", 0.0)
            try:
                self._wake()
            except Exception as e:
                logger.debug(f"把窗口拿到前面时出错: {e}")
        self._refresh_say()                           # 后台线程留下的话（启动结果、切大厅结果）在这里露面
        self._after(200, self._tick_logs)

    # --- 又打开了一次插件：窗口回到最前面，状态那一行说一声「已经开着了」 ---
    # 过程：窗口还原、回到最前面（游戏在最前面时不抢，只让任务栏图标闪）→ 状态那行的字马上换成醒目的「已经开着了，不用再开一个」，
    # 前面的小眼同时亮两下（每下 450 毫秒，变成金色再变回去）→ 一共停 3.2 秒 → 字用 0.8 秒从醒目的颜色暗回平时的灰棕色，
    # 小眼回到平时的颜色，然后换回平时那句状态。全程只变颜色，版面不动。系统里关了动画的电脑上不闪不渐变，到点直接换回
    WAKE_HOLD, WAKE_FADE, WAKE_PULSE = 3.2, 0.8, 0.45

    def _set_dot(self, name):
        if name != self.dot_now:
            self.dot_now = name
            self.cv.itemconfigure(self.dot, image=self.img[name])

    def _wake(self):
        import ctypes
        u = ctypes.windll.user32
        game = find_game_window()
        hwnd = u.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        if game and game == int(u.GetForegroundWindow() or 0):
            u.FlashWindow(hwnd, True)                 # 正在游戏里：不抢，任务栏图标闪一下
        else:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)    # 先顶到最上面再放开：只调 lift 的话常常被别的窗口压着
            self.root.after(400, lambda: self.root.attributes("-topmost", False))
            u.SetForegroundWindow(hwnd)
            self.root.focus_force()
        restart = not self.wake_at
        self.wake_at = time.time()
        self.wake_animated = self._animated()
        self.cv.itemconfigure(self.state_txt, text="已经开着了，不用再开一个", fill=UI["hi"])
        self._set_dot("ward_hi")
        if restart:
            self._wake_step()

    def _wake_step(self):
        t = time.time() - self.wake_at
        if not self.wake_at or t >= self.WAKE_HOLD + self.WAKE_FADE:
            self.wake_at = 0.0
            self._show_status()
            return
        rest = "ward_bad" if self._issue() else "ward"
        if not self.wake_animated:
            self._set_dot("ward_hi")
        elif t < self.WAKE_PULSE * 2:                 # 小眼亮两下：每下前一半是金色，后一半回到平时的颜色
            self._set_dot("ward_hi" if (t % self.WAKE_PULSE) / self.WAKE_PULSE < 0.55 else rest)
        elif t < self.WAKE_HOLD:
            self._set_dot("ward_hi")
        else:                                         # 收尾：字暗回灰棕色，小眼回到平时的颜色
            p = 1 - (1 - (t - self.WAKE_HOLD) / self.WAKE_FADE) ** 3
            self.cv.itemconfigure(self.state_txt, fill=_mix(UI["hi"], UI["muted"], p))
            self._set_dot(rest if p > 0.5 else "ward_hi")
        self._after(30, self._wake_step)

    def _show_status(self):
        """状态那一行平时的样子：连没连上客户端、当前登录的号"""
        c = self.companion
        bot = "机器人暂时连不上" if getattr(c, "bot_pending", False) else "已连上机器人"
        if c.lcu is not None:
            name = c.summoner.get("gameName") or c.summoner.get("displayName") or ""
            text = f"{bot} · 客户端 {name}".rstrip()
        else:
            text = f"{bot} · 等待客户端"
        self.cv.itemconfigure(self.state_txt, text=self._clip(text, 13, 240), fill=UI["muted"])
        self._set_dot("ward_bad" if self._issue() or getattr(c, "bot_pending", False) else "ward")

    def _tick_state(self):
        if not self.worker.is_alive():          # 主循环退出（比如自动更新换了新版本）：窗口跟着关
            self.root.destroy()
            return
        c = self.companion
        cv = self.cv
        issue = self._issue()
        if not self.wake_at:                    # 正显示着「已经开着了」的那几秒先不动这一行
            self._show_status()
        if issue:
            cv.itemconfigure(self.issue_txt, text=self._clip(f"⚠ {issue}（见值班记录）", 12, 306), state="normal")
            cv.itemconfigure(self.token_txt, state="normal")
        if bool(issue) != self.issue_shown:     # 红字出现 / 消失：设置框和它下面的整体让出（收回）一行的位置
            self.issue_shown = bool(issue)
            if not issue:
                cv.itemconfigure(self.issue_txt, state="hidden")
                cv.itemconfigure(self.token_txt, state="hidden")
            self.d["m1"] = 20 if issue else 0
            self._slide()
        day, n = UI_STATE["uploads"]
        cv.itemconfigure(self.count_txt, text=f"今天播报 {n if day == time.strftime('%Y-%m-%d') else 0} 局")
        if self.logbtn_txt is not None:
            cv.itemconfigure(self.logbtn_txt, text="收起日志" if not UI_STATE["console_hidden"] else "完整日志")
        if self.launch_until and time.time() >= self.launch_until:
            self.launch_until = 0.0
            self.btn_mode = ""                  # 下面按当前状态重新设置按钮
        if not self.launch_until:
            if c.lcu is None:
                mode = "launch"
            elif c.last_phase in IN_GAME_PHASES:
                mode = "ingame"
            else:
                mode = "show"
            if mode != self.btn_mode:
                self.btn_mode = mode
                self._set_hover(self.hover)     # 按钮的样子和鼠标指针一起按新状态换
        self._set_switch("acc", bool(self.accepter and self.accepter.enabled))
        if self.aram is not None:
            self._set_switch("hx", self.aram.enabled)
        self._refresh_zh()
        self._refresh_say()
        self._after(1000, self._tick_state)




# 经典皮肤：v1.14.0 及以前的主窗口，原样留着——深蓝底、金色字、勾选框，提醒的话写在「简中汉化」下面那一行。
# 和那时候比只多了右上角的「换皮肤」和「彩蛋功能」右边的「微信交流群」，窗口一打开的大小改成和警帽猫一样（多出来的高度给日志），照旧能拉大
CLASSIC_MIN_H = 495             # 这套皮肤的窗口最矮这么高（96 DPI 下的像素）：再矮日志就只剩一两行


class ClassicWindow(_MainWindow):
    SKIN = "classic"

    def _setup(self):
        root = self.root
        root.configure(bg=HEX["bg"])
        root.resizable(True, True)
        self._pick_scale()
        min_w, min_h = int(380 * self.px), int(CLASSIC_MIN_H * self.px)
        width = max(min_w, int(round(UI_W * self.s)))
        self.win_h = max(min_h, int(round(self.base_h * self.s)))
        root.minsize(min_w, min_h)
        root.geometry(f"{width}x{self.win_h}")
        self._build()
        self._dark_title_bar()

    def _dark_title_bar(self):
        """Windows 10/11 的标题栏改成深色，和窗口一个颜色系"""
        try:
            import ctypes
            self.root.update()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            auto = ctypes.c_int(-1)         # 从警帽猫换过来的：先把它染的奶油色标题栏还给系统
            for attr in (35, 36):
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(auto), ctypes.sizeof(auto))
            on = ctypes.c_int(1)
            for attr in (20, 19):           # DWMWA_USE_IMMERSIVE_DARK_MODE（新 / 旧版本号）
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), ctypes.sizeof(on)) == 0:
                    break
        except Exception:
            pass

    def _p(self, n):
        return int(n * self.px)

    def _build(self):
        tk = self.tk
        root, pad = self.root, self._p(18)
        body = tk.Frame(root, bg=HEX["bg"])
        body.pack(fill="both", expand=True, padx=pad, pady=(self._p(14), pad))
        self.content = body

        head = tk.Frame(body, bg=HEX["bg"])
        head.pack(fill="x")
        tk.Label(head, text="托子的小警察", bg=HEX["bg"], fg=HEX["gold"], font=(UI_FONT, 13, "bold")).pack(side="left")
        tk.Label(head, text=f"v{VERSION}", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9)).pack(side="left", padx=(6, 0), pady=(4, 0))
        self.log_btn = None
        if console_is_ours():
            self.log_btn = tk.Label(head, text="完整日志", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9), cursor="hand2")
            self.log_btn.pack(side="right", pady=(4, 0))
            self.log_btn.bind("<Button-1>", lambda e: self.toggle_console())
            self.log_btn.bind("<Enter>", lambda e: self.log_btn.config(fg=HEX["gold"]))
            self.log_btn.bind("<Leave>", lambda e: self.log_btn.config(fg=HEX["muted"]))
        self.skin_btn = tk.Label(head, text="换皮肤", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9), cursor="hand2")
        self.skin_btn.pack(side="right", padx=(0, self._p(12) if self.log_btn is not None else 0), pady=(4, 0))
        self.skin_btn.bind("<Button-1>", lambda e: self.switch_skin())
        self.skin_btn.bind("<Enter>", lambda e: self.skin_btn.config(fg=HEX["gold"]))
        self.skin_btn.bind("<Leave>", lambda e: self.skin_btn.config(fg=HEX["muted"]))

        st = tk.Frame(body, bg=HEX["bg"])
        st.pack(fill="x", pady=(self._p(10), 0))
        self.dot = tk.Label(st, text="●", bg=HEX["bg"], fg=HEX["ok"], font=(UI_FONT, 9))
        self.dot.pack(side="left")
        self.state_lbl = tk.Label(st, text="已连上机器人", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9))
        self.state_lbl.pack(side="left", padx=(4, 0))
        self.count_lbl = tk.Label(st, text="", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9))
        self.count_lbl.pack(side="right")
        # 当前登录的号有问题（没绑定 / 令牌是别人的）时才出现的一行红字，详细说明在下面的日志里
        self.issue_row = tk.Frame(body, bg=HEX["bg"])
        self.issue_lbl = tk.Label(self.issue_row, text="", bg=HEX["bg"], fg=HEX["bad"], font=(UI_FONT, 9), anchor="w")
        self.issue_lbl.pack(side="left")
        self.token_btn = tk.Label(self.issue_row, text="换令牌", bg=HEX["bg"], fg=HEX["gold"], font=(UI_FONT, 9), cursor="hand2")
        self.token_btn.pack(side="right")
        self.token_btn.bind("<Button-1>", lambda e: self.open_token())
        self.token_btn.bind("<Enter>", lambda e: self.token_btn.config(fg=HEX["gold_hi"]))
        self.token_btn.bind("<Leave>", lambda e: self.token_btn.config(fg=HEX["gold"]))
        self.issue_after = st
        self.issue_shown = False

        zh = tk.Frame(body, bg=HEX["bg"], cursor="hand2")
        zh.pack(fill="x", pady=(self._p(16), 0))
        self.box = tk.Label(zh, text="", width=2, bg=HEX["bg"], fg=HEX["gold"], font=(UI_FONT, 9, "bold"),
                            highlightthickness=1, highlightbackground=HEX["gold"], highlightcolor=HEX["gold"])
        self.box.pack(side="left")
        self.zh_lbl = tk.Label(zh, text="简中汉化（文字 + 语音）", bg=HEX["bg"], fg=HEX["text"], font=(UI_FONT, 11))
        self.zh_lbl.pack(side="left", padx=(self._p(8), 0))
        for w in (zh, self.box, self.zh_lbl):
            w.bind("<Button-1>", lambda e: self.toggle_zh())
        self.hint = tk.Label(body, text="", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9), anchor="w", justify="left")
        self.hint.pack(fill="x", pady=(self._p(4), 0))

        # 自动接受对局：和简中汉化同样的勾选框
        if self.accepter is not None:
            acc = tk.Frame(body, bg=HEX["bg"], cursor="hand2")
            acc.pack(fill="x", pady=(self._p(10), 0))
            self.acc_box = tk.Label(acc, text="✓" if self.accepter.enabled else "", width=2, bg=HEX["bg"], fg=HEX["gold"],
                                    font=(UI_FONT, 9, "bold"), highlightthickness=1,
                                    highlightbackground=HEX["gold"], highlightcolor=HEX["gold"])
            self.acc_box.pack(side="left")
            acc_lbl = tk.Label(acc, text="自动接受对局", bg=HEX["bg"], fg=HEX["text"], font=(UI_FONT, 11))
            acc_lbl.pack(side="left", padx=(self._p(8), 0))
            for w in (acc, self.acc_box, acc_lbl):
                w.bind("<Button-1>", lambda e: self.toggle_accept())

        # 海克斯助手：同样的勾选框
        if self.aram is not None:
            hx = tk.Frame(body, bg=HEX["bg"], cursor="hand2")
            hx.pack(fill="x", pady=(self._p(10), 0))
            self.aram_box = tk.Label(hx, text="✓" if self.aram.enabled else "", width=2, bg=HEX["bg"], fg=HEX["gold"],
                                     font=(UI_FONT, 9, "bold"), highlightthickness=1,
                                     highlightbackground=HEX["gold"], highlightcolor=HEX["gold"])
            self.aram_box.pack(side="left")
            hx_lbl = tk.Label(hx, text="海克斯助手", bg=HEX["bg"], fg=HEX["text"], font=(UI_FONT, 11))
            hx_lbl.pack(side="left", padx=(self._p(8), 0))
            for w in (self.aram_box, hx_lbl):
                w.bind("<Button-1>", lambda e: self.toggle_aram())
            # 细项：点一下在下面展开几个小勾选框（缩进一格），再点收起；窗口跟着变高 / 变矮
            self.aram_more = tk.Label(hx, text="细项 ▸", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9), cursor="hand2")
            self.aram_more.pack(side="right")
            self.aram_more.bind("<Button-1>", lambda e: self.toggle_aram_menu())
            self.aram_more.bind("<Enter>", lambda e: self.aram_more.config(fg=HEX["gold"]))
            self.aram_more.bind("<Leave>", lambda e: self.aram_more.config(fg=HEX["muted"]))
            self.aram_row = hx
            self.aram_open = False
            self.aram_sub = tk.Frame(body, bg=HEX["bg"])
            self.aram_sub_rows = {}
            for key, label in ARAM_OPTIONS:
                row = tk.Frame(self.aram_sub, bg=HEX["bg"], cursor="hand2")
                row.pack(fill="x", pady=(self._p(7), 0), padx=(self._p(30), 0))
                box = tk.Label(row, text="", width=2, bg=HEX["bg"], fg=HEX["gold"], font=(UI_FONT, 7, "bold"),
                               highlightthickness=1, highlightbackground=HEX["line"], highlightcolor=HEX["line"])
                box.pack(side="left")
                lbl = tk.Label(row, text=label, bg=HEX["bg"], fg=HEX["text"], font=(UI_FONT, 10))
                lbl.pack(side="left", padx=(self._p(8), 0))
                for w in (row, box, lbl):
                    w.bind("<Button-1>", lambda e, k=key: self.toggle_aram_option(k))
                self.aram_sub_rows[key] = (box, lbl)
            self._refresh_aram_sub()

        # 彩蛋功能：单独一行小字，和「细项」「完整日志」同一种小字（平时灰、鼠标移上去变金）。点了在另一个窗口里开头像墙
        egg = tk.Frame(body, bg=HEX["bg"])
        egg.pack(fill="x", pady=(self._p(12), 0))
        self.egg_lbl = tk.Label(egg, text="彩蛋功能", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9), cursor="hand2")
        self.egg_lbl.pack(side="left")
        self.group_lbl = tk.Label(egg, text="微信交流群", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9), cursor="hand2")
        self.group_lbl.pack(side="left", padx=(self._p(14), 0))
        self.group_lbl.bind("<Button-1>", lambda e: self.open_group())
        self.group_lbl.bind("<Enter>", lambda e: self.group_lbl.config(fg=HEX["gold"]))
        self.group_lbl.bind("<Leave>", lambda e: self.group_lbl.config(fg=HEX["muted"]))
        # 点了以后的回话就写在这一行右边（正在打开 / 开了 / 为什么打不开），几秒后自己消失
        self.egg_msg = tk.Label(egg, text="", bg=HEX["bg"], fg=HEX["muted"], font=(UI_FONT, 9), anchor="w")
        self.egg_msg.pack(side="left", padx=(self._p(10), 0))
        self.egg_note = ("", 0.0, False)        # (说什么, 说到什么时候, 是不是出错)
        self.egg_lbl.bind("<Button-1>", lambda e: self.open_egg())
        self.egg_lbl.bind("<Enter>", lambda e: self.egg_lbl.config(fg=HEX["gold"]))
        self.egg_lbl.bind("<Leave>", lambda e: self.egg_lbl.config(fg=HEX["muted"]))

        # 大按钮：金色描边。鼠标移上去描边变亮、底色提一点；按下去底色压暗；点完 8 秒内显示「启动中…」
        self.btn_frame = tk.Frame(body, bg=HEX["gold"], cursor="hand2")
        self.btn_frame.pack(fill="x", pady=(self._p(16), 0))
        self.btn = tk.Label(self.btn_frame, text="英雄联盟，启动！", bg=HEX["btn"], fg=HEX["gold_hi"],
                            font=(UI_FONT, 15, "bold"), pady=self._p(12), cursor="hand2")
        self.btn.pack(fill="both", padx=2, pady=2)
        for w in (self.btn_frame, self.btn):
            w.bind("<Enter>", lambda e: self._btn_look("hover"))
            w.bind("<Leave>", lambda e: self._btn_look("normal"))
            w.bind("<ButtonPress-1>", lambda e: self._btn_look("down"))
            w.bind("<ButtonRelease-1>", self._btn_release)

        tk.Frame(body, bg=HEX["line"], height=1).pack(fill="x", pady=(self._p(16), self._p(8)))
        self.log = tk.Text(body, bg=HEX["bg"], fg=HEX["log"], font=(UI_FONT, 9), relief="flat", borderwidth=0,
                           highlightthickness=0, wrap="char", height=8, cursor="arrow", state="disabled",
                           selectbackground=HEX["line"], spacing1=self._p(2))
        self.log.pack(fill="both", expand=True)
        try:
            from tkinter import font as tkfont
            indent = tkfont.Font(font=(UI_FONT, 9)).measure("00:00  ")
        except Exception:
            indent = 0
        self.log.tag_configure("ln", lmargin2=indent)
        self._refresh_zh()

    # --- 交互 ---
    def _btn_look(self, kind):
        if time.time() < self.launch_until:
            return
        if self.btn_mode == "ingame":                       # 对局中：按钮压暗，鼠标移上去也不亮
            self.btn.config(bg=HEX["btn"])
            self.btn_frame.config(bg=HEX["line"])
            return
        bg = {"hover": HEX["btn_hover"], "down": HEX["btn_down"]}.get(kind, HEX["btn"])
        self.btn.config(bg=bg)
        self.btn_frame.config(bg=HEX["gold_hi"] if kind in ("hover", "down") else HEX["gold"])

    def _btn_release(self, e):
        inside = 0 <= e.x_root - self.btn_frame.winfo_rootx() <= self.btn_frame.winfo_width() and \
            0 <= e.y_root - self.btn_frame.winfo_rooty() <= self.btn_frame.winfo_height()
        self._btn_look("hover" if inside else "normal")
        if inside and time.time() >= self.launch_until:
            if self.btn_mode == "show":
                self.show_client()
            elif self.btn_mode == "ingame":
                self.hint_override = ("正在对局中，打完再切回大厅", time.time() + 4)
            else:
                self.start_game()

    def start_game(self):
        self.launch_until = time.time() + 8
        self.btn.config(text="启动中…", bg=HEX["btn_down"], fg=HEX["muted"])
        self.btn_frame.config(bg=HEX["line"])

        def work():
            try:
                self.keeper.ensure()
                msg = launch_lol()
            except Exception as e:
                msg = f"启动失败：{e}"
                logger.warning(msg)
            self.hint_override = (msg, time.time() + 6)
        threading.Thread(target=work, daemon=True).start()

    def _egg_say(self, msg, seconds, bad=False):
        self.egg_note = (msg, time.time() + seconds, bad)      # 彩蛋功能的回话：这套皮肤里写在「彩蛋功能」右边

    def _notice(self, msg, seconds):
        self.hint_override = (msg.replace("\n", "，"), time.time() + seconds)      # 这套皮肤里写在「简中汉化」下面那一行

    def _look(self):
        """「微信交流群」「换令牌」面板在这套皮肤里的颜色和大小：深蓝底、金色标题，图外面一圈细金边"""
        return {"bg": HEX["bg"], "title": HEX["gold"], "text": HEX["text"], "muted": HEX["muted"], "hover": HEX["gold"], "bad": HEX["bad"],
                "box": HEX["btn"], "edge": HEX["gold"], "edge_w": 1, "u": self.px,
                "btn": HEX["gold"], "btn_fg": HEX["bg"], "btn_hover": HEX["gold_hi"], "focus": HEX["gold_hi"],
                "btn_off": HEX["btn_down"], "btn_off_fg": HEX["muted"]}

    def _refresh_egg(self):
        msg, until, bad = self.egg_note
        self.egg_msg.config(text=msg if time.time() < until else "", fg=HEX["bad"] if bad else HEX["muted"])

    def toggle_accept(self):
        on = not self.accepter.enabled
        self.acc_box.config(text="✓" if on else "")
        threading.Thread(target=self.accepter.set_enabled, args=(on,), daemon=True).start()

    def _refresh_aram_sub(self):
        """细项的勾和颜色：总开关关着时细项都变灰（勾还留着，表示重新打开后会恢复成这样）"""
        master = self.aram.enabled
        for key, (box, lbl) in self.aram_sub_rows.items():
            on = self.aram.option(key)
            box.config(text="✓" if on else "", fg=HEX["gold"] if master else HEX["line"],
                       highlightbackground=HEX["gold"] if master and on else HEX["line"])
            lbl.config(fg=HEX["text"] if master else HEX["muted"])

    def toggle_aram_option(self, key):
        if not self.aram.enabled:
            self.hint_override = ("先把上面的「海克斯助手」勾上", time.time() + 3)
            return
        on = not self.aram.option(key)
        self.aram.config[key] = on                    # 先改内存里的，勾马上变；写文件放后台
        self._refresh_aram_sub()
        threading.Thread(target=self.aram.set_option, args=(key, on), daemon=True).start()

    def toggle_aram_menu(self):
        """展开 / 收起细项。窗口高度分 4 步、约 120 毫秒变到位，细项在窗口开始变高时就出现"""
        self.aram_open = not self.aram_open
        self.aram_more.config(text="细项 ▾" if self.aram_open else "细项 ▸")
        root = self.root
        root.update_idletasks()
        if self.aram_open:
            self.aram_sub.pack(fill="x", after=self.aram_row)
            root.update_idletasks()
        delta = self.aram_sub.winfo_reqheight() * (1 if self.aram_open else -1)
        if not self.aram_open:
            self.aram_sub.pack_forget()
        width, height = root.winfo_width(), root.winfo_height()
        min_w = int(380 * self.px)
        base_min = int(CLASSIC_MIN_H * self.px)
        root.minsize(min_w, base_min + (self.aram_sub.winfo_reqheight() if self.aram_open else 0))
        for step in range(1, 5):
            self._after(step * 30, lambda s=step: root.geometry(f"{width}x{max(base_min, height + delta * s // 4)}"))

    def toggle_aram(self):
        on = not self.aram.enabled
        self.aram_box.config(text="✓" if on else "")
        self.aram.config["aram_helper"] = on          # 细项的灰 / 亮马上跟着变
        self._refresh_aram_sub()
        self.hint_override = (f"游戏要用无边框模式；没自动出来可以按 {self.aram.hotkey_name}" if on
                              else "海克斯助手已关闭", time.time() + 5)
        threading.Thread(target=self.aram.set_enabled, args=(on,), daemon=True).start()

    def toggle_zh(self):
        """勾选框马上变，改文件和查客户端进程放后台（查进程要一两百毫秒，别让窗口卡一下）"""
        on = not self.keeper.enabled
        self.box.config(text="✓" if on else "")
        self.hint_override = ("正在改成简体中文…" if on else "正在恢复原来的语言…", time.time() + 1)
        threading.Thread(target=self.keeper.set_enabled, args=(on,), daemon=True).start()

    def _refresh_zh(self):
        self.box.config(text="✓" if self.keeper.enabled else "")
        msg, until = self.hint_override
        self.hint.config(text=msg if time.time() < until else self.keeper.status(),
                         fg=HEX["bad"] if self.keeper.last_error else HEX["muted"])

    # --- 定时刷新 ---
    def _add_logs(self, lines):
        if not lines:
            return
        self.log.config(state="normal")
        for ln in lines:
            self.log.insert("end", ln + "\n", "ln")
        over = int(self.log.index("end-1c").split(".")[0]) - LOG_LINES
        if over > 0:
            self.log.delete("1.0", f"{over + 1}.0")
        self.log.see("end")
        self.log.config(state="disabled")

    def _tick_logs(self):
        lines = []
        try:
            while True:
                lines.append(self.log_q.get_nowait())
        except Exception:
            pass
        self._add_logs(lines)
        if UI_STATE.get("wake", 0.0) != self.wake_seen:
            self.wake_seen = UI_STATE.get("wake", 0.0)
            try:
                self._wake()
            except Exception as e:
                logger.debug(f"把窗口拿到前面时出错: {e}")
        self._after(200, self._tick_logs)

    # --- 又打开了一次插件：窗口回到最前面，状态那一行说一声「已经开着了」 ---
    # 过程：窗口还原、回到最前面（游戏在最前面时不抢，只让任务栏图标闪）→ 状态那行的字马上换成亮色的「已经开着了，不用再开一个」，
    # 前面的圆点同时亮两下（每下 450 毫秒，亮起来快、暗下去慢）→ 一共停 3.2 秒 → 字用 0.8 秒从亮色暗回平时的灰色，
    # 圆点回到平时的颜色，然后换回平时那句状态。全程只变颜色，版面不动。系统里关了动画的电脑上不闪不渐变，到点直接换回
    WAKE_HOLD, WAKE_FADE, WAKE_PULSE = 3.2, 0.8, 0.45

    def _wake(self):
        import ctypes
        u = ctypes.windll.user32
        game = find_game_window()
        hwnd = u.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        if game and game == int(u.GetForegroundWindow() or 0):
            u.FlashWindow(hwnd, True)                 # 正在游戏里：不抢，任务栏图标闪一下
        else:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)    # 先顶到最上面再放开：只调 lift 的话常常被别的窗口压着
            self.root.after(400, lambda: self.root.attributes("-topmost", False))
            u.SetForegroundWindow(hwnd)
            self.root.focus_force()
        animated = ctypes.c_int(1)
        try:
            u.SystemParametersInfoW(0x1042, 0, ctypes.byref(animated), 0)      # 系统设置里「显示动画」开没开
        except Exception:
            pass
        restart = not self.wake_at
        self.wake_at = time.time()
        self.wake_animated = bool(animated.value)
        self.state_lbl.config(text="已经开着了，不用再开一个", fg=HEX["gold_hi"])
        self.dot.config(fg=HEX["gold_hi"])
        if restart:
            self._wake_step()

    def _wake_step(self):
        t = time.time() - self.wake_at
        if not self.wake_at or t >= self.WAKE_HOLD + self.WAKE_FADE:
            self.wake_at = 0.0
            self._show_status()
            return
        rest = HEX["bad"] if self._issue() else HEX["ok"]
        if not self.wake_animated:
            self.dot.config(fg=HEX["gold"])
        elif t < self.WAKE_PULSE * 2:                 # 圆点亮两下：每下从亮色缓缓暗到金色
            p = (t % self.WAKE_PULSE) / self.WAKE_PULSE
            self.dot.config(fg=_mix(HEX["gold_hi"], HEX["gold"], 1 - (1 - p) ** 3))
        elif t < self.WAKE_HOLD:
            self.dot.config(fg=HEX["gold"])
        else:                                         # 收尾：字暗回灰色，圆点回到平时的颜色
            p = 1 - (1 - (t - self.WAKE_HOLD) / self.WAKE_FADE) ** 3
            self.state_lbl.config(fg=_mix(HEX["gold_hi"], HEX["muted"], p))
            self.dot.config(fg=_mix(HEX["gold"], rest, p))
        self._after(30, self._wake_step)

    def _show_status(self):
        """状态那一行平时的样子：连没连上客户端、当前登录的号"""
        c = self.companion
        bot = "机器人暂时连不上" if getattr(c, "bot_pending", False) else "已连上机器人"
        if c.lcu is not None:
            name = c.summoner.get("gameName") or c.summoner.get("displayName") or ""
            self.state_lbl.config(text=f"{bot} · 客户端 {name}".rstrip(), fg=HEX["muted"])
        else:
            self.state_lbl.config(text=f"{bot} · 等待客户端", fg=HEX["muted"])
        self.dot.config(fg=HEX["bad"] if self._issue() or getattr(c, "bot_pending", False) else HEX["ok"])

    def _tick_state(self):
        if not self.worker.is_alive():          # 主循环退出（比如自动更新换了新版本）：窗口跟着关
            self.root.destroy()
            return
        c = self.companion
        issue = self._issue()
        if not self.wake_at:                    # 正显示着「已经开着了」的那几秒先不动这一行
            self._show_status()
        if issue:
            self.issue_lbl.config(text=f"⚠ {issue}（见下面的日志）")
            if not self.issue_shown:
                self.issue_row.pack(fill="x", after=self.issue_after, pady=(self._p(2), 0))
                self.issue_shown = True
        elif self.issue_shown:
            self.issue_row.pack_forget()
            self.issue_shown = False
        day, n = UI_STATE["uploads"]
        self.count_lbl.config(text=f"今天播报 {n if day == time.strftime('%Y-%m-%d') else 0} 局")
        if self.log_btn is not None:
            self.log_btn.config(text="收起日志" if not UI_STATE["console_hidden"] else "完整日志")
        if self.launch_until and time.time() >= self.launch_until:
            self.launch_until = 0.0
            self.btn_mode = ""                  # 下面按当前状态重新设置按钮
        if not self.launch_until:
            if c.lcu is None:
                mode = "launch"
            elif c.last_phase in IN_GAME_PHASES:
                mode = "ingame"
            else:
                mode = "show"
            if mode != self.btn_mode:
                self.btn_mode = mode
                text = {"launch": "英雄联盟，启动！", "show": "切到游戏大厅", "ingame": "对局中"}[mode]
                self.btn.config(text=text, fg=HEX["muted"] if mode == "ingame" else HEX["gold_hi"],
                                cursor="arrow" if mode == "ingame" else "hand2")
                self.btn_frame.config(cursor="arrow" if mode == "ingame" else "hand2")
                self._btn_look("normal")
        self._refresh_zh()
        self._refresh_egg()
        self._after(1000, self._tick_state)


SKIN_CLASSES = {"cat": CompanionWindow, "classic": ClassicWindow}      # 排在前面的是默认


def run_with_window(companion, keeper: LocaleKeeper) -> int:
    """插件主循环放后台线程，窗口在主线程。窗口起不来就退回纯命令行"""
    import queue
    try:
        import tkinter  # noqa: F401
    except Exception as e:
        logger.info(f"窗口模块不可用（{e}），只用命令行。")
        companion.run()
        return 0
    log_q = queue.Queue()
    handler = _UiLogHandler(log_q)
    logging.getLogger().addHandler(handler)

    def work():
        try:
            companion.run()
        except Exception as e:
            logger.error(f"插件主循环出错: {e}", exc_info=True)
    worker = threading.Thread(target=work, daemon=True, name="companion")
    # 先开上次选的那套皮肤（没选过就是警帽猫）；它开不了（比如图片没带上）就开另一套，都开不了才退回命令行
    want = companion.config.get("skin")
    order = ([want] if want in SKIN_CLASSES else []) + [n for n in SKIN_CLASSES if n != want]
    win, why = None, ""
    for name in order:
        try:
            win = SKIN_CLASSES[name](companion, keeper, worker, log_q)
            break
        except Exception as e:
            why = str(e)
            logger.warning(f"「{SKIN_NAMES[name]}」皮肤打不开（{e}）")
    if win is None:
        logging.getLogger().removeHandler(handler)
        logger.warning(f"窗口打不开（{why}），只用命令行。")
        companion.run()
        return 0
    worker.start()
    threading.Thread(target=resume_avatar_wall, args=(companion,), daemon=True).start()
    GROUP_QR.refresh()                          # 微信交流群的二维码：每次启动从官网取最新的那张
    corner = "右上角" if win.SKIN == "classic" else "右下角"
    logger.info(f"窗口已打开。黑色命令行窗口已隐藏，点窗口{corner}「完整日志」可以再显示。" if console_is_ours()
                else "窗口已打开。")
    show_console(False)
    win.run()
    if UI_STATE.get("window_lost"):             # 换皮肤时两套都画不出来：窗口没了，插件接着在命令行里跑
        show_console(True)
        worker.join()
    return 0


def main() -> int:
    setup_console_utf8()
    parser = argparse.ArgumentParser(description=f"{APP_NAME} — Tuoz1 Bot 客户端插件")
    parser.add_argument("--server", help=f"调试用：临时覆盖机器人地址（默认 {SERVER_URL}），不写入配置文件")
    parser.add_argument("--token", help="/插件令牌 获取的令牌")
    parser.add_argument("--interval", type=int, default=60, help="平时检查新战绩的间隔（秒），默认 60")
    parser.add_argument("--send-latest", action="store_true", help="启动后立刻把最近一场比赛上报一次（用于测试）")
    parser.add_argument("--dump-dir", help="把上报的数据另存到此目录（调试用）")
    parser.add_argument("--reset", action="store_true", help="清除已保存的令牌并重新输入")
    parser.add_argument("--no-update", action="store_true", help="不自动检查/安装新版本")
    parser.add_argument("--import-blacklist", metavar="文件", help="批量导入黑名单：League Akari 的标记玩家导出，或带 riot_id 的 JSON 列表")
    parser.add_argument("file", nargs="?", help=argparse.SUPPRESS)   # 把文件拖到 exe 上时，路径就在这里
    parser.add_argument("--no-gui", action="store_true", help="不开窗口，只用命令行")
    parser.add_argument("--avatar-wall-selftest", action="store_true", help="检查头像墙（彩蛋功能）的文件带没带上，然后退出")
    parser.add_argument("--ocr-selftest", action="store_true", help="检查本机认字能不能用（模型和运行库在不在），然后退出")
    parser.add_argument("--history-test", action="store_true", help="量一下查别人的战绩有多快（直连和客户端代查各几秒；客户端要开着），结果写进日志，然后退出")
    parser.add_argument("--net-selftest", action="store_true", help="检查连机器人的加密连接走不走得通（只问首页，不带令牌），然后退出")
    parser.add_argument("--no-elevate", action="store_true", help="启动时不申请管理员权限（对局里按住 Tab 看出装可能没反应）")
    parser.add_argument("--elevated", action="store_true", help=argparse.SUPPRESS)    # 申请权限之后开出来的那个自己带着它
    parser.add_argument("--allow-multi", action="store_true", help=argparse.SUPPRESS)  # 调试用：允许同时开好几个
    parser.add_argument("--data-dir", help=argparse.SUPPRESS)       # 配置放哪：重新启动自己时带下去的（见 carry_args），文件开头就已经读过了
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    if args.ocr_selftest:
        return ocr_selftest()
    if args.avatar_wall_selftest:
        return avatar_wall_selftest()
    if args.net_selftest:
        return net_selftest()

    setup_logging(args.verbose)
    if args.history_test:
        return history_test()
    moved = migrate_config()
    logger.info(f"{APP_NAME} v{VERSION} — Tuoz1 Bot 客户端插件  (配置: {CONFIG_PATH})")
    if moved == "moved":
        logger.info(f"配置文件搬到了 {CONFIG_PATH}：以后把插件挪到别的文件夹，不用再重新输入令牌")
    elif moved == "failed":
        logger.warning(f"配置文件没能搬到 {DATA_DIR}，这次还用 exe 旁边的那份")
    # 同一台电脑只开一个。拖文件导入黑名单是用完就走的，不算；带 --elevated 的是来接班的（原来那个马上让位），等它一下
    if not (args.import_blacklist or args.file or args.allow_multi):
        if not claim_instance(INSTANCE_TAKEOVER_SECONDS if args.elevated else 0.0):
            already_running_notice()
            return 0
        watch_wake()
    ensure_desktop_shortcut(load_config())
    if ensure_elevated(args):
        return 0
    cleanup_old_binary()
    if check_for_update(not args.no_update):
        return 0

    config = load_config()
    if args.reset:
        config.pop("token", None)
    if args.token:
        config["token"] = args.token
    # 机器人地址一律以代码里的 SERVER_URL 为准：老用户的配置文件里存的是旧服务器的 IP，
    # 必须无条件覆盖并写回，否则搬家之后他们的插件会一直连不上
    if config.get("server") != SERVER_URL:
        if config.get("server"):
            logger.info(f"机器人地址已更新为 {SERVER_URL}")
        config["server"] = SERVER_URL

    if not config.get("token"):
        config["token"] = prompt("请粘贴令牌（在 Discord 输入 /插件令牌 获取）: ")
    if not config.get("token"):
        logger.error("缺少令牌。")
        return 2
    save_config(config)

    server = SERVER_URL
    if args.server:      # 调试用的临时覆盖：只在这次运行生效，不写进配置文件
        server = args.server if args.server.startswith(("http://", "https://")) else "http://" + args.server
        logger.warning(f"[调试] 本次临时连接 {server}（不会保存）")
    bot = BotAPI(server, config["token"])
    bot.config = config                 # 连机器人时顺带报开关状态（见 feature_flags）
    bot.gui = bool(IS_WINDOWS and not args.no_gui and not (args.import_blacklist or args.file))
    companion = Companion(config, bot, args)
    while True:
        status = companion.check_bot()
        if status is True:
            break
        if status != "unauthorized":
            if bot.gui:
                # 以前停在这里每 30 秒试一次，机器人不回来窗口就一直不出来：简中汉化、自动接受这些不靠机器人的也跟着用不了，
                # 玩家只看到一个黑框。现在先把窗口开起来，后台接着连（见 Companion.watch_bot）
                logger.warning("机器人暂时没响应（可能正在重启）。先把窗口开起来，后台每半分钟再连一次；"
                               "这期间打完的比赛先排着，2 小时内机器人回来会自动补报。")
                companion.watch_bot()
                break
            logger.warning("机器人暂时没响应（可能正在重启），30 秒后再试…")   # 以前直接退出，机器人重启那一分钟启动的插件就没了
            time.sleep(30)
            continue
        new_token = prompt("请粘贴新的令牌（在 Discord 输入 /插件令牌 查看；直接回车退出）: ")
        if not new_token:
            return 1
        config["token"] = new_token
        save_config(config)
        bot.headers = {"Authorization": f"Bearer {new_token}"}
    # 启动时问不到 GitHub 的：现在连上机器人了，从机器人再问一次有没有新版本
    if _update_said["pending"] and not companion.bot_pending and check_for_update(not args.no_update, bot):
        return 0
    import_file = args.import_blacklist or args.file
    if import_file:
        code = run_blacklist_import(Path(import_file), companion, bot)
        pause_before_exit()      # 拖文件启动的窗口会直接关掉，得让人看到结果
        return code
    keeper = LocaleKeeper(config)       # 简中汉化：开着就一直保持（不管是不是从窗口点的启动）
    companion.accepter = AutoAccepter(config, companion)
    if companion.accepter.enabled:
        logger.info("自动接受对局已开启")
    if IS_WINDOWS and not args.no_gui:      # 海克斯助手要靠窗口线程画标注，纯命令行模式没有
        try:
            companion.aram = AramAssistant(config, companion, bot)
        except Exception as e:
            logger.warning(f"海克斯助手启动失败，这次用不了: {e}")
    if keeper.enabled:
        logger.info(f"简中汉化已开启（{keeper.status()}）")
    try:
        if IS_WINDOWS and not args.no_gui:
            return run_with_window(companion, keeper)
        companion.run()
    except KeyboardInterrupt:
        logger.info("已退出。")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as e:  # 让 exe 用户能看到错误
        logging.getLogger("tuoz1-companion").error(f"发生错误: {e}", exc_info=True)
        code = 1
    if code != 0:
        pause_before_exit()
    sys.exit(code)
