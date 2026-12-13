
from typing import Protocol


class NotificationProvider(Protocol):
    def send(self, recipient: str, message: str) -> None: ...


class MockSMSProvider:
    """Local provider used for development and automated tests."""

    def send(self, recipient: str, message: str) -> None:
        if not recipient:
            raise ValueError("SMS recipient is missing")
        print(f"[MOCK SMS] to={recipient}: {message}")


class MockPushProvider:
    """Local provider used for development and automated tests."""

    def send(self, recipient: str, message: str) -> None:
        if not recipient:
            raise ValueError("Push recipient is missing")
        print(f"[MOCK PUSH] to={recipient}: {message}")
