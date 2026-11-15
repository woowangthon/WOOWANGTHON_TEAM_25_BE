from django.urls import include, path
from rest_framework.response import Response
from rest_framework.views import APIView

from .authentication import BearerTokenAuthentication
from .permissions import CanScan


class ProtectedView(APIView):
    authentication_classes = (BearerTokenAuthentication,)
    permission_classes = (CanScan,)
    throttle_classes = ()

    def post(self, request):
        return Response({"user_id": request.user.pk})


urlpatterns = [
    path("api/v1/auth/", include("access_control.urls")),
    path("protected/", ProtectedView.as_view()),
    path("api/v1/scan/", ProtectedView.as_view()),
]
