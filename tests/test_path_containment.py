"""The FACe registration number must not redirect the request to another endpoint."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from mcp_facturacion_electronica_es.tools import facturae


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock = MagicMock()
    mock._request = AsyncMock()
    monkeypatch.setattr(facturae, "_build_face_client", lambda _url: mock)
    monkeypatch.setattr(
        facturae, "_parse_face_response", lambda _r: {"codigo": "1200", "status_code": 200}
    )
    return mock


@pytest.mark.parametrize("bad", ["../otro", "1/../../x", "1?x=1", "1#x", "%2e%2e", ".."])
async def test_unsafe_invoice_id_sends_nothing(bad: str, client: MagicMock) -> None:
    result = await facturae.es__get_face_invoice_status(bad)
    assert "invoice_id" in str(result)
    assert "status_description" not in str(result)
    client._request.assert_not_awaited()


async def test_ordinary_invoice_id_is_sent(client: MagicMock) -> None:
    await facturae.es__get_face_invoice_status("202600012345")
    client._request.assert_awaited_once_with("GET", "/facturas/202600012345")
