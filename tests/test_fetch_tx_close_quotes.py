import sys
from pathlib import Path

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

import types
from unittest import mock
import pytest

from src.paper_tracker import fetch_tx_close_quotes


def _make_mock_response(text: str):
    """Create a simple mock response object mimicking ``requests.Response``."""
    mock_resp = types.SimpleNamespace()
    mock_resp.text = text
    mock_resp.encoding = "gbk"
    mock_resp.raise_for_status = lambda: None
    return mock_resp


def test_fetch_tx_close_quotes_success():
    """When the Tencent API returns a well‑formed response, the parser extracts the
    expected OHLC fields.
    """
    # Build a fake response with 35 tilde‑separated fields.
    fields = ["0"] * 35
    fields[3] = "9.59"   # close_price
    fields[4] = "9.37"   # pre_close
    fields[33] = "9.70"  # high_price
    fields[34] = "9.20"  # low_price
    joined = "~".join(fields)
    resp_text = f"v_sh600000=\"{joined}\";"

    with mock.patch("requests.get", return_value=_make_mock_response(resp_text)) as mocked_get:
        result = fetch_tx_close_quotes(["sh600000"])
        # Verify that ``requests.get`` was called with the correct URL.
        mocked_get.assert_called_once_with("http://qt.gtimg.cn/q=sh600000", timeout=5)
        # The function should return a dict with the symbol as key.
        assert "sh600000" in result
        q = result["sh600000"]
        # All required fields must be present and correctly parsed.
        assert q["close_price"] == 9.59
        assert q["pre_close"] == 9.37
        assert q["high_price"] == 9.70
        assert q["low_price"] == 9.20


def test_fetch_tx_close_quotes_failure_returns_none():
    """If a network error occurs, the symbol maps to ``None`` instead of raising.
    """
    with mock.patch("requests.get", side_effect=Exception("network error")) as mocked_get:
        result = fetch_tx_close_quotes(["sh600001"])
        mocked_get.assert_called_once_with("http://qt.gtimg.cn/q=sh600001", timeout=5)
        assert result == {"sh600001": None}
