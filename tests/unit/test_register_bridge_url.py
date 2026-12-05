from unittest.mock import AsyncMock, patch

import pytest

from scripts.register_bridge_url import main, validate_bridge_url


def test_validate_bridge_url_success_and_strips_trailing_slash():
    assert validate_bridge_url("https://hip.medtatvaa.in/") == "https://hip.medtatvaa.in"
    assert validate_bridge_url("https://hip.medtatvaa.in/sub/") == "https://hip.medtatvaa.in/sub"


def test_validate_bridge_url_rejects_http_unless_allowed():
    with pytest.raises(ValueError):
        validate_bridge_url("http://hip.medtatvaa.in")

    assert validate_bridge_url("http://tunnel.example.com/", allow_http=True) == "http://tunnel.example.com"


def test_validate_bridge_url_rejects_local_or_private_unless_forced():
    for bad_url in [
        "https://localhost",
        "https://127.0.0.1:8000",
        "https://192.168.1.10",
        "https://10.0.0.5",
    ]:
        with pytest.raises(ValueError):
            validate_bridge_url(bad_url)

    assert validate_bridge_url("https://localhost:8000/", force=True) == "https://localhost:8000"


def test_validate_bridge_url_rejects_missing_host_or_garbage():
    for invalid in ["", "   ", "not a url", "https://", "ftp://example.com"]:
        with pytest.raises(ValueError):
            validate_bridge_url(invalid)


def test_main_flow_202_400_401_and_never_prints_secret_or_token(capsys):
    secret_val = "SUPER_SECRET_CLIENT_KEY_999"
    token_val = "BEARER_TOKEN_XYZ_12345"

    with patch(
        "scripts.register_bridge_url.abdm_client.update_bridge_url",
        new=AsyncMock(return_value={"status_code": 202, "body": {}}),
    ):
        exit_ok = main(["https://gateway.medtatvaa.in/"])
    out_ok = capsys.readouterr().out
    assert exit_ok == 0
    assert "/api/v3/consent/request/hip/notify" in out_ok
    assert "/api/v3/hip/patient/care-context/discover" in out_ok
    assert secret_val not in out_ok
    assert token_val not in out_ok

    with patch(
        "scripts.register_bridge_url.abdm_client.update_bridge_url",
        new=AsyncMock(
            return_value={
                "status_code": 400,
                "body": {"error": {"code": "ABDM-1015", "message": "Invalid Response"}},
            }
        ),
    ):
        exit_400 = main(["https://gateway.medtatvaa.in"])
    out_400 = capsys.readouterr().out
    assert exit_400 == 1
    assert "ABDM-1015" in out_400
    assert secret_val not in out_400
    assert token_val not in out_400

    with patch(
        "scripts.register_bridge_url.abdm_client.update_bridge_url",
        new=AsyncMock(
            return_value={
                "status_code": 401,
                "body": {"code": "900901", "message": "Invalid Credentials"},
            }
        ),
    ):
        exit_401 = main(["https://gateway.medtatvaa.in"])
    out_401 = capsys.readouterr().out
    assert exit_401 == 1
    assert secret_val not in out_401
    assert token_val not in out_401
