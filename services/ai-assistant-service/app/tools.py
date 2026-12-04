"""Function (tool) calling for the transaction-explanation use case.

The model never receives data it did not ask for, and it can only ask through these tools.
Every tool call is executed with the AUTHENTICATED user's identity: ownership of the
account is validated by account-service before any transactions are returned, so a prompt
like "explain account SB123... (someone else's)" yields ACCESS_DENIED, not data.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import date

from . import prompts
from .common import ApiError, CurrentUser, call_service, log_event
from .config import settings
from .guardrails import mask_pii
from .llm import LLMClient, Usage

logger = logging.getLogger("tools")
ACCOUNT_RE = re.compile(r"^[A-Z]{2}\d{10}$")
MAX_TOOL_ROUNDS = 4

TOOLS = [
    {"type": "function", "function": {
        "name": "list_my_accounts",
        "description": "List the authenticated customer's own bank accounts (account number, type, balance).",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_recent_transactions",
        "description": "Get the most recent transactions (newest first) for one of the authenticated customer's accounts.",
        "parameters": {"type": "object", "properties": {
            "account_id": {"type": "string", "description": "Account number, e.g. SB1234567890"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "description": "How many transactions (default 5)"}},
            "required": ["account_id"], "additionalProperties": False}}},
]


def list_my_accounts(user: CurrentUser) -> dict:
    accts = call_service("GET", f"{settings.account_service_url}/accounts", user=user).json()
    return {"accounts": [{"account_number": a["account_number"], "account_type": a["account_type"],
                          "balance": a["balance"], "currency": a["currency"]} for a in accts if a["user_id"] == user.user_id]}


def get_recent_transactions(user: CurrentUser, account_id: str, limit: int = 5) -> dict:
    account_id = (account_id or "").strip().upper()
    if not ACCOUNT_RE.match(account_id):
        return {"error": "INVALID_ACCOUNT_ID", "message": "account_id must look like SB1234567890"}
    limit = max(1, min(int(limit or 5), 20))
    # 1) ownership check against account-service (owner of account data)
    try:
        acct = call_service("GET", f"{settings.account_service_url}/accounts/{account_id}", user=user).json()
    except ApiError as e:
        if e.status in (403, 404):
            return {"error": "ACCESS_DENIED", "message": "This account does not belong to the authenticated customer."}
        raise
    if acct["user_id"] != user.user_id:  # admins are not allowed to use the assistant on others' data either
        return {"error": "ACCESS_DENIED", "message": "This account does not belong to the authenticated customer."}
    # 2) fetch statement from transaction-service (it re-checks ownership too)
    stmt = call_service("GET", f"{settings.transaction_service_url}/accounts/{account_id}/statement",
                        user=user, params={"limit": limit}).json()
    return {"account_number": account_id, "account_type": acct["account_type"], "current_balance": acct["balance"],
            "currency": acct["currency"], "transactions": [{
                "date": t["date"][:19].replace("T", " "), "type": t["kind"], "direction": t["direction"],
                "amount": t["amount"], "balance_after": t["running_balance"],
                "counterparty_account": t["counterparty_account"], "description": t["description"]}
                for t in stmt["transactions"]]}


def execute_tool(name: str, raw_args: str, user: CurrentUser) -> tuple[dict, str]:
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        return {"error": "INVALID_ARGUMENTS"}, "invalid_arguments"
    if name == "list_my_accounts":
        return list_my_accounts(user), "ok"
    if name == "get_recent_transactions":
        result = get_recent_transactions(user, args.get("account_id", ""), args.get("limit", 5))
        return result, ("access_denied" if result.get("error") == "ACCESS_DENIED" else
                        "error" if result.get("error") else "ok")
    return {"error": "UNKNOWN_TOOL"}, "unknown_tool"


def explain_transactions(llm: LLMClient, user: CurrentUser, question: str, usage: Usage,
                         account_number: str | None = None, count: int | None = None,
                         temperature: float | None = None) -> dict:
    tpl = prompts.load("transaction_explainer", settings.explain_prompt_version)
    hint = ""
    if account_number:
        hint += f"\nThe customer is asking about account {account_number}."
    if count:
        hint += f"\nThe customer wants their last {count} transactions."
    messages = tpl.render(question=question + hint, today=date.today().isoformat())
    trace: list[dict] = []
    start = time.perf_counter()
    for _ in range(MAX_TOOL_ROUNDS):
        res = llm.chat(messages, temperature=settings.explain_temperature if temperature is None else temperature,
                       top_p=settings.explain_top_p, max_tokens=settings.explain_max_tokens,
                       purpose="transaction_explainer", tools=TOOLS, tool_choice="auto")
        usage.add_chat(res.usage)
        msg = res.message
        if not msg.tool_calls:
            answer, _ = mask_pii(msg.content or "")
            return {"answer": answer.strip(), "tool_calls": trace, "prompt_id": tpl.id,
                    "access_denied": any(t["status"] == "access_denied" for t in trace),
                    "latency_ms": round((time.perf_counter() - start) * 1000, 1)}
        messages.append({"role": "assistant", "content": msg.content, "tool_calls": [
            {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
            for tc in msg.tool_calls]})
        for tc in msg.tool_calls:
            result, status = execute_tool(tc.function.name, tc.function.arguments, user)
            trace.append({"tool": tc.function.name, "arguments": json.loads(tc.function.arguments or "{}"), "status": status,
                          "rows_returned": len(result.get("transactions", result.get("accounts", [])))})
            log_event(logger, "tool call executed", tool=tc.function.name, status=status, user_id=user.user_id)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(result, default=str)})
    return {"answer": "I couldn't complete the explanation right now. Please try again.", "tool_calls": trace,
            "prompt_id": tpl.id, "access_denied": False, "latency_ms": round((time.perf_counter() - start) * 1000, 1)}
