import json

import pytest

from app.billers import events
from app.billers.base import BillerResult, Outcome
from app.messaging.topology import EXCHANGE


class FakeChannel:
    def __init__(self):
        self.queues, self.bindings, self.published = [], [], []
        self.confirmed = False

    def exchange_declare(self, **kwargs):
        pass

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

    def URLParameters(self, url):  # mirrors the pika API
        return url

    def BlockingConnection(self, parameters):
        return self.connection

    def BasicProperties(self, **kwargs):
        return kwargs


@pytest.fixture
def fake_pika(monkeypatch):
    fake = FakePika()
    monkeypatch.setattr(events, "pika", fake)
    return fake


def test_a_confirmation_is_published_as_a_persistent_event(fake_pika):
    events.BrokerOutcomePort().report_outcome(
        "PL-1", BillerResult(Outcome.CONFIRMED, biller_reference="EC-1")
    )

    sent = fake_pika.channel.published[0]
    body = json.loads(sent["body"])
    assert sent["exchange"] == EXCHANGE
    assert sent["routing_key"] == "biller.outcome"
    assert sent["properties"]["delivery_mode"] == 2
    assert sent["mandatory"] is True
    assert body["event_type"] == "biller.outcome"
    assert (body["reference"], body["outcome"], body["biller_reference"]) == (
        "PL-1",
        "CONFIRMED",
        "EC-1",
    )
    assert body["event_id"]
    assert fake_pika.channel.confirmed is True
    assert fake_pika.connection.closed is True


def test_a_refusal_carries_its_reason(fake_pika):
    events.BrokerOutcomePort().report_outcome(
        "PL-2", BillerResult(Outcome.REFUSED, reason_code="AMOUNT_ABOVE_BILL")
    )

    body = json.loads(fake_pika.channel.published[0]["body"])
    assert (body["outcome"], body["reason_code"]) == ("REFUSED", "AMOUNT_ABOVE_BILL")


def test_the_outcome_queue_is_declared_and_bound(fake_pika):
    events.BrokerOutcomePort().report_outcome("PL-3", BillerResult(Outcome.CONFIRMED))

    assert events.OUTCOME_QUEUE in fake_pika.channel.queues
    assert (events.OUTCOME_QUEUE, "biller.outcome") in fake_pika.channel.bindings


@pytest.mark.parametrize("outcome", [Outcome.NO_ANSWER, Outcome.ACCEPTED])
def test_only_a_definite_answer_can_be_reported(fake_pika, outcome):
    with pytest.raises(ValueError):
        events.BrokerOutcomePort().report_outcome("PL-4", BillerResult(outcome))

    assert fake_pika.channel.published == []
