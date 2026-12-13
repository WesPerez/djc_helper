import argparse
import ctypes
import struct
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

import psutil

try:
    from PyQt5.QtGui import QImage
except ImportError:
    QImage = None


ROOT = Path(__file__).resolve().parent
DNF_HELPER_PACKAGE = "com.tencent.gamehelper.dnf"
DNF_HELPER_MAIN_ACTIVITY = "com.tencent.gamehelper.ui.main.MainActivity"
DNF_HELPER_WEBVIEW_ACTIVITY = "com.tencent.gamehelper.webview.WebViewActivity"
DNF_HELPER_WELCOME_ACTIVITY = "com.tencent.gamehelper.ui.main.WelcomeActivity"
DNF_HELPER_TOPIC_ACTIVITY = "com.tencent.gamehelper.ui.moment.TopicMomentActivity"
SCREENSHOT_REMOTE_PATH = "/sdcard/djc_helper_chronicle_state.png"
SCREENSHOT_LOCAL_PATH = ROOT / ".cached" / "mumu_chronicle_state.png"
UI_DUMP_REMOTE_PATH = "/sdcard/djc_helper_window.xml"
UI_DUMP_LOCAL_PATH = ROOT / ".cached" / "djc_helper_window.xml"
RUN_STATUS_PATH = ROOT / ".cached" / "mumu_chronicle_last_run.json"
SINGLE_INSTANCE_MUTEX_NAME = "Local\\djc_helper_mumu_chronicle_workflow"
SESSION_LOG_PATH = (
    ROOT / "logs" / f"mumu_chronicle_{time.strftime('%Y_%m_%d_%H_%M_%S')}.log"
)
SESSION_LOG_ENABLED = False
TASK_ACTION_TEXTS = ("去完成", "领取", "已领取", "已全部领取")
DAILY_SIGNIN_TITLE_PROFILE = (
    0, 4, 12, 12, 11, 10, 5, 16, 11, 8, 14, 8, 9, 16, 10, 13,
    11, 6, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
)
TASK_VISUAL_ORDER = (
    "【周】查看地区排行榜",
    "【周】分享助手周报",
    "浏览1篇内容",
    "进入圈子详细页",
)
TASK_ACTION_X_FRACTION = 0.675
TASK_TITLE_PROFILE_MAX_DISTANCE = 1.0
TASK_TITLE_PROFILES = {
    "【周】查看地区排行榜": (0, 0, 0, 6, 10, 13, 14, 11, 9, 0, 10, 20, 12, 16, 16, 10, 13, 16, 12, 18, 12, 13, 15, 6, 7, 11, 10, 14, 9, 0, 0, 0),
    "【周】分享助手周报": (0, 0, 0, 6, 10, 13, 16, 11, 9, 0, 9, 16, 11, 13, 16, 11, 14, 16, 9, 19, 10, 14, 15, 8, 11, 13, 5, 4, 0, 0, 0, 0),
    "浏览1篇内容": (0, 0, 5, 9, 8, 12, 14, 2, 7, 16, 18, 13, 14, 12, 12, 16, 17, 7, 8, 5, 7, 1, 0, 0, 4, 4, 4, 0, 0, 0, 0, 0),
    "进入圈子详细页": (0, 0, 6, 8, 9, 9, 9, 6, 11, 16, 10, 16, 11, 10, 16, 10, 18, 18, 13, 13, 13, 1, 0, 0, 4, 4, 4, 0, 0, 0, 0, 0),
}


def log(message):
    line = f"[mumu-chronicle] {message}"
    print(line, flush=True)
    if not SESSION_LOG_ENABLED:
        return
    try:
        SESSION_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with SESSION_LOG_PATH.open("a", encoding="utf-8") as log_file:
            log_file.write(f"{line}\n")
    except OSError:
        # Console output remains available even if the log directory is unwritable.
        pass


def acquire_single_instance_mutex(name=SINGLE_INSTANCE_MUTEX_NAME):
    if os.name != "nt":
        return None

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.ReleaseMutex.argtypes = (ctypes.c_void_p,)
    kernel32.ReleaseMutex.restype = ctypes.c_bool
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_bool

    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, True, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        kernel32.CloseHandle(handle)
        raise RuntimeError("已有 DNF助手完整流程正在运行，拒绝重复启动")
    return kernel32, handle


def release_single_instance_mutex(mutex):
    if mutex is None:
        return
    kernel32, handle = mutex
    kernel32.ReleaseMutex(handle)
    kernel32.CloseHandle(handle)


def run_command(args, timeout=60, check=True, cwd=None):
    # MuMu CLI can leave a descendant holding stdout open after the CLI itself
    # exits. PIPE-based subprocess.run then waits forever for EOF on Windows.
    # A temporary file lets us wait only for the command process and still keep
    # its diagnostic output.
    with tempfile.TemporaryFile() as output_file:
        process = subprocess.Popen(
            args,
            cwd=str(cwd or ROOT),
            stdout=output_file,
            stderr=subprocess.STDOUT,
        )
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            output_file.seek(0)
            output = output_file.read().decode("utf-8", errors="replace")
            raise subprocess.TimeoutExpired(
                args,
                timeout,
                output=output,
            ) from exc

        output_file.seek(0)
        output = output_file.read().decode("utf-8", errors="replace")

    if check and returncode != 0:
        joined = " ".join(str(arg) for arg in args)
        raise RuntimeError(f"Command failed ({returncode}): {joined}\n{output}")
    return output


def find_mumu_cli(explicit_path=None):
    candidates = []
    if explicit_path:
        candidates.append(Path(explicit_path))

    candidates.extend(
        [
            Path(r"D:\Program Files\Netease\MuMuPlayer\nx_main\mumu-cli.exe"),
            Path(r"D:\Program Files\Netease\MuMu\nx_main\mumu-cli.exe"),
            Path(r"C:\Program Files\Netease\MuMu\nx_main\mumu-cli.exe"),
            Path(os.environ.get("LOCALAPPDATA", "")) / "MuMu模拟器" / "nx_main" / "mumu-cli.exe",
        ]
    )

    for candidate in candidates:
        if candidate and candidate.exists():
            return candidate

    raise FileNotFoundError("未找到 mumu-cli.exe，请使用 --mumu-cli 指定路径")


def mumu(cli, *args, timeout=60, check=True):
    return run_command([str(cli), *map(str, args)], timeout=timeout, check=check)


def get_mumu_info(cli, vmindex):
    raw = mumu(cli, "info", "--vmindex", vmindex, timeout=30)
    data = json.loads(raw)

    if isinstance(data, dict) and data.get("index") == str(vmindex):
        return data

    if str(vmindex) not in data:
        raise RuntimeError(f"MuMu 实例 {vmindex} 不存在，当前信息：{raw}")
    return data[str(vmindex)]


def wait_for_android(cli, vmindex, timeout_seconds):
    deadline = time.time() + timeout_seconds
    last_info = None

    while time.time() < deadline:
        try:
            last_info = get_mumu_info(cli, vmindex)
            if last_info.get("is_android_started"):
                return last_info
        except Exception as exc:
            log(f"等待 MuMu 信息时出错，稍后重试：{exc}")

        time.sleep(3)

    raise TimeoutError(f"等待 MuMu Android 启动超时，最后状态：{last_info}")


def ensure_mumu_started(cli, vmindex, timeout_seconds):
    info = get_mumu_info(cli, vmindex)
    if info.get("is_android_started"):
        log(f"MuMu 实例 {vmindex} 已启动：{info.get('name')}")
        return info

    log(f"启动 MuMu 实例 {vmindex}：{info.get('name')}")
    mumu(cli, "control", "--vmindex", vmindex, "launch", timeout=60)
    return wait_for_android(cli, vmindex, timeout_seconds)


def adb(cli, vmindex, command, timeout=60, check=True):
    return mumu(cli, "adb", "--vmindex", vmindex, "--cmd", command, timeout=timeout, check=check)


def adb_shell(cli, vmindex, command, timeout=60, check=True):
    return adb(cli, vmindex, f"shell {command}", timeout=timeout, check=check)


def adb_pull(cli, vmindex, remote_path, local_path, timeout=60, check=True):
    return adb(cli, vmindex, f"pull {remote_path} {local_path}", timeout=timeout, check=check)


def app_info(cli, vmindex, package_name, timeout=10):
    return mumu(
        cli,
        "control",
        "--vmindex",
        vmindex,
        "app",
        "info",
        "--package",
        package_name,
        timeout=timeout,
        check=False,
    )


def parse_app_state(raw):
    try:
        parsed = json.loads(raw.strip())
        return parsed.get("state") if isinstance(parsed, dict) else None
    except (json.JSONDecodeError, AttributeError, TypeError):
        state_match = re.search(r'"state"\s*:\s*"([^"]+)"', raw)
        return state_match.group(1) if state_match else None


def wait_for_app_running(cli, vmindex, package_name, timeout_seconds=15):
    deadline = time.monotonic() + timeout_seconds
    last_raw = ""

    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        try:
            last_raw = app_info(
                cli,
                vmindex,
                package_name,
                timeout=max(1, min(5, remaining)),
            )
        except subprocess.TimeoutExpired:
            last_raw = "<app info timed out>"
        if parse_app_state(last_raw) == "running":
            return True, last_raw

        time.sleep(min(1, max(0, deadline - time.monotonic())))

    return False, last_raw


def require_dnf_helper_installed(cli, vmindex):
    raw = app_info(cli, vmindex, DNF_HELPER_PACKAGE)
    if DNF_HELPER_PACKAGE not in raw:
        raw = mumu(cli, "control", "--vmindex", vmindex, "app", "info", "--installed", timeout=60, check=False)
    if DNF_HELPER_PACKAGE not in raw:
        raise RuntimeError(
            "MuMu 中未检测到 DNF助手。请先在 MuMu 实例里安装并登录 DNF助手一次，"
            "之后这个脚本就能从电脑端自动跑任务。"
        )

    log("已检测到 MuMu 中安装了 DNF助手")


def tap(cli, vmindex, x, y):
    adb_shell(cli, vmindex, f"input tap {int(x)} {int(y)}", timeout=20, check=False)


def tap_fraction(cli, vmindex, width, height, x_fraction, y_fraction):
    tap(cli, vmindex, width * x_fraction, height * y_fraction)


def swipe(cli, vmindex, x1, y1, x2, y2, duration_ms):
    adb_shell(
        cli,
        vmindex,
        f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(duration_ms)}",
        timeout=20,
        check=False,
    )


def swipe_fraction(cli, vmindex, width, height, x1, y1, x2, y2, duration_ms):
    swipe(
        cli,
        vmindex,
        width * x1,
        height * y1,
        width * x2,
        height * y2,
        duration_ms,
    )


def back(cli, vmindex, count=1, delay=1.0):
    for _ in range(count):
        adb_shell(cli, vmindex, "input keyevent 4", timeout=20, check=False)
        time.sleep(delay)


def force_stop_app(cli, vmindex, package_name):
    adb_shell(cli, vmindex, f"am force-stop {package_name}", timeout=20, check=False)


def launch_dnf_helper(cli, vmindex):
    log("请求 MuMu 启动 DNF助手 App")
    output = mumu(
        cli,
        "control",
        "--vmindex",
        vmindex,
        "app",
        "launch",
        "--package",
        DNF_HELPER_PACKAGE,
        timeout=30,
        check=False,
    )
    log("MuMu 启动命令已返回，等待 DNF助手进入运行状态")
    running, state_raw = wait_for_app_running(cli, vmindex, DNF_HELPER_PACKAGE)
    if not running:
        raise RuntimeError(
            "MuMu CLI 未能启动 DNF助手。"
            f"启动输出：{output.strip() or '<empty>'}；"
            f"应用状态：{state_raw.strip() or '<empty>'}"
        )
    log("DNF助手 App 运行状态已确认")


def run_am_start(cli, vmindex, component, extras):
    parts = ["am", "start", "-n", f"{DNF_HELPER_PACKAGE}/{component}"]
    for key, value in extras.items():
        if isinstance(value, int):
            parts.extend(["--ei", key, str(value)])
        else:
            parts.extend(["--es", key, str(value)])
    adb_shell(cli, vmindex, " ".join(parts), timeout=30, check=False)
    time.sleep(8)


def query_screen_size(cli, vmindex):
    raw = adb_shell(cli, vmindex, "wm size", timeout=20, check=False)
    match = re.search(r"Physical size:\s*(\d+)x(\d+)", raw)
    if not match:
        log(f"未能识别分辨率，使用默认 1080x2160。原始输出：{raw.strip()}")
        return 1080, 2160

    width, height = int(match.group(1)), int(match.group(2))
    log(f"MuMu 分辨率：{width}x{height}")
    return width, height


def scaler(width, height):
    sx = width / 1080.0
    sy = height / 2160.0

    def scale(x, y):
        return int(x * sx), int(y * sy)

    return scale


def reset_to_home(cli, vmindex):
    open_dnf_home_fresh(cli, vmindex)


def open_dnf_home_fresh(cli, vmindex):
    force_stop_app(cli, vmindex, DNF_HELPER_PACKAGE)
    try:
        start_output = adb_shell(
            cli,
            vmindex,
            f"am start -S -n {DNF_HELPER_PACKAGE}/{DNF_HELPER_WELCOME_ACTIVITY}",
            timeout=30,
            check=False,
        )
        running, _ = wait_for_app_running(cli, vmindex, DNF_HELPER_PACKAGE, timeout_seconds=8)
        if not running:
            log(
                "直接启动 DNF助手 WelcomeActivity 后应用未运行，"
                f"改用 MuMu app launch。原始输出：{start_output.strip() or '<empty>'}"
            )
            launch_dnf_helper(cli, vmindex)

        time.sleep(5)
        return dismiss_startup_update_dialog(cli, vmindex, return_root=True)
    except Exception:
        try:
            running, _ = wait_for_app_running(
                cli,
                vmindex,
                DNF_HELPER_PACKAGE,
                timeout_seconds=3,
            )
        except Exception as state_error:
            log(f"检查 DNF助手恢复状态失败：{state_error}")
            running = False
        if not running:
            log("DNF助手冷启动失败，最后尝试恢复应用到运行状态")
            try:
                launch_dnf_helper(cli, vmindex)
            except Exception as recovery_error:
                log(f"恢复 DNF助手运行状态失败：{recovery_error}")
        raise


def tap_dnf_home_tab(cli, vmindex, width, height):
    tap_fraction(cli, vmindex, width, height, 0.127, 0.971)
    time.sleep(1.5)


def capture_screen(cli, vmindex):
    SCREENSHOT_LOCAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    # A failed pull must never turn the previous frame into proof of completion.
    output = adb_shell(cli, vmindex, f"screencap -p {SCREENSHOT_REMOTE_PATH} && echo captured", timeout=6)
    if "captured" not in output.split():
        raise RuntimeError("MuMu 未能生成新截图")
    SCREENSHOT_LOCAL_PATH.unlink(missing_ok=True)
    adb_pull(cli, vmindex, SCREENSHOT_REMOTE_PATH, SCREENSHOT_LOCAL_PATH, timeout=6)
    if not SCREENSHOT_LOCAL_PATH.is_file():
        raise RuntimeError("MuMu 截图传输失败")
    return SCREENSHOT_LOCAL_PATH


def dump_ui(cli, vmindex, attempts=3, command_timeout=30):
    UI_DUMP_LOCAL_PATH.parent.mkdir(parents=True, exist_ok=True)

    for attempt in range(1, attempts + 1):
        UI_DUMP_LOCAL_PATH.unlink(missing_ok=True)
        try:
            output = adb_shell(
                cli,
                vmindex,
                f"uiautomator dump --compressed {UI_DUMP_REMOTE_PATH}",
                timeout=command_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            output = f"uiautomator dump timed out after {command_timeout}s"
        if "dumped to" in output:
            try:
                adb_pull(
                    cli,
                    vmindex,
                    UI_DUMP_REMOTE_PATH,
                    UI_DUMP_LOCAL_PATH,
                    timeout=min(6, command_timeout),
                    check=False,
                )
            except subprocess.TimeoutExpired:
                output = f"{output.strip()}，adb pull 超时"

        if UI_DUMP_LOCAL_PATH.exists():
            try:
                return ET.parse(UI_DUMP_LOCAL_PATH).getroot()
            except ET.ParseError as exc:
                log(f"第 {attempt} 次解析 DNF助手页面结构失败：{exc}")
        else:
            log(f"第 {attempt} 次读取 DNF助手页面结构失败：{output.strip()}")

        if attempt < attempts:
            time.sleep(0.5)

    raise RuntimeError("无法读取 DNF助手页面结构")


def has_exact_ui_text(root, text):
    return any(node.get("text") == text for node in root.iter())


def looks_like_update_dialog_pixels(image_width, image_height, channels, rows):
    center_total = center_light = center_blue = 0
    for y in range(int(image_height * 0.39), int(image_height * 0.61)):
        row = rows[y]
        for x in range(int(image_width * 0.27), int(image_width * 0.73)):
            index = x * channels
            red, green, blue = row[index], row[index + 1], row[index + 2]
            center_total += 1
            if red > 220 and green > 220 and blue > 220:
                center_light += 1
            if red < 80 and 110 < green < 230 and blue > 150 and blue > green:
                center_blue += 1

    if not center_total or center_light / center_total <= 0.65 or center_blue / center_total <= 0.001:
        return False

    outer_total = outer_dim = 0
    outer_ranges = ((0.05, 0.35), (0.68, 0.95))
    for start_fraction, end_fraction in outer_ranges:
        for y in range(int(image_height * start_fraction), int(image_height * end_fraction)):
            row = rows[y]
            for x in range(int(image_width * 0.02), int(image_width * 0.98)):
                index = x * channels
                red, green, blue = row[index], row[index + 1], row[index + 2]
                outer_total += 1
                if (red + green + blue) / 3 < 200:
                    outer_dim += 1

    return bool(outer_total and outer_dim / outer_total > 0.60)


def screenshot_has_update_dialog(cli, vmindex):
    image_path = capture_screen(cli, vmindex)
    image_width, image_height, channels, rows = read_png_rgb(image_path)
    return looks_like_update_dialog_pixels(image_width, image_height, channels, rows)


def dismiss_startup_update_dialog(cli, vmindex, return_root=False):
    root = None
    try:
        root = dump_ui(cli, vmindex, attempts=1, command_timeout=5)
    except RuntimeError as exc:
        log(f"暂时无法读取 DNF助手页面结构，改用截图检查版本更新提示：{exc}")
        try:
            update_visible = screenshot_has_update_dialog(cli, vmindex)
        except Exception as screenshot_error:
            raise RuntimeError(
                "页面结构与截图均无法确认 DNF助手版本更新提示，已停止 App 自动操作"
            ) from screenshot_error
    else:
        update_visible = has_exact_ui_text(root, "版本更新")

    if not update_visible:
        return root if return_root else False

    log("检测到 DNF助手版本更新提示，使用 Android 返回键取消，避免误触应用升级")
    back(cli, vmindex, count=1, delay=2)

    root = None
    try:
        root = dump_ui(cli, vmindex, attempts=1, command_timeout=5)
    except RuntimeError as exc:
        log(f"关闭提示后页面结构仍不可读，改用截图复核：{exc}")
        try:
            update_still_visible = screenshot_has_update_dialog(cli, vmindex)
        except Exception as screenshot_error:
            raise RuntimeError(
                "关闭版本更新提示后，页面结构与截图均无法复核，已停止 App 自动操作"
            ) from screenshot_error
    else:
        update_still_visible = has_exact_ui_text(root, "版本更新")

    if update_still_visible:
        raise RuntimeError("DNF助手版本更新提示无法关闭，为避免误触升级已停止 App 自动操作")

    return root if return_root else True


def parse_bounds(value):
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", value or "")
    if not match:
        return None
    left, top, right, bottom = map(int, match.groups())
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def node_center(node):
    bounds = parse_bounds(node.get("bounds"))
    if not bounds:
        return None
    left, top, right, bottom = bounds
    return (left + right) // 2, (top + bottom) // 2


def find_visible_text_node(root, text, resource_id=None):
    candidates = []
    for node in root.iter():
        if node.get("text") != text or not node_center(node):
            continue
        if resource_id and node.get("resource-id") != resource_id:
            continue
        candidates.append(node)

    if not candidates:
        return None

    return min(candidates, key=lambda node: node_center(node)[1])


def find_task_action(root, task_name):
    parent_map = {child: parent for parent in root.iter() for child in parent}
    task_nodes = [node for node in root.iter() if node.get("text") == task_name]

    for task_node in task_nodes:
        card = parent_map.get(task_node)
        while card is not None:
            if sum(node.get("text") in TASK_VISUAL_ORDER for node in card.iter()) > 1:
                break
            action_nodes = [
                node
                for node in card.iter()
                if node.get("text") in TASK_ACTION_TEXTS
            ]
            if len(action_nodes) == 1:
                return action_nodes[0].get("text"), action_nodes[0]
            if action_nodes:
                break
            card = parent_map.get(card)

    return None, None


def read_task_rows_from_ui(cli, vmindex, width, height):
    # Only use XML when all four titles have distinct, unambiguous cards.
    # MuMu often exposes just the header of the WebView.
    root = dump_ui(cli, vmindex, attempts=1, command_timeout=5)
    states = {}
    last_y = 0
    for name in TASK_VISUAL_ORDER:
        label, node = find_task_action(root, name)
        center = node_center(node) if node is not None else None
        if not center or not (0 < center[0] < width and last_y < center[1] < height):
            raise RuntimeError("页面结构缺少完整的编年史任务卡片")
        last_y = center[1]
        states[name] = {
            "state": {"领取": "claim", "去完成": "todo", "已领取": "done", "已全部领取": "done"}[label],
            "y_fraction": last_y / height,
            "center": center,
        }
    return states


def wait_for_task_rows(cli, vmindex, width, height, timeout=5, allow_scroll=True):
    # A restored WebView can already be at the tasks, or still at sign-in.
    # Scroll only after positively identifying the sign-in card.
    deadline = time.monotonic() + timeout
    scrolled = False
    while True:
        pixels = read_png_rgb(capture_screen(cli, vmindex))
        try:
            return visual_task_states(*pixels)
        except RuntimeError as exc:
            error = exc
        if allow_scroll and not scrolled:
            try:
                signin = find_daily_signin_state_pixels(*pixels)
            except RuntimeError:
                pass
            else:
                if signin["y_fraction"] > 0.12:
                    swipe_to_tasks(cli, vmindex, width, height)
                    scrolled = True
                    deadline = max(deadline, time.monotonic() + 2)
                    continue
        if time.monotonic() >= deadline:
            raise error
        time.sleep(0.3)


def swipe_to_tasks(cli, vmindex, width, height):
    swipe_fraction(cli, vmindex, width, height, 0.5, 0.906, 0.5, 0.375, 700)
    time.sleep(0.45)


def capture_visual_task_states(cli, vmindex):
    return visual_task_states(*read_png_rgb(capture_screen(cli, vmindex)))


def visual_task_states(image_width, image_height, channels, rows):
    detected_rows = find_task_row_y_fractions(image_width, image_height, channels, rows)
    if len(detected_rows) < len(TASK_VISUAL_ORDER):
        raise RuntimeError(
            f"截图仅识别到 {len(detected_rows)} 个连续任务卡片，"
            f"预期至少 {len(TASK_VISUAL_ORDER)} 个"
        )

    row_profiles = [
        compute_task_title_profile(
            image_width,
            image_height,
            channels,
            rows,
            y_fraction,
        )
        for y_fraction in detected_rows
    ]
    expected_profiles = [TASK_TITLE_PROFILES[name] for name in TASK_VISUAL_ORDER]
    task_count = len(TASK_VISUAL_ORDER)
    best_start = min(
        range(len(detected_rows) - task_count + 1),
        key=lambda start: sum(
            sum(abs(actual - expected) for actual, expected in zip(row_profile, profile))
            / len(profile)
            for row_profile, profile in zip(
                row_profiles[start : start + task_count],
                expected_profiles,
            )
        ),
    )
    task_rows = detected_rows[best_start : best_start + task_count]

    observed_profiles = dict(zip(TASK_VISUAL_ORDER, row_profiles[best_start : best_start + task_count]))
    validate_task_title_profiles(observed_profiles)

    return {
        task_name: {
            "state": classify_task_button_pixels(
                image_width,
                image_height,
                channels,
                rows,
                task_rows[index],
            ),
            "y_fraction": task_rows[index],
        }
        for index, task_name in enumerate(TASK_VISUAL_ORDER)
    }


def compute_task_title_profile(image_width, image_height, channels, rows, y_fraction):
    x1 = int(image_width * 0.08)
    x2 = int(image_width * 0.52)
    y1 = int(image_height * (y_fraction - 0.035))
    y2 = int(image_height * (y_fraction + 0.035))
    profile = []

    for column in range(32):
        column_start = x1 + (x2 - x1) * column // 32
        column_end = x1 + (x2 - x1) * (column + 1) // 32
        dark = total = 0
        for y in range(max(0, y1), min(image_height, y2)):
            row = rows[y]
            for x in range(max(0, column_start), min(image_width, column_end)):
                index = x * channels
                red, green, blue = row[index], row[index + 1], row[index + 2]
                total += 1
                if red < 100 and green < 100 and blue < 100:
                    dark += 1
        profile.append(round(100 * dark / total) if total else 0)

    return tuple(profile)


def validate_task_title_profiles(observed_profiles):
    mismatches = []
    for task_name, expected in TASK_TITLE_PROFILES.items():
        observed = observed_profiles.get(task_name)
        if observed is None or len(observed) != len(expected):
            mismatches.append(f"{task_name}=missing")
            continue
        distance = sum(abs(actual - target) for actual, target in zip(observed, expected)) / len(expected)
        if distance > TASK_TITLE_PROFILE_MAX_DISTANCE:
            mismatches.append(f"{task_name}=distance:{distance:.2f}")

    if mismatches:
        raise RuntimeError(
            "截图中的任务标题与已验证的编年史任务页不一致："
            + ", ".join(mismatches)
        )


def verify_chronicle_tasks_completed(cli, vmindex):
    log("复核四项 DNF助手 App 行为任务是否均已领取")
    first = capture_visual_task_states(cli, vmindex)
    time.sleep(1)
    second = capture_visual_task_states(cli, vmindex)

    incomplete = {}
    for task_name in TASK_VISUAL_ORDER:
        states = (first[task_name]["state"], second[task_name]["state"])
        if states != ("done", "done"):
            incomplete[task_name] = states

    if incomplete:
        details = ", ".join(
            f"{task_name}={states[0]}/{states[1]}"
            for task_name, states in incomplete.items()
        )
        log(f"四项任务未能连续两次确认已领取：{details}")
        return False

    log("已连续两次确认四项 DNF助手 App 行为任务均为已领取")
    return True


def read_png_rgb(path):
    if QImage is not None:
        # Qt is already a Windows dependency. Keep the backing bytes alive
        # independently of QImage and expose the same RGB(A) row interface.
        image = QImage(str(path), "PNG")
        if image.isNull():
            raise ValueError(f"无法读取 PNG 截图：{path}")
        image = image.convertToFormat(QImage.Format_RGBA8888)
        data = memoryview(image.constBits().asstring(image.byteCount()))
        stride = image.bytesPerLine()
        rows = [data[i : i + stride] for i in range(0, len(data), stride)]
        return image.width(), image.height(), 4, rows

    return read_png_rgb_python(path)


def read_png_rgb_python(path):
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path} 不是 PNG 文件")

    pos = 8
    width = height = bit_depth = color_type = None
    compressed = bytearray()

    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_data = data[pos + 8 : pos + 8 + length]
        pos += 12 + length

        if chunk_type == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", chunk_data)
            if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
                raise ValueError(f"不支持的 PNG 格式：bit_depth={bit_depth}, color_type={color_type}, interlace={interlace}")
        elif chunk_type == b"IDAT":
            compressed.extend(chunk_data)
        elif chunk_type == b"IEND":
            break

    if width is None or height is None:
        raise ValueError(f"{path} 缺少 IHDR")

    channels = 4 if color_type == 6 else 3
    row_size = width * channels
    raw = zlib.decompress(bytes(compressed))
    rows = []
    previous = bytearray(row_size)
    offset = 0

    for _ in range(height):
        filter_type = raw[offset]
        offset += 1
        row = bytearray(raw[offset : offset + row_size])
        offset += row_size

        for i in range(row_size):
            left = row[i - channels] if i >= channels else 0
            up = previous[i]
            up_left = previous[i - channels] if i >= channels else 0

            if filter_type == 1:
                row[i] = (row[i] + left) & 0xFF
            elif filter_type == 2:
                row[i] = (row[i] + up) & 0xFF
            elif filter_type == 3:
                row[i] = (row[i] + ((left + up) // 2)) & 0xFF
            elif filter_type == 4:
                predictor = paeth_predictor(left, up, up_left)
                row[i] = (row[i] + predictor) & 0xFF
            elif filter_type != 0:
                raise ValueError(f"不支持的 PNG filter：{filter_type}")

        rows.append(row)
        previous = row

    return width, height, channels, rows


def paeth_predictor(left, up, up_left):
    estimate = left + up - up_left
    left_distance = abs(estimate - left)
    up_distance = abs(estimate - up)
    up_left_distance = abs(estimate - up_left)

    if left_distance <= up_distance and left_distance <= up_left_distance:
        return left
    if up_distance <= up_left_distance:
        return up
    return up_left


def classify_task_button_pixels(
    image_width, image_height, channels, rows, y_fraction, x_fractions=(0.57, 0.90)
):
    x1 = int(image_width * x_fractions[0])
    # Include the gray completed-state label to the right of the black/red
    # action button. The task title itself remains outside this x range.
    x2 = int(image_width * x_fractions[1])
    y1 = int(image_height * (y_fraction - 0.032))
    y2 = int(image_height * (y_fraction + 0.032))
    total = black = red = gray = 0

    for y in range(max(0, y1), min(image_height, y2)):
        row = rows[y]
        for x in range(max(0, x1), min(image_width, x2)):
            idx = x * channels
            r, g, b = row[idx], row[idx + 1], row[idx + 2]
            total += 1

            if r < 55 and g < 55 and b < 55:
                black += 1
            elif r > 190 and g < 105 and b < 125:
                red += 1
            elif 105 <= r <= 185 and 105 <= g <= 185 and 105 <= b <= 185 and max(r, g, b) - min(r, g, b) < 24:
                gray += 1

    if total == 0:
        return "unknown"

    black_ratio = black / total
    red_ratio = red / total
    gray_ratio = gray / total

    if black_ratio > 0.09:
        return "todo"
    if red_ratio > 0.015:
        return "claim"
    if gray_ratio > 0.015:
        return "done"
    return "unknown"


def is_task_card_background(r, g, b):
    return (
        232 <= r <= 249
        and 235 <= g <= 252
        and 239 <= b <= 255
        and r <= g <= b
        and b - r <= 14
    )


def find_task_row_y_fractions(image_width, image_height, channels, rows):
    # The WebView does not reliably expose its task text through uiautomator.
    # Detect the repeated light-gray task cards instead of binding task names to
    # absolute Y coordinates, which drift when the page layout changes.
    sample_xs = [int(image_width * fraction) for fraction in (0.45, 0.50, 0.55)]
    card_rows = []
    for y, row in enumerate(rows):
        matches = 0
        for x in sample_xs:
            idx = x * channels
            if is_task_card_background(row[idx], row[idx + 1], row[idx + 2]):
                matches += 1
        if matches >= 2:
            card_rows.append(y)

    segments = []
    start = last = None
    for y in card_rows:
        if start is None:
            start = last = y
        elif y - last <= 3:
            last = y
        else:
            segments.append((start, last))
            start = last = y
    if start is not None:
        segments.append((start, last))

    min_height = image_height * 0.07
    max_height = image_height * 0.15
    centers = [
        (start + end) / 2 / image_height
        for start, end in segments
        if min_height <= end - start + 1 <= max_height
    ]

    # The actual task cards form the longest evenly spaced run. This excludes
    # similarly colored fragments inside the larger daily-signin card.
    best_run = []
    for start_index in range(len(centers)):
        run = [centers[start_index]]
        for center in centers[start_index + 1 :]:
            gap = center - run[-1]
            if 0.07 <= gap <= 0.16:
                run.append(center)
            else:
                break
        if len(run) > len(best_run):
            best_run = run

    return best_run


def find_visible_claim_buttons(image_width, image_height, channels, rows):
    x1 = int(image_width * 0.48)
    x2 = int(image_width * 0.72)
    y1 = int(image_height * 0.34)
    y2 = int(image_height * 0.91)
    red_rows = []

    for y in range(y1, y2):
        red_pixels = 0
        for x in range(x1, x2):
            idx = x * channels
            r, g, b = rows[y][idx], rows[y][idx + 1], rows[y][idx + 2]
            if r > 190 and g < 115 and b < 135:
                red_pixels += 1

        if red_pixels >= max(6, int((x2 - x1) * 0.035)):
            red_rows.append(y)

    segments = []
    start = last = None
    for y in red_rows:
        if start is None:
            start = last = y
        elif y - last <= 3:
            last = y
        else:
            segments.append((start, last))
            start = last = y

    if start is not None:
        segments.append((start, last))

    button_y_values = []
    for start, end in segments:
        height = end - start + 1
        center_y = (start + end) / 2

        # A claim button has red text and/or red rounded border in this right-side region.
        # Ignore tiny decorative red marks and near-bottom floating controls.
        if height < 8 or center_y > image_height * 0.90:
            continue

        y_fraction = center_y / image_height
        if all(abs(y_fraction - existing) > 0.035 for existing in button_y_values):
            button_y_values.append(y_fraction)

    return sorted(button_y_values)


def read_reward_page(cli, vmindex, first_page):
    pixels = read_png_rgb(capture_screen(cli, vmindex))
    card_rows = find_task_row_y_fractions(*pixels)
    if first_page:
        visual_task_states(*pixels)
    elif not card_rows:
        raise RuntimeError("奖励扫描时未找到任务卡片，无法确认是否还有奖励")
    buttons = find_visible_claim_buttons(*pixels)
    if any(not any(abs(y - row) < 0.035 for row in card_rows) for y in buttons):
        raise RuntimeError("领取标记与任务卡片未对齐，停止点击并重新确认页面")
    # Exclude the system clock and the animated overscroll edge.
    _, height, _, rows = pixels
    signature = tuple(zlib.crc32(row) for row in rows[height // 4 : height * 19 // 20 : 8])
    return buttons, signature


def scan_reward_pages(cli, vmindex, width, height, claim, max_pages):
    claimed = unchanged = 0
    previous = None
    moved = False
    for page in range(max_pages):
        attempted = set()
        while True:
            buttons, signature = read_reward_page(cli, vmindex, page == 0)
            if not buttons:
                break
            if not claim:
                log(f"第 {page + 1} 页仍检测到 {len(buttons)} 个可领取按钮，不会关闭 DNF助手")
                return False
            y = buttons[0]
            if len(attempted) >= 20 or any(abs(y - seen) < 0.02 for seen in attempted):
                raise RuntimeError(f"当前页 y={y:.3f} 仍有可领取按钮，无法确认奖励已领取")
            attempted.add(y)
            log(f"领取当前页可见奖励：y={y:.3f}")
            tap_fraction(cli, vmindex, width, height, 0.648, y)
            finish_claim_dialogs(cli, vmindex, width, height)
            claimed += 1

        # A single swipe can be swallowed by a WebView. Require two unchanged
        # screens, and always inspect the new frame for rewards before stopping.
        if previous == signature:
            unchanged += 1
            if unchanged >= 2:
                break
        elif previous is not None:
            moved = True
            unchanged = 0
        previous = signature
        if page + 1 < max_pages:
            swipe_fraction(cli, vmindex, width, height, 0.5, 0.86, 0.5, 0.50, 500)
            time.sleep(0.45)

    if claim and moved and not claimed:
        restore_task_rows(cli, vmindex, width, height)
    return claimed if claim else True


def daily_signin_today_checked_pixels(image_width, image_height, channels, rows, y_fraction):
    # Today's cell is pink. After claiming, its two-character label becomes a
    # single connected checkmark and the claim button disappears completely.
    sample_y = int(image_height * (y_fraction + 0.145))
    if sample_y >= image_height:
        return False
    pink_segments = []
    for x in range(int(image_width * 0.09), int(image_width * 0.90)):
        index = x * channels
        red, green, blue = rows[sample_y][index : index + 3]
        if red > 220 and 100 < green < 190 and 100 < blue < 205 and red - green > 55:
            if pink_segments and x - pink_segments[-1][1] <= 3:
                pink_segments[-1][1] = x
            else:
                pink_segments.append([x, x])

    for left, right in pink_segments:
        if not image_width * 0.07 <= right - left + 1 <= image_width * 0.13:
            continue
        dark_pixels = set()
        for y in range(
            int(image_height * (y_fraction + 0.15)),
            min(image_height, int(image_height * (y_fraction + 0.176))),
        ):
            for x in range(left, right + 1):
                index = x * channels
                if max(rows[y][index : index + 3]) < 100:
                    dark_pixels.add((x, y))

        while dark_pixels:
            pending = [dark_pixels.pop()]
            component = []
            while pending:
                x, y = pending.pop()
                component.append((x, y))
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    neighbor = (x + dx, y + dy)
                    if neighbor in dark_pixels:
                        dark_pixels.remove(neighbor)
                        pending.append(neighbor)
            mark_width = max(x for x, _ in component) - min(x for x, _ in component) + 1
            mark_height = max(y for _, y in component) - min(y for _, y in component) + 1
            if mark_width >= image_width * 0.035 and mark_height >= image_height * 0.01:
                return True
    return False


class SigninNotVisible(RuntimeError):
    pass


def find_daily_signin_state_pixels(image_width, image_height, channels, rows):
    # Locate the actual title so a retained scroll position cannot redirect the
    # daily claim to a different task. Ignore the separate partner-state label.
    title_rows = []
    for y in range(int(image_height * 0.04), int(image_height * 0.80)):
        dark = 0
        row = rows[y]
        for x in range(int(image_width * 0.10), int(image_width * 0.32)):
            index = x * channels
            if row[index] < 100 and row[index + 1] < 100 and row[index + 2] < 100:
                dark += 1
        if dark >= image_width * 0.015:
            title_rows.append(y)

    segments = []
    for y in title_rows:
        if segments and y - segments[-1][1] <= 4:
            segments[-1][1] = y
        else:
            segments.append([y, y])

    matches = []
    for start, end in segments:
        if not image_height * 0.010 <= end - start + 1 <= image_height * 0.04:
            continue
        y_fraction = (start + end) / 2 / image_height
        profile = compute_task_title_profile(
            image_width, image_height, channels, rows, y_fraction
        )
        distance = sum(
            abs(actual - expected)
            for actual, expected in zip(profile, DAILY_SIGNIN_TITLE_PROFILE)
        ) / len(DAILY_SIGNIN_TITLE_PROFILE)
        if distance <= TASK_TITLE_PROFILE_MAX_DISTANCE:
            matches.append((distance, y_fraction))

    if not matches:
        raise SigninNotVisible("截图未能定位 DNF助手签到卡片，无法确认每日奖励状态")

    _, y_fraction = min(matches)
    state = classify_task_button_pixels(
        image_width, image_height, channels, rows, y_fraction,
        x_fractions=(0.57, 0.735),
    )
    if state == "unknown" and daily_signin_today_checked_pixels(
        image_width, image_height, channels, rows, y_fraction
    ):
        state = "done"
    return {"state": state, "y_fraction": y_fraction}


def capture_daily_signin_state(cli, vmindex):
    pixels = read_png_rgb(capture_screen(cli, vmindex))
    return find_daily_signin_state_pixels(*pixels)


def claim_daily_signin_reward(cli, vmindex, width, height, state=None):
    if state is None:
        state = capture_daily_signin_state(cli, vmindex)
    if state["state"] == "done":
        log("已确认 DNF助手签到奖励已领取")
        return 0
    if state["state"] != "claim":
        raise RuntimeError(f"DNF助手签到状态未确认，当前状态={state['state']}")

    for attempt in range(2):
        log(f"领取 DNF助手每日签到奖励，第 {attempt + 1}/2 次")
        tap_fraction(cli, vmindex, width, height, 0.675, state["y_fraction"])
        finish_claim_dialogs(cli, vmindex, width, height)
        state = capture_daily_signin_state(cli, vmindex)
        if state["state"] == "done":
            log("已复核 DNF助手每日签到奖励领取成功")
            return 1
        if state["state"] != "claim":
            break

    raise RuntimeError("DNF助手每日签到点击领取后仍未确认成功")


def restore_task_rows(cli, vmindex, width, height):
    try:
        return wait_for_task_rows(cli, vmindex, width, height, timeout=2)
    except RuntimeError:
        return open_chronicle_task_list(cli, vmindex, width, height)


def check_daily_signin(cli, vmindex, width, height, claim):
    # Most layouts show today's cell above all four tasks. On longer lists
    # scroll up only until the actual title is visible, then restore the list.
    for attempt in range(5):
        try:
            state = capture_daily_signin_state(cli, vmindex)
        except SigninNotVisible:
            if attempt == 4:
                raise
            swipe_fraction(cli, vmindex, width, height, 0.5, 0.30, 0.5, 0.85, 500)
            time.sleep(0.45)
            continue
        result = claim_daily_signin_reward(cli, vmindex, width, height, state) if claim else state["state"] == "done"
        if attempt or (claim and result):
            restore_task_rows(cli, vmindex, width, height)
        return result


def claim_all_chronicle_rewards(cli, vmindex, width, height, max_pages=6):
    log("开始扫描并领取编年史任务页全部可见奖励")
    total_claimed = check_daily_signin(cli, vmindex, width, height, claim=True)
    total_claimed += scan_reward_pages(cli, vmindex, width, height, claim=True, max_pages=max_pages)
    log(f"编年史任务页奖励扫描完成，本次领取 {total_claimed} 个")
    return total_claimed


def verify_no_claimable_chronicle_rewards(cli, vmindex, width, height, max_pages=6):
    log("复核编年史任务页是否仍有可领取奖励")
    if not check_daily_signin(cli, vmindex, width, height, claim=False):
        log("DNF助手签到尚未确认已领取，不会关闭 DNF助手")
        return False
    if not scan_reward_pages(cli, vmindex, width, height, claim=False, max_pages=max_pages):
        return False
    log("已确认编年史任务页没有待领取奖励")
    return True


def stop_dnf_helper_app(cli, vmindex, timeout_seconds=15):
    log("全部奖励已确认领取，关闭 MuMu 中的 DNF助手 App")
    force_stop_app(cli, vmindex, DNF_HELPER_PACKAGE)
    deadline = time.time() + timeout_seconds
    last_raw = ""

    while time.time() < deadline:
        last_raw = app_info(cli, vmindex, DNF_HELPER_PACKAGE)
        if parse_app_state(last_raw) == "stopped":
            log("DNF助手 App 已关闭，MuMu 模拟器保持运行")
            return
        time.sleep(1)

    raise RuntimeError(
        "DNF助手 App 未能确认关闭，"
        f"应用状态：{last_raw.strip() or '<empty>'}"
    )


def current_dnf_activity(cli, vmindex):
    raw = adb_shell(cli, vmindex, "dumpsys window", timeout=4, check=False)
    match = re.search(r"mCurrentFocus=.*?" + re.escape(DNF_HELPER_PACKAGE) + r"/([\w.]+)", raw)
    return match.group(1) if match else None


def home_shortcut(root):
    if root is None:
        return None
    node = find_visible_text_node(root, "编年有礼", resource_id=f"{DNF_HELPER_PACKAGE}:id/access_title")
    return node_center(node) if node is not None else None


def open_chronicle_task_list(cli, vmindex, width, height, launch_first=True):
    log("打开 DNF助手编年史任务页" + ("（冷启动）" if launch_first else "（从主页返回）"))
    if launch_first:
        root = open_dnf_home_fresh(cli, vmindex)
    else:
        root = dismiss_startup_update_dialog(cli, vmindex, return_root=True)
    center = home_shortcut(root)
    if center:
        tap(cli, vmindex, *center)
    else:
        tap_dnf_home_tab(cli, vmindex, width, height)
        tap_fraction(cli, vmindex, width, height, 0.133, 0.128)
    time.sleep(1)

    if current_dnf_activity(cli, vmindex) == DNF_HELPER_MAIN_ACTIVITY:
        # A transient overlay may have consumed the first tap. Re-locate
        # the actual shortcut before retrying, never tap a stale coordinate.
        root = dismiss_startup_update_dialog(cli, vmindex, return_root=True)
        center = home_shortcut(root)
        if center and current_dnf_activity(cli, vmindex) == DNF_HELPER_MAIN_ACTIVITY:
            log("仍在主页，重新点击已确认的编年有礼入口")
            tap(cli, vmindex, *center)
            time.sleep(1)

    try:
        return wait_for_task_rows(cli, vmindex, width, height, timeout=8)
    except RuntimeError as exc:
        if not launch_first or current_dnf_activity(cli, vmindex) != DNF_HELPER_WEBVIEW_ACTIVITY:
            raise
        log(f"未能直接定位任务，恢复页面滚动位置：{exc}")

    # Old versions can retain an arbitrary scroll offset across launches.
    for _ in range(4):
        swipe_fraction(cli, vmindex, width, height, 0.5, 0.30, 0.5, 0.85, 500)
        time.sleep(0.45)
        try:
            if capture_daily_signin_state(cli, vmindex)["y_fraction"] > 0.45:
                break
        except RuntimeError:
            continue
    swipe_to_tasks(cli, vmindex, width, height)
    try:
        return wait_for_task_rows(cli, vmindex, width, height, timeout=2, allow_scroll=False)
    except RuntimeError as exc:
        log(f"截图无法确认完整任务行，尝试页面结构：{exc}")
        return read_task_rows_from_ui(cli, vmindex, width, height)


def return_to_task_list(cli, vmindex, width, height, from_detail=False):
    # Never send a second Back to a task list that was restored by the first.
    back(cli, vmindex, delay=0.7)
    activity = current_dnf_activity(cli, vmindex)
    if from_detail and activity and activity not in (DNF_HELPER_MAIN_ACTIVITY, DNF_HELPER_WEBVIEW_ACTIVITY):
        back(cli, vmindex, delay=0.7)
        activity = current_dnf_activity(cli, vmindex)
    if activity == DNF_HELPER_MAIN_ACTIVITY:
        return open_chronicle_task_list(cli, vmindex, width, height, launch_first=False)
    if activity == DNF_HELPER_WEBVIEW_ACTIVITY:
        return wait_for_task_rows(cli, vmindex, width, height, timeout=3)
    raise RuntimeError("跨页返回后未找到编年史或 DNF 助手主页")


def has_reward_overlay(image_width, image_height, channels, rows):
    # WebView buttons are often absent from the accessibility tree. Verify
    # a bright panel over a dim backdrop before using the legacy tap points.
    def bright_fraction(x1, x2, y1, y2):
        light = total = 0
        for y in range(int(image_height * y1), int(image_height * y2), 5):
            row = rows[y]
            for x in range(int(image_width * x1), int(image_width * x2), 5):
                i = x * channels
                total += 1
                if min(row[i], row[i + 1], row[i + 2]) > 205:
                    light += 1
        return light / max(1, total)

    return (
        bright_fraction(0.25, 0.75, 0.40, 0.57) > 0.4
        and bright_fraction(0.02, 0.98, 0.12, 0.28) < 0.25
        and bright_fraction(0.02, 0.98, 0.72, 0.88) < 0.25
    )


def finish_claim_dialogs(cli, vmindex, width, height):
    time.sleep(0.8)
    root = dismiss_startup_update_dialog(cli, vmindex, return_root=True)

    # 普通任务可能直接弹“获得奖励”。能读到文字时优先点实际按钮。
    # 仅第一帧可以使用刚读取的页面结构，点击后必须以新画面为准。
    for x, y in ((0.668, 0.584), (0.5, 0.595)):
        pixels = read_png_rgb(capture_screen(cli, vmindex))
        if looks_like_update_dialog_pixels(*pixels):
            raise RuntimeError("领取时仍有版本更新提示，停止点击")
        overlay = has_reward_overlay(*pixels)
        if not overlay and find_task_row_y_fractions(*pixels):
            return
        button = None
        if root is not None:
            if has_exact_ui_text(root, "奖励确认领取"):
                button = find_visible_text_node(root, "确认")
            elif has_exact_ui_text(root, "获得奖励"):
                button = find_visible_text_node(root, "知道了")
        if button is not None:
            tap(cli, vmindex, *node_center(button))
        elif overlay:
            tap_fraction(cli, vmindex, width, height, x, y)
        else:
            raise RuntimeError("未确认领奖弹窗或任务列表，停止点击")
        root = None
        time.sleep(0.8)


def browse_one_content(cli, vmindex, width, height):
    # Enter through the task button and retain the reading time for credit.
    time.sleep(6)
    tap_fraction(cli, vmindex, width, height, 0.278, 0.375)
    time.sleep(12)
    swipe_fraction(cli, vmindex, width, height, 0.5, 0.875, 0.5, 0.52, 600)
    time.sleep(5)
    return return_to_task_list(cli, vmindex, width, height, from_detail=True)


def enter_circle_detail(cli, vmindex, width, height):
    time.sleep(6)
    tap_fraction(cli, vmindex, width, height, 0.37, 0.63)
    time.sleep(10)
    return return_to_task_list(cli, vmindex, width, height, from_detail=True)


def view_region_ranking(cli, vmindex, width, height):
    time.sleep(7)
    return return_to_task_list(cli, vmindex, width, height)


def share_weekly_report(cli, vmindex, width, height):
    time.sleep(3)
    for attempt in range(2):
        try:
            root = dump_ui(cli, vmindex, attempts=1, command_timeout=6)
        except RuntimeError:
            if attempt:
                raise
        else:
            share_node = find_visible_text_node(
                root, "分享", resource_id=f"{DNF_HELPER_PACKAGE}:id/funcation"
            )
            if share_node is not None:
                break
        if attempt:
            raise RuntimeError("周报页未找到顶部分享按钮")
        time.sleep(2)

    tap(cli, vmindex, *node_center(share_node))
    time.sleep(3)
    # 打开分享面板即满足任务条件，不选择联系人或平台。
    back(cli, vmindex, delay=1)
    return return_to_task_list(cli, vmindex, width, height)


def enter_weekly_topic(cli, vmindex, width, height):
    log("执行：每周浏览话题详细页")
    reset_to_home(cli, vmindex)
    run_am_start(cli, vmindex, DNF_HELPER_TOPIC_ACTIVITY, {"id": 403443, "name": "编年7月组队"})

    tap_fraction(cli, vmindex, width, height, 0.5, 0.394)
    time.sleep(10)
    back(cli, vmindex, count=2, delay=1.5)


def tap_task_row(cli, vmindex, width, height, row):
    if "center" in row:
        tap(cli, vmindex, *row["center"])
    else:
        tap_fraction(cli, vmindex, width, height, TASK_ACTION_X_FRACTION, row["y_fraction"])


def refresh_after_action(cli, vmindex, width, height, name, previous, read_rows):
    # Give asynchronous rewards a chance to arrive before restarting the App.
    try:
        rows = read_rows()
        if rows[name]["state"] in (previous, "unknown"):
            time.sleep(1)
            rows = capture_visual_task_states(cli, vmindex)
        if rows[name]["state"] not in (previous, "unknown"):
            return rows
        log(f"{name} 页面状态未更新，重新进入核对")
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        log(f"{name} 未能在原页确认，重新进入核对：{exc}")
    return open_chronicle_task_list(cli, vmindex, width, height)


def run_chronicle_task_safely(task_name, task, cli, vmindex, width, height, rows):
    args = cli, vmindex, width, height
    try:
        if rows is None:
            rows = open_chronicle_task_list(*args)
        if rows[task_name]["state"] == "done":
            log(f"跳过：{task_name} 已领取")
            return rows
        if rows[task_name]["state"] == "todo":
            log(f"执行：{task_name}")
            tap_task_row(*args, rows[task_name])
            rows = refresh_after_action(*args, task_name, "todo", lambda: task(*args))
        if rows[task_name]["state"] == "claim":
            log(f"领取任务奖励：{task_name}")
            tap_task_row(*args, rows[task_name])
            finish_claim_dialogs(*args)
            rows = refresh_after_action(*args, task_name, "claim", lambda: wait_for_task_rows(*args, timeout=3))
        if rows[task_name]["state"] != "done":
            raise RuntimeError(f"未确认已领取，状态={rows[task_name]['state']}")
        log(f"已确认领取：{task_name}")
        return rows
    except Exception as exc:
        log(f"执行 {task_name} 时失败，将继续后续任务：{exc}")
        # A failed action can leave any page on screen. Never reuse old coordinates.
        return None


def run_chronicle_app_tasks(cli, vmindex, include_weekly_topic=False):
    log("开始执行 DNF助手 App 行为任务")
    width, height = query_screen_size(cli, vmindex)
    args = cli, vmindex, width, height
    tasks = {
        "【周】查看地区排行榜": view_region_ranking,
        "【周】分享助手周报": share_weekly_report,
        "浏览1篇内容": browse_one_content,
        "进入圈子详细页": enter_circle_detail,
    }
    rows = open_chronicle_task_list(*args)
    changed = include_weekly_topic or any(row["state"] != "done" for row in rows.values())
    pending = list(tasks)
    for attempt in range(2):
        failed = []
        while pending:
            # Claim ready rewards before following a link away from this page.
            name = next((n for n in pending if rows and rows[n]["state"] == "claim"), pending[0])
            pending.remove(name)
            task_start = time.monotonic()
            rows = run_chronicle_task_safely(name, tasks[name], *args, rows)
            elapsed = time.monotonic() - task_start
            if elapsed >= 1:
                log(f"{name} 本次耗时 {elapsed:.1f} 秒")
            if rows is None:
                failed.append(name)
        if not failed:
            break
        if attempt == 0:
            log(f"首次执行后未确认完成，将重试：{', '.join(failed)}")
            pending = failed.copy()

    if include_weekly_topic:
        log("兼容执行旧版每周话题详情任务")
        enter_weekly_topic(*args)
        rows = None

    if rows is None:
        open_chronicle_task_list(*args)
    claimed = claim_all_chronicle_rewards(*args)
    if failed:
        raise RuntimeError(f"DNF助手 App 任务未完成：{', '.join(failed)}")

    if changed or claimed:
        log("本轮有任务或奖励变化，重新加载后独立复核")
        open_chronicle_task_list(*args)
    if not verify_chronicle_tasks_completed(cli, vmindex):
        raise RuntimeError("DNF助手 App 四项行为任务未能确认全部完成")
    if not verify_no_claimable_chronicle_rewards(*args):
        raise RuntimeError("DNF助手 App 仍有待领取奖励")

    stop_dnf_helper_app(cli, vmindex)
    log("DNF助手 App 行为任务已执行完毕")


def run_chronicle_app_stage(
    cli,
    vmindex,
    startup_timeout,
    include_weekly_topic=False,
    attempts=2,
):
    started = time.monotonic()
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            log(f"开始 DNF助手 App 阶段（第 {attempt}/{attempts} 次）")
            ensure_mumu_started(cli, vmindex, startup_timeout)
            require_dnf_helper_installed(cli, vmindex)
            run_chronicle_app_tasks(cli, vmindex, include_weekly_topic)
            log(f"DNF助手 App 阶段耗时 {time.monotonic() - started:.1f} 秒（含启动与重试）")
            return
        except Exception as exc:
            last_error = exc
            log(f"DNF助手 App 阶段第 {attempt}/{attempts} 次失败：{exc}")
            if attempt < attempts:
                log("等待 5 秒后从 MuMu/App 就绪检查重新执行完整阶段")
                time.sleep(5)

    raise RuntimeError(f"DNF助手 App 阶段连续 {attempts} 次失败：{last_error}")


def run_djc_helper(timeout_seconds=2700):
    python_exe = ROOT / ".venv" / "Scripts" / "python.exe"
    if not python_exe.exists():
        python_exe = Path(sys.executable)

    log("开始运行 djc_helper 领取奖励/经验")
    pause_flag = ROOT / ".disable_pause_after_run"
    created_pause_flag = False

    if not pause_flag.exists():
        pause_flag.write_text("created by run_with_mumu_chronicle.py\n", encoding="utf-8")
        created_pause_flag = True

    process = subprocess.Popen(
        [str(python_exe), "main.py", "--no_max_console"],
        cwd=str(ROOT),
    )
    try:
        return process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        try:
            root_process = psutil.Process(process.pid)
            descendants = root_process.children(recursive=True)
            for child in descendants:
                child.terminate()
            root_process.terminate()
            _, alive = psutil.wait_procs([*descendants, root_process], timeout=5)
            for remaining in alive:
                remaining.kill()
        except psutil.Error:
            process.kill()
        raise TimeoutError(
            f"djc_helper 主流程运行超过 {timeout_seconds} 秒，已停止本次所属进程树"
        ) from exc
    finally:
        if created_pause_flag and pause_flag.exists():
            pause_flag.unlink()


def write_run_status(status):
    RUN_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = RUN_STATUS_PATH.with_suffix(".json.tmp")
    temporary_path.write_text(
        json.dumps(status, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary_path.replace(RUN_STATUS_PATH)


def finalize_run_status(status, exit_code, error=None):
    status["completed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    status["success"] = exit_code == 0
    status["exit_code"] = exit_code
    if error and not status.get("error"):
        status["error"] = error
    write_run_status(status)


def parse_args():
    parser = argparse.ArgumentParser(description="Run DNF helper chronicle app tasks in MuMu, then run djc_helper.")
    parser.add_argument("--vmindex", default="0", help="MuMu instance index, default: 0")
    parser.add_argument("--mumu-cli", default=None, help="Path to mumu-cli.exe")
    parser.add_argument("--startup-timeout", type=int, default=180, help="Seconds to wait for Android startup")
    parser.add_argument("--helper-timeout", type=int, default=2700, help="Seconds allowed for djc_helper main.py")
    parser.add_argument("--skip-app-tasks", action="store_true", help="Only run djc_helper")
    parser.add_argument("--skip-djc-helper", action="store_true", help="Only run MuMu/DNF Assistant app tasks")
    parser.add_argument("--include-weekly-topic", action="store_true", help="Also run the weekly topic detail task")
    return parser.parse_args()


def run_workflow(args):
    app_task_error = None
    status = {
        "run_id": uuid.uuid4().hex,
        "pid": os.getpid(),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "completed_at": None,
        "app_tasks": "pending",
        "djc_helper": "pending",
        "success": None,
        "exit_code": None,
        "error": None,
        "session_log": str(SESSION_LOG_PATH.relative_to(ROOT)),
    }
    write_run_status(status)

    try:
        if not args.skip_app_tasks:
            try:
                cli = find_mumu_cli(args.mumu_cli)
                log(f"使用 MuMu CLI：{cli}")
                run_chronicle_app_stage(
                    cli,
                    args.vmindex,
                    args.startup_timeout,
                    args.include_weekly_topic,
                )
                status["app_tasks"] = "succeeded"
            except Exception as exc:
                app_task_error = exc
                status["app_tasks"] = "failed"
                status["error"] = f"MuMu/DNF助手 App 阶段失败：{exc}"
                log(f"MuMu/DNF助手 App 阶段失败：{exc}")
        else:
            status["app_tasks"] = "skipped"
            log("跳过 MuMu/DNF助手 App 行为任务")
        write_run_status(status)

        if not args.skip_djc_helper:
            try:
                helper_exit_code = run_djc_helper(args.helper_timeout)
            except Exception as exc:
                helper_exit_code = 1
                status["djc_helper"] = "failed"
                status["error"] = status["error"] or f"djc_helper 启动失败：{exc}"
                log(f"djc_helper 阶段失败：{exc}")
            else:
                status["djc_helper"] = "succeeded" if helper_exit_code == 0 else "failed"
                if helper_exit_code != 0 and not status["error"]:
                    status["error"] = f"djc_helper 返回退出码 {helper_exit_code}"
        else:
            helper_exit_code = 0
            status["djc_helper"] = "skipped"
            log("跳过 djc_helper")
    except KeyboardInterrupt:
        finalize_run_status(status, 130, "等待或执行流程时收到中断信号")
        raise
    except Exception as exc:
        finalize_run_status(status, 1, f"完整流程发生未处理异常：{exc}")
        raise

    exit_code = helper_exit_code or (1 if app_task_error else 0)
    finalize_run_status(status, exit_code)

    if exit_code == 0:
        completed_stages = [
            name
            for name, state in (
                ("App 行为任务", status["app_tasks"]),
                ("djc_helper", status["djc_helper"]),
            )
            if state == "succeeded"
        ]
        log(f"完整流程验证成功：{'、'.join(completed_stages)}已完成")
    else:
        log(f"完整流程未通过，退出码={exit_code}，详情见状态文件 {RUN_STATUS_PATH}")
    return exit_code


def main():
    global SESSION_LOG_ENABLED
    SESSION_LOG_ENABLED = True
    args = parse_args()

    try:
        mutex = acquire_single_instance_mutex()
    except RuntimeError as exc:
        log(str(exc))
        return 2

    try:
        return run_workflow(args)
    except KeyboardInterrupt:
        log("收到中断信号，已退出完整流程")
        return 130
    finally:
        release_single_instance_mutex(mutex)


if __name__ == "__main__":
    raise SystemExit(main())
