from django.core.cache import cache

from .models import SITE_SETTINGS_CACHE_KEY, SiteSettings

CACHE_SECONDS = 30


def get_site_settings() -> SiteSettings:
    """The site settings row, cached for 30 seconds and cleared on save. With no row yet this
    is an unsaved instance holding the defaults."""
    settings = cache.get(SITE_SETTINGS_CACHE_KEY)
    if settings is None:
        settings = SiteSettings.objects.filter(pk=1).first() or SiteSettings()
        cache.set(SITE_SETTINGS_CACHE_KEY, settings, CACHE_SECONDS)
    return settings
