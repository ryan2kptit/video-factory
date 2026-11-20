"""The test suite itself must never be able to spend money, even when the factory's .env holds real keys."""
import os

import pytest
import requests

from vfactory.core.util import load_env


def test_dotenv_is_not_loaded_in_tests():
    load_env()
    for k in ("XAI_API_KEY", "ELEVENLABS_API_KEY", "TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"):
        assert not os.environ.get(k), k


@pytest.mark.parametrize("url", ["https://api.x.ai/v1/tts", "https://api.elevenlabs.io/v1/voices",
                                 "https://open.tiktokapis.com/v2/post/publish/creator_info/query/"])
def test_real_hosts_are_blocked(url):
    with pytest.raises(AssertionError, match="blocked"):
        requests.post(url, json={}, timeout=1)
