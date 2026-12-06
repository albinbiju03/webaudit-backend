from django.urls import path

from .views import ai_insights, analyze_website, backend_home, health_check

urlpatterns = [
    path("", backend_home, name="backend_home"),
    path("api/health/", health_check, name="health_check"),
    path("api/analyze/", analyze_website, name="analyze_website"),
    path("api/ai-insights/", ai_insights, name="ai_insights"),
]
