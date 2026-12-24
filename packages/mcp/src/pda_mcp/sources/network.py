"""Use the configured IP for the connection and the original host for TLS."""

import httpx2

from .config import Target


async def request(
    target: Target,
    method: str = "GET",
    *,
    path: str | None = None,
    params: dict[str, str] | None = None,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> httpx2.Response:
    url = httpx2.URL(target.endpoint)
    if url.scheme not in {"http", "https"}:
        raise ValueError("invalid_http_endpoint")
    pinned = url.copy_with(host=target.address)
    if path is not None:
        pinned = pinned.copy_with(path=path, query=None)
    fields = httpx2.Headers(headers)
    fields["Host"] = url.netloc.decode("ascii")
    fields["Accept-Encoding"] = "identity"
    if target.token:
        fields["Authorization"] = "Bearer " + target.token
    async with (
        httpx2.AsyncClient(
            transport=transport,
            timeout=target.timeout,
            trust_env=False,
            follow_redirects=False,
        ) as client,
        client.stream(
            method,
            pinned,
            params=params,
            content=body,
            headers=fields,
            extensions={"sni_hostname": url.host},
        ) as response,
    ):
        if 300 <= response.status_code < 400:
            raise ValueError("redirect_denied")
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError("unexpected_encoding")
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > 262144:
                raise ValueError("response_too_large")
            data.extend(chunk)
        return httpx2.Response(
            response.status_code,
            headers=response.headers,
            content=bytes(data),
            request=response.request,
        )
