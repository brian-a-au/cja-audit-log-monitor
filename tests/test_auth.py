"""Tests for authentication module."""

import re
import threading
import time

import httpx
import pytest
from pydantic import SecretStr
from pytest_httpx import HTTPXMock

from cja_audit_log_monitor.auth import ADOBE_BUSY, AuthenticationError, TokenManager
from cja_audit_log_monitor.config import CJASettings

pytestmark = pytest.mark.httpx_mock(can_send_already_matched_responses=True)


class TestTokenManager:
    """Tests for TokenManager class."""

    def test_get_oauth_token(
        self,
        sample_settings: CJASettings,
        httpx_mock: HTTPXMock,
    ) -> None:
        """Test OAuth token acquisition."""
        httpx_mock.add_response(
            url="https://ims-na1.adobelogin.com/ims/token/v3",
            json={
                "access_token": "test_access_token",
                "token_type": "bearer",
                "expires_in": 86400,
            },
        )

        token_manager = TokenManager(sample_settings)
        token = token_manager.get_token()

        assert token == "test_access_token"

    def test_token_caching(
        self,
        sample_settings: CJASettings,
        httpx_mock: HTTPXMock,
    ) -> None:
        """Test that tokens are cached and reused."""
        httpx_mock.add_response(
            url="https://ims-na1.adobelogin.com/ims/token/v3",
            json={
                "access_token": "test_token",
                "token_type": "bearer",
                "expires_in": 86400,
            },
        )

        token_manager = TokenManager(sample_settings)
        token1 = token_manager.get_token()
        token2 = token_manager.get_token()

        assert token1 == token2
        # Only one HTTP request should have been made
        assert len(httpx_mock.get_requests()) == 1

    def test_token_invalidation(
        self,
        sample_settings: CJASettings,
        httpx_mock: HTTPXMock,
    ) -> None:
        """Test token invalidation forces refresh."""
        httpx_mock.add_response(
            url="https://ims-na1.adobelogin.com/ims/token/v3",
            json={
                "access_token": "token_1",
                "token_type": "bearer",
                "expires_in": 86400,
            },
        )
        httpx_mock.add_response(
            url="https://ims-na1.adobelogin.com/ims/token/v3",
            json={
                "access_token": "token_2",
                "token_type": "bearer",
                "expires_in": 86400,
            },
        )

        token_manager = TokenManager(sample_settings)
        token1 = token_manager.get_token()
        token_manager.invalidate_token()
        token2 = token_manager.get_token()

        assert token1 == "token_1"
        assert token2 == "token_2"

    def test_oauth_error_handling(
        self,
        sample_settings: CJASettings,
        httpx_mock: HTTPXMock,
    ) -> None:
        """Test OAuth error is properly raised with helpful message."""
        httpx_mock.add_response(
            url="https://ims-na1.adobelogin.com/ims/token/v3",
            status_code=401,
            json={"error": "invalid_client"},
        )

        token_manager = TokenManager(sample_settings)
        with pytest.raises(AuthenticationError) as exc_info:
            token_manager.get_token()

        assert "invalid_client" in str(exc_info.value)

    def test_no_credentials_error(self) -> None:
        """Test error when no credentials configured."""
        # Explicitly create settings with empty credentials (bypass .env loading)
        settings = CJASettings(
            client_id="",
            secret="",
            org_id="",
            _env_file=None,  # Disable .env loading for this test
        )
        token_manager = TokenManager(settings)

        with pytest.raises(AuthenticationError) as exc_info:
            token_manager.get_token()

        assert "OAuth not configured" in str(exc_info.value)

    def test_get_auth_headers(
        self,
        sample_settings: CJASettings,
        httpx_mock: HTTPXMock,
    ) -> None:
        """Test auth headers generation."""
        httpx_mock.add_response(
            url="https://ims-na1.adobelogin.com/ims/token/v3",
            json={
                "access_token": "test_token",
                "token_type": "bearer",
                "expires_in": 86400,
            },
        )

        token_manager = TokenManager(sample_settings)
        headers = token_manager.get_auth_headers()

        assert headers["Authorization"] == "Bearer test_token"
        assert headers["x-api-key"] == sample_settings.client_id
        assert headers["x-gw-ims-org-id"] == sample_settings.org_id

    def test_is_token_valid_no_token(self, sample_settings: CJASettings) -> None:
        """Test _is_token_valid returns False when no token."""
        token_manager = TokenManager(sample_settings)
        assert token_manager._is_token_valid() is False


def test_token_response_without_access_token(httpx_mock: HTTPXMock, sample_settings) -> None:
    httpx_mock.add_response(url=re.compile(".*/ims/token/v3"), json={"error": "weird"})
    with pytest.raises(AuthenticationError, match="access_token"):
        TokenManager(sample_settings).get_token()


def test_oauth_error_body_redacted(httpx_mock: HTTPXMock, sample_settings) -> None:
    httpx_mock.add_response(
        url=re.compile(".*/ims/token/v3"),
        status_code=400,
        text="bad request client_secret=TOPSECRET&x=1",
    )
    with pytest.raises(AuthenticationError) as info:
        TokenManager(sample_settings).get_token()
    assert "TOPSECRET" not in str(info.value)


@pytest.mark.parametrize("as_json", [True, False])
def test_oauth_error_that_repeats_the_secret_is_redacted(
    httpx_mock: HTTPXMock, sample_settings, as_json: bool
) -> None:
    secret = "fake secret/with+marks"
    settings = sample_settings.model_copy(update={"secret": SecretStr(secret)})
    text = f"the secret {secret} is wrong, sent as fake+secret%2Fwith%2Bmarks"
    answer = {"json": {"error": secret, "error_description": text}} if as_json else {"text": text}
    httpx_mock.add_response(url=re.compile(".*/ims/token/v3"), status_code=400, **answer)
    with pytest.raises(AuthenticationError) as info:
        TokenManager(settings).get_token()
    for shown in (str(info.value), info.value.detail):
        assert "with" not in shown
        assert "is wrong" in shown


def test_the_code_is_found_before_the_secret_is_removed(
    httpx_mock: HTTPXMock, sample_settings
) -> None:
    settings = sample_settings.model_copy(update={"secret": SecretStr("secret")})
    answer = {"error": "invalid_client", "error_description": "invalid client_secret parameter"}
    httpx_mock.add_response(url=re.compile(".*/ims/token/v3"), status_code=401, json=answer)
    with pytest.raises(AuthenticationError) as info:
        TokenManager(settings).get_token()
    assert info.value.code == "bad_secret"


def test_token_info_repr_hides_token() -> None:
    from cja_audit_log_monitor.models import TokenInfo

    info = TokenInfo(access_token="TOKSENTINEL", expires_in=10)
    assert "TOKSENTINEL" not in repr(info)


def test_token_response_not_json(httpx_mock: HTTPXMock, sample_settings) -> None:
    httpx_mock.add_response(url=re.compile(".*/ims/token/v3"), text="<html>oops</html>")
    with pytest.raises(AuthenticationError, match="non-JSON"):
        TokenManager(sample_settings).get_token()


class TestTokenManagerThreads:
    """Concurrent callers share one token request."""

    def test_concurrent_get_token_makes_one_request(
        self, sample_settings: CJASettings, httpx_mock: HTTPXMock
    ) -> None:
        def slow_token(request: httpx.Request) -> httpx.Response:
            time.sleep(0.1)  # keep the request in flight so the other threads pile up
            return httpx.Response(
                200,
                json={"access_token": "shared", "token_type": "bearer", "expires_in": 86400},
            )

        httpx_mock.add_callback(
            slow_token,
            url="https://ims-na1.adobelogin.com/ims/token/v3",
            is_reusable=True,
        )
        manager = TokenManager(sample_settings)
        barrier = threading.Barrier(8)
        tokens: list[str] = []

        def worker() -> None:
            barrier.wait()
            tokens.append(manager.get_token())

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert tokens == ["shared"] * 8
        assert len(httpx_mock.get_requests()) == 1


class TestTokenLifecycle:
    """Expiry and the token request itself (G50)."""

    IMS = "https://ims-na1.adobelogin.com/ims/token/v3"

    def test_expired_token_is_fetched_again(
        self, sample_settings: CJASettings, httpx_mock: HTTPXMock
    ) -> None:
        from datetime import UTC, datetime, timedelta

        httpx_mock.add_response(url=self.IMS, json={"access_token": "a", "expires_in": 86400})
        httpx_mock.add_response(url=self.IMS, json={"access_token": "b", "expires_in": 86400})
        manager = TokenManager(sample_settings)
        assert manager.get_token() == "a"
        manager._token_expiry = datetime.now(UTC) - timedelta(seconds=1)
        assert manager.get_token() == "b"

    def test_token_request_sends_the_credentials(
        self, sample_settings: CJASettings, httpx_mock: HTTPXMock
    ) -> None:
        from urllib.parse import parse_qs

        httpx_mock.add_response(url=self.IMS, json={"access_token": "a", "expires_in": 86400})
        TokenManager(sample_settings).get_token()
        body = parse_qs(httpx_mock.get_requests()[0].content.decode())
        assert body["grant_type"] == ["client_credentials"]
        assert body["client_id"] == [sample_settings.client_id]
        assert body["client_secret"] == [sample_settings.secret.get_secret_value()]
        assert body["scope"] == [",".join(sample_settings.scopes_list)]


class TestTransientFailures:
    """IMS outages and network errors are marked transient; bad credentials are not (G2)."""

    IMS = "https://ims-na1.adobelogin.com/ims/token/v3"

    @pytest.mark.parametrize("status", [429, 500, 503])
    def test_ims_server_error_is_transient(
        self, sample_settings: CJASettings, httpx_mock: HTTPXMock, status: int
    ) -> None:
        httpx_mock.add_response(url=self.IMS, status_code=status, text="busy")
        with pytest.raises(AuthenticationError) as info:
            TokenManager(sample_settings).get_token()
        assert info.value.transient is True

    @pytest.mark.parametrize("status", [429, 500, 503])
    @pytest.mark.parametrize(
        "body",
        [
            {"error": "invalid_client", "error_description": "invalid client_secret"},
            {"error": "invalid_client", "error_description": "unknown client"},
            {"error": "invalid_scope", "error_description": "scope not allowed"},
        ],
    )
    def test_the_status_decides_before_the_body(
        self, sample_settings: CJASettings, httpx_mock: HTTPXMock, status: int, body
    ) -> None:
        """A 429 or 5xx is sign_in_failed even when the body names a credential error."""
        httpx_mock.add_response(url=self.IMS, status_code=status, json=body)
        with pytest.raises(AuthenticationError) as info:
            TokenManager(sample_settings).get_token()
        assert info.value.code == "sign_in_failed"
        assert info.value.transient is True
        assert info.value.detail == f"HTTP {status}: {body['error_description']} {ADOBE_BUSY}"
        assert str(info.value) == (
            f"OAuth error ({status}): {body['error']} - {body['error_description']} {ADOBE_BUSY}"
        )

    def test_network_error_is_transient(
        self, sample_settings: CJASettings, httpx_mock: HTTPXMock
    ) -> None:
        httpx_mock.add_exception(httpx.ConnectError("dns"), url=self.IMS)
        with pytest.raises(AuthenticationError) as info:
            TokenManager(sample_settings).get_token()
        assert info.value.transient is True

    @pytest.mark.parametrize("status", [400, 401])
    def test_bad_credentials_are_not_transient(
        self, sample_settings: CJASettings, httpx_mock: HTTPXMock, status: int
    ) -> None:
        httpx_mock.add_response(url=self.IMS, status_code=status, json={"error": "invalid_client"})
        with pytest.raises(AuthenticationError) as info:
            TokenManager(sample_settings).get_token()
        assert info.value.transient is False

    def test_missing_credentials_are_not_transient(self) -> None:
        with pytest.raises(AuthenticationError) as info:
            TokenManager(CJASettings(_env_file=None)).get_token()
        assert info.value.transient is False


class TestTokenEdges:
    IMS = "https://ims-na1.adobelogin.com/ims/token/v3"

    def test_short_lived_token_is_reused(self, sample_settings, httpx_mock) -> None:
        httpx_mock.add_response(url=self.IMS, json={"access_token": "a", "expires_in": 200})
        manager = TokenManager(sample_settings)
        manager.get_token()
        manager.get_token()
        assert len(httpx_mock.get_requests()) == 1

    def test_huge_expires_in_does_not_raise(self, sample_settings, httpx_mock) -> None:
        httpx_mock.add_response(url=self.IMS, json={"access_token": "a", "expires_in": 10**20})
        assert TokenManager(sample_settings).get_token() == "a"

    def test_empty_token_is_an_error(self, sample_settings, httpx_mock) -> None:
        httpx_mock.add_response(url=self.IMS, json={"access_token": "", "expires_in": 100})
        with pytest.raises(AuthenticationError):
            TokenManager(sample_settings).get_token()

    def test_ims_error_description_is_cut_and_redacted(self, sample_settings, httpx_mock):
        description = "client_secret=TOPSECRET " + "x" * 1000
        httpx_mock.add_response(
            url=self.IMS,
            status_code=400,
            json={"error": "invalid_request", "error_description": description},
        )
        with pytest.raises(AuthenticationError) as info:
            TokenManager(sample_settings).get_token()
        assert "TOPSECRET" not in str(info.value)
        assert len(str(info.value)) < 400


class TestImsMessages:
    """The hint shown for each IMS failure a misconfigured setup can hit."""

    IMS = "https://ims-na1.adobelogin.com/ims/token/v3"

    @pytest.mark.parametrize(
        ("code", "hint"),
        [
            ("invalid_scope", "Copy SCOPES exactly"),
            ("unauthorized_client", "Ensure OAuth Server-to-Server is enabled"),
            ("something_new", "OAuth error (400): something_new - why"),
        ],
    )
    def test_oauth_error_codes(self, sample_settings, httpx_mock, code, hint) -> None:
        httpx_mock.add_response(
            url=self.IMS, status_code=400, json={"error": code, "error_description": "why"}
        )
        with pytest.raises(AuthenticationError, match=re.escape(hint)) as info:
            TokenManager(sample_settings).get_token()
        assert info.value.transient is False

    @pytest.mark.parametrize(
        ("status", "hint"),
        [
            (401, "401 Unauthorized: Check that credentials are current"),
            (403, "403 Forbidden: Ensure both CJA API and Experience Platform API"),
            (418, "OAuth authentication failed: 418 - client_secret=*** teapot"),
        ],
    )
    def test_a_non_json_error_body(self, sample_settings, httpx_mock, status, hint) -> None:
        httpx_mock.add_response(
            url=self.IMS, status_code=status, text="client_secret=abc123 teapot"
        )
        with pytest.raises(AuthenticationError, match=re.escape(hint)) as info:
            TokenManager(sample_settings).get_token()
        assert "abc123" not in str(info.value)

    @pytest.mark.parametrize("body", [{}, ["not", "an", "object"], {"access_token": {"a": 1}}])
    def test_a_token_response_without_a_usable_token(self, sample_settings, httpx_mock, body):
        httpx_mock.add_response(url=self.IMS, json=body)
        with pytest.raises(AuthenticationError, match="IMS response had no access_token"):
            TokenManager(sample_settings).get_token()

    @pytest.mark.parametrize("expires_in", ["soon", None, "86399.0", [1], "1e400"])
    def test_an_unreadable_lifetime_is_named_in_the_error(
        self, sample_settings, httpx_mock, expires_in
    ):
        if expires_in == "1e400":  # JSON reads this as float infinity, which int() refuses
            httpx_mock.add_response(url=self.IMS, text='{"access_token": "a", "expires_in": 1e400}')
        else:
            httpx_mock.add_response(
                url=self.IMS, json={"access_token": "a", "expires_in": expires_in}
            )
        with pytest.raises(AuthenticationError, match="IMS response had an unreadable expires_in"):
            TokenManager(sample_settings).get_token()

    @pytest.mark.parametrize("expires_in", [0, -5])
    def test_a_zero_lifetime_token_is_still_reused(self, sample_settings, httpx_mock, expires_in):
        """A token IMS says lasts 0 seconds is kept a minute, not fetched per request."""
        from datetime import UTC, datetime, timedelta

        httpx_mock.add_response(url=self.IMS, json={"access_token": "a", "expires_in": expires_in})
        manager = TokenManager(sample_settings)
        manager.get_token()
        manager.get_token()
        assert len(httpx_mock.get_requests()) == 1
        assert manager._token_expiry is not None
        kept = manager._token_expiry - datetime.now(UTC)
        assert timedelta(seconds=55) < kept <= timedelta(seconds=60)


@pytest.mark.parametrize("secret", ["abc&def12345", "my secret 1234", "x=1&client_secret=zz99"])
def test_a_secret_with_a_separator_is_removed_whole(
    httpx_mock: HTTPXMock, sample_settings, secret: str
) -> None:
    settings = sample_settings.model_copy(update={"secret": SecretStr(secret)})
    answer = {"error": "invalid_request", "error_description": f"rejected client_secret={secret}"}
    httpx_mock.add_response(url=re.compile(".*/ims/token/v3"), status_code=400, json=answer)
    with pytest.raises(AuthenticationError) as info:
        TokenManager(settings).get_token()
    for shown in (str(info.value), info.value.detail):
        assert secret[-4:] not in shown
        assert "rejected" in shown


@pytest.mark.parametrize("as_json", [True, False])
def test_oauth_error_that_repeats_the_client_id_masks_it(
    httpx_mock: HTTPXMock, sample_settings, as_json: bool
) -> None:
    client_id = "aaaa1111bbbb2222cccc3333dddd4444"
    settings = sample_settings.model_copy(update={"client_id": client_id})
    text = f"invalid client_id {client_id}"
    answer = (
        {"json": {"error": "invalid_client", "error_description": text}}
        if as_json
        else {"text": text}
    )
    httpx_mock.add_response(url=re.compile(".*/ims/token/v3"), status_code=400, **answer)
    with pytest.raises(AuthenticationError) as info:
        TokenManager(settings).get_token()
    for shown in (str(info.value), info.value.detail):
        assert "1111bbbb" not in shown
        assert "aaaa****4444" in shown


def test_a_sign_in_error_does_not_carry_the_request(httpx_mock: HTTPXMock, sample_settings) -> None:
    """The request body holds the secret, so the httpx error is not chained."""
    httpx_mock.add_response(url=re.compile(".*/ims/token/v3"), status_code=400, text="no")
    with pytest.raises(AuthenticationError) as info:
        TokenManager(sample_settings).get_token()
    assert info.value.__cause__ is None

    httpx_mock.add_exception(httpx.ConnectError("refused"), url=re.compile(".*/ims/token/v3"))
    with pytest.raises(AuthenticationError) as info:
        TokenManager(sample_settings).get_token()
    assert info.value.__cause__ is None


@pytest.mark.parametrize(
    "answer", [{"access_token": {"a": 1}}, {"access_token": "x", "expires_in": "soon"}]
)
def test_a_200_answer_with_an_unreadable_token_is_unreachable(
    httpx_mock: HTTPXMock, sample_settings, answer: dict
) -> None:
    httpx_mock.add_response(url=re.compile(".*/ims/token/v3"), json=answer)
    with pytest.raises(AuthenticationError) as info:
        TokenManager(sample_settings).get_token()
    assert info.value.code == "unreachable"
