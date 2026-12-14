"""Vistas de la app de compra (hogares, supermercados, lista y modo supermercado)."""

from decimal import Decimal
import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import TemplateView

from .analytics import build_dashboard_analytics, parse_iso_date
from .forms import (
    ExtraItemForm,
    HouseholdAddMemberForm,
    HouseholdCreateForm,
    HouseholdRenameForm,
    ShoppingItemForm,
    SupermarketForm,
    TripEditForm,
    TripFinishForm,
    TripStartForm,
)
from .models import HouseholdMembership, ShoppingItem, ShoppingTrip, Supermarket
from .services import (
    add_extra_item,
    add_member_to_household,
    add_shopping_item,
    aggregate_recipe_ingredients,
    cancel_trip,
    complete_trip,
    create_household_for_user,
    get_active_trip,
    get_available_categories,
    get_last_completed_trip,
    get_pending_items_grouped,
    get_trip_mode_data,
    get_user_membership,
    group_items_by_category,
    import_recipes_to_household,
    leave_household,
    parse_optional_price,
    remove_member_from_household,
    resolve_accessible_food,
    set_item_price,
    start_trip,
    toggle_item_in_cart,
)


class HouseholdRequiredMixin(LoginRequiredMixin):
    """Exige usuario autenticado con hogar asignado; si no tiene, redirige al alta/unión."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.membership = get_user_membership(request.user)
        if self.membership is None:
            return redirect("household_setup")
        self.household = self.membership.household
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["household"] = self.household
        ctx["membership"] = self.membership
        ctx["active_trip"] = get_active_trip(self.household)
        return ctx


class ShoppingHomeView(HouseholdRequiredMixin, TemplateView):
    """Lista de la compra compartida del hogar (artículos pendientes agrupados)."""

    template_name = "shopping/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        grouped = get_pending_items_grouped(self.household)
        ctx["grouped_items"] = grouped
        ctx["total_items_count"] = sum(len(g["items"]) for g in grouped)
        ctx["available_categories"] = get_available_categories()
        ctx["active_supermarkets"] = self.household.supermarkets.filter(is_active=True)
        ctx["members_count"] = self.household.memberships.count()
        ctx["last_completed_trip"] = get_last_completed_trip(self.household)
        ctx.setdefault("item_form", ShoppingItemForm())
        ctx.setdefault("trip_start_form", TripStartForm(household=self.household))
        return ctx

    def post(self, request, *args, **kwargs):
        form = ShoppingItemForm(request.POST)
        if form.is_valid():
            food = resolve_accessible_food(request.user, form.cleaned_data.get("food_id"))
            # Si el usuario editó manualmente el texto tras seleccionar un alimento, no forzar el vínculo
            if food is not None and food.name.strip().lower() != form.cleaned_data["name"].strip().lower():
                food = None
            item = add_shopping_item(
                self.household,
                request.user,
                name=form.cleaned_data["name"],
                food=food,
                category_name=form.cleaned_data["category_name"],
                quantity_text=form.cleaned_data["quantity_text"],
                notes=form.cleaned_data["notes"],
            )
            messages.success(request, f"«{item.name}» añadido a la lista.")
            return redirect("shopping_home")
        return self.render_to_response(self.get_context_data(item_form=form))


class ShoppingItemEditView(HouseholdRequiredMixin, View):
    """Edición de un artículo de la lista perteneciente al hogar."""

    template_name = "shopping/item_edit.html"

    def get(self, request, pk):
        item = get_object_or_404(ShoppingItem, pk=pk, household=self.household, trip__isnull=True)
        form = ShoppingItemForm(
            instance=item,
            initial={"food_id": item.food_id or ""},
        )
        return render(
            request,
            self.template_name,
            {
                "household": self.household,
                "membership": self.membership,
                "active_trip": get_active_trip(self.household),
                "item": item,
                "form": form,
                "available_categories": get_available_categories(),
            },
        )

    def post(self, request, pk):
        item = get_object_or_404(ShoppingItem, pk=pk, household=self.household, trip__isnull=True)
        form = ShoppingItemForm(request.POST, instance=item)
        if form.is_valid():
            updated = form.save(commit=False)
            food = resolve_accessible_food(request.user, form.cleaned_data.get("food_id"))
            if food is not None and food.name.strip().lower() != updated.name.strip().lower():
                food = None
            updated.food = food
            if not updated.category_name and food is not None and food.category_id:
                updated.category_name = food.category.name
            updated.save()
            messages.success(request, f"Artículo «{updated.name}» actualizado.")
            return redirect("shopping_home")
        return render(
            request,
            self.template_name,
            {
                "household": self.household,
                "membership": self.membership,
                "active_trip": get_active_trip(self.household),
                "item": item,
                "form": form,
                "available_categories": get_available_categories(),
            },
        )


class ShoppingItemDeleteView(HouseholdRequiredMixin, View):
    """Elimina un artículo pendiente de la lista del hogar."""

    def post(self, request, pk):
        item = get_object_or_404(ShoppingItem, pk=pk, household=self.household, trip__isnull=True)
        item_name = item.name
        item.delete()
        messages.info(request, f"«{item_name}» eliminado de la lista.")
        return redirect("shopping_home")


class TripStartView(HouseholdRequiredMixin, View):
    """Inicia una sesión de compra en el supermercado seleccionado."""

    def post(self, request):
        form = TripStartForm(request.POST, household=self.household)
        if not form.is_valid():
            messages.error(request, "Selecciona un supermercado activo para iniciar la compra.")
            return redirect("shopping_home")
        try:
            trip = start_trip(self.household, request.user, form.cleaned_data["supermarket"])
        except ValueError as exc:
            messages.warning(request, str(exc))
            return redirect("trip_active")
        messages.success(request, f"Compra iniciada en {trip.supermarket.name}. ¡Buena compra!")
        return redirect("trip_active")


class TripActiveView(HouseholdRequiredMixin, TemplateView):
    """Modo Súper optimizado para móvil: marcar artículos en el carro, precios y extras."""

    template_name = "shopping/trip_active.html"

    def dispatch(self, request, *args, **kwargs):
        resp = super().dispatch(request, *args, **kwargs)
        return resp

    def get(self, request, *args, **kwargs):
        if get_active_trip(self.household) is None:
            messages.info(request, "No hay ninguna compra en curso. Elige un supermercado para empezar.")
            return redirect("shopping_home")
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["trip_data"] = get_trip_mode_data(self.household)
        ctx["available_categories"] = get_available_categories()
        ctx.setdefault("extra_form", ExtraItemForm())
        return ctx


class TripAddExtraView(HouseholdRequiredMixin, View):
    """Añade un producto fuera de lista directamente al carro durante la compra activa."""

    def post(self, request):
        active_trip = get_active_trip(self.household)
        if active_trip is None:
            messages.error(request, "No hay ninguna compra en curso.")
            return redirect("shopping_home")

        next_target = "trip_finish" if request.POST.get("next") == "finish" else "trip_active"
        form = ExtraItemForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Revisa los datos del producto extra.")
            return redirect(next_target)

        food = resolve_accessible_food(request.user, form.cleaned_data.get("food_id"))
        if food is not None and food.name.strip().lower() != form.cleaned_data["name"].strip().lower():
            food = None
        try:
            item = add_extra_item(
                self.household,
                request.user,
                name=form.cleaned_data["name"],
                food=food,
                category_name=form.cleaned_data["category_name"],
                quantity_text=form.cleaned_data["quantity_text"],
                price=form.cleaned_data["price"],
            )
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect(next_target)

        messages.success(request, f"Extra «{item.name}» añadido al carro.")
        return redirect(next_target)


class TripFinishView(HouseholdRequiredMixin, TemplateView):
    """Pantalla de cierre de compra: importe total, últimos extras y confirmación."""

    template_name = "shopping/trip_finish.html"

    def get(self, request, *args, **kwargs):
        if get_active_trip(self.household) is None:
            messages.info(request, "No hay ninguna compra en curso para finalizar.")
            return redirect("shopping_home")
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        trip_data = get_trip_mode_data(self.household)
        ctx["trip_data"] = trip_data
        ctx["available_categories"] = get_available_categories()
        ctx.setdefault("extra_form", ExtraItemForm())
        ctx.setdefault("finish_form", TripFinishForm())
        return ctx

    def post(self, request, *args, **kwargs):
        active_trip = get_active_trip(self.household)
        if active_trip is None:
            messages.info(request, "No hay ninguna compra en curso.")
            return redirect("shopping_home")

        form = TripFinishForm(request.POST)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(finish_form=form))

        try:
            trip, bought_count, remaining_count = complete_trip(
                active_trip,
                total_amount=form.cleaned_data["total_amount"],
                notes=form.cleaned_data["notes"],
            )
        except ValueError as exc:
            form.add_error(None, str(exc))
            return self.render_to_response(self.get_context_data(finish_form=form))

        msg = (
            f"Compra en {trip.supermarket.name} cerrada ({trip.total_amount:.2f} € · "
            f"{bought_count} artículo{'s' if bought_count != 1 else ''})."
        )
        if remaining_count:
            msg += f" {remaining_count} artículo{'s quedan' if remaining_count != 1 else ' queda'} pendiente{'s' if remaining_count != 1 else ''} para la próxima lista."
        messages.success(request, msg)
        return redirect("shopping_home")


class TripCancelView(HouseholdRequiredMixin, View):
    """Cancela la compra en curso devolviendo los artículos marcados a pendientes."""

    def post(self, request):
        active_trip = get_active_trip(self.household)
        if active_trip is None:
            messages.info(request, "No hay ninguna compra en curso.")
            return redirect("shopping_home")
        supermarket_name = active_trip.supermarket.name
        cancel_trip(active_trip)
        messages.info(
            request,
            f"Compra en {supermarket_name} cancelada. Todos los artículos siguen en la lista pendiente.",
        )
        return redirect("shopping_home")


class TripItemToggleAPIView(HouseholdRequiredMixin, View):
    """Endpoint JSON para marcar o desmarcar un artículo en el carro sin recargar."""

    def post(self, request, pk):
        if get_active_trip(self.household) is None:
            return JsonResponse({"success": False, "error": "No hay ninguna compra activa."}, status=400)
        item = get_object_or_404(ShoppingItem, pk=pk, household=self.household, trip__isnull=True)
        in_cart = None
        if request.body:
            try:
                payload = json.loads(request.body.decode("utf-8"))
                if "in_cart" in payload:
                    in_cart = bool(payload["in_cart"])
            except (ValueError, UnicodeDecodeError):
                return JsonResponse({"success": False, "error": "JSON inválido."}, status=400)

        toggle_item_in_cart(item, request.user, in_cart=in_cart)
        data = get_trip_mode_data(self.household)
        return JsonResponse(
            {
                "success": True,
                "item": {
                    "id": item.id,
                    "is_in_cart": item.is_in_cart,
                    "price": f"{item.price:.2f}" if item.price is not None else "",
                },
                "stats": {
                    "total_count": data["total_count"],
                    "in_cart_count": data["in_cart_count"],
                    "remaining_count": data["remaining_count"],
                    "progress_pct": data["progress_pct"],
                    "priced_subtotal": f"{data['priced_subtotal']:.2f}",
                },
            }
        )


class TripItemPriceAPIView(HouseholdRequiredMixin, View):
    """Endpoint JSON para guardar o borrar el precio opcional de un artículo."""

    def post(self, request, pk):
        if get_active_trip(self.household) is None:
            return JsonResponse({"success": False, "error": "No hay ninguna compra activa."}, status=400)
        item = get_object_or_404(ShoppingItem, pk=pk, household=self.household, trip__isnull=True)
        try:
            payload = json.loads(request.body.decode("utf-8")) if request.body else {}
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"success": False, "error": "JSON inválido."}, status=400)

        try:
            set_item_price(item, payload.get("price"))
        except ValueError as exc:
            return JsonResponse({"success": False, "error": str(exc)}, status=400)

        data = get_trip_mode_data(self.household)
        return JsonResponse(
            {
                "success": True,
                "item": {
                    "id": item.id,
                    "price": f"{item.price:.2f}" if item.price is not None else "",
                },
                "stats": {
                    "priced_subtotal": f"{data['priced_subtotal']:.2f}",
                },
            }
        )


class ShoppingDashboardView(HouseholdRequiredMixin, TemplateView):
    """Dashboard analítico para pantallas grandes: gasto, supermercados y comparador de precios."""

    template_name = "shopping/dashboard.html"

    def _parse_int(self, raw):
        try:
            return int(raw) if raw else None
        except (TypeError, ValueError):
            return None

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        date_from = parse_iso_date(self.request.GET.get("desde"))
        date_to = parse_iso_date(self.request.GET.get("hasta"))
        supermarket_id = self._parse_int(self.request.GET.get("supermercado"))
        buyer_id = self._parse_int(self.request.GET.get("comprador"))
        product_query = (self.request.GET.get("q") or "").strip()

        analytics = build_dashboard_analytics(
            self.household,
            date_from=date_from,
            date_to=date_to,
            supermarket_id=supermarket_id,
            buyer_id=buyer_id,
            product_query=product_query,
        )

        paginator = Paginator(analytics["trips_qs"], 15)
        page_obj = paginator.get_page(self.request.GET.get("page"))

        ctx.update(
            {
                "kpis": analytics["kpis"],
                "supermarket_stats": analytics["supermarket_stats"],
                "monthly_series": analytics["monthly_series"],
                "price_comparison": analytics["price_comparison"],
                "price_comparison_groups": analytics["price_comparison_groups"],
                "chart_data": analytics["chart_data"],
                "trips_page": page_obj,
                "all_supermarkets": self.household.supermarkets.all().order_by("name"),
                "household_members": self.household.memberships.select_related("user").order_by("joined_at"),
                "filters": {
                    "desde": date_from.isoformat() if date_from else "",
                    "hasta": date_to.isoformat() if date_to else "",
                    "supermercado": supermarket_id,
                    "comprador": buyer_id,
                    "q": product_query,
                },
                "has_active_filters": any([date_from, date_to, supermarket_id, buyer_id, product_query]),
            }
        )
        return ctx


class TripDetailView(HouseholdRequiredMixin, TemplateView):
    """Detalle completo de una compra cerrada del hogar."""

    template_name = "shopping/trip_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        trip = get_object_or_404(
            ShoppingTrip.objects.select_related("supermarket", "buyer"),
            pk=self.kwargs["pk"],
            household=self.household,
            status=ShoppingTrip.STATUS_COMPLETED,
        )
        items = list(
            trip.items.select_related("food", "added_by").order_by("is_extra", "category_name", "name")
        )
        list_items = [i for i in items if not i.is_extra]
        extra_items = [i for i in items if i.is_extra]
        priced_items = [i for i in items if i.price is not None]
        priced_subtotal = sum((i.price for i in priced_items), Decimal("0.00"))

        ctx.update(
            {
                "trip": trip,
                "items": items,
                "list_items": list_items,
                "extra_items": extra_items,
                "list_item_groups": group_items_by_category(list_items),
                "extra_item_groups": group_items_by_category(extra_items),
                "priced_count": len(priced_items),
                "priced_subtotal": priced_subtotal,
            }
        )
        return ctx


class TripEditView(HouseholdRequiredMixin, View):
    """Permite editar una compra ya finalizada: importe global, súper, fecha, notas y artículos."""

    template_name = "shopping/trip_edit.html"

    def _get_trip(self, pk):
        return get_object_or_404(
            ShoppingTrip.objects.select_related("supermarket", "buyer"),
            pk=pk,
            household=self.household,
            status=ShoppingTrip.STATUS_COMPLETED,
        )

    def _render(self, request, trip, trip_form=None, extra_form=None):
        from django.utils import timezone

        if trip_form is None:
            initial = {}
            if trip.completed_at:
                initial["completed_at"] = timezone.localtime(trip.completed_at).strftime("%Y-%m-%dT%H:%M")
            trip_form = TripEditForm(instance=trip, household=self.household, initial=initial)
        items = list(
            trip.items.select_related("food").order_by("is_extra", "category_name", "name")
        )
        return render(
            request,
            self.template_name,
            {
                "household": self.household,
                "membership": self.membership,
                "active_trip": get_active_trip(self.household),
                "trip": trip,
                "trip_form": trip_form,
                "extra_form": extra_form or ExtraItemForm(),
                "items": items,
                "available_categories": get_available_categories(),
            },
        )

    def get(self, request, pk):
        trip = self._get_trip(pk)
        return self._render(request, trip)

    def post(self, request, pk):
        from django.utils import timezone

        trip = self._get_trip(pk)
        action = request.POST.get("action") or "update_trip"

        if action == "update_trip":
            form = TripEditForm(request.POST, instance=trip, household=self.household)
            if form.is_valid():
                updated = form.save(commit=False)
                if not form.cleaned_data.get("completed_at"):
                    updated.completed_at = trip.completed_at or timezone.now()
                updated.save()
                messages.success(request, "Compra actualizada correctamente.")
                return redirect("trip_detail", pk=trip.pk)
            return self._render(request, trip, trip_form=form)

        if action == "update_item":
            item_id = request.POST.get("item_id")
            item = get_object_or_404(ShoppingItem, pk=item_id, household=self.household, trip=trip)
            name = (request.POST.get("name") or "").strip()
            if not name:
                messages.error(request, "El nombre del artículo no puede estar vacío.")
                return redirect("trip_edit", pk=trip.pk)
            try:
                parsed_price = parse_optional_price(request.POST.get("price"))
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect("trip_edit", pk=trip.pk)

            item.name = name
            item.quantity_text = (request.POST.get("quantity_text") or "").strip()[:60]
            item.category_name = (request.POST.get("category_name") or "").strip()[:100]
            item.price = parsed_price
            item.save(update_fields=["name", "quantity_text", "category_name", "price", "updated_at"])
            messages.success(request, f"Artículo «{item.name}» actualizado.")
            return redirect("trip_edit", pk=trip.pk)

        if action == "add_item":
            extra_form = ExtraItemForm(request.POST)
            if extra_form.is_valid():
                food = resolve_accessible_food(request.user, extra_form.cleaned_data.get("food_id"))
                if food is not None and food.name.strip().lower() != extra_form.cleaned_data["name"].strip().lower():
                    food = None
                category = extra_form.cleaned_data["category_name"].strip()
                if not category and food is not None and food.category_id:
                    category = food.category.name
                ShoppingItem.objects.create(
                    household=self.household,
                    trip=trip,
                    food=food,
                    name=extra_form.cleaned_data["name"],
                    category_name=category,
                    quantity_text=extra_form.cleaned_data["quantity_text"].strip(),
                    added_by=request.user,
                    is_in_cart=True,
                    checked_by=request.user,
                    checked_at=trip.completed_at or timezone.now(),
                    is_extra=True,
                    price=extra_form.cleaned_data["price"],
                )
                messages.success(request, f"Artículo «{extra_form.cleaned_data['name']}» añadido al ticket.")
                return redirect("trip_edit", pk=trip.pk)
            return self._render(request, trip, extra_form=extra_form)

        if action == "delete_item":
            item_id = request.POST.get("item_id")
            item = get_object_or_404(ShoppingItem, pk=item_id, household=self.household, trip=trip)
            item_name = item.name
            item.delete()
            messages.info(request, f"Artículo «{item_name}» eliminado de la compra.")
            return redirect("trip_edit", pk=trip.pk)

        messages.error(request, "Acción no reconocida.")
        return redirect("trip_edit", pk=trip.pk)


class ImportFromRecipesView(HouseholdRequiredMixin, TemplateView):
    """Importa ingredientes desde recetas o el plan semanal a la lista compartida del hogar."""

    template_name = "shopping/import_recipes.html"

    def _parse_selection(self, query_dict) -> tuple[list[int], dict[int, int]]:
        selected_ids: list[int] = []
        for raw in query_dict.getlist("r"):
            if str(raw).isdigit():
                val = int(raw)
                if val not in selected_ids:
                    selected_ids.append(val)

        overrides: dict[int, int] = {}
        for rid in selected_ids:
            raw_target = (query_dict.get(f"s_{rid}") or "").strip()
            if raw_target.isdigit() and int(raw_target) > 0:
                overrides[rid] = int(raw_target)
        return selected_ids, overrides

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        selected_ids, overrides = self._parse_selection(self.request.GET)
        data = aggregate_recipe_ingredients(
            self.request.user,
            selected_ids,
            servings_overrides=overrides,
        )
        ctx.update(data)
        ctx["selected_ids"] = selected_ids
        return ctx

    def post(self, request, *args, **kwargs):
        selected_ids, overrides = self._parse_selection(request.POST)
        if not selected_ids:
            messages.warning(request, "Selecciona al menos una receta para importar sus ingredientes.")
            return redirect("import_from_recipes")

        raw_food_ids = request.POST.getlist("food_id")
        selected_food_ids = {int(fid) for fid in raw_food_ids if str(fid).isdigit()}
        if not selected_food_ids:
            messages.warning(request, "Marca al menos un ingrediente para añadir a la lista.")
            return redirect("import_from_recipes")

        created, updated = import_recipes_to_household(
            self.household,
            request.user,
            selected_ids,
            servings_overrides=overrides,
            selected_food_ids=selected_food_ids,
        )
        parts = []
        if created:
            parts.append(f"{created} artículo{'s' if created != 1 else ''} añadido{'s' if created != 1 else ''}")
        if updated:
            parts.append(f"{updated} actualizado{'s' if updated != 1 else ''}")
        messages.success(
            request,
            "Ingredientes importados a la lista: " + (" y ".join(parts) if parts else "sin cambios") + ".",
        )
        return redirect("shopping_home")


class HouseholdSetupView(LoginRequiredMixin, TemplateView):
    """Pantalla de bienvenida para crear un hogar nuevo si el usuario aún no tiene uno."""

    template_name = "shopping/household_setup.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and get_user_membership(request.user) is not None:
            return redirect("shopping_home")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.setdefault("create_form", HouseholdCreateForm())
        return ctx

    def post(self, request, *args, **kwargs):
        create_form = HouseholdCreateForm(request.POST)
        if create_form.is_valid():
            try:
                household = create_household_for_user(request.user, create_form.cleaned_data["name"])
            except ValueError as exc:
                create_form.add_error(None, str(exc))
            else:
                messages.success(
                    request,
                    f"Hogar «{household.name}» creado con éxito. Ya puedes añadir miembros desde Mi hogar.",
                )
                return redirect("shopping_home")
        return self.render_to_response(self.get_context_data(create_form=create_form))


class HouseholdDetailView(HouseholdRequiredMixin, TemplateView):
    """Gestión del hogar: miembros (selección de usuarios dados de alta) y ajustes."""

    template_name = "shopping/household_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["members"] = self.household.memberships.select_related("user").order_by("joined_at")
        ctx["is_owner"] = self.membership.role == HouseholdMembership.ROLE_OWNER
        ctx.setdefault("rename_form", HouseholdRenameForm(instance=self.household))
        add_member_form = ctx.setdefault("add_member_form", HouseholdAddMemberForm())
        ctx["has_available_users"] = add_member_form.fields["user"].queryset.exists()
        return ctx

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        is_owner = self.membership.role == HouseholdMembership.ROLE_OWNER

        if action == "add_member":
            if not is_owner:
                messages.error(request, "Solo el administrador del hogar puede añadir miembros.")
                return redirect("household_detail")
            form = HouseholdAddMemberForm(request.POST)
            if form.is_valid():
                selected_user = form.cleaned_data["user"]
                try:
                    add_member_to_household(self.household, selected_user)
                except ValueError as exc:
                    form.add_error("user", str(exc))
                else:
                    display = selected_user.get_full_name().strip() or selected_user.email
                    messages.success(request, f"«{display}» añadido al hogar.")
                    return redirect("household_detail")
            return self.render_to_response(self.get_context_data(add_member_form=form))

        if action == "remove_member":
            if not is_owner:
                messages.error(request, "Solo el administrador del hogar puede quitar miembros.")
                return redirect("household_detail")
            raw_uid = request.POST.get("user_id")
            try:
                member_uid = int(raw_uid)
            except (TypeError, ValueError):
                messages.error(request, "Usuario no válido.")
                return redirect("household_detail")
            try:
                removed_display = remove_member_from_household(self.household, member_uid, request.user)
            except ValueError as exc:
                messages.error(request, str(exc))
            else:
                messages.info(request, f"«{removed_display}» ha sido quitado del hogar.")
            return redirect("household_detail")

        if action == "rename":
            if not is_owner:
                messages.error(request, "Solo un administrador puede renombrar el hogar.")
                return redirect("household_detail")
            form = HouseholdRenameForm(request.POST, instance=self.household)
            if form.is_valid():
                form.save()
                messages.success(request, "Nombre del hogar actualizado.")
                return redirect("household_detail")
            return self.render_to_response(self.get_context_data(rename_form=form))

        if action == "leave":
            household_name = self.household.name
            leave_household(request.user)
            messages.info(request, f"Has salido del hogar «{household_name}».")
            return redirect("household_setup")

        messages.error(request, "Acción no reconocida.")
        return redirect("household_detail")


class SupermarketListView(HouseholdRequiredMixin, TemplateView):
    """Listado y alta de supermercados del hogar."""

    template_name = "shopping/supermarket_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["supermarkets"] = self.household.supermarkets.all()
        ctx.setdefault("form", SupermarketForm(household=self.household))
        return ctx

    def post(self, request, *args, **kwargs):
        form = SupermarketForm(request.POST, household=self.household)
        if form.is_valid():
            supermarket = form.save(commit=False)
            supermarket.household = self.household
            supermarket.save()
            messages.success(request, f"Supermercado «{supermarket.name}» añadido.")
            return redirect("supermarket_list")
        return self.render_to_response(self.get_context_data(form=form))


class SupermarketEditView(HouseholdRequiredMixin, View):
    """Edición de un supermercado perteneciente al hogar del usuario."""

    template_name = "shopping/supermarket_edit.html"

    def get(self, request, pk):
        supermarket = get_object_or_404(Supermarket, pk=pk, household=self.household)
        form = SupermarketForm(instance=supermarket, household=self.household)
        return render(
            request,
            self.template_name,
            {
                "household": self.household,
                "membership": self.membership,
                "supermarket": supermarket,
                "form": form,
            },
        )

    def post(self, request, pk):
        supermarket = get_object_or_404(Supermarket, pk=pk, household=self.household)
        form = SupermarketForm(request.POST, instance=supermarket, household=self.household)
        if form.is_valid():
            form.save()
            messages.success(request, f"Supermercado «{supermarket.name}» actualizado.")
            return redirect("supermarket_list")
        return render(
            request,
            self.template_name,
            {
                "household": self.household,
                "membership": self.membership,
                "supermarket": supermarket,
                "form": form,
            },
        )


class SupermarketToggleView(HouseholdRequiredMixin, View):
    """Activa o desactiva un supermercado del hogar."""

    def post(self, request, pk):
        supermarket = get_object_or_404(Supermarket, pk=pk, household=self.household)
        supermarket.is_active = not supermarket.is_active
        supermarket.save(update_fields=["is_active"])
        estado = "activado" if supermarket.is_active else "desactivado"
        messages.success(request, f"Supermercado «{supermarket.name}» {estado}.")
        return redirect("supermarket_list")
