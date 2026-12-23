#!/usr/bin/env python3
"""VAX Termux bridge — runs in Sabir's Termux, polls VAX outbound.

Usage: python3 vax_termux_bridge.py https://vax...railway.app PAIR-CODE
Only whitelisted passive commands run. No arbitrary shell, ever.
Config (device token) saved chmod 600 in ~/.vax-bridge.json
"""
import json, os, platform, re, shutil, subprocess, sys, time
import urllib.request

CONFIG = os.path.expanduser("~/.vax-bridge.json")
WHITELIST = {"whoami", "date", "ls_home", "sysinfo", "sab_tools",
             "sabport", "sabdns", "sabhead", "sabweb", "sabwho"}
TARGET_COMMANDS = {"sabport", "sabdns", "sabhead", "sabweb", "sabwho"}
TARGET_RE = re.compile(
    r"^(?=.{1,253}$)([a-zA-Z0-9-]+\.)*[a-zA-Z0-9-]+\.[a-zA-Z]{2,}$"
    r"|^\d{1,3}(\.\d{1,3}){3}$")


def post(base, path, data):
    req = urllib.request.Request(
        base.rstrip("/") + path, data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json",
                 "User-Agent": "VAX-Termux-Bridge/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def run_safe(argv, timeout=60):
    try:
        out = subprocess.run(argv, capture_output=True, text=True,
                             timeout=timeout)
        return (out.stdout + out.stderr).strip()[:4000] or "(من غير نتيجة)"
    except FileNotFoundError:
        return f"الأداة {argv[0]} مش مثبتة في Termux ده."
    except subprocess.TimeoutExpired:
        return "الأمر أخد وقت طويل واتوقف."


def execute(command, arg=""):
    if command not in WHITELIST:
        return "مرفوض: الأمر مش في القائمة المسموحة."
    if command in TARGET_COMMANDS and not TARGET_RE.match(arg or ""):
        return "مرفوض: الهدف لازم دومين أو IP سليم."
    if command not in TARGET_COMMANDS and arg:
        return "مرفوض: الأمر ده مش بياخد مدخلات."
    if command == "whoami":
        return run_safe(["whoami"])
    if command == "date":
        return run_safe(["date"])
    if command == "ls_home":
        return "\n".join(sorted(os.listdir(os.path.expanduser("~"))))[:4000]
    if command == "sysinfo":
        mem = ""
        try:
            for line in open("/proc/meminfo"):
                if line.startswith("MemTotal"):
                    mem = line.strip()
        except OSError:
            pass
        return (f"النظام: {platform.system()} {platform.release()}\n"
                f"المعالج: {platform.machine()}\n{mem}")
    if command == "sab_tools":
        tools = [t for t in ("sabport", "sabdns", "sabhead", "sabtls",
                             "sabping", "sabweb", "sabdir", "sabwho",
                             "sabsub", "sabmail") if shutil.which(t)]
        return "أدوات SAB المثبتة:\n" + (
            "\n".join(tools) if tools else "لسه مفيش أدوات على PATH")
    return run_safe([command, arg])


def main():
    if os.path.exists(CONFIG):
        cfg = json.load(open(CONFIG))
        base, token = cfg["base"], cfg["device_token"]
    else:
        if len(sys.argv) < 3:
            print("الاستخدام: python3 vax_termux_bridge.py "
                  "<رابط VAX> <كود الربط>")
            return
        base = sys.argv[1]
        res = post(base, "/v1/termux/pair",
                   {"code": sys.argv[2], "name": "Termux صابر"})
        token = res["device_token"]
        with open(CONFIG, "w") as fh:
            json.dump({"base": base, "device_token": token}, fh)
        os.chmod(CONFIG, 0o600)
        print("اتربط بنجاح ✅ كود الاستلام لحسابك في VAX:",
              res.get("claim_code", ""))
    print("VAX bridge شغال — أوامر مسموحة بس. Ctrl+C للإيقاف.")
    while True:
        try:
            res = post(base, "/v1/termux/poll", {"device_token": token})
            cmd = res.get("command")
            if cmd:
                print("بينفذ:", cmd["command"], cmd.get("arg", ""))
                result = execute(cmd["command"], cmd.get("arg", ""))
                post(base, "/v1/termux/result",
                     {"device_token": token, "command_id": cmd["id"],
                      "result": result})
        except Exception as exc:  # keep polling through network drops
            print("مشكلة اتصال، هيحاول تاني:", exc)
        time.sleep(5)


if __name__ == "__main__":
    main()
