# -*- coding: utf-8 -*-
"""Public-only, DNS-pinned transport for user-supplied model endpoints."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import zlib
from collections.abc import AsyncIterator

import httpx

# A customer's own endpoint decides what it sends; these keep its answer from filling the server's memory or time.
MAX_ENDPOINT_ANSWER = 2 * 1024 * 1024
ENDPOINT_SECONDS = 20.0
# The packed answers unpacked here, one layer only; the value is zlib's window setting for the format.
PACKED = {"gzip": zlib.MAX_WBITS | 16, "deflate": zlib.MAX_WBITS}


async def _unpacked(response: httpx.Response, encoding: str) -> AsyncIterator[bytes]:
    """The body unpacked no further than one byte past the limit.

    httpx unpacks a whole network chunk at once, and one chunk of gzip can hold a thousand times its size.
    """
    room = MAX_ENDPOINT_ANSWER + 1
    unpacker = zlib.decompressobj(PACKED[encoding])
    first = True
    async for chunk in response.aiter_raw():
        try:
            piece = unpacker.decompress(chunk, room)
        except zlib.error as error:
            if not (first and encoding == "deflate"):
                raise ValueError("Endpoint answer is damaged") from error
            # "deflate" without the zlib header, which httpx accepts too.
            unpacker = zlib.decompressobj(-zlib.MAX_WBITS)
            try:
                piece = unpacker.decompress(chunk, room)
            except zlib.error as again:
                raise ValueError("Endpoint answer is damaged") from again
        first = False
        room -= len(piece)
        yield piece
        # What follows the end of the packed data would only pile up inside the unpacker.
        if unpacker.eof:
            return


async def bounded_get(
    client: httpx.AsyncClient, url: str, *, headers: dict[str, str], params: dict[str, int] | None = None
) -> httpx.Response:
    """A GET whose answer is read within a total time and size.

    Too long in time raises ``httpx.ReadTimeout``; too long in size, or packed in a way that cannot be bounded,
    raises ``ValueError``.
    """
    wanted = httpx.Headers(headers)
    wanted["accept-encoding"] = "identity"
    body = bytearray()
    try:
        async with asyncio.timeout(ENDPOINT_SECONDS):
            async with client.stream("GET", url, headers=wanted, params=params) as response:
                encoding = response.headers.get("content-encoding", "").lower()
                if encoding in PACKED:
                    chunks = _unpacked(response, encoding)
                elif encoding in ("", "identity"):
                    chunks = response.aiter_bytes()
                else:
                    raise ValueError("Endpoint answer has an unsupported encoding")
                async for chunk in chunks:
                    body += chunk
                    if len(body) > MAX_ENDPOINT_ANSWER:
                        raise ValueError("Endpoint answer is too large")
    except TimeoutError as error:
        raise httpx.ReadTimeout("Endpoint answered too slowly") from error
    kind = response.headers.get("content-type", "")
    return httpx.Response(response.status_code, headers={"content-type": kind}, content=bytes(body))


class PublicEndpointTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.raw_host.decode("ascii")
        if request.url.scheme != "https" or request.url.userinfo:
            raise httpx.ConnectError("Only public HTTPS endpoints are allowed", request=request)
        try:
            records = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(host, request.url.port or 443, type=socket.SOCK_STREAM), 5.0)
        except (OSError, TimeoutError) as error:
            raise httpx.ConnectError("Endpoint DNS lookup failed", request=request) from error
        addresses = [ipaddress.ip_address(record[4][0]) for record in records]
        if not addresses or any(not address.is_global or address.is_multicast for address in addresses):
            raise httpx.ConnectError("Endpoint resolves to a non-public address", request=request)
        # Connect to the inspected address, preserving Host and TLS verification for the original hostname.
        # Resolving the hostname a second time would reintroduce DNS rebinding.
        pinned = httpx.Request(
            request.method, request.url.copy_with(host=str(addresses[0])), headers=request.headers,
            stream=request.stream, extensions={**request.extensions, "sni_hostname": host},
        )
        return await super().handle_async_request(pinned)
