import re
from datetime import timedelta

import pytest
from django.utils import timezone

from accounts import emails
from accounts.models import User

SAMPLES = {
    "confirm_email": {"code": "482913", "minutes": 15},
    "reset_password": {"code": "735204", "minutes": 15},
    "deletion_scheduled": {"due_at": timezone.now() + timedelta(days=30)},
}


def test_every_email_has_a_sample():
    assert set(SAMPLES) == set(emails.SUBJECTS)


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_both_versions_render(name):
    text, html = emails.render(name, {"user": User(email="a@example.com"), **SAMPLES[name]})
    # Plain text: no markup, no leftover template syntax, ends with the site link.
    assert "<" not in text and not re.search(r"\{[%{#]|[%}#]\}", text)
    assert text.rstrip().endswith("https://www.rtap.app")
    assert "\n-- \n" in text
    # HTML: a full document in the dark theme, with a preview line and no leftover syntax.
    assert html.lstrip().startswith("<!doctype html>")
    assert 'name="color-scheme" content="dark"' in html
    # A {# #} comment only works on one line; one spread over two shows in the email.
    assert not re.search(r"\{[%{#]|[%}#]\}", html)
    for value in ("code", "minutes"):
        if value in SAMPLES[name]:
            assert str(SAMPLES[name][value]) in text
            assert str(SAMPLES[name][value]) in html


def test_deletion_date_in_both_versions():
    due = timezone.now() + timedelta(days=30)
    text, html = emails.render("deletion_scheduled", {"due_at": due})
    shown = due.strftime("%-d %B %Y")
    assert shown in text and shown in html


def test_sent_as_text_with_html_alternative(user, mailoutbox):
    emails.send_confirm_email(user, "123456")
    (message,) = mailoutbox
    assert message.subject == "Confirm your RTAP email"
    assert re.search(r"^\s+123456$", message.body, re.M)
    (html, mimetype), *_ = message.alternatives
    assert mimetype == "text/html" and "123456" in html


def test_preview_is_404_without_debug(client, settings):
    settings.DEBUG = False
    assert client.get("/dev/emails/").status_code == 404
    assert client.get("/dev/emails/confirm_email/").status_code == 404


@pytest.mark.django_db
def test_preview_pages(client, settings):
    settings.DEBUG = True
    index = client.get("/dev/emails/")
    assert index.status_code == 200
    for name, subject in emails.SUBJECTS.items():
        assert subject in index.content.decode()
        page = client.get(f"/dev/emails/{name}/")
        assert page.status_code == 200
        # The email sits in the frames' srcdoc, so it must be escaped to survive the attribute.
        assert 'srcdoc="&lt;!doctype html&gt;' in page.content.decode()
        assert client.get(f"/dev/emails/{name}/?part=html").content.startswith(b"<!doctype html>")
        text = client.get(f"/dev/emails/{name}/?part=text")
        assert text["Content-Type"].startswith("text/plain")
    assert client.get("/dev/emails/nope/").status_code == 404


def test_send_test_email_sends_all(mailoutbox):
    from django.core.management import call_command

    call_command("send_test_email", "me@example.com")
    assert [m.subject for m in mailoutbox] == list(emails.SUBJECTS.values())
    assert all(m.to == ["me@example.com"] and m.alternatives for m in mailoutbox)


def test_send_test_email_one(mailoutbox):
    from django.core.management import call_command

    call_command("send_test_email", "me@example.com", "--email", "reset_password")
    (message,) = mailoutbox
    assert message.subject == emails.SUBJECTS["reset_password"]


def test_send_test_email_refuses_a_bad_address():
    from django.core.management import CommandError, call_command

    with pytest.raises(CommandError, match="isn't an email address"):
        call_command("send_test_email", "nope")


def test_send_test_email_shows_failures(monkeypatch):
    from django.core.mail import EmailMultiAlternatives
    from django.core.management import CommandError, call_command

    def fail(self, *args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(EmailMultiAlternatives, "send", fail)
    with pytest.raises(CommandError, match="connection refused"):
        call_command("send_test_email", "me@example.com", "--email", "confirm_email")


def test_send_test_email_smtp_uses_the_smtp_mailer(monkeypatch, settings):
    from django.core.mail import EmailMultiAlternatives
    from django.core.management import call_command

    settings.MAILERS = {
        **settings.MAILERS,
        "smtp": {**settings.MAILERS["smtp"], "OPTIONS": {"password": "re_test"}},
    }
    used = []
    monkeypatch.setattr(
        EmailMultiAlternatives, "send", lambda self, *a, using=None, **k: used.append(using)
    )
    call_command("send_test_email", "me@example.com", "--smtp", "--email", "confirm_email")
    assert used == ["smtp"]


def test_send_test_email_smtp_needs_the_key(settings):
    from django.core.management import CommandError, call_command

    settings.MAILERS = {
        **settings.MAILERS,
        "smtp": {**settings.MAILERS["smtp"], "OPTIONS": {"password": ""}},
    }
    with pytest.raises(CommandError, match="EMAIL_HOST_PASSWORD isn't set"):
        call_command("send_test_email", "me@example.com", "--smtp")
