from django.urls import path

from . import views

urlpatterns = [
    path("", views.ShoppingHomeView.as_view(), name="shopping_home"),
    path("articulos/<int:pk>/editar/", views.ShoppingItemEditView.as_view(), name="shopping_item_edit"),
    path("articulos/<int:pk>/eliminar/", views.ShoppingItemDeleteView.as_view(), name="shopping_item_delete"),
    path("compra/iniciar/", views.TripStartView.as_view(), name="trip_start"),
    path("compra/activa/", views.TripActiveView.as_view(), name="trip_active"),
    path("compra/activa/extra/", views.TripAddExtraView.as_view(), name="trip_add_extra"),
    path("compra/activa/finalizar/", views.TripFinishView.as_view(), name="trip_finish"),
    path("compra/activa/cancelar/", views.TripCancelView.as_view(), name="trip_cancel"),
    path("dashboard/", views.ShoppingDashboardView.as_view(), name="shopping_dashboard"),
    path("compras/<int:pk>/", views.TripDetailView.as_view(), name="trip_detail"),
    path("compras/<int:pk>/editar/", views.TripEditView.as_view(), name="trip_edit"),
    path("importar-recetas/", views.ImportFromRecipesView.as_view(), name="import_from_recipes"),
    path("api/articulos/<int:pk>/carro/", views.TripItemToggleAPIView.as_view(), name="api_item_toggle"),
    path("api/articulos/<int:pk>/precio/", views.TripItemPriceAPIView.as_view(), name="api_item_price"),
    path("hogar/configurar/", views.HouseholdSetupView.as_view(), name="household_setup"),
    path("hogar/", views.HouseholdDetailView.as_view(), name="household_detail"),
    path("supermercados/", views.SupermarketListView.as_view(), name="supermarket_list"),
    path("supermercados/<int:pk>/editar/", views.SupermarketEditView.as_view(), name="supermarket_edit"),
    path("supermercados/<int:pk>/estado/", views.SupermarketToggleView.as_view(), name="supermarket_toggle"),
]
