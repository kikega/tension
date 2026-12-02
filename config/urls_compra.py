"""URLconf de compra.egalvez.es.

Sirve la app ``shopping`` en la raíz del subdominio, con autenticación
compartida (SSO) y búsqueda de alimentos accesible en el mismo origen.
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import TemplateView

from nutrition import views as nutrition_views

urlpatterns = [
    path("", include("shopping.urls")),
    # API de búsqueda de alimentos en el mismo origen (para añadir artículos del catálogo)
    path("api/foods/search/", nutrition_views.FoodSearchAPIView.as_view(), name="api_food_search"),
    # Autenticación (con redirección a la portada de compra)
    path(
        "accounts/login/",
        auth_views.LoginView.as_view(
            template_name="shopping/login.html",
            next_page="shopping_home",
        ),
        name="login",
    ),
    path("accounts/logout/", auth_views.LogoutView.as_view(next_page="login"), name="logout"),
    path("accounts/", include("django.contrib.auth.urls")),
    path(
        "robots.txt",
        TemplateView.as_view(template_name="shopping/robots.txt", content_type="text/plain"),
        name="compra_robots",
    ),
    path(
        "manifest.webmanifest",
        TemplateView.as_view(
            template_name="shopping/manifest.webmanifest",
            content_type="application/manifest+json",
        ),
        name="compra_manifest",
    ),
]

# En desarrollo Django sirve los ficheros subidos; en producción lo hace Nginx.
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
