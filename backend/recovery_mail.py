"""SMTP delivery for temporary-password recovery; never log message contents."""

import os
import secrets
import smtplib
import ssl
import string
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from html import escape
from pathlib import Path


def strong_password(value):
    return (isinstance(value, str) and 10 <= len(value) <= 128
            and any(c in string.ascii_lowercase for c in value)
            and any(c in string.ascii_uppercase for c in value)
            and any(c in string.digits for c in value)
            and any(c in string.punctuation for c in value)
            and not any(c.isspace() for c in value))


def temporary_password():
    groups = (string.ascii_lowercase, string.ascii_uppercase, string.digits, '!@#$%&*+-=?')
    characters = [secrets.choice(group) for group in groups]
    alphabet = ''.join(groups)
    characters.extend(secrets.choice(alphabet) for _ in range(12))
    secrets.SystemRandom().shuffle(characters)
    return ''.join(characters)


def mail_configured():
    return bool(os.getenv('SMTP_HOST') and os.getenv('SMTP_FROM'))


def send_temporary_password(email, name, password, expires_at, *, username=None, role=None):
    """TLS SMTP; credentials come only from backend environment variables."""
    if not mail_configured():
        raise RuntimeError('SMTP is not configured')
    expiry = expires_at.strftime('%Y-%m-%d %H:%M UTC')
    instructions = 'Sign in with this temporary password and change it immediately in the dashboard.'
    welcome = username is not None
    title = 'Welcome to PineVision' if welcome else 'Your temporary password'
    role_label = 'Farm Manager' if role == 'farm_manager' else 'Field Operator'
    introduction = f'Your Farm Manager created your {role_label} account.' if welcome else ''
    account_text = f'{introduction}\nUsername: {username}\n\n' if welcome else ''
    account_html = f'<p>{escape(introduction)}</p><p><strong>Username:</strong> {escape(username)}</p>' if welcome else ''
    reason = ('Your Farm Manager requested this account welcome email.' if welcome else
              'You are receiving this email because a password reset was requested for your PineVision account.')
    sender_name, sender_address = parseaddr(os.environ['SMTP_FROM'].strip())
    if not sender_address or '@' not in sender_address:
        raise RuntimeError('SMTP sender address is invalid')
    msg = EmailMessage(policy=SMTP)
    msg['Subject'] = 'Welcome to PineVision — your account details' if welcome else 'PineVision temporary password'
    msg['From'] = formataddr((sender_name or 'PineVision', sender_address))
    msg['To'] = email
    msg['Date'] = formatdate(localtime=False, usegmt=True)
    msg['Message-ID'] = make_msgid(domain=sender_address.rsplit('@', 1)[1])
    msg['Auto-Submitted'] = 'auto-generated'
    msg.set_content(f'PineVision\n\nHello {name or "there"},\n\n{reason}\n\n{account_text}Your temporary password: {password}\n'
                    f'Expires: {expiry} (20 minutes).\n\n{instructions}\n\n'
                    'If you did not request this, contact your Farm Manager.\nPineVision')
    msg.add_alternative(f'''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:Arial,sans-serif;background:#f1f6ef;color:#183c25;margin:0;padding:24px">
<div style="max-width:520px;margin:auto;background:white;padding:28px;border-radius:12px">
<table role="presentation" cellpadding="0" cellspacing="0" style="margin-bottom:24px"><tr>
<td style="vertical-align:middle;padding-right:12px"><img src="cid:pinevision-email-logo" alt="PineVision logo" width="64" height="64" style="display:block;border:0;border-radius:12px"></td>
<td style="vertical-align:middle"><h1 style="font-size:24px;color:#2d6a3f;margin:0">PineVision</h1></td>
</tr></table><h2 style="font-size:20px">{escape(title)}</h2>
<p>Hello {escape(name or 'there')},</p><p>{escape(reason)}</p>{account_html}<p>{escape(instructions)}</p>
<p style="padding:16px;background:#e8f5ee;font-size:20px;overflow-wrap:anywhere"><strong>{escape(password)}</strong></p>
<p>Expires: <strong>{escape(expiry)}</strong> (20 minutes).</p>
<p style="font-size:13px">If you did not request this, contact your Farm Manager.</p>
</div></body></html>''', subtype='html')
    logo = Path(__file__).resolve().parent / 'assets' / 'pinevision-email-logo.png'
    msg.get_payload()[-1].add_related(logo.read_bytes(), maintype='image', subtype='png',
                                    cid='<pinevision-email-logo>', disposition='inline')
    context = ssl.create_default_context()
    implicit_tls = os.getenv('SMTP_SSL', 'false').lower() == 'true'
    factory = smtplib.SMTP_SSL if implicit_tls else smtplib.SMTP
    options = {'context': context} if implicit_tls else {}
    port = int(os.getenv('SMTP_PORT', '465' if implicit_tls else '587'))
    try:
        with factory(os.environ['SMTP_HOST'], port, timeout=15, **options) as smtp:
            if not implicit_tls:
                smtp.starttls(context=context)
            if os.getenv('SMTP_USERNAME'):
                smtp.login(os.environ['SMTP_USERNAME'], os.environ.get('SMTP_PASSWORD', ''))
            refused = smtp.send_message(msg, from_addr=sender_address, to_addrs=[email])
            if refused:
                raise smtplib.SMTPRecipientsRefused(refused)
    except (smtplib.SMTPException, OSError) as exc:
        # Keep credentials, recipients and message content out of server logs.
        print(f'❌ PineVision email submission failed: {type(exc).__name__}; '
              f'SMTP code: {getattr(exc, "smtp_code", "unavailable")}; message ID: {msg["Message-ID"]}')
        raise
    print(f'✅ PineVision email accepted by SMTP; message ID: {msg["Message-ID"]}')
