"""Adapter/Factory: builds the adapter for a biller from configuration.

Adding a biller means one new adapter class (registered with @register_adapter)
and one configuration entry. This file does not change.
"""
import os

from app.billers.aquaco import AquaCoAdapter
from app.billers.base import BillerAdapter
from app.billers.electroco import ElectroCoAdapter
from app.billers.topupnet import TopUpNetAdapter

ADAPTER_TYPES: dict[str, type[BillerAdapter]] = {
    "electroco": ElectroCoAdapter,
    "aquaco": AquaCoAdapter,
    "topupnet": TopUpNetAdapter,
}


class UnknownBiller(Exception):
    pass


def register_adapter(type_name: str):
    def decorator(cls):
        ADAPTER_TYPES[type_name] = cls
        return cls

    return decorator


class BillerAdapterFactory:
    def __init__(self, config: dict[str, dict]):
        self._config = config
        self._adapters: dict[str, BillerAdapter] = {}

    def for_biller(self, code: str) -> BillerAdapter:
        if code not in self._adapters:
            if code not in self._config:
                raise UnknownBiller(code)
            settings = dict(self._config[code])
            adapter_type = ADAPTER_TYPES[settings.pop("type")]
            self._adapters[code] = adapter_type(**settings)
        return self._adapters[code]


def load_config() -> dict[str, dict]:
    """Biller settings. Addresses and the timeout come from the environment."""
    timeout = float(os.environ.get("BILLER_TIMEOUT_SECONDS", "10"))
    return {
        "electroco": {
            "type": "electroco",
            "base_url": os.environ.get("ELECTROCO_URL", "http://localhost:9001"),
            "timeout_seconds": timeout,
        },
        "aquaco": {
            "type": "aquaco",
            "base_url": os.environ.get("AQUACO_URL", "http://localhost:9002"),
            "timeout_seconds": timeout,
        },
        "topupnet": {
            "type": "topupnet",
            "base_url": os.environ.get("TOPUPNET_URL", "http://localhost:9003"),
            "callback_url": os.environ.get(
                "TOPUPNET_CALLBACK_URL", "http://localhost:8000/callbacks/topupnet"
            ),
            "timeout_seconds": timeout,
        },
    }
