"""Choose how text messages go out. The outbox is the default, so nothing is sent by surprise."""

from receptionist.core.config import Settings
from receptionist.integrations.messaging.android import AndroidSmsGateway
from receptionist.integrations.messaging.base import OutboxOnly, SmsSender


def create_sms_sender(settings: Settings) -> SmsSender:
    if (
        settings.sms_provider == "android"
        and settings.android_sms_url
        and settings.android_sms_username
        and settings.android_sms_password is not None
    ):
        return AndroidSmsGateway(
            base_url=settings.android_sms_url,
            username=settings.android_sms_username,
            password=settings.android_sms_password.get_secret_value(),
            timeout_seconds=settings.sms_timeout_seconds,
        )
    return OutboxOnly()
