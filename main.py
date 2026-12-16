"""NOVA EXECUTOR - safe Arabic command executor for training."""
from __future__ import annotations

import ast
import datetime
import operator

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: operator.pow,
       ast.USub: operator.neg, ast.UAdd: operator.pos}

HELP = """الأوامر المتاحة:
  help          عرض المساعدة
  about         عن التطبيق
  echo كلام     طباعة كلام
  calc 2+3*4    آلة حاسبة آمنة
  time          الوقت الحالي
  clear         مسح الشاشة
  exit          خروج"""


def calc(expr: str) -> float:
    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            return OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in OPS:
            return OPS[type(node.op)](ev(node.operand))
        raise ValueError("تعبير غير مسموح")
    return ev(ast.parse(expr, mode="eval"))


def run(command: str) -> str:
    parts = command.strip().split(maxsplit=1)
    if not parts:
        return ""
    name, arg = parts[0].lower(), parts[1] if len(parts) > 1 else ""
    if name == "help":
        return HELP
    if name == "about":
        return "NOVA EXECUTOR: منفذ أوامر عربي آمن للتدريب."
    if name == "echo":
        return arg
    if name == "calc":
        try:
            return str(calc(arg))
        except Exception:
            return "خطأ: اكتب عملية حسابية صحيحة، مثال calc 2+3"
    if name == "time":
        return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if name == "clear":
        return "\033[2J\033[H"
    if name in {"exit", "quit"}:
        raise SystemExit(0)
    return f"أمر غير معروف: {name} — اكتب help"


def main() -> None:
    print("NOVA EXECUTOR — اكتب help للبدء")
    while True:
        try:
            out = run(input("nova> "))
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if out:
            print(out)


if __name__ == "__main__":
    main()
