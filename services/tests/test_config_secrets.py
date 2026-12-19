"""Outside APP_ENV=local, a shipped default secret stops the app at start-up.

Deployment_Analysis readiness scan, high finding: services/common/config.py ships
a JWT secret and a LiveKit secret as defaults, so anyone who has read this file
could sign a session token for a server started with them.
"""

import pytest
from pydantic import ValidationError

from services.common.config import Settings

REAL = {
    "jwt_secret": "j" * 48,
    "livekit_api_secret": "l" * 48,
    "postgres_password": "p" * 24,
    "minio_root_password": "m" * 24,
}


@pytest.fixture(autouse=True)
def _no_secrets_from_the_environment(monkeypatch):
    for name in [*REAL, "app_env"]:
        monkeypatch.delenv(name.upper(), raising=False)


def test_local_runs_on_the_defaults():
    assert Settings(_env_file=None).app_env == "local"


def test_production_with_a_default_secret_refuses_to_start():
    with pytest.raises(ValidationError) as caught:
        Settings(
            _env_file=None,
            app_env="production",
            **{**REAL, "jwt_secret": Settings.model_fields["jwt_secret"].default},
        )
    assert "JWT_SECRET" in str(caught.value)
    assert "LIVEKIT_API_SECRET" not in str(caught.value)


def test_production_names_every_default_secret_left():
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, app_env="production")
    for name in REAL:
        assert name.upper() in str(caught.value)


def test_production_with_real_secrets_starts():
    assert Settings(_env_file=None, app_env="production", **REAL).app_env == "production"
