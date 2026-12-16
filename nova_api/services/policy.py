DANGEROUS_INTENT_MARKERS = ("delete all", "wipe database", "steal credentials", "bypass authentication", "deploy malware")

def is_allowed_request(instruction: str) -> bool:
    normalized = instruction.casefold()
    return not any(marker in normalized for marker in DANGEROUS_INTENT_MARKERS)
