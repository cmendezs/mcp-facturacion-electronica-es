"""A confirmation token only executes the tool call it was issued for."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp_einvoicing_core.confirmation import ConfirmationGate, ConfirmationStore

from mcp_facturacion_electronica_es.tools.facturae import (
    es__sign_facturae_xades,
    es__submit_to_face,
)
from mcp_facturacion_electronica_es.tools.sii import es__submit_sii_batch
from mcp_facturacion_electronica_es.tools.verifactu import es__submit_verifactu_to_aeat

_TOOLS = "mcp_facturacion_electronica_es.tools"
_RECORD = "<Record><NIF>B12345674</NIF><NombreRazon>Test SL</NombreRazon></Record>"

# tool -> (confirmed arguments, altered arguments, environment variable naming the target)
_CASES: dict[Callable[..., Any], tuple[dict[str, Any], dict[str, Any], str | None]] = {
    es__sign_facturae_xades: (
        {
            "xml": "<Facturae/>",
            "cert_path": "/certs/a.p12",
            "signature_policy_id": "urn:policy:a",
            "signature_policy_hash": "aGFzaC1h",
        },
        {
            "xml": "<Facturae version='2'/>",
            "cert_path": "/certs/b.p12",
            "signature_policy_id": "urn:policy:b",
            "signature_policy_hash": "aGFzaC1i",
        },
        None,
    ),
    es__submit_to_face: (
        {
            "xml": "<Facturae/>",
            "administrative_unit": "U1",
            "accounting_office": "O1",
            "management_body": "M1",
        },
        {
            "xml": "<Facturae version='2'/>",
            "administrative_unit": "U2",
            "accounting_office": "O2",
            "management_body": "M2",
        },
        "FACE_ENV",
    ),
    es__submit_sii_batch: (
        {"records": [_RECORD], "record_type": "issued", "fiscal_year": 2026},
        {"records": [_RECORD, _RECORD], "record_type": "received", "fiscal_year": 2025},
        "AEAT_ENV",
    ),
    es__submit_verifactu_to_aeat: (
        {"xml": "<RegistroAlta/>", "nif": "B12345674"},
        {"xml": "<RegistroAnulacion/>", "nif": "B87654323"},
        "AEAT_ENV",
    ),
}


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Fresh gate, and every outbound call routed to one shared mock."""
    monkeypatch.setattr("mcp_einvoicing_core.confirmation._HITL_DISABLED", False)
    monkeypatch.setattr(ConfirmationGate, "_default", ConfirmationGate(ConfirmationStore()))
    for name in ("AEAT_READ_ONLY", "AEAT_ENV", "FACE_ENV"):
        monkeypatch.delenv(name, raising=False)

    send = AsyncMock(return_value={"status_code": 200, "body": ""})
    signer = MagicMock()
    signer.is_configured.return_value = True
    signer.from_env.return_value.mtls_submit_files = send
    for module in ("facturae", "sii", "verifactu"):
        monkeypatch.setattr(f"{_TOOLS}.{module}.SignerClient", signer)

    face_client = MagicMock()
    face_client._request = send
    monkeypatch.setattr(f"{_TOOLS}.facturae._build_face_client", lambda url: face_client)
    monkeypatch.setattr(f"{_TOOLS}.facturae._parse_face_response", lambda response: {})
    monkeypatch.setattr(f"{_TOOLS}.sii._merge_sii_records", lambda **kwargs: b"<merged/>")
    monkeypatch.setattr(f"{_TOOLS}.sii._parse_sii_response", lambda body: {})
    monkeypatch.setattr(f"{_TOOLS}.verifactu._parse_verifactu_response", lambda body: {})
    monkeypatch.setattr(f"{_TOOLS}.verifactu._build_chain_result", lambda *args: None)

    async def _sign(*args: Any, **kwargs: Any) -> bytes:
        await send()
        return b"<signed/>"

    signer.from_env.return_value.sign = _sign
    return send


@pytest.mark.parametrize("tool", list(_CASES), ids=lambda t: t.__name__)
async def test_token_rejected_when_the_call_changes(
    tool, backend: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, altered, env_var = _CASES[tool]
    # A new tool argument must be altered here, and added to the handler's payload.
    assert set(altered) == set(inspect.signature(tool).parameters) - {"confirmation_token"}

    token = (await tool(**args))["token"]

    for name, value in altered.items():
        response = await tool(**{**args, name: value}, confirmation_token=token)
        assert response.get("status") == "awaiting_confirmation", name
        assert response["token"] != token, name

    if env_var:
        monkeypatch.setenv(env_var, "production")
        response = await tool(**args, confirmation_token=token)
        assert response.get("status") == "awaiting_confirmation", env_var
        monkeypatch.delenv(env_var)
    backend.assert_not_awaited()

    response = await tool(**args, confirmation_token=token)
    assert "error" not in response and response.get("status") != "awaiting_confirmation"
    backend.assert_awaited_once()


@pytest.mark.parametrize(
    ("issuer", "other"),
    [
        (es__sign_facturae_xades, es__submit_to_face),
        (es__submit_to_face, es__submit_verifactu_to_aeat),
        (es__submit_verifactu_to_aeat, es__submit_sii_batch),
    ],
    ids=lambda t: t.__name__,
)
async def test_token_rejected_for_another_tool(issuer, other, backend: AsyncMock) -> None:
    token = (await issuer(**_CASES[issuer][0]))["token"]

    response = await other(**_CASES[other][0], confirmation_token=token)

    assert response["status"] == "awaiting_confirmation"
    backend.assert_not_awaited()
