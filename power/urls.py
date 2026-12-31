from django.urls import path

from . import views

app_name = "power"
urlpatterns = [
    path("order/<int:pk>/", views.group, name="order"),
    path("order/<int:pk>/clear/", views.clear, name="clear"),
    path("hosts/<int:pk>/", views.act, name="act"),
]
