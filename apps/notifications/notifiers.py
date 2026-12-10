"""Provider adapters behind one interface (V2-18).

Each notifier sends one ``Notification`` and either returns the list of recipients
or raises:

- ``RetryableNotifierError``: timeouts, connection errors, 429, 5xx, SMTP trouble.
  The service retries with backoff.
- ``PermanentNotifierError``: the provider said no for good (bad token, deleted
  webhook, unknown channel). The notification goes to ``failed`` at once.
- ``NoRecipients``: nothing to send to; the notification is ``skipped``.

Secrets (Slack URL/token, SMTP password) come from settings and never appear in an
exception message, log line or stored ``last_error``.
"""

import logging

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import BadHeaderError, EmailMessage

from apps.notifications.events import Channel

logger = logging.getLogger(__name__)

SLACK_API_URL = "https://slack.com/api/chat.postMessage"
_SEVERITY_ICON = {
    "info": ":information_source:", "warning": ":warning:", "critical": ":rotating_light:",
}
# Slack API "ok: false" errors that a later attempt can fix.
_SLACK_RETRYABLE_ERRORS = {
    "ratelimited", "service_unavailable", "internal_error", "request_timeout", "fatal_error",
}


class NotifierError(Exception):
    pass


class RetryableNotifierError(NotifierError):
    pass


class PermanentNotifierError(NotifierError):
    pass


class NoRecipients(NotifierError):
    pass


class Notifier:
    channel = None

    def is_configured(self):
        """False = never route messages to this channel (e.g. no Slack URL)."""
        raise NotImplementedError

    def send(self, notification):
        """Send ``notification``; return the recipients. Raises a ``NotifierError``."""
        raise NotImplementedError


class SlackNotifier(Notifier):
    """Incoming webhook (``SLACK_WEBHOOK_URL``) or bot token (``SLACK_BOT_TOKEN`` +
    ``SLACK_CHANNEL``). The bot token wins when both are set."""

    channel = Channel.SLACK

    def __init__(self, session=None):
        self.session = session or requests

    def is_configured(self):
        if settings.SLACK_BOT_TOKEN:
            return bool(settings.SLACK_CHANNEL)
        return bool(settings.SLACK_WEBHOOK_URL)

    def send(self, notification):
        if not self.is_configured():
            raise PermanentNotifierError("Slack is not configured.")
        text = self.format(notification)
        if settings.SLACK_BOT_TOKEN:
            self._post_api(text)
            return [f"slack:{settings.SLACK_CHANNEL}"]
        self._post_webhook(text)
        return ["slack:webhook"]

    @staticmethod
    def format(notification):
        icon = _SEVERITY_ICON.get(notification.severity, "")
        text = f"{icon} *{notification.title}*\n{notification.body}\n_{notification.shop.name}_"
        return text.strip()

    def _request(self, url, **kwargs):
        timeout = (settings.NOTIFICATION_HTTP_CONNECT_TIMEOUT_SECONDS,
                   settings.NOTIFICATION_HTTP_READ_TIMEOUT_SECONDS)
        try:
            return self.session.post(url, timeout=timeout, **kwargs)
        except requests.Timeout as error:
            raise RetryableNotifierError("Slack request timed out.") from error
        except requests.RequestException as error:
            # The exception text can contain the webhook URL: never pass it on.
            message = f"Slack request failed ({type(error).__name__})."
            raise RetryableNotifierError(message) from error

    @staticmethod
    def _raise_for_status(response):
        status = response.status_code
        if status == 429 or status >= 500:
            raise RetryableNotifierError(f"Slack answered HTTP {status}.")
        if status >= 400:
            raise PermanentNotifierError(f"Slack answered HTTP {status}.")

    def _post_webhook(self, text):
        response = self._request(settings.SLACK_WEBHOOK_URL, json={"text": text})
        self._raise_for_status(response)

    def _post_api(self, text):
        response = self._request(
            SLACK_API_URL,
            json={"channel": settings.SLACK_CHANNEL, "text": text},
            headers={"Authorization": f"Bearer {settings.SLACK_BOT_TOKEN}"},
        )
        self._raise_for_status(response)
        try:
            data = response.json()
        except ValueError as error:
            raise RetryableNotifierError("Slack answered with invalid JSON.") from error
        if not data.get("ok"):
            code = str(data.get("error", "unknown_error"))[:60]
            if code in _SLACK_RETRYABLE_ERRORS:
                raise RetryableNotifierError(f"Slack API error: {code}.")
            raise PermanentNotifierError(f"Slack API error: {code}.")


class EmailNotifier(Notifier):
    """Django e-mail backend → the shop's owners and admins (``ShopMembership``)."""

    channel = Channel.EMAIL

    def is_configured(self):
        return bool(settings.EMAIL_BACKEND)

    @staticmethod
    def recipients_for(shop):
        """Active owners/admins of ``shop`` with an e-mail address. Never another shop's."""
        from apps.shops.models import ShopMembership

        roles = (ShopMembership.Role.OWNER, ShopMembership.Role.ADMIN)
        emails = (
            get_user_model()
            .objects.filter(
                shop_memberships__shop=shop,
                shop_memberships__role__in=roles,
                is_active=True,
            )
            .exclude(email="")
            .order_by("email")
            .values_list("email", flat=True)
            .distinct()
        )
        return list(emails)

    def send(self, notification):
        recipients = self.recipients_for(notification.shop)
        if not recipients:
            raise NoRecipients("The shop has no active owner or admin with an e-mail address.")
        subject = f"[ShopFlow] [{notification.severity.upper()}] {notification.title}"
        body = (
            f"{notification.body}\n\n"
            f"Shop: {notification.shop.name} ({notification.shop.domain})\n"
            f"Event: {notification.event_type}\n"
            "-- \nShopFlow BIOMedical. You get this because you are an owner or admin of the shop."
        )
        message = EmailMessage(
            subject=subject[:200].replace("\n", " "),
            body=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[settings.DEFAULT_FROM_EMAIL],
            bcc=recipients,  # admins don't see each other's addresses
        )
        try:
            message.send(fail_silently=False)
        except BadHeaderError as error:
            raise PermanentNotifierError("Invalid e-mail header.") from error
        except Exception as error:  # SMTPException, OSError (connection refused, DNS, TLS)
            message = f"E-mail sending failed ({type(error).__name__})."
            raise RetryableNotifierError(message) from error
        return recipients


_NOTIFIERS = {}


def get_notifier(channel):
    """The notifier for ``channel``. Tests replace entries with ``set_notifier``."""
    if channel not in _NOTIFIERS:
        classes = {Channel.SLACK: SlackNotifier, Channel.EMAIL: EmailNotifier}
        _NOTIFIERS[channel] = classes[channel]()
    return _NOTIFIERS[channel]


def set_notifier(channel, notifier):
    """Replace the notifier for ``channel`` (tests); ``None`` restores the default."""
    if notifier is None:
        _NOTIFIERS.pop(channel, None)
    else:
        _NOTIFIERS[channel] = notifier
