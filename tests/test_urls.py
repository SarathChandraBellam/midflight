from __future__ import annotations

import pytest

from midflight.tasks.urls import BlockedURLError, check_public_url


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://10.1.2.3/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]:8000/",
        "http://192.168.1.1/",
        "ftp://93.184.215.14/",
        "file:///etc/passwd",
        "https://user:pw@93.184.215.14/",
    ],
)
async def test_blocks_private_and_odd_addresses(url: str) -> None:
    with pytest.raises(BlockedURLError):
        await check_public_url(url)


async def test_allows_a_public_address() -> None:
    assert await check_public_url("https://93.184.215.14/page") == "https://93.184.215.14/page"
