"""Music Assistant server answers on the NUC at the pinned version.

`GET /info` needs no authentication (observed on 2.10.9: it returns
server_id, server_version, onboard_done, status and the base URLs).
"""

import pytest
import requests
from test_compose import MUSIC_ASSISTANT_IMAGE

MA_INFO_URL = "http://127.0.0.1:8095/info"
HTTP_TIMEOUT = 10


@pytest.mark.stack
def test_music_assistant_info() -> None:
    expected_version = MUSIC_ASSISTANT_IMAGE.rsplit(":", 1)[1]
    response = requests.get(MA_INFO_URL, timeout=HTTP_TIMEOUT)
    assert response.status_code == 200, response.text
    info = response.json()
    print(f"music assistant: version {info.get('server_version')}, status {info.get('status')}")
    assert info["server_version"] == expected_version
    assert info["homeassistant_addon"] is False
