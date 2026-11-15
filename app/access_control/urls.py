from django.urls import path

from .views import LoginView, LogoutAllView, LogoutView, MeView
from .demo_views import DemoView


app_name = "woowang_auth"

urlpatterns = [
    path("demo/", DemoView.as_view(), name="demo"),
    path("login/", LoginView.as_view(), name="login"),
    path("me/", MeView.as_view(), name="me"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("logout-all/", LogoutAllView.as_view(), name="logout_all"),
]
