from django.urls import path

from .views import TodayView

app_name = "dashboard"
urlpatterns = [path("", TodayView.as_view(), name="today")]
