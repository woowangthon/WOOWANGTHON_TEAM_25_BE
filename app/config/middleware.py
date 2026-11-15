"""Trust only the configured proxy and bound JSON before application parsing."""
import io
import ipaddress
from django.conf import settings
from django.http import JsonResponse
from django.utils.cache import patch_vary_headers


class PrivateApiResponseMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith('/api/v1/'):
            response['Cache-Control'] = 'private, no-store'
            response['Pragma'] = 'no-cache'
            patch_vary_headers(response, ['Authorization'])
        return response


class TrustedProxyHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.networks = [ipaddress.ip_network(value) for value in settings.WOOWANG_TRUSTED_PROXY_CIDRS]

    def __call__(self, request):
        try:
            peer = ipaddress.ip_address(request.META.get('REMOTE_ADDR', ''))
            trusted = any(peer in network for network in self.networks)
        except ValueError:
            trusted = False
        request.META.pop('HTTP_X_FORWARDED_HOST', None)
        proto = request.META.get('HTTP_X_FORWARDED_PROTO', '')
        if not trusted or proto not in ('http', 'https'):
            request.META.pop('HTTP_X_FORWARDED_PROTO', None)
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
        try:
            ipaddress.ip_address(forwarded)
        except ValueError:
            request.META.pop('HTTP_X_FORWARDED_FOR', None)
        if not trusted:
            request.META.pop('HTTP_X_FORWARDED_FOR', None)
        return self.get_response(request)


class ApiBodyLimitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith('/api/v1/') and request.method not in ('GET', 'HEAD', 'OPTIONS'):
            maximum = settings.WOOWANG_MAX_BODY_BYTES
            declared = request.META.get('CONTENT_LENGTH', '')
            if declared:
                try:
                    size = int(declared)
                    if size < 0:
                        raise ValueError
                except ValueError:
                    return JsonResponse({'detail': 'Invalid request length.'}, status=400)
                if size > maximum:
                    return JsonResponse({'detail': 'Request body too large.'}, status=413)
            body = request.read(maximum + 1)
            if len(body) > maximum:
                return JsonResponse({'detail': 'Request body too large.'}, status=413)
            request._body = body
            request._stream = io.BytesIO(body)
        return self.get_response(request)
