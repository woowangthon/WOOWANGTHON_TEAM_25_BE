from django.conf import settings
from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path
from django.views.decorators.http import require_safe


@require_safe
def live(request):
    return JsonResponse({'status': 'ok'})


urlpatterns = [
    path('api/v1/health/live/', live, name='health-live'),
    path('api/v1/auth/', include('access_control.urls')),
    path('api/v1/scan/', include('scan.urls')),
]
if not settings.WOOWANG_PRODUCTION:
    urlpatterns.append(path('admin/', admin.site.urls))
