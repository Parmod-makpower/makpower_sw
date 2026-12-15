from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/accounts/', include('accounts.urls')),
    path("api/asm/", include("asm.urls")),
    path('api/', include('products.urls')),
    path("api/", include("orders.urls")),
    path("api/", include("distributer.urls")),
    path("api/", include("cargo.urls")),
    path("api/", include("otherinfo.urls")),
    path("api/documents/", include("documents.urls")),
    path("api/fg-ims/", include("fg_ims.urls")),
   
   
]+ static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
