from django.urls import path

from . import centro_views, views

app_name = "reportes"

urlpatterns = [
    path("admin/", centro_views.centro_reportes, name="reportes_admin"),
    path("admin/clasico/", views.reportes_admin, name="reportes_clasico"),
    path("centro/<slug:tipo>/<slug:formato>/", centro_views.exportar_centro, name="exportar_centro"),
    path("exportar/<str:tipo>/", views.exportar_reporte_pdf, name="exportar_reporte_pdf"),
    path("exportar/excel/<str:tipo>/", views.exportar_reporte_excel, name="exportar_reporte_excel"),
    path("exportar/xml/<str:tipo>/", views.exportar_reporte_xml, name="exportar_reporte_xml"),
]
