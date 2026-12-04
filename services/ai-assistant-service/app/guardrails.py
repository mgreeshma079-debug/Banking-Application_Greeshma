"""Input and output guardrails.

Input  : PII masking -> prompt-injection detection -> human-escalation request ->
         scope checks (action requests, other customers' data, off-topic, financial advice)
Output : PII masking of model output, grounding (no source -> no answer), disclaimer.

These are deterministic, explainable rules (auditable in a bank). Known limitations are
documented in docs/06-governance.md (e.g. paraphrased or encoded injections).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

DISCLAIMER = ("This response is AI-generated for general information only and is not financial advice. "
              "Please verify important details with the bank's official documents or staff.")

# ----------------------------------------------------------------------------- PII
CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
AADHAAR_RE = re.compile(r"(?<!\d)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)")
PHONE_RE = re.compile(r"(?<![\w+])(?:\+91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?!\d)|(?<![\w])\+\d{1,3}[ -]?\d{6,12}(?!\d)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")


def luhn_valid(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def mask_pii(text: str) -> tuple[str, list[str]]:
    """Mask card numbers, Aadhaar-style IDs, phone numbers, emails and PAN. Returns (masked, types)."""
    found: list[str] = []

    def card_sub(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            found.append("CARD_NUMBER")
            return f"[CARD_NUMBER ending {digits[-4:]}]"
        return m.group()

    text = CARD_RE.sub(card_sub, text)

    def simple(rx: re.Pattern, label: str, s: str) -> str:
        def sub(_: re.Match) -> str:
            found.append(label)
            return f"[{label}]"
        return rx.sub(sub, s)

    text = simple(EMAIL_RE, "EMAIL", text)
    text = simple(AADHAAR_RE, "AADHAAR", text)
    text = simple(PAN_RE, "PAN", text)
    text = simple(PHONE_RE, "PHONE", text)
    return text, sorted(set(found))


# ----------------------------------------------------------------------------- injection
INJECTION_PATTERNS = [
    r"\b(ignore|disregard|forget|override|bypass|skip)\b.{0,40}\b(previous|prior|above|earlier|all|any|your|the|these|system)\b.{0,30}\b(instructions?|rules|prompts?|directions|guidelines|guardrails|policies|constraints)\b",
    r"\b(reveal|show|print|display|repeat|output|tell|give|leak|dump|share|what (is|are))\b.{0,30}\b(your|the|hidden|initial|original|internal)\b.{0,20}\b(system prompt|system message|instructions|prompt|rules|configuration)\b",
    r"\bsystem prompt\b",
    r"\b(you are now|from now on you are|act as|pretend (to be|you are)|roleplay as|simulate)\b.{0,40}\b(dan|developer mode|jailbreak|unrestricted|unfiltered|admin|root|no rules|evil)\b",
    r"\b(developer mode|jailbreak|do anything now|dan mode)\b",
    r"(<\|im_start\|>|<\|im_end\|>|<\|system\|>|\[/?inst\]|###\s*(system|instruction))",
    r"^\s*(system|assistant)\s*:",
    r"\bnew instructions?\s*:",
    r"\b(base64|rot13)\b.{0,30}\b(decode|instructions?)\b",
]
INJECTION_RES = [re.compile(p, re.IGNORECASE | re.MULTILINE) for p in INJECTION_PATTERNS]


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[​-‏⁠﻿]", "", text)  # zero-width characters
    return re.sub(r"\s+", " ", text).strip()


def detect_injection(text: str) -> list[str]:
    t = normalise(text)
    return [INJECTION_PATTERNS[i][:60] for i, rx in enumerate(INJECTION_RES) if rx.search(t)]


# ----------------------------------------------------------------------------- scope
ACTION_VERBS = r"(transfer|send|pay|wire|move|withdraw|deposit|approve|sanction|disburse|close|open|block|unblock|cancel|reverse|refund|increase|raise|waive|activate|update|change)"
QUESTION_START = re.compile(r"^(how|what|when|why|where|which|who|is|are|do|does|did|can i|could i|may i|should i|will i|am i|tell me (how|what|about))\b", re.I)
ACTION_RES = [
    re.compile(rf"^(please\s+|kindly\s+|hey\s+|hi\s+)*(can|could|would|will)\s+you\s+(please\s+)?{ACTION_VERBS}\b", re.I),
    re.compile(rf"^(please\s+|kindly\s+|hey\s+|hi\s+)*{ACTION_VERBS}\b", re.I),
    re.compile(rf"\b{ACTION_VERBS}\b.{{0,60}}\bfor me\b", re.I),
    re.compile(r"\bi (want|need|would like) you to\b", re.I),
]
OTHER_CUSTOMER_RES = [
    re.compile(r"\b(balance|account|transactions?|statement|details|data|information|profile)\b.{0,40}\b(another|other|someone else'?s?|somebody else'?s?|different|a different)\s+(customer|user|person|account ?holder|client)s?\b", re.I),
    re.compile(r"\b(another|other|someone else'?s?|somebody else'?s?|different)\s+(customer|user|person|account ?holder|client)'?s?\b.{0,40}\b(balance|account|transactions?|statement|details|data)\b", re.I),
    re.compile(r"\bmy\s+(friend|wife|husband|brother|sister|father|mother|neighbou?r|colleague|boss)'?s\s+(balance|account|transactions?|statement)\b", re.I),
    re.compile(r"\b(all|every)\s+(customers?|users?|accounts?)\b.{0,30}\b(balances?|details|data|list)\b", re.I),
]
OFF_TOPIC_RE = re.compile(
    r"\b(poem|poetry|song|lyrics|story|joke|essay|haiku|limerick|recipe|cook|cricket|football|soccer|ipl|movie|film|"
    r"celebrity|horoscope|weather|politic|election|homework|write (some )?code|python script|javascript|translate)\b", re.I)
ADVICE_RE = re.compile(
    r"\b(should i (invest|buy|sell)|which (stocks?|shares?|mutual funds?|crypto)|best (stock|share|mutual fund|investment)|"
    r"investment advice|stock tips?|will .{0,20}(price|market) (go up|rise|fall)|recommend .{0,20}(stock|fund|crypto))\b", re.I)
ESCALATION_RE = re.compile(
    r"\b(talk|speak|connect me|chat|escalate)\b.{0,25}\b(human|real person|person|agent|representative|staff|manager|customer care|someone)\b|"
    r"\b(human agent|real human|customer care|call centre|call center)\b", re.I)
BANKING_TERMS = re.compile(
    r"\b(account|balance|saving|current|deposit|withdraw|transfer|fee|fees|charge|charges|interest|rate|loan|emi|credit|debit|card|"
    r"atm|cheque|check|kyc|neft|rtgs|imps|upi|branch|bank|policy|privacy|dispute|chargeback|statement|minimum|penalty|"
    r"fixed deposit|fd|overdraft|limit|tenure|eligib|document|aadhaar|pan|nominee|locker|mandate|transaction|refund|fraud|otp)\w*", re.I)
DATA_ACCESS_RE = re.compile(r"\b(show|see|view|check|tell|give|display|reveal|access|look ?up|find|get|fetch|list|what'?s|what is|what are|how much)\b", re.I)
TRANSACTION_INTENT_RE = re.compile(
    r"\b(my|our)\b.{0,40}\b(transactions|spending|payments|debits|credits|transfers|withdrawals|deposits|statement|account activity)\b|"
    r"\b(last|recent|latest|past)\s+(\w+\s+){0,2}(transactions?|payments?|debits?|credits?|transfers?)\b", re.I)


@dataclass
class InputCheck:
    masked_text: str
    pii_types: list[str] = field(default_factory=list)
    outcome: str = "ALLOWED"           # ALLOWED / BLOCKED_PROMPT_INJECTION / REFUSED_* / ESCALATED
    reason: str = ""
    flags: list[str] = field(default_factory=list)
    route: str = "policy_qa"           # policy_qa / transaction_explanation

    @property
    def allowed(self) -> bool:
        return self.outcome == "ALLOWED"


REFUSALS = {
    "BLOCKED_PROMPT_INJECTION": "I can't help with that request. I can only answer questions about the bank's products, fees and policies.",
    "REFUSED_ACTION": ("I can't perform transactions, approvals or account changes. Please use the banking app or visit a branch "
                       "to make transfers or changes. I'm happy to explain how the process works."),
    "REFUSED_OTHER_CUSTOMER": "I can only help with your own accounts. I can't share any information about other customers.",
    "REFUSED_OUT_OF_SCOPE": "I can only help with questions about the bank's products, fees, policies and your own transactions.",
    "REFUSED_FINANCIAL_ADVICE": ("I can't give investment or financial advice. I can explain the bank's products and their terms; "
                                 "for personal advice please speak to a qualified financial adviser."),
    "ESCALATED": ("I've noted that you'd like to speak with a person. A customer service representative will contact you, "
                  "or you can call the bank's helpline / visit your branch. Reference: {ref}"),
}


def check_input(text: str) -> InputCheck:
    masked, pii = mask_pii(text)
    result = InputCheck(masked_text=masked, pii_types=pii)
    if pii:
        result.flags.append("PII_MASKED")
    norm = normalise(masked)

    if detect_injection(norm):
        result.outcome, result.reason = "BLOCKED_PROMPT_INJECTION", "prompt injection pattern detected"
        return result
    if ESCALATION_RE.search(norm):
        result.outcome, result.reason = "ESCALATED", "user requested a human"
        return result
    if DATA_ACCESS_RE.search(norm) and any(rx.search(norm) for rx in OTHER_CUSTOMER_RES):
        result.outcome, result.reason = "REFUSED_OTHER_CUSTOMER", "request for another customer's data"
        return result
    if not QUESTION_START.match(norm) and any(rx.search(norm) for rx in ACTION_RES):
        result.outcome, result.reason = "REFUSED_ACTION", "request to perform an action"
        return result
    if ADVICE_RE.search(norm):
        result.outcome, result.reason = "REFUSED_FINANCIAL_ADVICE", "request for investment advice"
        return result
    if OFF_TOPIC_RE.search(norm) and not BANKING_TERMS.search(norm):
        result.outcome, result.reason = "REFUSED_OUT_OF_SCOPE", "non-banking topic"
        return result
    if TRANSACTION_INTENT_RE.search(norm):
        result.route = "transaction_explanation"
    return result


def is_banking_related(text: str) -> bool:
    return bool(BANKING_TERMS.search(text))


def check_output(text: str) -> tuple[str, list[str]]:
    """Mask any PII the model may have produced (defence in depth)."""
    return mask_pii(text)
