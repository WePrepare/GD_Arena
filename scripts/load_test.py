"""Load test the API: `python scripts/load_test.py --url https://api.example --users 200`.

Each virtual student registers, opens a practice session, reads it back and
checks their coach page. It does not join LiveKit rooms; load-test media with
LiveKit's own `lk load-test`. Creates real accounts: use a staging environment.
"""

import argparse
import asyncio
import statistics
import time
import uuid

import httpx


async def student(client: httpx.AsyncClient, times: list[float], errors: list[str]) -> None:
    async def call(method: str, path: str, **kwargs) -> dict | None:
        began = time.monotonic()
        try:
            response = await client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            errors.append(f"{path}: {type(exc).__name__}")
            return None
        times.append(time.monotonic() - began)
        if response.status_code >= 400:
            errors.append(f"{path}: {response.status_code}")
            return None
        return response.json() if response.content else {}

    account = {
        "email": f"load-{uuid.uuid4().hex[:12]}@example.com",
        "password": uuid.uuid4().hex + "Aa1!",
        "full_name": "Load Test",
    }
    if await call("POST", "/api/v1/auth/register", json=account) is None:
        return
    tokens = await call("POST", "/api/v1/auth/login", json=account)
    if tokens is None:
        return
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    created = await call(
        "POST",
        "/api/v1/practice",
        headers=headers,
        json={"topic": "Load test topic", "personas": [{"preset": "arjun"}]},
    )
    if created:
        await call("GET", f"/api/v1/sessions/{created['id']}", headers=headers)
    await call("GET", "/api/v1/coaching/profile", headers=headers)


async def main(url: str, users: int, at_once: int) -> int:
    times: list[float] = []
    errors: list[str] = []
    gate = asyncio.Semaphore(at_once)
    async with httpx.AsyncClient(base_url=url, timeout=30) as client:

        async def one() -> None:
            async with gate:
                await student(client, times, errors)

        began = time.monotonic()
        await asyncio.gather(*(one() for _ in range(users)))
    took = time.monotonic() - began
    print(f"{len(times)} requests in {took:.1f}s, {len(errors)} errors")
    if len(times) > 1:
        cuts = statistics.quantiles(times, n=100)
        print(f"p50 {cuts[49] * 1000:.0f} ms, p95 {cuts[94] * 1000:.0f} ms")
    for line in sorted(set(errors))[:10]:
        print("  ", line)
    return 1 if errors else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--users", type=int, default=50)
    parser.add_argument("--at-once", type=int, default=20)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.url, args.users, args.at_once)))
