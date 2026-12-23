"""VAX <-> Termux bridge: pairing, heartbeat, whitelisted command queue.

The bridge script in Sabir's Termux polls Railway outbound, so no
Tailscale/inbound port is needed. Only whitelisted passive commands
ever run; arbitrary shell is rejected server-side AND in the script.
Tokens/codes are stored hashed only.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from vax_api.models import TermuxCommand, TermuxDevice, TermuxPairing, User

WHITELIST = {
    "whoami": "اسم المستخدم في Termux",
    "date": "تاريخ ووقت الموبايل",
    "ls_home": "أسماء الملفات في مجلد البيت",
    "sysinfo": "معلومات النظام والمعالج والذاكرة",
    "sab_tools": "قائمة أدوات SAB المثبتة",
    "sabport": "فحص منافذ هدف مسموح",
    "sabdns": "سجلات DNS",
    "sabhead": "هيدرز أمان موقع",
    "sabweb": "بصمة موقع",
    "sabwho": "معلومات نطاق",
}
TARGET_COMMANDS = {"sabport", "sabdns", "sabhead", "sabweb", "sabwho"}
TARGET_RE = re.compile(
    r"^(?=.{1,253}$)([a-zA-Z0-9-]+\.)*[a-zA-Z0-9-]+\.[a-zA-Z]{2,}$"
    r"|^\d{1,3}(\.\d{1,3}){3}$")
ONLINE_SECONDS = 30


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _code() -> str:
    return "-".join(secrets.token_hex(2).upper() for _ in range(3))


def _aware(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def validate_command(command: str, arg: str = "") -> str:
    if command not in WHITELIST:
        return "الأمر ده مش في القائمة المسموحة. مفيش تنفيذ أوامر حرة."
    if command in TARGET_COMMANDS:
        if not TARGET_RE.match(arg or ""):
            return "الهدف لازم يكون دومين أو IP سليم من غير رموز."
    elif arg:
        return "الأمر ده مش بياخد مدخلات."
    return ""


def create_pairing(db: Session, user: User) -> dict:
    code = _code()
    row = TermuxPairing(user_id=user.id, code_hash=_hash(code),
                        expires_at=datetime.now(timezone.utc)
                        + timedelta(minutes=15))
    db.add(row)
    db.commit()
    return {"code": code, "expires_in_minutes": 15}


def pair(db: Session, code: str, name: str = "Termux صابر") -> dict | None:
    now = datetime.now(timezone.utc)
    row = db.scalar(select(TermuxPairing).where(
        TermuxPairing.code_hash == _hash((code or "").strip().upper()),
        TermuxPairing.used_at.is_(None)))
    if row is None or _aware(row.expires_at) < now:
        return None
    row.used_at = now
    token, claim = secrets.token_urlsafe(32), _code()
    device = TermuxDevice(user_id=row.user_id, name=(name or "Termux")[:80],
                          token_hash=_hash(token), claim_hash=_hash(claim),
                          last_seen=now)
    db.add(device)
    db.commit()
    return {"device_token": token, "claim_code": claim,
            "device_id": device.id}


def _device(db: Session, token: str) -> TermuxDevice | None:
    if not token:
        return None
    return db.scalar(select(TermuxDevice).where(
        TermuxDevice.token_hash == _hash(token)))


def poll(db: Session, token: str) -> dict | None:
    device = _device(db, token)
    if device is None:
        return None
    device.last_seen = datetime.now(timezone.utc)
    cmd = db.scalar(select(TermuxCommand).where(
        TermuxCommand.device_id == device.id,
        TermuxCommand.status == "queued")
        .order_by(TermuxCommand.created_at).limit(1))
    out = {"command": None}
    if cmd is not None:
        cmd.status = "running"
        out["command"] = {"id": cmd.id, "command": cmd.command,
                          "arg": cmd.arg}
    db.commit()
    return out


def submit_result(db: Session, token: str, command_id: str,
                  result: str) -> bool:
    device = _device(db, token)
    if device is None:
        return False
    cmd = db.scalar(select(TermuxCommand).where(
        TermuxCommand.id == command_id,
        TermuxCommand.device_id == device.id))
    if cmd is None:
        return False
    cmd.status = "done"
    cmd.result = (result or "")[:8000]
    cmd.completed_at = datetime.now(timezone.utc)
    device.last_seen = cmd.completed_at
    db.commit()
    return True


def user_device(db: Session, user: User) -> TermuxDevice | None:
    return db.scalar(select(TermuxDevice).where(
        TermuxDevice.user_id == user.id)
        .order_by(TermuxDevice.created_at.desc()).limit(1))


def status(db: Session, user: User) -> dict:
    device = user_device(db, user)
    if device is None:
        return {"linked": False, "online": False,
                "message_ar": "Termux لسه مش مربوط بحسابك. "
                              "قول «اربط ترمكس» وأديك كود الربط."}
    age = (datetime.now(timezone.utc) - _aware(device.last_seen)
           ).total_seconds() if device.last_seen else 10 ** 9
    online = age <= ONLINE_SECONDS
    return {"linked": True, "online": online, "name": device.name,
            "last_seen_seconds_ago": int(age),
            "message_ar": ("Termux متصل ✅" if online else
                           "Termux مربوط بس مش متصل دلوقتي — افتح "
                           "Termux وخلي الجسر شغال.")}


def queue(db: Session, user: User, command: str, arg: str = "") -> dict:
    err = validate_command(command, arg)
    if err:
        return {"ok": False, "message_ar": f"مرفوض: {err}"}
    device = user_device(db, user)
    if device is None:
        return {"ok": False, "message_ar": status(db, user)["message_ar"]}
    if not status(db, user)["online"]:
        return {"ok": False,
                "message_ar": "Termux مش متصل دلوقتي، فالأمر ما اتبعتش. "
                              "افتح Termux وخلي الجسر شغال وحاول تاني."}
    cmd = TermuxCommand(device_id=device.id, user_id=user.id,
                        command=command, arg=arg or "")
    db.add(cmd)
    db.commit()
    note = (" فحص سلبي بس، وهدفك لازم يكون بتاعك أو معاك إذن مكتوب."
            if command in TARGET_COMMANDS else "")
    return {"ok": True, "command_id": cmd.id,
            "message_ar": f"بعت «{command}» لـ Termux.{note} "
                          "النتيجة هتظهر هنا لما يرد."}


def command_result(db: Session, user: User, command_id: str) -> dict | None:
    cmd = db.scalar(select(TermuxCommand).where(
        TermuxCommand.id == command_id, TermuxCommand.user_id == user.id))
    if cmd is None:
        return None
    return {"id": cmd.id, "command": cmd.command, "arg": cmd.arg,
            "status": cmd.status, "result": cmd.result}


def claim(db: Session, user: User, code: str) -> dict:
    device = db.scalar(select(TermuxDevice).where(
        TermuxDevice.claim_hash == _hash((code or "").strip().upper())))
    if device is None:
        return {"ok": False, "message_ar": "كود الاستلام غلط."}
    device.user_id = user.id
    device.claim_hash = _hash(secrets.token_urlsafe(16))
    db.commit()
    return {"ok": True,
            "message_ar": "تمام ✅ Termux بقى مربوط بحسابك. "
                          "قول «حالة ترمكس» أو «شغل في ترمكس whoami»."}

def latest_command(db: Session, user: User) -> dict | None:
    cmd = db.scalar(select(TermuxCommand).where(
        TermuxCommand.user_id == user.id)
        .order_by(TermuxCommand.created_at.desc()).limit(1))
    if cmd is None:
        return None
    return {"id": cmd.id, "command": cmd.command, "arg": cmd.arg,
            "status": cmd.status, "result": cmd.result}
