"""Synthetic room: `python -m services.synthetic`. Exit code 0 means a student could use it.

Signs in as a dedicated account, opens a one-person room with an AI panel, joins
the LiveKit room and waits to hear the panel. Needs SYNTHETIC_API_URL,
SYNTHETIC_EMAIL and SYNTHETIC_PASSWORD. Runs in the panel worker's image.
"""

import asyncio
import json
import os
import sys
import time

import httpx

HEAR_SECONDS = 45


async def _heard_the_panel(url: str, token: str) -> bool:
    from livekit import rtc

    room = rtc.Room()
    heard = asyncio.Event()

    @room.on("track_subscribed")
    def on_track(track, publication, participant) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            heard.set()

    await room.connect(url, token)
    try:
        await asyncio.wait_for(heard.wait(), HEAR_SECONDS)
        return True
    except TimeoutError:
        return False
    finally:
        await room.disconnect()


async def check(api: str, email: str, password: str) -> dict:
    began = time.monotonic()
    async with httpx.AsyncClient(base_url=api, timeout=20) as client:

        async def post(path: str, body: dict | None = None) -> dict:
            response = await client.post(path, json=body)
            response.raise_for_status()
            return response.json() if response.content else {}

        health = (await client.get("/health")).json()
        tokens = await post("/api/v1/auth/login", {"email": email, "password": password})
        client.headers["Authorization"] = f"Bearer {tokens['access_token']}"
        await post("/api/v1/privacy/consent", {"kind": "recording"})
        room = await post(
            "/api/v1/sessions",
            {
                "topic": "Synthetic check: should libraries open all night?",
                "min_participants": 1,
                "max_participants": 5,
                "duration_seconds": 120,
                "preparation_seconds": 0,
                "video_required": False,
                "fill_with_ai": True,
            },
        )
        sid = room["id"]
        try:
            await post(f"/api/v1/lobbies/{sid}/ready", {"ready": True})
            await post(f"/api/v1/sessions/{sid}/start")
            media = (await client.get(f"/api/v1/sessions/{sid}/media-token")).json()
            heard = await _heard_the_panel(media["url"], media["token"])
        finally:
            await client.post(f"/api/v1/sessions/{sid}/end")
    return {
        "ok": heard and health.get("status") == "ok",
        "health": health.get("status"),
        "heard_panel": heard,
        "seconds": round(time.monotonic() - began, 1),
    }


def main() -> None:
    result = asyncio.run(
        check(
            os.environ["SYNTHETIC_API_URL"],
            os.environ["SYNTHETIC_EMAIL"],
            os.environ["SYNTHETIC_PASSWORD"],
        )
    )
    print(json.dumps({"message": "synthetic room", **result}))
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
