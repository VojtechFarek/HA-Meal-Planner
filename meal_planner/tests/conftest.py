from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import INGRESS_PROXY_IP, Config
from app.main import create_app

INGRESS_PREFIX = "/api/hassio_ingress/AbCdEf123_-x"


@pytest.fixture
def dev_config(tmp_path: Path) -> Config:
    return Config(dev_mode=True, data_dir=tmp_path)


@pytest.fixture
def prod_config(tmp_path: Path) -> Config:
    return Config(dev_mode=False, data_dir=tmp_path)


@pytest.fixture
def client(dev_config: Config):
    with TestClient(create_app(dev_config)) as c:
        yield c


@pytest.fixture
def ingress_client(prod_config: Config):
    """A client that looks exactly like the HA ingress proxy."""
    with TestClient(
        create_app(prod_config),
        client=(INGRESS_PROXY_IP, 40000),
        headers={"X-Ingress-Path": INGRESS_PREFIX},
    ) as c:
        yield c
