import json
from datetime import date
from decimal import Decimal
from typing import Any, Dict, List

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import F, IntegerField, Q, Value
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views.generic import CreateView, DeleteView, DetailView, ListView, TemplateView, UpdateView, View

from nutrition.models import Allergen, Food, FoodCategory

from .forms import RecipeForm, RecipeIngredientFormSet, RecipeMediaFormSet, RecipeStepFormSet
from .models import (
    IngredientGroup,
    Recipe,
    RecipeCategory,
    RecipeCollection,
    RecipeFavorite,
    RecipeIngredient,
    RecipeNote,
    RecipeStep,
    RecipeTag,
)
from .services.recipe_nutrition import calculate_recipe_nutrition_summary


def _current_season() -> tuple[str, str]:
    month = date.today().month
    if month in (3, 4, 5):
        return ("spring", "Primavera")
    if month in (6, 7, 8):
        return ("summer", "Verano")
    if month in (9, 10, 11):
        return ("autumn", "Otoño")
    return ("winter", "Invierno")


class RecipeListView(LoginRequiredMixin, ListView):
    """Portada y catálogo navegable de recetas con filtros combinables."""
    model = Recipe
    template_name = "recipes/recipe_list.html"
    context_object_name = "recipes"
    paginate_by = 18

    def _active_filters(self) -> Dict[str, Any]:
        req = self.request.GET
        return {
            "q": (req.get("q") or "").strip(),
            "category": (req.get("category") or "").strip(),
            "tag": (req.get("tag") or "").strip(),
            "difficulty": (req.get("difficulty") or "").strip(),
            "max_time": (req.get("max_time") or "").strip(),
            "max_kcal": (req.get("max_kcal") or "").strip(),
            "dash": req.get("dash") == "1",
            "mine": req.get("mine") == "1",
            "favorites": req.get("favorites") == "1",
            "collection": (req.get("collection") or "").strip(),
            "season": (req.get("season") or "").strip(),
            "exclude_allergen": [a for a in req.getlist("exclude_allergen") if a],
            "sort": (req.get("sort") or "newest").strip(),
        }

    def get_queryset(self):
        f = self._active_filters()
        qs = (
            Recipe.objects.visible_for(self.request.user)
            .select_related("user")
            .prefetch_related("ingredients__food", "media", "categories", "tags")
            .annotate(
                annotated_total_time=(
                    Coalesce("prep_time_min", Value(0), output_field=IntegerField())
                    + Coalesce("cook_time_min", Value(0), output_field=IntegerField())
                    + Coalesce("rest_time_min", Value(0), output_field=IntegerField())
                )
            )
        )

        if f["q"]:
            qs = qs.filter(
                Q(name__icontains=f["q"])
                | Q(description__icontains=f["q"])
                | Q(ingredients__food__name__icontains=f["q"])
            )
        if f["category"]:
            qs = qs.filter(categories__slug=f["category"])
        if f["tag"]:
            qs = qs.filter(tags__slug=f["tag"])
        if f["difficulty"] in ("easy", "medium", "hard"):
            qs = qs.filter(difficulty=f["difficulty"])
        if f["max_time"].isdigit():
            max_t = int(f["max_time"])
            qs = qs.filter(
                Q(prep_time_min__isnull=False) | Q(cook_time_min__isnull=False) | Q(rest_time_min__isnull=False),
                annotated_total_time__lte=max_t,
            )
        if f["max_kcal"].isdigit():
            qs = qs.filter(cached_kcal_per_serving__lte=int(f["max_kcal"]))
        if f["dash"]:
            qs = qs.filter(cached_sodium_mg_per_serving__lte=Decimal("500.00"))
        if f["mine"]:
            qs = qs.filter(user=self.request.user)
        if f["favorites"]:
            qs = qs.filter(favorites__user=self.request.user)
        if f["collection"].isdigit():
            qs = qs.filter(collections__id=int(f["collection"]), collections__user=self.request.user)
        if f["season"] in ("spring", "summer", "autumn", "winter"):
            qs = qs.filter(seasonality__in=(f["season"], "all"))
        if f["exclude_allergen"]:
            qs = qs.exclude(ingredients__food__allergens__code__in=f["exclude_allergen"])

        qs = qs.distinct()

        sort_map = {
            "name": ("name",),
            "newest": ("-created_at", "name"),
            "kcal_asc": ("cached_kcal_per_serving", "name"),
            "protein_desc": ("-cached_proteins_per_serving", "name"),
            "sodium_asc": ("cached_sodium_mg_per_serving", "name"),
            "quickest": ("annotated_total_time", "name"),
        }
        return qs.order_by(*sort_map.get(f["sort"], ("-created_at", "name")))

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        f = self._active_filters()
        has_filters = any([
            f["q"], f["category"], f["tag"], f["difficulty"],
            f["max_time"], f["max_kcal"], f["dash"], f["mine"],
            f["favorites"], f["collection"], f["season"], f["exclude_allergen"],
        ])
        season_code, season_label = _current_season()

        context["filters"] = f
        context["has_filters"] = has_filters
        context["meal_categories"] = RecipeCategory.objects.filter(kind="meal_type")
        context["dish_categories"] = RecipeCategory.objects.filter(kind="dish_type")
        context["all_tags"] = RecipeTag.objects.all()
        context["all_allergens"] = Allergen.objects.all()
        context["current_season_code"] = season_code
        context["current_season_label"] = season_label

        # En la portada sin filtros y en la página 1 mostramos recetas de temporada
        if not has_filters and context["page_obj"].number == 1:
            context["seasonal_recipes"] = (
                Recipe.objects.visible_for(self.request.user)
                .filter(seasonality=season_code)
                .prefetch_related("media", "categories")
                .order_by("-created_at")[:3]
            )
        return context


class _RecipeEditorMixin:
    """Comparte formsets (ingredientes, pasos, fotos) y catálogo de alimentos entre alta y edición."""

    def _build_editor_context(self, data: Dict[str, Any], instance=None) -> Dict[str, Any]:
        post = self.request.POST or None
        files = self.request.FILES or None
        kwargs_inst = {"instance": instance} if instance is not None else {}

        data["ingredients"] = RecipeIngredientFormSet(
            post, form_kwargs={"user": self.request.user}, **kwargs_inst
        )
        data["steps"] = RecipeStepFormSet(post, files, prefix="steps", **kwargs_inst)
        data["media_formset"] = RecipeMediaFormSet(post, files, prefix="media", **kwargs_inst)

        foods_qs = (
            Food.objects.filter(Q(user__isnull=True) | Q(user=self.request.user))
            .prefetch_related("household_measures")
            .order_by("name")
        )
        data["available_foods"] = [
            {
                "id": f.id,
                "name": f.name,
                "energy_kcal": float(f.energy_kcal or 0),
                "proteins_g": float(f.proteins_g or 0),
                "lipids_g": float(f.lipids_g or 0),
                "carbohydrates_g": float(f.carbohydrates_g or 0),
                "fiber_g": float(f.fiber_g or 0),
                "sodium_mg": float(f.sodium_mg or 0),
                "potassium_mg": float(f.potassium_mg or 0),
                "edible_portion": float(f.edible_portion) if f.edible_portion is not None else 100.0,
                "glycemic_index": float(f.glycemic_index) if f.glycemic_index is not None else None,
                "measures": [
                    {"id": m.id, "name": m.name, "grams": float(m.grams)}
                    for m in f.household_measures.all()
                ],
            }
            for f in foods_qs
        ]
        data["food_categories"] = FoodCategory.objects.all()
        return data

    def _save_editor_formsets(self, form, assign_owner: bool = False):
        context = self.get_context_data()
        ingredients = context["ingredients"]
        steps = context["steps"]
        media_formset = context["media_formset"]
        if not (ingredients.is_valid() and steps.is_valid() and media_formset.is_valid()):
            return self.form_invalid(form)
        with transaction.atomic():
            if assign_owner:
                form.instance.user = self.request.user
            self.object = form.save()
            ingredients.instance = self.object
            ingredients.save()
            steps.instance = self.object
            steps.save()
            media_formset.instance = self.object
            media_formset.save()
        return super().form_valid(form)


class RecipeCreateView(LoginRequiredMixin, _RecipeEditorMixin, CreateView):
    """Creación guiada de receta con metadatos, ingredientes, pasos y multimedia."""
    model = Recipe
    form_class = RecipeForm
    template_name = "recipes/recipe_form.html"

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        data = super().get_context_data(**kwargs)
        return self._build_editor_context(data, instance=None)

    def form_valid(self, form):
        return self._save_editor_formsets(form, assign_owner=True)

    def get_success_url(self) -> str:
        return reverse("recipe_detail", kwargs={"pk": self.object.pk})


class RecipeDetailView(LoginRequiredMixin, DetailView):
    """Vista detallada de una receta con escalado, pasos, multimedia y nutrición completa."""
    model = Recipe
    template_name = "recipes/recipe_detail.html"
    context_object_name = "recipe"

    def get_queryset(self):
        return (
            Recipe.objects.visible_for(self.request.user)
            .select_related("user")
            .prefetch_related(
                "ingredients__food__allergens",
                "ingredients__household_measure",
                "ingredients__group",
                "ingredient_groups",
                "steps",
                "media",
                "categories",
                "tags",
                "utensils",
            )
        )

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        summary = calculate_recipe_nutrition_summary(self.object, user=self.request.user)
        context["nutrition_summary"] = summary
        # Compatibilidad con claves existentes
        context["nutrition"] = summary["totals"]
        context["nutrition_per_serving"] = summary["per_serving"]
        context["nutrition_per_100g"] = summary["per_100g"]
        context["glycemic_load"] = summary["glycemic_load"]
        context["allergens"] = summary["allergens"]

        # Agrupar ingredientes por IngredientGroup + sin grupo
        grouped = []
        ungrouped = []
        groups_by_id = {g.id: {"group": g, "items": []} for g in self.object.ingredient_groups.all()}
        for ing in self.object.ingredients.all():
            if ing.group_id and ing.group_id in groups_by_id:
                groups_by_id[ing.group_id]["items"].append(ing)
            else:
                ungrouped.append(ing)
        for entry in groups_by_id.values():
            if entry["items"]:
                grouped.append(entry)
        context["grouped_ingredients"] = grouped
        context["ungrouped_ingredients"] = ungrouped

        # Recetas relacionadas (por categoría o etiqueta)
        cat_ids = list(self.object.categories.values_list("id", flat=True))
        tag_ids = list(self.object.tags.values_list("id", flat=True))
        related_qs = Recipe.objects.visible_for(self.request.user).exclude(pk=self.object.pk)
        if cat_ids or tag_ids:
            related_qs = related_qs.filter(Q(categories__in=cat_ids) | Q(tags__in=tag_ids)).distinct()
        context["related_recipes"] = related_qs.prefetch_related("media")[:3]

        # Favorito, nota personal y colecciones del usuario
        context["is_favorite"] = RecipeFavorite.objects.filter(
            user=self.request.user, recipe=self.object
        ).exists()
        context["user_note"] = RecipeNote.objects.filter(
            user=self.request.user, recipe=self.object
        ).first()
        user_collections = list(RecipeCollection.objects.filter(user=self.request.user))
        context["user_collections"] = user_collections
        context["recipe_collection_ids"] = set(
            self.object.collections.filter(user=self.request.user).values_list("id", flat=True)
        )
        return context


class WhatCanICookView(LoginRequiredMixin, TemplateView):
    """Buscador '¿Qué cocino con lo que tengo?' por alimentos disponibles."""
    template_name = "recipes/what_can_i_cook.html"

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        accessible_foods = Food.objects.filter(
            Q(user__isnull=True) | Q(user=self.request.user)
        ).select_related("category").order_by("name")
        context["foods"] = accessible_foods

        selected_ids: List[int] = []
        for raw_id in self.request.GET.getlist("food"):
            if raw_id.isdigit():
                selected_ids.append(int(raw_id))

        query_text = (self.request.GET.get("q") or "").strip()
        terms = [t.strip().lower() for t in query_text.split(",") if t.strip()]

        if terms and not selected_ids:
            term_q = Q()
            for t in terms:
                term_q |= Q(name__icontains=t)
            selected_ids = list(accessible_foods.filter(term_q).values_list("id", flat=True))

        selected_set = set(selected_ids)
        context["selected_food_ids"] = selected_set
        context["query_text"] = query_text

        results = []
        if selected_set:
            recipes = (
                Recipe.objects.visible_for(self.request.user)
                .prefetch_related("ingredients__food", "media")
                .filter(ingredients__food_id__in=selected_set)
                .distinct()
            )
            for recipe in recipes:
                ings = list(recipe.ingredients.all())
                if not ings:
                    continue
                matched = [i.food.name for i in ings if i.food_id in selected_set]
                missing = [i.food.name for i in ings if i.food_id not in selected_set]
                pct = round((len(matched) / len(ings)) * 100)
                results.append({
                    "recipe": recipe,
                    "matched": matched,
                    "missing": missing,
                    "matched_count": len(matched),
                    "total_count": len(ings),
                    "match_pct": pct,
                })
            results.sort(key=lambda r: (r["match_pct"], r["matched_count"], -len(r["missing"])), reverse=True)

        context["results"] = results
        return context


class RecipeCompareView(LoginRequiredMixin, TemplateView):
    """Comparador nutricional lado a lado de 2 a 4 recetas visibles."""
    template_name = "recipes/recipe_compare.html"

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        visible_qs = Recipe.objects.visible_for(self.request.user).order_by("name")
        context["available_recipes"] = visible_qs

        raw_ids = self.request.GET.getlist("r")
        selected_ids: List[int] = []
        for raw in raw_ids:
            if raw.isdigit():
                val = int(raw)
                if val not in selected_ids:
                    selected_ids.append(val)
        selected_ids = selected_ids[:4]
        context["selected_ids"] = selected_ids

        compared = []
        if selected_ids:
            recipes_by_id = {
                r.id: r
                for r in visible_qs.filter(pk__in=selected_ids).prefetch_related(
                    "ingredients__food__allergens", "media"
                )
            }
            for rid in selected_ids:
                recipe = recipes_by_id.get(rid)
                if recipe is None:
                    continue
                summary = calculate_recipe_nutrition_summary(recipe, user=self.request.user)
                compared.append({"recipe": recipe, "summary": summary})

        # Identificar mejores valores en métricas clave cuando hay >= 2 recetas
        best = {}
        if len(compared) >= 2:
            best["min_kcal"] = min(c["summary"]["per_serving"]["energy_kcal"] for c in compared)
            best["max_protein"] = max(c["summary"]["per_serving"]["proteins_g"] for c in compared)
            best["min_sodium"] = min(c["summary"]["per_serving"]["sodium_mg"] for c in compared)
            best["max_fiber"] = max(c["summary"]["per_serving"]["fiber_g"] for c in compared)
            best["min_cg"] = min(c["summary"]["glycemic_load_per_serving"] for c in compared)

        context["compared"] = compared
        context["best"] = best
        return context


class ShoppingListView(LoginRequiredMixin, TemplateView):
    """Lista de la compra agregada por categoría a partir de varias recetas (o del plan semanal)."""
    template_name = "recipes/shopping_list.html"

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        visible_recipes = Recipe.objects.visible_for(self.request.user).order_by("name")
        context["available_recipes"] = visible_recipes

        selected_ids: List[int] = []
        for raw in self.request.GET.getlist("r"):
            if raw.isdigit():
                val = int(raw)
                if val not in selected_ids:
                    selected_ids.append(val)
        context["selected_ids"] = selected_ids

        selected_recipes = []
        # Acumulador por food_id
        aggregated: Dict[int, Dict[str, Any]] = {}
        if selected_ids:
            recipes_qs = (
                visible_recipes.filter(pk__in=selected_ids)
                .prefetch_related("ingredients__food__category")
            )
            by_id = {r.id: r for r in recipes_qs}
            for rid in selected_ids:
                recipe = by_id.get(rid)
                if recipe is None:
                    continue
                base_servings = max(1, int(recipe.servings or 1))
                raw_target = (self.request.GET.get(f"s_{rid}") or "").strip()
                try:
                    target_servings = max(1, int(raw_target)) if raw_target else base_servings
                except ValueError:
                    target_servings = base_servings
                scale = target_servings / float(base_servings)

                selected_recipes.append({
                    "recipe": recipe,
                    "target_servings": target_servings,
                })

                for ing in recipe.ingredients.all():
                    food = ing.food
                    grams = float(ing.quantity_g) * scale
                    if food.id not in aggregated:
                        aggregated[food.id] = {
                            "food": food,
                            "category": food.category.name if food.category else "Otros",
                            "total_g": 0.0,
                            "recipes": [],
                        }
                    aggregated[food.id]["total_g"] += grams
                    if recipe.name not in aggregated[food.id]["recipes"]:
                        aggregated[food.id]["recipes"].append(recipe.name)

        # Agrupar por categoría ordenada alfabéticamente ("Otros" al final)
        grouped_map: Dict[str, List[Dict[str, Any]]] = {}
        for item in aggregated.values():
            item["total_g"] = round(item["total_g"], 1)
            grouped_map.setdefault(item["category"], []).append(item)

        grouped_items = []
        for cat_name in sorted(grouped_map.keys(), key=lambda c: (c == "Otros", c.lower())):
            items_sorted = sorted(grouped_map[cat_name], key=lambda x: x["food"].name.lower())
            grouped_items.append({"category": cat_name, "items": items_sorted})

        context["selected_recipes"] = selected_recipes
        context["grouped_items"] = grouped_items
        context["total_items_count"] = len(aggregated)
        return context


class RecipeCookModeView(LoginRequiredMixin, DetailView):
    """Modo cocina sin distracciones: pasos grandes, temporizadores y Wake Lock."""
    model = Recipe
    template_name = "recipes/cook_mode.html"
    context_object_name = "recipe"

    def get_queryset(self):
        return (
            Recipe.objects.visible_for(self.request.user)
            .prefetch_related("ingredients__food", "ingredients__household_measure", "steps")
        )

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        steps_list = list(self.object.steps.all())
        if not steps_list and self.object.instructions:
            # Si la receta solo tiene texto libre, dividir por párrafos para el modo paso a paso
            paragraphs = [p.strip() for p in self.object.instructions.split("\n") if p.strip()]
            context["cook_steps"] = [
                {"order": i + 1, "instruction": text, "tip": "", "timer_seconds": None, "image": None}
                for i, text in enumerate(paragraphs)
            ]
        else:
            context["cook_steps"] = steps_list
        return context


class RecipeFavoriteToggleView(LoginRequiredMixin, View):
    """Marca o desmarca una receta como favorita del usuario actual."""

    def post(self, request, pk: int, *args, **kwargs):
        recipe = get_object_or_404(Recipe.objects.visible_for(request.user), pk=pk)
        fav, created = RecipeFavorite.objects.get_or_create(user=request.user, recipe=recipe)
        if not created:
            fav.delete()
            is_fav = False
        else:
            is_fav = True

        if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.accepts("application/json") and not request.accepts("text/html"):
            return JsonResponse({"success": True, "is_favorite": is_fav})
        return redirect("recipe_detail", pk=recipe.pk)


class RecipeNoteSaveView(LoginRequiredMixin, View):
    """Guarda o actualiza la nota y valoración personal privada del usuario sobre una receta."""

    def post(self, request, pk: int, *args, **kwargs):
        recipe = get_object_or_404(Recipe.objects.visible_for(request.user), pk=pk)
        note_text = (request.POST.get("note") or "").strip()
        raw_rating = (request.POST.get("rating") or "").strip()
        rating = int(raw_rating) if raw_rating.isdigit() and 1 <= int(raw_rating) <= 5 else None

        if not note_text and rating is None:
            RecipeNote.objects.filter(user=request.user, recipe=recipe).delete()
            messages.info(request, "Nota personal eliminada.")
        else:
            RecipeNote.objects.update_or_create(
                user=request.user,
                recipe=recipe,
                defaults={"note": note_text, "rating": rating},
            )
            messages.success(request, "Nota personal guardada.")
        return redirect("recipe_detail", pk=recipe.pk)


class RecipeCollectionListView(LoginRequiredMixin, TemplateView):
    """Gestión de colecciones personales de recetas."""
    template_name = "recipes/collections.html"

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["collections"] = (
            RecipeCollection.objects.filter(user=self.request.user)
            .prefetch_related("recipes__media")
        )
        return context

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action", "create")
        if action == "delete":
            col_id = request.POST.get("collection_id")
            if col_id and col_id.isdigit():
                RecipeCollection.objects.filter(user=request.user, pk=int(col_id)).delete()
                messages.info(request, "Colección eliminada.")
        else:
            name = (request.POST.get("name") or "").strip()[:120]
            if name:
                RecipeCollection.objects.get_or_create(user=request.user, name=name)
                messages.success(request, f"Colección «{name}» creada.")
        return redirect("recipe_collections")


class RecipeCollectionToggleView(LoginRequiredMixin, View):
    """Añade o quita una receta de una colección personal del usuario."""

    def post(self, request, pk: int, *args, **kwargs):
        recipe = get_object_or_404(Recipe.objects.visible_for(request.user), pk=pk)
        col_id = (request.POST.get("collection_id") or "").strip()
        new_name = (request.POST.get("new_collection_name") or "").strip()[:120]

        if new_name:
            col, _ = RecipeCollection.objects.get_or_create(user=request.user, name=new_name)
            col.recipes.add(recipe)
            messages.success(request, f"Añadida a la colección «{col.name}».")
        elif col_id.isdigit():
            col = get_object_or_404(RecipeCollection, user=request.user, pk=int(col_id))
            if col.recipes.filter(pk=recipe.pk).exists():
                col.recipes.remove(recipe)
                messages.info(request, f"Quitada de «{col.name}».")
            else:
                col.recipes.add(recipe)
                messages.success(request, f"Añadida a «{col.name}».")
        return redirect("recipe_detail", pk=recipe.pk)


class RecipeFoodListView(LoginRequiredMixin, ListView):
    """Catálogo de alimentos dentro de recetas.egalvez.es."""
    model = Food
    template_name = "recipes/food_list.html"
    context_object_name = "foods"
    paginate_by = 24

    def get_queryset(self):
        qs = (
            Food.objects.filter(Q(user__isnull=True) | Q(user=self.request.user))
            .select_related("category")
            .prefetch_related("allergens")
            .order_by("name")
        )
        q = (self.request.GET.get("q") or "").strip()
        category = (self.request.GET.get("category") or "").strip()
        if q:
            qs = qs.filter(name__icontains=q)
        if category.isdigit():
            qs = qs.filter(category_id=int(category))
        return qs

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["categories"] = FoodCategory.objects.all()
        context["query"] = (self.request.GET.get("q") or "").strip()
        context["selected_category"] = (self.request.GET.get("category") or "").strip()
        return context


class RecipeFoodDetailView(LoginRequiredMixin, DetailView):
    """Ficha nutricional de un alimento y recetas que lo utilizan."""
    model = Food
    template_name = "recipes/food_detail.html"
    context_object_name = "food"

    def get_queryset(self):
        return (
            Food.objects.filter(Q(user__isnull=True) | Q(user=self.request.user))
            .select_related("category")
            .prefetch_related("allergens", "household_measures")
        )

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["recipes_using_food"] = (
            Recipe.objects.visible_for(self.request.user)
            .filter(ingredients__food=self.object)
            .prefetch_related("media")
            .distinct()[:12]
        )
        return context


class RecipeUpdateView(LoginRequiredMixin, _RecipeEditorMixin, UpdateView):
    """Edición guiada de recetas propias (o cualquier receta si staff)."""
    model = Recipe
    form_class = RecipeForm
    template_name = "recipes/recipe_form.html"

    def get_queryset(self):
        return Recipe.objects.editable_by(self.request.user)

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        data = super().get_context_data(**kwargs)
        return self._build_editor_context(data, instance=self.object)

    def form_valid(self, form):
        return self._save_editor_formsets(form, assign_owner=False)

    def get_success_url(self) -> str:
        return reverse("recipe_detail", kwargs={"pk": self.object.pk})


class RecipeDuplicateView(LoginRequiredMixin, View):
    """Duplica una receta visible como borrador propio para personalizarla."""

    def post(self, request, pk: int, *args, **kwargs):
        source = get_object_or_404(
            Recipe.objects.visible_for(request.user).prefetch_related(
                "categories", "tags", "utensils", "ingredient_groups", "ingredients", "steps"
            ),
            pk=pk,
        )
        with transaction.atomic():
            copy = Recipe.objects.create(
                user=request.user,
                name=f"{source.name[:190]} (copia)",
                description=source.description,
                instructions=source.instructions,
                servings=source.servings,
                status=Recipe.STATUS_DRAFT,
                prep_time_min=source.prep_time_min,
                cook_time_min=source.cook_time_min,
                rest_time_min=source.rest_time_min,
                difficulty=source.difficulty,
                cost_level=source.cost_level,
                seasonality=source.seasonality,
                cooked_weight_g=source.cooked_weight_g,
                video_url=source.video_url,
            )
            copy.categories.set(source.categories.all())
            copy.tags.set(source.tags.all())
            copy.utensils.set(source.utensils.all())

            group_map = {}
            for grp in source.ingredient_groups.all():
                new_grp = IngredientGroup.objects.create(recipe=copy, name=grp.name, order=grp.order)
                group_map[grp.id] = new_grp

            for ing in source.ingredients.all():
                RecipeIngredient.objects.create(
                    recipe=copy,
                    group=group_map.get(ing.group_id),
                    food=ing.food,
                    quantity_g=ing.quantity_g,
                    household_measure=ing.household_measure,
                    household_quantity=ing.household_quantity,
                    notes=ing.notes,
                    order=ing.order,
                )

            for step in source.steps.all():
                RecipeStep.objects.create(
                    recipe=copy,
                    order=step.order,
                    instruction=step.instruction,
                    tip=step.tip,
                    timer_seconds=step.timer_seconds,
                )

        messages.success(request, f"Receta duplicada como borrador: «{copy.name}».")
        return redirect("recipe_edit", pk=copy.pk)


class RecipeDeleteView(LoginRequiredMixin, DeleteView):
    """Eliminación de recetas propias."""
    model = Recipe
    template_name = "recipes/recipe_confirm_delete.html"
    success_url = reverse_lazy("recipe_list")

    def get_queryset(self):
        return Recipe.objects.editable_by(self.request.user)


# ==============================================================================
# ENDPOINTS API PARA CREACIÓN Y CONSULTA AL VUELO
# ==============================================================================

class QuickRecipeCreateAPIView(LoginRequiredMixin, View):
    """Endpoint AJAX para crear una receta al vuelo con sus ingredientes."""

    def post(self, request, *args, **kwargs) -> JsonResponse:
        try:
            if request.content_type == "application/json":
                data = json.loads(request.body.decode("utf-8"))
            else:
                data = request.POST.dict()
                if "ingredients" in data and isinstance(data["ingredients"], str):
                    try:
                        data["ingredients"] = json.loads(data["ingredients"])
                    except Exception:
                        pass

            name = (data.get("name") or "").strip()
            if not name:
                return JsonResponse({"success": False, "error": "El nombre de la receta es obligatorio."}, status=400)

            servings_str = data.get("servings") or "1"
            try:
                servings = max(1, int(servings_str))
            except (ValueError, TypeError):
                servings = 1

            description = (data.get("description") or "").strip()
            instructions = (data.get("instructions") or "").strip()
            ingredients_list = data.get("ingredients") or []

            if not ingredients_list or not isinstance(ingredients_list, list):
                return JsonResponse({"success": False, "error": "La receta debe tener al menos un ingrediente."}, status=400)

            with transaction.atomic():
                recipe = Recipe.objects.create(
                    user=request.user,
                    name=name,
                    servings=servings,
                    description=description,
                    instructions=instructions,
                )

                created_ingredients_count = 0
                for item in ingredients_list:
                    food_id = item.get("food_id") or item.get("food")
                    quantity_str = item.get("quantity_g")
                    if not food_id or not quantity_str:
                        continue

                    try:
                        quantity_g = Decimal(str(quantity_str))
                        if quantity_g <= 0:
                            continue
                    except Exception:
                        continue

                    food = Food.objects.filter(
                        Q(user__isnull=True) | Q(user=request.user),
                        pk=int(food_id)
                    ).first()

                    if food:
                        RecipeIngredient.objects.create(
                            recipe=recipe,
                            food=food,
                            quantity_g=quantity_g
                        )
                        created_ingredients_count += 1

                if created_ingredients_count == 0:
                    transaction.set_rollback(True)
                    return JsonResponse({"success": False, "error": "No se añadieron ingredientes válidos a la receta."}, status=400)

            total_weight = recipe.calculate_total_weight()
            nutrition = recipe.calculate_nutrition()

            return JsonResponse({
                "success": True,
                "recipe": {
                    "id": recipe.id,
                    "name": recipe.name,
                    "servings": recipe.servings,
                    "total_weight_g": total_weight,
                    "calories": round(nutrition.get("energy_kcal", 0.0), 1),
                    "proteins": round(nutrition.get("proteins_g", 0.0), 1),
                    "lipids": round(nutrition.get("lipids_g", 0.0), 1),
                    "carbs": round(nutrition.get("carbohydrates_g", 0.0), 1),
                },
                "message": f"Receta '{recipe.name}' creada correctamente."
            })

        except Exception as e:
            return JsonResponse({"success": False, "error": str(e)}, status=500)


class RecipeDetailAPIView(LoginRequiredMixin, View):
    """Endpoint AJAX para obtener los detalles e ingredientes de una receta para usar como plantilla."""

    def get(self, request, pk: int, *args, **kwargs) -> JsonResponse:
        recipe = Recipe.objects.visible_for(request.user).filter(pk=pk).first()

        if not recipe:
            return JsonResponse({"success": False, "error": "Receta no encontrada."}, status=404)

        ingredients_data = []
        for ing in recipe.ingredients.select_related("food").all():
            ingredients_data.append({
                "food_id": ing.food.id,
                "food_name": ing.food.name,
                "quantity_g": float(ing.quantity_g),
                "energy_kcal": float(ing.food.energy_kcal or 0),
                "proteins_g": float(ing.food.proteins_g or 0),
                "lipids_g": float(ing.food.lipids_g or 0),
                "carbohydrates_g": float(ing.food.carbohydrates_g or 0),
                "glycemic_index": float(ing.food.glycemic_index) if ing.food.glycemic_index is not None else None,
            })

        nutrition = recipe.calculate_nutrition()
        cg_data = recipe.calculate_glycemic_load()

        return JsonResponse({
            "success": True,
            "recipe": {
                "id": recipe.id,
                "name": recipe.name,
                "description": recipe.description,
                "instructions": recipe.instructions,
                "servings": recipe.servings,
                "total_weight_g": recipe.calculate_total_weight(),
                "ingredients": ingredients_data,
                "nutrition": {
                    "energy_kcal": round(nutrition.get("energy_kcal", 0.0), 1),
                    "proteins_g": round(nutrition.get("proteins_g", 0.0), 1),
                    "lipids_g": round(nutrition.get("lipids_g", 0.0), 1),
                    "carbohydrates_g": round(nutrition.get("carbohydrates_g", 0.0), 1),
                },
                "glycemic_load": cg_data,
            }
        })
