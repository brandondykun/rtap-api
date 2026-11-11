from django.utils import timezone


def travel(monkeypatch, delta):
    """Move Django's clock (timezone.now) by delta. PyJWT keeps the real clock."""
    target = timezone.now() + delta
    monkeypatch.setattr(timezone, "now", lambda: target)
    return target
