"""在模拟器上把手机 App 从登录用到报告：写到一半被结束、后台通知、点通知打开、复制分享保存、键盘、重新打开。

由 .github/workflows/mobile-app.yml 运行，服务端是 app_stack.py。模型服务是假的，不花钱。
用法：python tests/app_check.py <调试包> <证书> <截图目录>。只在一次性的模拟器上运行，它会改系统的证书和设置。
"""

from __future__ import annotations

import json
import re
import sqlite3
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from xml.etree import ElementTree

from websockets.sync.client import connect

from app_stack import PASSWORD, PORT

APP = "io.mirofish.studio"
APK, CERTIFICATE, SHOTS = sys.argv[1], sys.argv[2], Path(sys.argv[3])
OTHER = "食堂调价"
QUESTION = "推演这项教务改革在学生群体中的舆论走向。"
MATERIAL = "某高校计划调整选课与考核制度。学生会收集了学生意见，周教授对方案作了说明，林岚等同学在论坛发帖表达关切。\n" * 8


def step(text: str) -> None:
    print(f"\n######## {text}", flush=True)


def adb(*args: str, timeout: float = 60, fails: bool = False) -> str:
    done = subprocess.run(["adb", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if done.returncode and not fails:
        raise RuntimeError(f"adb {' '.join(args)}：{done.stderr or done.stdout}")
    return done.stdout.strip()


def shell(command: str, **options) -> str:
    return adb("shell", command, **options)


def until(what: str, check, seconds: float = 30):
    deadline, last = time.monotonic() + seconds, None
    while True:
        try:
            if value := check():
                return value
        except (RuntimeError, OSError, subprocess.TimeoutExpired, ElementTree.ParseError) as error:
            last = error
        if time.monotonic() > deadline:
            raise AssertionError(f"等了 {seconds} 秒：{what}（{last}）")
        time.sleep(0.5)


def in_front() -> bool:
    return bool(re.search(rf"mCurrentFocus=.*{APP}/", shell("dumpsys window")))


def insist(what: str, act, check):
    """点一下，没反应就再点。系统自己的窗口或键盘还在收起时，点击会被它丢掉，人也会再点一次。"""
    act()
    for _ in range(2):
        try:
            return until(what, check, 12)
        except AssertionError:
            if in_front():   # 不在前面就是窗口已经出来了，只是慢，接着等
                print(f"没反应，再点一次：{what}", flush=True)
                act()
    return until(what, check, 12)


def screen(*options: str) -> bytes:
    """截图。系统忙不过来时偶尔给回空的，再截一次。"""
    return until("截图", lambda: subprocess.run(["adb", "exec-out", "screencap", *options], capture_output=True, timeout=60).stdout)


def shot(name: str) -> None:
    shot.count = getattr(shot, "count", 0) + 1
    (SHOTS / f"{shot.count:02d}-{name}.png").write_bytes(screen("-p"))


def rooted() -> bool:
    # 切换身份时连接会断，有时比回答还早
    try:
        if shell("id -u", timeout=20) == "0":
            return True
        adb("root", timeout=20)
    except (RuntimeError, subprocess.TimeoutExpired):
        pass
    return False


# ---- 系统界面：权限对话框、通知栏、分享、文件选择器 ----

def texts() -> list[tuple[str, int, int]]:
    shell("uiautomator dump /sdcard/ui.xml")
    found = []
    for node in ElementTree.fromstring(adb("exec-out", "cat", "/sdcard/ui.xml")).iter("node"):
        left, top, right, bottom = map(int, re.findall(r"-?\d+", node.get("bounds")))
        for text in {node.get("text"), node.get("content-desc")} - {"", None}:
            found.append((text.strip(), (left + right) // 2, (top + bottom) // 2))
    return found


def see(*wanted: str, seconds: float = 30) -> tuple[str, int, int]:
    low = {text.lower() for text in wanted}
    return until(f"屏幕上出现 {wanted}", lambda: next((n for n in texts() if n[0].lower() in low), None), seconds)


def press(*wanted: str, seconds: float = 30) -> None:
    _, x, y = see(*wanted, seconds=seconds)
    shell(f"input tap {x} {y}")


def bar(kind: str) -> tuple[int, int] | None:
    """状态栏、导航栏或键盘占的上下边。各版本安卓叫法不同。"""
    names = {"top": "ITYPE_STATUS_BAR|statusBars", "bottom": "ITYPE_NAVIGATION_BAR|navigationBars", "keyboard": "ITYPE_IME|ime"}[kind]
    box = r"\[-?\d+,(-?\d+)\]\[-?\d+,(-?\d+)\]"
    for frame in re.finditer(rf"type=(?:{names}) frame={box}(?: visibleFrame=\S+)? visible=true", shell("dumpsys window")):
        if frame[1] != frame[2]:
            return int(frame[1]), int(frame[2])
    assert kind == "keyboard", f"系统里查不到 {names} 的位置"
    return None


# ---- 网页里的界面 ----

SPOT = """async (selector, text) => {
  const found = () => [...document.querySelectorAll(selector)].reverse().find(e =>
    e.getClientRects().length && !e.disabled && e.innerText.trim().startsWith(text))
  let e = found()
  if (!e) return null
  e.scrollIntoView({ block: 'center', behavior: 'instant' })
  const place = () => { const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2] }
  const before = place()
  await new Promise(done => setTimeout(done, 150))
  const [x, y] = place()
  if (x !== before[0] || y !== before[1] || found() !== e || !e.contains(document.elementFromPoint(x, y))) return null
  return [x * devicePixelRatio, y * devicePixelRatio]
}"""


class Page:
    def __init__(self):
        def target():
            process = shell(f"pidof {APP}").split()[0]
            adb("forward", "tcp:9333", f"localabstract:webview_devtools_remote_{process}")
            with urllib.request.urlopen("http://127.0.0.1:9333/json", timeout=5) as answer:
                return next((p["webSocketDebuggerUrl"] for p in json.load(answer) if p["url"].startswith("https://localhost")), None)

        # 旧网页组件收到心跳就会断开
        self.socket = connect(until("App 的页面", target, 60), max_size=None, proxy=None, ping_interval=None)
        self.count = 0
        self.left, self.top = 0, 0
        until("页面画出来", lambda: self.js("document.querySelector('#app')?.children.length"))
        self.left, self.top = until("网页在屏幕上的位置", self.corner)

    @staticmethod
    def corner():
        shell("uiautomator dump /sdcard/ui.xml")
        for node in ElementTree.fromstring(adb("exec-out", "cat", "/sdcard/ui.xml")).iter("node"):
            if node.get("class") == "android.webkit.WebView":
                return tuple(map(int, re.findall(r"-?\d+", node.get("bounds"))[:2]))

    def call(self, method: str, **params):
        self.count += 1
        self.socket.send(json.dumps({"id": self.count, "method": method, "params": params}))
        while True:
            answer = json.loads(self.socket.recv(timeout=30))
            if answer.get("id") == self.count:
                if "error" in answer:
                    raise RuntimeError(f"{method}：{answer['error']}")
                return answer["result"]

    def js(self, source: str):
        result = self.call("Runtime.evaluate", expression=source, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in result:
            raise RuntimeError(json.dumps(result["exceptionDetails"], ensure_ascii=False)[:600])
        return result["result"].get("value")

    def run(self, function: str, *args):
        return self.js(f"({function})({', '.join(json.dumps(a) for a in args)})")

    def shows(self, text: str) -> bool:
        return self.run("t => document.body.innerText.includes(t)", text)

    def says(self, text: str, seconds: float = 30) -> None:
        until(f"页面出现“{text}”", lambda: self.shows(text), seconds)

    def tap(self, selector: str, text: str = "", seconds: float = 30) -> None:
        """用手指点：先滚到中间，等它停下来，并确认没有被别的东西挡住。"""
        until("系统的窗口收起来", in_front)
        x, y = until(f"可以点 {selector} {text}", lambda: self.run(SPOT, selector, text), seconds)
        shell(f"input tap {round(x) + self.left} {round(y) + self.top}")

    def fill(self, selector: str, value) -> None:
        until(f"可以填 {selector}", lambda: self.run("""(selector, value) => {
          const e = document.querySelector(selector)
          if (!e) return false
          e.value = value; e.dispatchEvent(new Event('input', { bubbles: true })); return true }""", selector, value))

    def edges(self, selector: str) -> tuple[float, float]:
        """一个元素在屏幕上的上下边。"""
        top, bottom = self.run("""selector => { const r = document.querySelector(selector).getBoundingClientRect()
          return [r.top * devicePixelRatio, r.bottom * devicePixelRatio] }""", selector)
        return top + self.top, bottom + self.top


COVERED: list[str] = []


def clear_of_bars(page: Page, what: str, top: str = "", bottom: str = "") -> None:
    """标题不能被状态栏挡住，底部的按钮不能被导航栏或键盘挡住。先记下来，最后一起报。"""
    for selector, kind, name in ((top, "top", "状态栏"), (bottom, "keyboard", "键盘"), (bottom, "bottom", "导航栏")):
        if not selector or not (limit := bar(kind)):
            continue
        upper, lower = page.edges(selector)
        covered = upper < limit[1] - 1 if kind == "top" else lower > limit[0] + 1
        print(f"{what}：{selector} 在 {upper:.0f}–{lower:.0f}，{name}在 {limit[0]}–{limit[1]}{'，被挡住' if covered else ''}")
        if covered:
            COVERED.append(f"{what}的 {selector} 被{name}挡住")


def contrast(top: int, bottom: int) -> tuple[int, int]:
    """屏幕上这一条里最暗和最亮的地方。"""
    raw = screen()
    width, height = struct.unpack("<II", raw[:8])
    strip = raw[len(raw) - width * height * 4 + 1::4][top * width:bottom * width]
    return min(strip), max(strip)


def legible(what: str) -> None:
    """状态栏和导航栏上的图标要和底色分得开。App 刚打开时，系统过一会儿才把图标重画成深色。"""
    for kind, name in (("top", "状态栏"), ("bottom", "导航栏")):
        if limit := bar(kind):
            for _ in range(5):
                strip = contrast(*limit)
                if clear := max(strip) - min(strip) > 80:
                    break
                time.sleep(2)
            print(f"{what}：{name}的明暗 {min(strip)}–{max(strip)}{'' if clear else '，图标看不清'}")
            if not clear:
                COVERED.append(f"{what}的{name}图标看不清")
                print(shell(f"dumpsys window windows | grep -E 'Window #|apr=' | grep -A1 {APP}", fails=True))


def notices() -> list[str]:
    """App 现在挂着的通知：标题和内容。"""
    return [" ".join(re.findall(r"android\.(?:title|text)=String \((.*)\)", record))
            for record in shell("dumpsys notification --noredact").split("NotificationRecord(")[1:] if f"pkg={APP} " in record]


def asked() -> str:
    """App 向系统要通知权限之后，系统窗口的来龙去脉。"""
    return shell("logcat -d | grep -A2000 'act=android.content.pm.action.REQUEST_PERMISSIONS' "
                 "| grep -E 'Activity(Task)?Manager|WindowManager|AndroidRuntime' | head -40", fails=True)


def scheduled() -> str:
    """App 自己登记的后台任务、系统替它排的任务还在等什么，以及系统正忙着跑哪些。"""
    report = [shell(f"date; am get-standby-bucket {APP}; cat /data/data/{APP}/shared_prefs/watches.xml", fails=True)]
    folder = SHOTS / "workdb"
    folder.mkdir(exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        data = subprocess.run(["adb", "exec-out", "cat", f"/data/data/{APP}/no_backup/androidx.work.workdb{suffix}"], capture_output=True, timeout=60).stdout
        (folder / f"work.db{suffix}").write_bytes(data)
    with sqlite3.connect(folder / "work.db") as store:
        for table in ("SELECT id, state, initial_delay, last_enqueue_time, schedule_requested_at, run_attempt_count FROM WorkSpec", "SELECT * FROM SystemIdInfo"):
            report += [table, *map(str, store.execute(table))]
    uid = int(re.search(r"(?:userId|appId)=(\d+)", shell(f"dumpsys package {APP}"))[1]) - 10000
    lines = shell("dumpsys jobscheduler").splitlines()
    for number, line in enumerate(lines):
        if "JOB " in line and f"u0a{uid}/" in line:
            report += lines[number:number + 45]
        elif re.match(r"\s*(Pending queue|Active jobs|Concurrency)", line):
            report += lines[number:number + 60]
        elif re.search(rf"(START|STOP).*u0a{uid} ", line):
            report.append(line)
    return "\n".join(line[:260] for line in report)


def open_app() -> None:
    shell(f"am start -W -n {APP}/.MainActivity")


def leave_and_end() -> None:
    """回到桌面，然后像内存不够时那样结束进程。"""
    shell("input keyevent KEYCODE_HOME")
    time.sleep(6)   # 网页存的东西隔几秒才写进手机
    # 后台任务正在跑的那几秒系统不肯结束它，隔一会儿再来
    until("进程结束", lambda: shell(f"am kill {APP}; pidof {APP} || echo 没有了", fails=True) == "没有了", 60)


def taken_along(log: list[str]) -> bool:
    """App 最后一次被结束，是不是因为谷歌服务重启。

    网页组件一直用着谷歌服务的字体，谷歌服务重启时系统会把 App 一起结束。模拟器刚开机时常有，和 App 无关。
    """
    ends = [line for line in log if re.search(rf"ActivityManager: Killing \d+:{APP}/", line)]
    return bool(ends) and "in dying proc com.google.android.gms" in ends[-1]


def main(name: str) -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    api = int(shell("getprop ro.build.version.sdk"))
    webview = re.search(r"Current WebView package.*?\((\S+), (\d+)", shell("dumpsys webviewupdate"))
    step(f"安卓 API {api}，{webview[1]} {webview[2]}")
    until("拿到 root", rooted, 60)
    adb("install", "-r", APK, timeout=180)
    shell("logcat -G 16M", fails=True)
    if int(webview[2]) < 87:
        open_app()
        _, _, y = see("请先更新系统的网页组件", seconds=60)
        time.sleep(5)
        shot("网页组件太旧")
        dark, light = contrast(y - 10, y + 10)
        assert light - dark > 80, f"标题没有画出来：{dark}–{light}"
        return

    step("信任测试服务器的证书")   # 调试包信任用户装的证书，正式包不信任
    digest = subprocess.run(["openssl", "x509", "-subject_hash_old", "-noout", "-in", CERTIFICATE],
                            capture_output=True, text=True, check=True).stdout.strip()
    folder = "/data/misc/user/0/cacerts-added"
    shell(f"mkdir -p {folder}")
    adb("push", CERTIFICATE, f"{folder}/{digest}.0")
    shell(f"chown -R system:system {folder} && chmod 755 {folder} && chmod 644 {folder}/{digest}.0 && restorecon -R {folder}")
    adb("reverse", f"tcp:{PORT}", f"tcp:{PORT}")

    step("登录")
    open_app()
    page = Page()
    page.says("连接你的")
    clear_of_bars(page, "登录页", top=".mark")
    legible("登录页")
    page.fill("#srv", f"127.0.0.1:{PORT}")
    page.fill("#pw", "wrong-password")
    page.tap("form button", "登录")
    until("密码不对的提示", lambda: page.js("document.querySelector('.err')?.innerText"))
    shot("密码不对")
    page.fill("#pw", PASSWORD)
    page.tap("form button", "登录")
    page.says("引擎运行中", 60)
    time.sleep(1)
    shot("首页")
    clear_of_bars(page, "首页", top=".page h1", bottom=".tabbar a svg")
    legible("首页")

    def describe(name: str) -> None:
        page.tap("a.plus")
        page.fill("#nn", name)
        page.fill("#nq", QUESTION)
        page.tap("button", "粘贴文字")
        page.fill("textarea[rows='7']", MATERIAL)
        page.tap("button", "收起")

    def submit() -> None:
        page.tap("form > button")
        until("进入项目", lambda: page.js("location.hash").startswith("#/p/"), 90)

    step("新建推演")
    describe(name)
    leave_and_end()
    open_app()
    page = Page()
    page.tap("a.plus")
    page.says("接着上次没写完的内容")
    page.says(f"{len(MATERIAL)} 字")
    assert page.js("[document.querySelector('#nn').value, document.querySelector('#nq').value]") == [name, QUESTION]
    shot("新建")
    submit()
    if api >= 33:
        try:
            see("allow", "允许")
            shot("要通知权限")
            press("allow", "允许")
        except AssertionError:
            # 有一次窗口刚弹出来就被系统自己收走了。这不算回答过，开始推演时 App 要再问
            assert (events := asked()), "App 没有要通知权限"
            print(f"通知权限的窗口没留住：\n{events}", flush=True)
    until("环境准备好", lambda: page.js("document.querySelector('#rounds')?.max > 1"), 120)
    page.fill("#rounds", 6)
    page.says("预计")
    if not page.js("document.querySelector('#auto-report').checked"):
        page.tap("label.check")
    shot("准备好了")

    step("开始推演")
    page.tap("#start-run")
    page.tap(".sheet button", "开始推演")
    if api >= 33 and "POST_NOTIFICATIONS: granted=true" not in shell(f"dumpsys package {APP}"):
        press("allow", "允许")
    page.says("看实时动态", 60)
    project = page.js("location.hash")
    shot("推演中")

    step("再建一个，然后回到桌面并结束进程，等系统叫醒它，两个项目都发通知")
    describe(OTHER)
    submit()
    leave_and_end()
    begin = time.monotonic()

    def told():
        if time.monotonic() - begin > 210 and not told.shown:
            told.shown = True
            try:
                print(scheduled(), flush=True)
            except Exception as error:   # 只是帮忙查原因
                print(f"查不到后台任务的情况：{error!r}", flush=True)
        found = notices()
        return {f"{name} 报告写好了", f"{OTHER} 环境已准备好，等你开跑"} <= set(found) and found
    told.shown = False
    found = until("两个项目的通知", told, 480)
    print(f"{time.monotonic() - begin:.0f} 秒后收到：{'；'.join(filter(None, found))}")

    step("点通知打开对应的项目")
    shell("cmd statusbar expand-notifications")
    _, _, y = see("报告写好了")
    shot("通知")
    # 新版安卓把同一个 App 的几条叠成一摞，先点标题行上的箭头展开
    arrows = [(y - top, x, top) for text, x, top in texts() if text.lower() in ("expand", "展开") and 0 <= y - top < 250]
    if arrows:
        _, x, top = min(arrows)
        shell(f"input tap {x} {top}")
        time.sleep(1)
        shot("展开后")
    press("报告写好了")
    page = Page()
    until("打开这个项目", lambda: page.js("location.hash") == project)
    page.says("阅读报告")
    time.sleep(1)
    shot("从通知打开")

    step("报告：复制、分享、保存")
    page.tap("button", "阅读报告")
    page.says("保存为 Markdown")
    time.sleep(1)
    shot("报告")
    clear_of_bars(page, "报告页", top=".back")
    page.tap("button", "分享")
    until("系统的分享窗口", lambda: re.search(r"ResumedActivity.*(Chooser|Resolver)Activity", shell("dumpsys activity activities")))
    time.sleep(1)
    shot("分享")
    shell("input keyevent KEYCODE_BACK")
    insist("系统的保存窗口", lambda: page.tap("button", "保存为 Markdown"), lambda: any(name.lower() in ("save", "保存") for name, _, _ in texts()))
    shot("保存")
    press("save", "保存")
    page.says("已保存")
    saved = until("保存的文件", lambda: shell("cat /sdcard/Download/*.md"))
    insist("已复制", lambda: page.tap("button", "复制"), lambda: page.shows("已复制"))

    step("对话：键盘弹出时输入框还看得见")
    shell("settings put secure show_ime_with_hard_keyboard 1")
    page.tap("button", "进入互动")
    time.sleep(8 if api >= 33 else 1)   # 复制后左下角有几秒系统的预览
    insist("键盘弹出", lambda: page.tap("#ask"), lambda: bar("keyboard"))
    time.sleep(1)
    shot("键盘")
    clear_of_bars(page, "对话页", top=".who-bar", bottom=".composer button")
    shell("input keyevent KEYCODE_PASTE")
    pasted = until("粘贴出来的报告", lambda: page.js("document.querySelector('#ask').value"))
    plain = lambda text: re.sub(r"\s", "", text)
    assert plain(pasted) and plain(saved).startswith(plain(pasted)[:200]), (pasted[:200], saved[:200])
    page.fill("#ask", "学生最关心什么？")
    page.tap(".composer button")
    page.says("假模型的回答", 60)
    shot("回答")

    step("返回键：先收键盘，再一页一页退回，最后回到桌面")
    insist("键盘弹出", lambda: page.tap("#ask"), lambda: bar("keyboard"))
    shell("input keyevent KEYCODE_BACK")
    until("键盘收起", lambda: not bar("keyboard"))
    assert page.js("location.hash").startswith("#/chat/")
    for place, hash_ in (("报告", "#/report/"), ("项目", project), ("首页", "#/")):
        shell("input keyevent KEYCODE_BACK")
        until(f"退回{place}", lambda: page.js("location.hash").startswith(hash_), 10)
        time.sleep(1)
    shell("input keyevent KEYCODE_BACK")
    until("回到桌面", lambda: APP not in re.search(r"ResumedActivity.*", shell("dumpsys activity activities"))[0])

    step("重新打开：不用再登录；断网也能看以前的记录和报告")
    shell(f"am force-stop {APP}")
    open_app()
    page = Page()
    page.says(name)
    adb("reverse", "--remove", f"tcp:{PORT}")
    shell(f"am force-stop {APP}")
    open_app()
    page = Page()
    page.says(name)
    time.sleep(2)
    shot("断网")
    page.tap(".rec", name)
    page.tap("button", "阅读报告")
    page.says("学生群体对改革持谨慎态度")
    shot("断网看报告")
    for hash_ in (project, "#/"):
        shell("input keyevent KEYCODE_BACK")
        until("退回上一页", lambda: page.js("location.hash") == hash_, 10)
    adb("reverse", f"tcp:{PORT}", f"tcp:{PORT}")

    step("黑夜外观和横屏")
    page.tap(".tabbar a", "设置")
    page.tap(".seg button", "黑夜")
    time.sleep(1)
    shot("黑夜")
    legible("黑夜")
    shell("settings put system accelerometer_rotation 0; settings put system user_rotation 1")
    time.sleep(3)
    shot("横屏")
    shell("settings put system user_rotation 0")
    time.sleep(3)

    step("退出登录")
    page.tap("button", "退出")
    page.tap(".sheet button", "退出")
    page.says("连接你的")
    shot("退出登录")
    assert not COVERED, "；".join(COVERED)
    print("\n全部通过", flush=True)


if __name__ == "__main__":
    for project in ("教务改革", "再议教务改革"):
        try:
            main(project)
            break
        except BaseException as cause:
            log = shell("logcat -d", fails=True).splitlines()
            print("\n".join([l for l in log if re.search(r"Capacitor|chromium|mirofish|WM-|FATAL|AndroidRuntime: +at ", l)
                             and "Handling local request" not in l][-200:]), flush=True)
            try:
                shot("失败时")
            except AssertionError as error:
                print(error, flush=True)
            offline = "device offline" in str(cause)
            if project != "教务改革" or not (offline or taken_along(log)):
                raise
            print("\n" + ("和模拟器的连接断了一下" if offline else "谷歌服务重启时系统连带结束了 App") + "，从头再来一次", flush=True)
            adb("wait-for-device")
            shell(f"pm clear {APP}; logcat -c; settings put system user_rotation 0")
            COVERED.clear()
