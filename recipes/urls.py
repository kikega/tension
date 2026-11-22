from django.urls import path

from . import views

urlpatterns = [
    path("", views.RecipeListView.as_view(), name="recipe_list"),
    path("add/", views.RecipeCreateView.as_view(), name="recipe_add"),
    path("que-cocino/", views.WhatCanICookView.as_view(), name="what_can_i_cook"),
    path("comparar/", views.RecipeCompareView.as_view(), name="recipe_compare"),
    path("lista-compra/", views.ShoppingListView.as_view(), name="shopping_list"),
    path("colecciones/", views.RecipeCollectionListView.as_view(), name="recipe_collections"),
    path("alimentos/", views.RecipeFoodListView.as_view(), name="recetas_food_list"),
    path("alimentos/<int:pk>/", views.RecipeFoodDetailView.as_view(), name="recetas_food_detail"),
    path("receta/<slug:slug>/", views.RecipeDetailView.as_view(), name="recipe_detail_slug"),
    path("<int:pk>/", views.RecipeDetailView.as_view(), name="recipe_detail"),
    path("<int:pk>/cocinar/", views.RecipeCookModeView.as_view(), name="recipe_cook_mode"),
    path("<int:pk>/favorite/", views.RecipeFavoriteToggleView.as_view(), name="recipe_favorite"),
    path("<int:pk>/note/", views.RecipeNoteSaveView.as_view(), name="recipe_note"),
    path("<int:pk>/collection/", views.RecipeCollectionToggleView.as_view(), name="recipe_collection_toggle"),
    path("<int:pk>/edit/", views.RecipeUpdateView.as_view(), name="recipe_edit"),
    path("<int:pk>/duplicate/", views.RecipeDuplicateView.as_view(), name="recipe_duplicate"),
    path("<int:pk>/delete/", views.RecipeDeleteView.as_view(), name="recipe_delete"),
    # API endpoints para creación y consulta al vuelo
    path("api/recipes/create/", views.QuickRecipeCreateAPIView.as_view(), name="api_recipe_create"),
    path("api/recipes/<int:pk>/detail/", views.RecipeDetailAPIView.as_view(), name="api_recipe_detail"),
]
