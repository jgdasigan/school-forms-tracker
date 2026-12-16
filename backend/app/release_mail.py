import logging
import os
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage

from email_validator import validate_email

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    sender: str
    username: str
    password: str = field(repr=False)


def smtp_settings() -> SmtpSettings | None:
    host = os.getenv("SMART_SMTP_HOST", "").strip()
    sender = os.getenv("SMART_SMTP_FROM", "").strip()
    username = os.getenv("SMART_SMTP_USERNAME", "")
    password = os.getenv("SMART_SMTP_PASSWORD", "")
    if not host or not sender or bool(username) != bool(password):
        return None
    try:
        port = int(os.getenv("SMART_SMTP_PORT", "587"))
        sender = validate_email(sender, check_deliverability=False).normalized
    except ValueError:
        return None
    if not 1 <= port <= 65535:
        return None
    return SmtpSettings(host, port, sender, username, password)


def send_status_email(settings: SmtpSettings, address: str, ticket: str, status: str) -> None:
    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = address
    message["Subject"] = "SMART SF10 request update"
    message.set_content(
        f"Your SF10 request status changed.\n\nReference: {ticket}\nStatus: {status}\n\n"
        "For the latest status, open Check request status on the SMART sign-in page."
    )
    try:
        context = ssl.create_default_context()
        smtp = (smtplib.SMTP_SSL(settings.host, settings.port, timeout=10, context=context)
                if settings.port == 465 else smtplib.SMTP(settings.host, settings.port, timeout=10))
        with smtp:
            if settings.port != 465:
                smtp.starttls(context=context)
            if settings.username:
                smtp.login(settings.username, settings.password)
            smtp.send_message(message)
    except OSError as error:
        # SMTP errors can contain the address or provider response, so log only the failure type.
        logger.warning("SF10 status email failed (%s).", type(error).__name__)
