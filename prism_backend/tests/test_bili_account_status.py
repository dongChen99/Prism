"""Explicit status checks must use a live account match, never a platform default."""
import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from automation_worker import worker
from myUtils.fast_cookie_validator import FastCookieValidator
from myUtils.login_status_checker import cookie_manager, login_status_checker


@pytest.mark.parametrize(("nav", "expected"), [
    ({"code": 0, "data": {"isLogin": True, "mid": 123}}, "logged_in"),
    ({"code": 0, "data": {"isLogin": True, "mid": 456}}, "error"),
    ({"code": 0, "data": {"isLogin": True}}, "error"),
    ({"code": 0, "data": {"isLogin": False}}, "session_expired"),
    ({"code": -101}, "session_expired"),
    ({"code": -500}, "error"),
    (None, "error"),
])
def test_explicit_bili_check(nav, expected):
    acc = {"platform": "bilibili", "cookie_file": "test.json", "account_id": "test", "user_id": "123"}
    probe = AsyncMock(return_value={"data": nav})
    save = Mock()
    with (patch.object(cookie_manager, "list_flat_accounts", return_value=[acc]),
          patch.object(FastCookieValidator, "validate_cookie_fast", probe),
          patch.object(login_status_checker, "update_login_status", save)):
        response = asyncio.run(worker._check_specific_accounts_status(["test"]))
    assert response["checked"] == 1
    assert response["details"][0]["login_status"] == expected
    assert response["logged_in"] == int(expected == "logged_in")
    assert "data" not in response["details"][0]
    assert probe.await_args.kwargs["fallback"] is False
    save.assert_called_once_with("test", "bilibili", expected)
