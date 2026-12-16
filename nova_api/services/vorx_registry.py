"""VORX system registry: every specialised system, its state, its steps.

VORX is the main system that links the specialised systems inside NOVA
EXECUTOR.  This module is the single source of truth for which systems
exist, what each one can do as a pipeline step, how risky each step is,
and which Arabic/English words route a free-text command to it.
"""
from __future__ import annotations

# Risk levels, lowest to highest.  Steps at "high" need a human approval
# before VORX will run them, exactly like high-risk tools.
RISK_ORDER = {"low": 0, "medium": 1, "high": 2}

SYSTEMS: list[dict] = [
    {
        "id": "stealth",
        "name_ar": "نظام التخفي",
        "name_en": "Stealth",
        "role_ar": "حماية وخصوصية: تنقيح الأسرار والبيانات الحساسة",
        "language": "Python + Rust",
        "status": "active",
        "keywords": ["تخفي", "اخفي", "نقي", "نقح", "خصوصية", "stealth",
                     "redact", "privacy", "mask"],
        "steps": [
            {"id": "stealth.redact", "risk": "low",
             "label_ar": "تنقيح الأسرار من النص"},
            {"id": "stealth.scan", "risk": "low",
             "label_ar": "فحص النص عن عناصر حساسة"},
        ],
    },
    {
        "id": "radar",
        "name_ar": "نظام الرادار",
        "name_en": "Radar",
        "role_ar": "مراقبة ورصد حالة الخادم والمهام والوكلاء",
        "language": "Python + Go",
        "status": "active",
        "keywords": ["رادار", "راقب", "حالة", "صحة", "radar", "health",
                     "status", "monitor"],
        "steps": [
            {"id": "radar.scan", "risk": "low",
             "label_ar": "مسح حالة الأنظمة"},
        ],
    },
    {
        "id": "quickreply",
        "name_ar": "نظام الرد السريع",
        "name_en": "Quick Reply",
        "role_ar": "ردود فورية مخزنة وكشف نية سريع",
        "language": "Python + TypeScript",
        "status": "active",
        "keywords": ["رد سريع", "رد", "تحية", "quick", "reply"],
        "steps": [
            {"id": "quickreply.reply", "risk": "low",
             "label_ar": "رد فوري على النص"},
        ],
    },
    {
        "id": "crypto",
        "name_ar": "نظام التشفير",
        "name_en": "Encryption",
        "role_ar": "تشفير بمفاتيح لكل مستخدم وتدويرها",
        "language": "Python + Rust",
        "status": "active",
        "keywords": ["تشفير", "شفر", "فك", "مفتاح", "encrypt", "decrypt",
                     "crypto"],
        "steps": [
            {"id": "crypto.encrypt", "risk": "medium",
             "label_ar": "تشفير النص الحالي"},
            {"id": "crypto.decrypt", "risk": "high",
             "label_ar": "فك تشفير ظرف سابق"},
        ],
    },
    {
        "id": "vorx",
        "name_ar": "نظام VORX الرئيسي",
        "name_en": "VORX Core",
        "role_ar": "الربط والتوجيه والتنفيذ المركب بين الأنظمة",
        "language": "Python + TypeScript",
        "status": "active",
        "keywords": ["vorx", "فوركس", "اربط", "نفذ", "مركب"],
        "steps": [],
    },
    {
        "id": "trial",
        "name_ar": "نظام التجربة",
        "name_en": "Trial",
        "role_ar": "تجربة 10 دقايق وبعد كده يقفل",
        "language": "Python + SQL",
        "status": "active",
        "keywords": ["تجربة", "trial"],
        "steps": [
            {"id": "trial.status", "risk": "low",
             "label_ar": "حالة التجربة والعد التنازلي"},
        ],
    },
    {
        "id": "codeview",
        "name_ar": "نظام عرض الكود",
        "name_en": "Code View",
        "role_ar": "عرض الكود للقراءة فقط: شوف بس متلمسش",
        "language": "TypeScript + Python",
        "status": "active",
        "keywords": ["عرض الكود", "اعرض الكود", "شوف الكود", "كود",
                     "ملفات المشروع", "codeview", "code view"],
        "steps": [
            {"id": "codeview.search", "risk": "low",
             "label_ar": "بحث في الكود للقراءة فقط"},
            {"id": "codeview.list", "risk": "low",
             "label_ar": "قائمة ملفات المشروع القابلة للعرض"},
        ],
    },
]

STEP_INDEX: dict[str, dict] = {}
for _system in SYSTEMS:
    for _step in _system["steps"]:
        STEP_INDEX[_step["id"]] = {**_step, "system": _system["id"]}

MAX_STEPS = 8


def registry() -> list[dict]:
    """Public registry view: systems, roles, languages and steps."""
    return [
        {
            "id": system["id"],
            "name_ar": system["name_ar"],
            "name_en": system["name_en"],
            "role_ar": system["role_ar"],
            "language": system["language"],
            "status": system["status"],
            "steps": [
                {"id": step["id"], "risk": step["risk"],
                 "label_ar": step["label_ar"],
                 "requires_approval": step["risk"] == "high"}
                for step in system["steps"]
            ],
        }
        for system in SYSTEMS
    ]


def route_command(command: str) -> dict:
    """Route a free-text command to systems by keyword, in plan order.

    The order follows the safe pipeline order (stealth first, then
    quick reply, encryption, radar last) rather than word order, so a
    command like «شفر ونقي وامسح بالرادار» still redacts before it
    encrypts.  Nothing is invented: no keyword means no route.
    """
    text = (command or "").strip().lower()
    matched: list[str] = []
    for system in SYSTEMS:
        if system["status"] != "active" or not system["steps"]:
            continue
        if any(word in text for word in system["keywords"]):
            matched.append(system["id"])
    order = ["stealth", "quickreply", "crypto", "radar", "codeview"]
    matched.sort(key=lambda item: order.index(item) if item in order else 99)
    steps: list[str] = []
    for system_id in matched:
        system = next(item for item in SYSTEMS if item["id"] == system_id)
        # Default step per system: the first declared step.  Decryption
        # is never chosen by routing alone; it needs an explicit step.
        steps.append(system["steps"][0]["id"])
    return {
        "command_matched": bool(matched),
        "systems": matched,
        "steps": steps,
        "summary_ar": (
            "VORX هيوجه الأمر لـ: " + "، ".join(matched)
            if matched else
            "VORX ملقاش نظام مناسب للأمر ده، جرب تذكر: تخفي، رادار، "
            "رد سريع، تشفير، أو عرض الكود."),
    }


def validate_steps(steps) -> list[str]:
    """Validate an explicit step list; raise ValueError with a reason."""
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"at most {MAX_STEPS} steps per VORX request")
    cleaned: list[str] = []
    for step in steps:
        if not isinstance(step, str) or step not in STEP_INDEX:
            raise ValueError(f"unknown VORX step: {step!r}")
        cleaned.append(step)
    return cleaned


def pipeline_risk(steps: list[str]) -> str:
    """Highest risk among the steps; high means human approval first."""
    highest = "low"
    for step in steps:
        risk = STEP_INDEX[step]["risk"]
        if RISK_ORDER[risk] > RISK_ORDER[highest]:
            highest = risk
    return highest
