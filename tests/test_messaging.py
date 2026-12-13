import json

import pytest

from app.messaging import publisher, topology


class FakeChannel:
    def __init__(self):
        self.exchanges, self.queues, self.bindings, self.published = [], [], [], []
        self.confirmed = False

    def exchange_declare(self, **kwargs):
        self.exchanges.append(kwargs)

    def queue_declare(self, **kwargs):
        self.queues.append(kwargs["queue"])

    def queue_bind(self, **kwargs):
        self.bindings.append((kwargs["queue"], kwargs["routing_key"]))

    def confirm_delivery(self):
        self.confirmed = True

    def basic_publish(self, **kwargs):
        self.published.append(kwargs)


class FakeConnection:
    def __init__(self, channel):
        self._channel = channel
        self.closed = False

    def channel(self):
        return self._channel

    def close(self):
        self.closed = True


class FakePika:
    def __init__(self):
        self.channel = FakeChannel()
        self.connection = FakeConnection(self.channel)
        self.url = None

    def URLParameters(self, url):  # mirrors the pika API
        self.url = url
        return url

    def BlockingConnection(self, parameters):
        return self.connection

    def BasicProperties(self, **kwargs):
        return kwargs


EVENT = {
    "event_id": "m-1",
    "event_type": "payment.completed",
    "payment_id": 1,
    "customer_id": 2,
    "amount": "10.00",
}


@pytest.fixture
def fake_pika(monkeypatch):
    fake = FakePika()
    monkeypatch.setattr(publisher, "pika", fake)
    return fake


def test_topology_has_a_durable_exchange_and_both_queues():
    channel = FakeChannel()

    topology.declare_topology(channel)

    assert channel.exchanges[0]["durable"] is True
    assert set(channel.queues) == {
        topology.NOTIFICATIONS_QUEUE,
        topology.RECONCILIATION_QUEUE,
    }
    assert (topology.NOTIFICATIONS_QUEUE, "payment.*") in channel.bindings
    assert (topology.RECONCILIATION_QUEUE, "payment.*") in channel.bindings


def test_event_is_published_as_a_persistent_json_message(fake_pika, monkeypatch):
    monkeypatch.setenv("RABBITMQ_URL", "amqp://u:p@broker:5672/")

    publisher.publish_payment_event(EVENT)

    sent = fake_pika.channel.published[0]
    assert fake_pika.url == "amqp://u:p@broker:5672/"
    assert sent["routing_key"] == "payment.completed"
    assert json.loads(sent["body"])["event_id"] == "m-1"
    assert sent["properties"]["delivery_mode"] == 2
    assert fake_pika.channel.confirmed is True
    assert fake_pika.connection.closed is True


def test_unknown_payment_event_is_accepted(fake_pika):
    publisher.publish_payment_event({**EVENT, "event_type": "payment.unknown"})

    assert fake_pika.channel.published[0]["routing_key"] == "payment.unknown"


def test_event_with_missing_fields_is_rejected(fake_pika):
    with pytest.raises(ValueError, match="customer_id"):
        publisher.publish_payment_event({"event_id": "x", "event_type": "payment.failed",
                                         "payment_id": 1})

    assert fake_pika.channel.published == []


def test_unsupported_event_type_is_rejected(fake_pika):
    with pytest.raises(ValueError, match="Unsupported"):
        publisher.publish_payment_event({**EVENT, "event_type": "payment.exploded"})


def test_connection_is_closed_even_when_publishing_fails(fake_pika):
    def broken(**kwargs):
        raise RuntimeError("broker down")

    fake_pika.channel.basic_publish = broken

    with pytest.raises(RuntimeError):
        publisher.publish_payment_event(EVENT)

    assert fake_pika.connection.closed is True