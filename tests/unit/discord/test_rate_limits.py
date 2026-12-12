import httpx
import pytest

from app.modules.discord.client import DiscordClient


@pytest.mark.parametrize("global_limit", [True, False])
def test_feed_rate_limit_only_pauses_dm_when_global(app_settings, global_limit):
    calls = []

    def provider(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/channels/100/messages"):
            return httpx.Response(
                429,
                headers={"Retry-After": "30", "X-RateLimit-Bucket": "channel_messages"},
                json={"global": global_limit},
            )
        return httpx.Response(200, json={"id": "900"})

    client = DiscordClient(app_settings, httpx.MockTransport(provider))
    assert client.send("100", {}, "first").status == 429
    assert client.send("100", {}, "deferred").status == 429
    assert client.send("200", {}, "dm").status == (429 if global_limit else 200)
    assert len(calls) == (1 if global_limit else 2)
