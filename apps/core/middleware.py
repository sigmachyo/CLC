class SecurityBoundaryMiddleware:
    """No public cache until invalidation and load tests are available."""
    def __init__(self, get_response):
        self.get_response = get_response
    def __call__(self, request):
        response = self.get_response(request)
        response["Cache-Control"] = "no-store"
        if request.path.startswith(("/staff/","/manage/","/accounts/","/account/","/profile/","/tickets/","/join/","/checkout/","/orders/","/sandbox/")):
            response["X-Robots-Tag"]="noindex, nofollow"
            response["Referrer-Policy"]="strict-origin"
        if request.path == "/search/":
            response["Referrer-Policy"] = "same-origin"
            response["X-Robots-Tag"] = "noindex, nofollow"
        response["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self'; font-src 'self'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        if getattr(request.resolver_match, "url_name", None) in (
            "material", "live", "home", "library", "library_videos", "library_worship", "legacy_worship",
        ):
            response["Content-Security-Policy"] += (
                "; frame-src https://rutube.ru https://www.youtube-nocookie.com"
                " https://vkvideo.ru; media-src 'self' https://podster.fm https://kclcfamily.podster.fm https://cdn2.podster.fm"
            )
        response["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
        if getattr(request.resolver_match, "url_name", None) in ("desk", "legacy_desk") and response.status_code == 200:
            response["Permissions-Policy"] = "geolocation=(), camera=(self), microphone=()"
        return response


class CoverRequestLimit:
    """Reject oversized requests before the CSRF middleware parses multipart data."""
    routes = {"cover_update", "event_cover_update", "ministry_cover_update", "group_cover_update"}
    limit = 10_000_000 + 64 * 1024

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        from django.http import HttpResponse
        if request.method != "POST" or request.resolver_match.url_name not in self.routes:
            return None
        raw = request.META.get("CONTENT_LENGTH", "")
        if not raw:
            return HttpResponse("Не указан размер запроса.", status=411)
        if not raw.isascii() or not raw.isdecimal() or request.META.get("HTTP_TRANSFER_ENCODING"):
            return HttpResponse("Некорректный размер запроса.", status=400)
        if len(raw) > 10 or int(raw) > self.limit:
            return HttpResponse("Запрос слишком большой. Загрузите одно изображение до 10 МБ.", status=413)
        return None
