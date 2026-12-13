# Pattern note: Observer (notifications)

## 1. Problem

When a payment finishes, the customer must get an SMS and a push message, and other parts of
the system may also want to react to the same event (for example an audit writer or a new
e-mail channel). The payment code must not know who is listening, and a listener that fails
must not break the payment or the other listeners.

## 2. Code before

The first version had a single class that called the notification service directly. There was
no list of listeners, so adding a second reaction meant editing the worker.

```python
class PaymentEventObserver:
    def __init__(self, service=None):
        self.service = service or NotificationService()

    def update(self, db, event, recipients):
        return self.service.process_event(db, event, recipients)
```

and the worker called it by hand:

```python
observer = PaymentEventObserver()
observer.update(db, event, recipients)
```

## 3. AI refactoring prompt

**Tool and model:** ChatGPT

**Prompt:**

> Act as a Senior Python Backend Engineer with experience in software design patterns.
> Context: I am implementing the Observer pattern in the PayLink notification module. Currently, `PaymentEventObserver` directly calls `NotificationService`, and the worker invokes the observer manually. This tightly couples event handling to a single observer.
> Task: Refactor the implementation by introducing an `EventBus` that acts as the Subject. It should support subscribing observers, unsubscribing observers, and publishing payment events to all registered observers. Keep `PaymentEventObserver` as an observer with an `update()` method, and integrate the bus into the notifications worker.
> Constraints:
>
> * Follow the Observer design pattern and maintain loose coupling.
> * Do not modify unrelated payment-processing modules.
> * Ensure that one observer failure does not prevent other observers from receiving the event.
> * Keep the implementation simple and avoid unnecessary abstractions.
> * Add unit tests for multiple observers, observer failures, subscription, and unsubscription.
> * Consider how exceptions interact with the worker's message acknowledgment and retry behavior.
>
> Output: Provide the refactored code, explain the responsibilities of the Subject and Observer, show the worker integration, and include the required tests.

## 4. AI answer (summary)

The refactor adds a subject, `EventBus`, with `subscribe`, `unsubscribe` and `publish`.
`PaymentEventObserver` stays an observer with an `update` method, and the worker subscribes it to the bus.

## 5. My critique

The AI successfully separated event publishing from notification handling by introducing `EventBus`. However, I reviewed some design and reliability concerns:

1. **Observer failure handling:** The implementation continues notifying the remaining observers when one fails, then raises the first captured exception. This is better than stopping immediately, but the exception can still cause the worker to reject the message without requeueing it.
2. **Unsubscribe method:** It is not currently required by the worker's main flow, but I kept it because it completes the subscription interface and allows observers to be removed when needed. Its implementation should remain simple.
3. **EventBus abstraction:** There is currently only one observer, so a bus might seem unnecessary. However, the requirement anticipates additional listeners, such as audit logging and email notifications. The EventBus provides a clear extension point without changing the payment code.
4. **Message loss risk:** The worker's rejection without requeue means an event may not be processed again if an observer fails. This is a reliability concern. A retry strategy or dead-letter queue should be considered to avoid losing failed notifications.

**Overall evaluation:** I accepted the refactoring because it improves separation of concerns and supports multiple observers. However, I identified message retry and failure handling as areas that need further attention before considering the notification flow fully reliable.

## 6. Final code

`app/notifications/observer.py`:

```python
class EventBus:
    def __init__(self):
        self._observers = []

    def subscribe(self, observer): ...
    def unsubscribe(self, observer): ...
    def publish(self, db, event, recipients): ...   # calls observer.update(...) on each
```

`workers/notifications_worker.py` builds the bus once and subscribes the notification observer:

```python
bus = EventBus()
bus.subscribe(PaymentEventObserver())
```

Tests: `tests/test_observer.py` (every observer is notified, one failing observer does not stop the
others, subscribe and unsubscribe) and `tests/test_worker.py`.

## 7. Where the pattern lives

| Part | Folder / file |
|------|---------------|
| Subject (`EventBus`) | `app/notifications/observer.py` |
| Observer (`PaymentEventObserver`) | `app/notifications/observer.py` |
| What the observer does (retry, SMS, push) | `app/notifications/service.py`, `app/notifications/providers.py` |
| Where it is wired | `workers/notifications_worker.py` |
| Tests | `tests/test_observer.py`, `tests/test_worker.py` |