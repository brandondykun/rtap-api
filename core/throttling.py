from rest_framework.throttling import ScopedRateThrottle

from .site_settings import get_site_settings


class SiteScopedRateThrottle(ScopedRateThrottle):
    """ScopedRateThrottle whose rate comes from SiteSettings (field rate_<scope>), so the admin
    can change it without a restart."""

    def get_rate(self):
        return getattr(get_site_settings(), f"rate_{self.scope}")
