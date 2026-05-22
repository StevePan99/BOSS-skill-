import re


BLOCK_PATTERNS = [
    r"我是AI",
    r"作为AI",
    r"无法提供",
    r"不方便透露",
    r"随时都可以入职",
    r"保证",
    r"百分百",
    r"年薪百万",
]


def sanitize_reply(reply: str, *, intent: str = "", fallback: str = "") -> tuple[str, list[str]]:
    """Final safety pass before sending a message to HR."""
    text = " ".join((reply or "").strip().split())
    notes: list[str] = []
    if not text:
        return "", ["empty"]

    for pattern in BLOCK_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            notes.append(f"blocked:{pattern}")
            text = fallback or _fallback_for_intent(intent)
            break

    if len(text) > 180:
        notes.append("trimmed")
        text = text[:177].rstrip("，。；、 ") + "。"

    question_marks = text.count("？") + text.count("?")
    if question_marks >= 2:
        notes.append("too_many_questions")
        parts = re.split(r"[？?]", text)
        text = (parts[0] + "。").strip()

    if intent in {"ask_salary", "ask_available", "ask_contact", "ask_resume"} and "方便聊" in text:
        notes.append("removed_generic_chat_prompt")
        text = text.replace("方便聊聊吗", "").replace("方便聊下吗", "").replace("方便聊", "").strip("，。 ")
        if text:
            text += "。"

    return text, notes


def _fallback_for_intent(intent: str) -> str:
    if intent == "ask_salary":
        return "我的期望薪资在15-25K范围，具体可以结合岗位职责和福利面谈。"
    if intent == "ask_resume":
        return "好，简历发您。"
    if intent == "ask_contact":
        return "手机你的手机号，微信同号。"
    if intent == "ask_available":
        return "我目前在职看机会，合适的话可以尽快推进面试。"
    return "收到。我之前在某互联网公司担任产品经理，负责ToC产品从0-1搭建和用户增长。方便深入沟通了解。"
