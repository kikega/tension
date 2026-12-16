import json
from decimal import Decimal
from typing import Any, Dict, List, Optional
from django.contrib import messages
from django.shortcuts import render, get_object_or_404
from django.views.generic import ListView, CreateView, DetailView, UpdateView, DeleteView, View
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.urls import reverse_lazy
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse, HttpResponseForbidden, HttpResponseBadRequest

from .models import Food, FoodCategory
from .forms import FoodForm
from .services.nutrition_calculator import (
    FOOD_GENERAL_COPY_FIELDS,
    NUTRIENT_FIELDS,
    build_food_nutrient_diff_rows,
    normalize_nutrients_to_100g,
    scale_nutrients_for_weight,
    calculate_glycemic_load_for_portion,
    serialize_food_for_copy,
)


def _visible_foods_qs(user):
    """Devuelve los alimentos accesibles por el usuario (oficiales + propios)."""
    return Food.objects.filter(Q(user__isnull=True) | Q(user=user))


def _is_food_visible_to(food: Optional[Food], user) -> bool:
    """Comprueba si un alimento (ej. base_food) es visible por el usuario."""
    if food is None:
        return False
    return food.user_id is None or food.user_id == user.id


class FoodListView(LoginRequiredMixin, ListView):
    """Lista del catálogo de alimentos (globales + propios del usuario)."""
    model = Food
    template_name = "nutrition/food_list.html"
    context_object_name = "foods"
    paginate_by = 30

    def get_queryset(self):
        qs = _visible_foods_qs(self.request.user).select_related("category", "base_food")
        category = self.request.GET.get("category")
        query = self.request.GET.get("q")
        if category:
            qs = qs.filter(category_id=category)
        if query:
            qs = qs.filter(name__icontains=query)
        return qs

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["categories"] = FoodCategory.objects.all()
        context["selected_category"] = self.request.GET.get("category", "")
        context["query"] = self.request.GET.get("q", "")
        return context


class FoodCreateView(LoginRequiredMixin, CreateView):
    """Alta de alimentos (propios para cualquier usuario; oficiales o propios para staff)."""
    model = Food
    form_class = FoodForm
    template_name = "nutrition/food_form.html"

    def _get_visible_base_food(self) -> Optional[Food]:
        raw_from = (self.request.GET.get("from") or "").strip()
        if not raw_from.isdigit():
            return None
        return (
            _visible_foods_qs(self.request.user)
            .select_related("category")
            .filter(pk=int(raw_from))
            .first()
        )

    def get_form_kwargs(self) -> Dict[str, Any]:
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        kwargs["allow_official_toggle"] = True
        return kwargs

    def get_initial(self) -> Dict[str, Any]:
        initial = super().get_initial()
        base_food = self._get_visible_base_food()
        if base_food is not None:
            initial["base_food"] = base_food.pk
            initial["category"] = base_food.category_id
            initial["description"] = base_food.description
            initial["seasonality"] = base_food.seasonality
            initial["edible_portion"] = base_food.edible_portion
            initial["nutritional_rating"] = base_food.nutritional_rating
            initial["glycemic_index"] = base_food.glycemic_index
            for field in NUTRIENT_FIELDS:
                initial[field] = getattr(base_food, field)
        return initial

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        base_food = None
        form = context.get("form")
        if form is not None and form.is_bound:
            raw_base_id = (form.data.get("base_food") or "").strip()
            if raw_base_id.isdigit():
                base_food = (
                    _visible_foods_qs(self.request.user)
                    .select_related("category")
                    .filter(pk=int(raw_base_id))
                    .first()
                )
        if base_food is None:
            base_food = self._get_visible_base_food()

        context["base_food"] = base_food
        context["base_food_payload"] = serialize_food_for_copy(base_food) if base_food else None
        context["available_base_foods"] = [
            {
                "id": row["id"],
                "name": row["name"],
                "category": row["category__name"] or "",
                "is_custom": row["user_id"] is not None,
            }
            for row in _visible_foods_qs(self.request.user)
            .select_related("category")
            .order_by("name")
            .values("id", "name", "user_id", "category__name")
        ]
        context["is_create_mode"] = True
        return context

    def form_valid(self, form):
        if self.request.user.is_staff and form.cleaned_data.get("is_official", False):
            form.instance.user = None
        else:
            form.instance.user = self.request.user
        form.instance.data_source = "manual"
        form.instance.external_id = ""
        response = super().form_valid(form)
        if self.object.base_food_id:
            messages.success(
                self.request,
                f"Variante «{self.object.name}» creada a partir de «{self.object.base_food.name}».",
            )
        else:
            messages.success(self.request, f"Alimento «{self.object.name}» creado correctamente.")
        return response

    def get_success_url(self) -> str:
        return str(reverse_lazy("food_detail", kwargs={"pk": self.object.pk}))


class FoodDetailView(LoginRequiredMixin, DetailView):
    """Detalle de un alimento del catálogo."""
    model = Food
    template_name = "nutrition/food_detail.html"
    context_object_name = "food"

    def get_queryset(self):
        return _visible_foods_qs(self.request.user).select_related("category", "base_food")

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        food = self.object
        visible_base = food.base_food if _is_food_visible_to(food.base_food, self.request.user) else None
        nutrient_rows, changed_count = build_food_nutrient_diff_rows(food, visible_base)

        context["visible_base_food"] = visible_base
        context["nutrient_rows"] = nutrient_rows
        context["changed_nutrients_count"] = changed_count
        context["variants"] = (
            food.variants.filter(Q(user__isnull=True) | Q(user=self.request.user))
            .select_related("category")
            .order_by("name")
        )
        return context


class FoodUpdateView(LoginRequiredMixin, UserPassesTestMixin, UpdateView):
    """Edición de alimentos (staff para globales, usuario para sus propios alimentos)."""
    model = Food
    form_class = FoodForm
    template_name = "nutrition/food_form.html"

    def get_queryset(self):
        return Food.objects.select_related("category", "base_food")

    def test_func(self) -> bool:
        food = self.get_object()
        if self.request.user.is_staff:
            return True
        return bool(food.user and food.user == self.request.user)

    def get_form_kwargs(self) -> Dict[str, Any]:
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        kwargs["allow_official_toggle"] = False
        return kwargs

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        base_food = (
            self.object.base_food
            if _is_food_visible_to(self.object.base_food, self.request.user)
            else None
        )
        context["base_food"] = base_food
        context["base_food_payload"] = serialize_food_for_copy(base_food) if base_food else None
        context["available_base_foods"] = []
        context["is_create_mode"] = False
        return context

    def get_success_url(self) -> str:
        return str(reverse_lazy("food_detail", kwargs={"pk": self.object.pk}))


class FoodDeleteView(LoginRequiredMixin, UserPassesTestMixin, DeleteView):
    """Eliminación de alimentos (staff para globales, usuario para sus propios alimentos)."""
    model = Food
    template_name = "nutrition/food_confirm_delete.html"
    success_url = reverse_lazy("food_list")

    def test_func(self) -> bool:
        food = self.get_object()
        if self.request.user.is_staff:
            return True
        return bool(food.user and food.user == self.request.user)


# ==============================================================================
# ENDPOINTS API PARA CREACIÓN Y CONSULTA AL VUELO
# ==============================================================================

class FoodDetailAPIView(LoginRequiredMixin, View):
    """Endpoint AJAX que devuelve todos los datos nutricionales de un alimento accesible."""

    def get(self, request, pk: int, *args, **kwargs) -> JsonResponse:
        food = get_object_or_404(
            _visible_foods_qs(request.user).select_related("category"),
            pk=pk,
        )
        return JsonResponse({"success": True, "food": serialize_food_for_copy(food)})


class QuickFoodCreateAPIView(LoginRequiredMixin, View):
    """Endpoint AJAX para crear un alimento al vuelo con cálculo proporcional y herencia opcional."""

    def post(self, request, *args, **kwargs) -> JsonResponse:
        try:
            if request.content_type == "application/json":
                data = json.loads(request.body.decode("utf-8"))
            else:
                data = request.POST.dict()

            name = (data.get("name") or "").strip()
            if not name:
                return JsonResponse({"success": False, "error": "El nombre del alimento es obligatorio."}, status=400)

            base_food = None
            raw_base_id = data.get("base_food_id")
            if raw_base_id not in (None, ""):
                try:
                    base_food = _visible_foods_qs(request.user).get(pk=int(raw_base_id))
                except (Food.DoesNotExist, ValueError, TypeError):
                    return JsonResponse(
                        {"success": False, "error": "El alimento base seleccionado no es válido."},
                        status=400,
                    )
                if name.lower() == base_food.name.strip().lower():
                    return JsonResponse(
                        {
                            "success": False,
                            "error": "El nombre de la variante debe ser distinto al del alimento base.",
                        },
                        status=400,
                    )

            portion_type = data.get("portion_type", "100g")
            portion_weight_str = data.get("portion_weight_g") or "100"
            try:
                portion_weight_g = float(portion_weight_str)
            except (ValueError, TypeError):
                portion_weight_g = 100.0

            category_id = data.get("category")
            category = None
            if category_id not in (None, ""):
                try:
                    category = FoodCategory.objects.get(pk=int(category_id))
                except (FoodCategory.DoesNotExist, ValueError, TypeError):
                    pass
            elif base_food is not None and ("category" not in data or data.get("category") in (None, "")):
                category = base_food.category

            seasonality = data.get("seasonality") or (base_food.seasonality if base_food else "all")
            if "description" in data:
                description = (data.get("description") or "").strip()
            else:
                description = base_food.description if base_food else ""

            edible_portion = base_food.edible_portion if base_food else None
            nutritional_rating = base_food.nutritional_rating if base_food else ""

            # Extraer nutrientes enviados explícitamente en el payload
            present_fields = [f for f in NUTRIENT_FIELDS if f in data]
            has_gi = "glycemic_index" in data

            raw_nutrients: Dict[str, Any] = {}
            for field in NUTRIENT_FIELDS:
                raw_nutrients[field] = data.get(field)
            raw_nutrients["glycemic_index"] = data.get("glycemic_index")

            # Normalizar a 100g si fue ingresado por porción de peso
            if portion_type == "custom_weight" and portion_weight_g > 0 and portion_weight_g != 100.0:
                parsed = normalize_nutrients_to_100g(raw_nutrients, portion_weight_g)
            else:
                parsed = {}
                for field in NUTRIENT_FIELDS:
                    val = raw_nutrients.get(field)
                    if val is not None and str(val).strip() != "":
                        try:
                            parsed[field] = Decimal(str(round(float(val), 2)))
                        except (ValueError, TypeError):
                            parsed[field] = None
                    else:
                        parsed[field] = None
                gi = raw_nutrients.get("glycemic_index")
                if gi is not None and str(gi).strip() != "":
                    try:
                        parsed["glycemic_index"] = Decimal(str(round(float(gi), 2)))
                    except (ValueError, TypeError):
                        parsed["glycemic_index"] = None
                else:
                    parsed["glycemic_index"] = None

            # Combinar: los campos omitidos en el payload heredan directamente del alimento base (ya a 100g)
            normalized: Dict[str, Optional[Decimal]] = {}
            for field in NUTRIENT_FIELDS:
                if field in present_fields:
                    normalized[field] = parsed[field]
                elif base_food is not None:
                    normalized[field] = getattr(base_food, field)
                else:
                    normalized[field] = None

            if has_gi:
                normalized["glycemic_index"] = parsed["glycemic_index"]
            elif base_food is not None:
                normalized["glycemic_index"] = base_food.glycemic_index
            else:
                normalized["glycemic_index"] = None

            # Crear el alimento asociado al usuario
            food = Food.objects.create(
                user=request.user,
                base_food=base_food,
                name=name,
                category=category,
                description=description,
                seasonality=seasonality,
                edible_portion=edible_portion,
                nutritional_rating=nutritional_rating,
                data_source="manual",
                external_id="",
                **normalized,
            )

            return JsonResponse({
                "success": True,
                "food": {
                    "id": food.id,
                    "name": food.name,
                    "base_food_id": food.base_food_id,
                    "base_food_name": food.base_food.name if food.base_food_id else None,
                    "energy_kcal": float(food.energy_kcal) if food.energy_kcal is not None else 0.0,
                    "proteins_g": float(food.proteins_g) if food.proteins_g is not None else 0.0,
                    "lipids_g": float(food.lipids_g) if food.lipids_g is not None else 0.0,
                    "carbohydrates_g": float(food.carbohydrates_g) if food.carbohydrates_g is not None else 0.0,
                    "fiber_g": float(food.fiber_g) if food.fiber_g is not None else 0.0,
                    "sodium_mg": float(food.sodium_mg) if food.sodium_mg is not None else 0.0,
                    "glycemic_index": float(food.glycemic_index) if food.glycemic_index is not None else None,
                },
                "entered_portion_weight_g": portion_weight_g,
                "message": f"Alimento '{food.name}' creado correctamente."
            })

        except Exception as e:
            return JsonResponse({"success": False, "error": str(e)}, status=500)


class FoodSearchAPIView(LoginRequiredMixin, View):
    """Endpoint AJAX para buscar y obtener catálogo de alimentos accesibles por el usuario."""

    def get(self, request, *args, **kwargs) -> JsonResponse:
        q = (request.GET.get("q") or "").strip()
        qs = Food.objects.filter(
            Q(user__isnull=True) | Q(user=request.user)
        ).select_related("category").order_by("name")

        if q:
            qs = qs.filter(name__icontains=q)

        foods_data = []
        for food in qs[:1000]:
            foods_data.append({
                "id": food.id,
                "name": food.name,
                "category": food.category.name if food.category else "",
                "energy_kcal": float(food.energy_kcal) if food.energy_kcal is not None else 0.0,
                "proteins_g": float(food.proteins_g) if food.proteins_g is not None else 0.0,
                "lipids_g": float(food.lipids_g) if food.lipids_g is not None else 0.0,
                "carbohydrates_g": float(food.carbohydrates_g) if food.carbohydrates_g is not None else 0.0,
                "fiber_g": float(food.fiber_g) if food.fiber_g is not None else 0.0,
                "glycemic_index": float(food.glycemic_index) if food.glycemic_index is not None else None,
                "is_custom": (food.user_id is not None),
            })

        return JsonResponse({"success": True, "foods": foods_data})
