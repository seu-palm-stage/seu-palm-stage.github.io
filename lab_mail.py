from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
import json
from pathlib import Path
import re
import smtplib
import ssl
from urllib.parse import urlsplit


SMTP_TIMEOUT = 8
DNS_LABEL = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?')


class MailError(RuntimeError):
    pass


class MailConfigurationError(MailError):
    pass


class MailDeliveryError(MailError):
    pass


def _address(value):
    if (not isinstance(value, str) or not 3 <= len(value) <= 254
            or not value.isascii() or not all('!' <= char <= '~' for char in value)):
        raise ValueError('Invalid email address.')
    address = Address(addr_spec=value)
    labels = address.domain.split('.')
    if (address.addr_spec != value or not 1 <= len(address.username) <= 64
            or len(labels) < 2 or not all(DNS_LABEL.fullmatch(label) for label in labels)):
        raise ValueError('Invalid email address.')
    return value


def _validate_reset_url(value):
    if not isinstance(value, str) or not all('!' <= char <= '~' for char in value):
        raise ValueError('Invalid reset URL.')
    url = urlsplit(value)
    if (url.scheme not in {'http', 'https'} or not url.hostname
            or url.username is not None or url.password is not None or url.port == 0):
        raise ValueError('Invalid reset URL.')


def load_mail_sender(data_dir):
    """Read private SMTP settings and return a password reset sender if configured."""
    path = Path(data_dir) / 'smtp.json'
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise MailConfigurationError('SMTP configuration could not be loaded.') from None

    try:
        if not isinstance(config, dict):
            raise ValueError('Expected SMTP settings.')
        host, port, tls = (config[key] for key in ('host', 'port', 'tls'))
        sender = _address(config['sender'])
        username, password = config.get('username'), config.get('password')
        if (not isinstance(host, str) or not re.fullmatch(r'[A-Za-z0-9.:-]+', host)
                or type(port) is not int or not 1 <= port <= 65535 or tls not in ('ssl', 'starttls')):
            raise ValueError('Invalid SMTP connection settings.')
        if (username, password) != (None, None) and not all(
            isinstance(value, str) and value for value in (username, password)
        ):
            raise ValueError('Incomplete SMTP credentials.')
        tls_context = ssl.create_default_context()
    except (HeaderParseError, KeyError, OSError, ValueError):
        raise MailConfigurationError('SMTP configuration is invalid.') from None

    def send(email, absolute_reset_url):
        try:
            recipient = _address(email)
            _validate_reset_url(absolute_reset_url)
            message = EmailMessage()
            message['From'] = sender
            message['To'] = recipient
            message['Subject'] = '重置课题组网站登录密码'
            message.set_content(f'请打开以下链接，设置课题组网站的新登录密码。\n\n{absolute_reset_url}\n',
                                charset='utf-8', cte='quoted-printable')
        except (HeaderParseError, ValueError):
            raise MailDeliveryError('The reset email address or link is invalid.') from None

        try:
            if tls == 'ssl':
                connection = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT, context=tls_context)
            else:
                connection = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
            with connection as smtp:
                if tls == 'starttls':
                    smtp.starttls(context=tls_context)
                    smtp.ehlo()
                if username is not None:
                    smtp.login(username, password)
                if smtp.send_message(message, from_addr=sender, to_addrs=[recipient]):
                    raise MailDeliveryError('The reset email could not be sent.')
        except (OSError, ValueError):
            raise MailDeliveryError('The reset email could not be sent.') from None

    return send
