"""Function-calling tool must enforce ownership of the account (no leakage across customers)."""
from app import tools
from app.common import ApiError, CurrentUser

USER = CurrentUser(user_id="u-alice", role="CUSTOMER", username="alice", token="t")


def test_invalid_account_format_rejected_without_calls(monkeypatch):
    called = []
    monkeypatch.setattr(tools, "call_service", lambda *a, **k: called.append(a))
    r = tools.get_recent_transactions(USER, "12345; DROP TABLE", 3)
    assert r["error"] == "INVALID_ACCOUNT_ID" and called == []


def test_other_customers_account_returns_access_denied(monkeypatch):
    def fake(method, url, **kw):
        raise ApiError(403, "FORBIDDEN", "You do not have access to this account")
    monkeypatch.setattr(tools, "call_service", fake)
    r = tools.get_recent_transactions(USER, "SB9999999999", 3)
    assert r["error"] == "ACCESS_DENIED" and "transactions" not in r


def test_owned_account_returns_limited_rows(monkeypatch):
    class R:
        def __init__(self, d): self.d = d
        def json(self): return self.d
    stmt = {"transactions": [{"date": "2026-12-04T10:00:00", "kind": "DEPOSIT", "direction": "CREDIT", "amount": "100.00",
                              "running_balance": "100.00", "counterparty_account": None, "description": None}] * 3}
    def fake(method, url, **kw):
        if url.endswith("/statement"):
            assert kw["params"]["limit"] == 3
            return R(stmt)
        return R({"user_id": "u-alice", "account_type": "SAVINGS", "balance": "100.00", "currency": "INR"})
    monkeypatch.setattr(tools, "call_service", fake)
    r = tools.get_recent_transactions(USER, "sb1234567890", 3)
    assert r["account_number"] == "SB1234567890" and len(r["transactions"]) == 3
