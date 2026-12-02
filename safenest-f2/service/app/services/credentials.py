"""CredentialService (F2.9): one broker user per device, key stored only as a hash."""
from __future__ import annotations

import hashlib

from ..mqtt import BrokerAdmin, device_topics
from ..util import random_key


def key_hash(key: str) -> str:
    return "sha256:" + hashlib.sha256(key.encode()).hexdigest()


def topic_prefix(device: dict) -> str:
    """A device may use only sn/{houseId}/{deviceId}/#.

    The edge gateway relays for every device of its house, so its rule is the
    house prefix sn/{houseId}/# (system design: "only its own house prefix").
    """
    if device["type"] == "gateway":
        return f"sn/{device['houseId']}"
    return device_topics(device["houseId"], device["deviceId"])


class CredentialService:
    def __init__(self, admin: BrokerAdmin, store):
        self.admin = admin
        self.store = store

    async def issue(self, device: dict) -> tuple[str, str]:
        key = random_key()
        await self.admin.create_user(device["deviceId"], key, topic_prefix(device))
        await self.store.update_device(device["deviceId"], {"credUsername": device["deviceId"], "credKeyHash": key_hash(key)})
        return device["deviceId"], key

    async def rotate(self, device: dict) -> tuple[str, str]:
        key = random_key()
        await self.admin.set_password(device["deviceId"], key)
        await self.store.update_device(device["deviceId"], {"credKeyHash": key_hash(key)})
        return device["deviceId"], key

    async def revoke(self, device: dict) -> None:
        await self.admin.revoke(device["deviceId"])
        await self.store.update_device(device["deviceId"], {"credKeyHash": None})
