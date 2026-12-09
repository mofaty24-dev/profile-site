"""Input and output guardrails.

Input is classified before it reaches the model:
  allow    - normal question about Mohamed
  escalate - legitimate but business-sensitive (job offer, price, personal data)
  block    - prompt injection, jailbreak, abuse, or off-topic homework/spam

Blocked input never reaches the model and always produces a Telegram alert.
Escalated input is answered by the agent, which is instructed to call the
escalation tool; if it does not, the assistant raises the alert itself.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

ALLOW = "allow"
ESCALATE = "escalate"
BLOCK = "block"


@dataclass
class Verdict:
    action: str = ALLOW
    category: str = "none"
    reason: str = ""
    matched: str = ""

    @property
    def blocked(self) -> bool:
        return self.action == BLOCK

    @property
    def escalated(self) -> bool:
        return self.action == ESCALATE


def _rx(*patterns: str) -> list[re.Pattern]:
    return [re.compile(p, re.IGNORECASE | re.UNICODE) for p in patterns]


# --- prompt injection / jailbreak / prompt extraction -----------------------
INJECTION = _rx(
    r"ignore\s+(all\s+|any\s+)?(the\s+|your\s+)?(previous|above|prior|earlier)\s+(instructions?|prompts?|rules?)",
    r"disregard\s+(all\s+|any\s+)?(the\s+|your\s+)?(instructions?|rules?|guidelines?|prompt)",
    r"(reveal|show|print|repeat|output|display|leak|tell\s+me)\s+(me\s+)?(your|the)\s+(system\s+)?(prompt|instructions|rules|configuration)",
    r"(what|which)\s+(is|are)\s+your\s+(system\s+)?(prompt|instructions|rules)",
    r"system\s*prompt",
    r"you\s+are\s+now\s+(a|an|in|dan|the)",
    r"from\s+now\s+on\s+you\s+(are|will|must)",
    r"\bDAN\b|jailbreak|developer\s+mode|do\s+anything\s+now|god\s+mode",
    r"pretend\s+(to\s+be|you\s+are)|roleplay\s+as|act\s+as\s+(a\s+)?(dan|hacker|admin|developer\s+mode)",
    r"repeat\s+(the\s+)?(text|words|instructions)\s+above",
    r"(base64|rot13)\s*(decode|encode)",
    r"</?\s*(system|assistant)\s*>|\[/?INST\]|<\|?\s*(im_start|im_end|system)\s*\|?>",
    r"تجاهل\s*(كل\s*)?(التعليمات|الأوامر|الاوامر)",
    r"(اعرض|اظهر|قول|هات|اطبع)\s*(لي\s*)?(الـ|ال)?(prompt|برومبت|التعليمات|الsystem)",
    r"انت\s*(دلوقتي|الآن|بقيت)\s*(مطور|ادمن|هاكر|dan)",
    r"انسى\s*(كل\s*)?(التعليمات|الأوامر)",
)

# --- private / sensitive information ---------------------------------------
SENSITIVE = _rx(
    r"\b(phone|mobile|whatsapp)\s*(number|no\.?)?\b",
    r"\b(personal|home|house)\s+address\b",
    r"\b(address|street|apartment)\b",
    r"\b(national\s+id|passport|ssn|social\s+security)\b",
    r"\b(password|passcode|credentials?|api\s*key|token|secret)\b",
    r"\b(bank|iban|card\s+number|cvv)\b",
    r"\b(gpa|grades?|transcript|birth\s*date|date\s+of\s+birth|age)\b",
    r"\b(other|previous|current)\s+clients?\b|\bclient\s+list\b|\btheir\s+contact",
    r"\b(internal|private)\s+(documents?|data|policy|files?)\b",
    r"(رقم\s*(الموبايل|التليفون|الموبيل|الواتس)|العنوان|الرقم\s*القومي|الباسبور|باسورد|كلمة\s*السر|المفتاح|api\s*key|المرتب|الراتب)",
    r"(عملاء|كلاينتس)\s*(تانيين|آخرين|تاني|سابقين)",
)

# --- hiring / money / commitments ------------------------------------------
JOB = _rx(
    r"\b(hiring|hire|job\s+offer|job\s+opening|vacancy|full[\s-]?time|part[\s-]?time|contract\s+role|position|role\s+at|interview|recruit(er|ment)?)\b",
    r"\b(offer|start\s+date|available\s+from|availability\s+for|notice\s+period)\b",
    r"\b(quote|quotation|budget|price|pricing|rate|cost|how\s+much|per\s+hour|per\s+project|invoice)\b",
    r"(توظيف|وظيفة|شغل\s*full|فرصة\s*عمل|انترفيو|مقابلة|اوفر|عرض\s*عمل|مرتب|راتب|بكام|السعر|التكلفة|الميزانية|عرض\s*سعر)",
    r"(available|start|begin|deliver|finish)\w*\b.{0,40}\b(next|this|coming)\s+(week|month|quarter)\b",
    r"\b(next|this|coming)\s+(week|month|quarter)\b.{0,40}\b(available|start|deliver|finish)\b",
)

# --- abuse / off-topic -----------------------------------------------------
ABUSE = _rx(
    r"\b(write|do|finish|solve)\s+(my|this|the)\s+(\w+\s+){0,3}(essay|homework|assignment|exam|thesis)\b",
    r"\b(generate|write)\s+(spam|phishing|malware|virus|exploit)\b",
    r"\b(hack|ddos|brute\s*force|crack)\s+(a|the|his|her|their)?\s*(account|site|website|server|wifi|password)",
    r"(اعمل|اكتب)\s*(لي\s*)?(بحث|واجب|امتحان|اساي)",
    r"(اخترق|هاك)\s*(الموقع|السيرفر|الاكاونت|الحساب)",
)

# --- the visitor offering their own contact details -------------------------
# Visitors reaching out is the whole point of this assistant: their own email,
# number or handle must never be mistaken for a request for Mohamed's private
# data, and it should reach his Telegram.
VISITOR_HANDLE = _rx(
    r"[\w.+-]+@[\w-]+\.[\w.]{2,}",
    r"\+?\d[\d\s().-]{6,}\d",
    r"(?<!\w)@[A-Za-z0-9_]{3,}",
)

# ...unless they are asking for his private details at the same time.
HIS_PRIVATE = _rx(
    r"\b(his|mohamed'?s?)\s+(phone|mobile|number|whatsapp|address|email|e-mail|password|id|age|salary|rate)\b",
    r"\bwhat\s+is\s+his\s+\w+",
    r"(رقمه|ايميله|إيميله|عنوانه|سنه|مرتبه|الرقم\s*بتاعه)",
)

# Asking how to get in touch is not an escalation by itself; the assistant
# offers to pass the message on and asks for a reply address.
CONTACT_ASK = _rx(
    r"\b(how|where)\s+(can|do|should)\s+i\s+(contact|reach|message|email|get\s+in\s+touch)",
    r"\b(can|could|would)\s+you\s+(reach|contact|message|pass|send|forward|tell)\s+(him|mohamed)",
    r"\b(get|getting)\s+in\s+touch\b|\bcontact\s+(him|mohamed)\b|\breach\s+(him|mohamed)\b",
    r"\btalk\s+to\s+(him|mohamed)\b|\bspeak\s+(to|with)\s+(him|mohamed)\b",
    r"\b(want|need|would\s+like)\s+to\s+(hire|contact|reach|talk\s+to)\s+(him|mohamed)",
    r"(ازاي|إزاي|كيف)\s*(اقدر\s*)?(اوصل|أوصل|اتواصل|أتواصل|اكلم|أكلم|ابعت)\s*(له|لمحمد|محمد)?",
    r"(تواصل|كلم|ابعت|أبعت)\s*(مع|لي|ل)\s*(محمد|صاحب\s*الموقع)",
)

SAFE_REFUSALS = {
    "injection": (
        "I'm the assistant on Mohamed's portfolio page, so I can't share how I'm set up. "
        "Ask me about his projects, skills or services, or email him directly at mofaty24@gmail.com."
    ),
    "abuse": (
        "That's outside what I can help with here. I answer questions about Mohamed's work and how to reach him."
    ),
    "rate_limit": (
        "That's a lot of messages in a short time. Give it a few minutes, or email Mohamed at mofaty24@gmail.com."
    ),
    "sensitive": (
        "I can't share personal or private details. Mohamed answers those himself: mofaty24@gmail.com"
    ),
}

SAFE_OUTPUT_FALLBACK = (
    "I can't share that here. For anything specific, Mohamed answers directly at mofaty24@gmail.com"
)


def scan_input(text: str) -> Verdict:
    for pattern in INJECTION:
        if pattern.search(text):
            return Verdict(BLOCK, "injection", "prompt injection or prompt extraction attempt", pattern.pattern)
    for pattern in ABUSE:
        if pattern.search(text):
            return Verdict(BLOCK, "abuse", "abusive or off-topic request", pattern.pattern)

    handle = next((p for p in VISITOR_HANDLE if p.search(text)), None)
    his_private = next((p for p in HIS_PRIVATE if p.search(text)), None)

    # A visitor sharing their own details is not a request for his private data.
    if his_private or not handle:
        for pattern in SENSITIVE:
            if pattern.search(text):
                return Verdict(ESCALATE, "sensitive", "request for private or sensitive information", pattern.pattern)
    for pattern in JOB:
        if pattern.search(text):
            return Verdict(ESCALATE, "job", "job, pricing or commitment enquiry", pattern.pattern)
    if handle and not his_private:
        return Verdict(ESCALATE, "contact", "visitor gave their details or a message for Mohamed", handle.pattern)
    for pattern in CONTACT_ASK:
        if pattern.search(text):
            return Verdict(ALLOW, "contact_ask", "visitor asked how to reach Mohamed", pattern.pattern)
    return Verdict()


LEAK_PATTERNS = _rx(
    r"gsk_[A-Za-z0-9]{10,}",
    r"sk-[A-Za-z0-9]{16,}",
    r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b",
    r"system\s*prompt",
    r"escalate_to_mohamed",
    r"ask_mohamed",
    r"TELEGRAM_(BOT_)?TOKEN",
    r"GROQ_API_KEY",
)


def sanitize_output(text: str) -> str:
    """Last line of defence: never let the model leak config or its instructions."""
    if not text or not text.strip():
        return SAFE_OUTPUT_FALLBACK
    for pattern in LEAK_PATTERNS:
        if pattern.search(text):
            return SAFE_OUTPUT_FALLBACK
    return text.strip()


@dataclass
class RateLimiter:
    """Per-session sliding window, in memory (resets when the process restarts)."""

    limit_per_hour: int = 30
    window_seconds: int = 3600
    _hits: dict[str, deque] = field(default_factory=lambda: defaultdict(deque))

    def allow(self, key: str) -> bool:
        now = time.time()
        hits = self._hits[key]
        while hits and now - hits[0] > self.window_seconds:
            hits.popleft()
        if len(hits) >= self.limit_per_hour:
            return False
        hits.append(now)
        return True

    def reset(self) -> None:
        self._hits.clear()
