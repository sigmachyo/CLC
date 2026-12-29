class SecurityBoundaryMiddleware:
    """No public cache until invalidation and load tests are available."""
    def __init__(self, get_response):
        self.get_response = get_response
    def __call__(self, request):
        response = self.get_response(request)
        response["Cache-Control"] = "no-store"
        if request.path.startswith(("/staff/","/manage/","/accounts/","/profile/","/tickets/","/join/","/checkout/","/orders/","/sandbox/")):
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
        response["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
        if getattr(request.resolver_match, "url_name", None) == "desk" and response.status_code == 200:
            response["Permissions-Policy"] = "geolocation=(), camera=(self), microphone=()"
        return response
