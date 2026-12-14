"""Servicios de dominio para gestión de hogares, supermercados y lista de la compra."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
import unicodedata

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from nutrition.models import Food, FoodCategory

from .models import (
    NON_FOOD_CATEGORIES,
    Household,
    HouseholdMembership,
    ShoppingItem,
    ShoppingTrip,
    Supermarket,
)


def get_user_membership(user) -> HouseholdMembership | None:
    if not user or not user.is_authenticated:
        return None
    return (
        HouseholdMembership.objects.select_related("household")
        .filter(user=user)
        .first()
    )


def get_user_household(user) -> Household | None:
    membership = get_user_membership(user)
    return membership.household if membership else None


@transaction.atomic
def create_household_for_user(user, name: str) -> Household:
    """Crea un hogar, asigna al usuario como administrador y precarga supermercados."""
    if get_user_membership(user) is not None:
        raise ValueError("Ya perteneces a un hogar.")

    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("El nombre del hogar es obligatorio.")

    household = Household.objects.create(name=clean_name, created_by=user)
    HouseholdMembership.objects.create(
        household=household,
        user=user,
        role=HouseholdMembership.ROLE_OWNER,
    )
    household.seed_default_supermarkets()
    return household


def get_available_users_for_household():
    """Devuelve usuarios activos dados de alta que aún no pertenecen a ningún hogar."""
    User = get_user_model()
    return User.objects.filter(
        is_active=True,
        household_membership__isnull=True,
    ).order_by("first_name", "last_name", "email")


@transaction.atomic
def add_member_to_household(household: Household, user_to_add) -> HouseholdMembership:
    """Añade un usuario activo sin hogar a ``household`` como miembro."""
    if not user_to_add or not user_to_add.is_active:
        raise ValueError("Solo se pueden añadir usuarios activos.")
    if get_user_membership(user_to_add) is not None:
        raise ValueError("Ese usuario ya pertenece a un hogar.")

    return HouseholdMembership.objects.create(
        household=household,
        user=user_to_add,
        role=HouseholdMembership.ROLE_MEMBER,
    )


@transaction.atomic
def remove_member_from_household(household: Household, member_user_id: int, acting_user) -> str:
    """Elimina a un miembro del hogar (solo permitido al administrador y no sobre sí mismo)."""
    acting_membership = get_user_membership(acting_user)
    if (
        acting_membership is None
        or acting_membership.household_id != household.id
        or acting_membership.role != HouseholdMembership.ROLE_OWNER
    ):
        raise ValueError("Solo el administrador del hogar puede quitar miembros.")

    if acting_user.id == member_user_id:
        raise ValueError("Usa la opción 'Salir del hogar' para abandonar tu propia cuenta.")

    target = (
        HouseholdMembership.objects.select_related("user")
        .filter(household=household, user_id=member_user_id)
        .first()
    )
    if target is None:
        raise ValueError("El usuario indicado no pertenece a este hogar.")

    display = target.user.get_full_name().strip() or target.user.email
    target.delete()
    return display


@transaction.atomic
def leave_household(user) -> None:
    """Saca al usuario de su hogar actual; si era el último, elimina el hogar."""
    membership = get_user_membership(user)
    if membership is None:
        raise ValueError("No perteneces a ningún hogar.")

    household = membership.household
    was_owner = membership.role == HouseholdMembership.ROLE_OWNER
    membership.delete()

    remaining = household.memberships.order_by("joined_at")
    if not remaining.exists():
        household.delete()
        return

    if was_owner and not remaining.filter(role=HouseholdMembership.ROLE_OWNER).exists():
        next_owner = remaining.first()
        next_owner.role = HouseholdMembership.ROLE_OWNER
        next_owner.save(update_fields=["role"])


def category_sort_key(category: str) -> tuple[bool, str]:
    normalized = "".join(
        ch for ch in unicodedata.normalize("NFKD", category.lower())
        if not unicodedata.combining(ch)
    )
    return (normalized == "otros", normalized)


_category_sort_key = category_sort_key


def get_available_categories() -> list[str]:
    """Combina categorías de alimentos de nutrición con categorías no alimentarias."""
    food_cats = list(FoodCategory.objects.order_by("name").values_list("name", flat=True))
    seen = set()
    result = []
    for cat in food_cats + list(NON_FOOD_CATEGORIES):
        clean = (cat or "").strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            result.append(clean)
    return sorted(result, key=_category_sort_key)


def resolve_accessible_food(user, food_id: int | None) -> Food | None:
    """Devuelve el Food si existe y es accesible por el usuario (global o propio)."""
    if not food_id:
        return None
    return (
        Food.objects.select_related("category")
        .filter(Q(user__isnull=True) | Q(user=user), pk=food_id)
        .first()
    )


def add_shopping_item(
    household: Household,
    user,
    *,
    name: str,
    food: Food | None = None,
    category_name: str = "",
    quantity_text: str = "",
    notes: str = "",
) -> ShoppingItem:
    """Añade un artículo (del catálogo nutricional o texto libre) a la lista del hogar."""
    clean_name = (name or "").strip()
    if not clean_name and food is not None:
        clean_name = food.name.strip()
    if not clean_name:
        raise ValueError("Introduce el nombre del artículo.")

    clean_category = (category_name or "").strip()
    if not clean_category and food is not None and food.category_id:
        clean_category = food.category.name

    return ShoppingItem.objects.create(
        household=household,
        food=food,
        name=clean_name,
        category_name=clean_category,
        quantity_text=(quantity_text or "").strip(),
        notes=(notes or "").strip(),
        added_by=user,
    )


def group_items_by_category(items) -> list[dict]:
    """Agrupa artículos de compra por categoría con conteo y subtotal de precios anotados."""
    groups: dict[str, list[ShoppingItem]] = defaultdict(list)
    for item in items:
        groups[item.display_category].append(item)

    result: list[dict] = []
    for cat in sorted(groups.keys(), key=category_sort_key):
        cat_items = sorted(groups[cat], key=lambda i: (i.name.lower(), i.id or 0))
        priced = [i.price for i in cat_items if i.price is not None]
        subtotal = sum(priced, Decimal("0.00")).quantize(Decimal("0.01"))
        result.append(
            {
                "category": cat,
                "items": cat_items,
                "count": len(cat_items),
                "priced_count": len(priced),
                "subtotal": subtotal,
            }
        )
    return result


def get_pending_items_grouped(household: Household) -> list[dict]:
    """Devuelve los artículos pendientes (sin compra cerrada) agrupados por categoría."""
    items = (
        household.items.filter(trip__isnull=True)
        .select_related("food", "food__category", "added_by")
        .order_by("category_name", "name", "added_at")
    )
    groups: dict[str, list[ShoppingItem]] = defaultdict(list)
    for item in items:
        groups[item.display_category].append(item)

    sorted_categories = sorted(groups.keys(), key=_category_sort_key)
    return [{"category": cat, "items": groups[cat]} for cat in sorted_categories]


def get_active_trip(household: Household) -> ShoppingTrip | None:
    """Devuelve la compra actualmente en curso en el hogar, si existe."""
    return (
        household.trips.select_related("supermarket", "buyer")
        .filter(status=ShoppingTrip.STATUS_IN_PROGRESS)
        .first()
    )


def get_last_completed_trip(household: Household) -> ShoppingTrip | None:
    """Devuelve la última compra cerrada del hogar."""
    return (
        household.trips.select_related("supermarket", "buyer")
        .filter(status=ShoppingTrip.STATUS_COMPLETED)
        .order_by("-completed_at", "-started_at")
        .first()
    )


def get_trip_mode_data(household: Household) -> dict:
    """Agrupa artículos pendientes (por categoría) y artículos ya en el carro."""
    open_items = list(
        household.items.filter(trip__isnull=True)
        .select_related("food", "food__category", "added_by", "checked_by")
        .order_by("category_name", "name", "added_at")
    )
    pending_map: dict[str, list[ShoppingItem]] = defaultdict(list)
    in_cart_items: list[ShoppingItem] = []

    for item in open_items:
        if item.is_in_cart:
            in_cart_items.append(item)
        else:
            pending_map[item.display_category].append(item)

    in_cart_items.sort(key=lambda i: i.checked_at or i.added_at, reverse=True)
    sorted_categories = sorted(pending_map.keys(), key=_category_sort_key)
    pending_groups = [{"category": cat, "items": pending_map[cat]} for cat in sorted_categories]

    priced_subtotal = sum(
        (item.price for item in in_cart_items if item.price is not None),
        Decimal("0.00"),
    )
    total_count = len(open_items)
    in_cart_count = len(in_cart_items)
    return {
        "pending_groups": pending_groups,
        "in_cart_items": in_cart_items,
        "total_count": total_count,
        "in_cart_count": in_cart_count,
        "remaining_count": total_count - in_cart_count,
        "priced_subtotal": priced_subtotal,
        "progress_pct": int(round((in_cart_count / total_count) * 100)) if total_count else 0,
    }


def parse_optional_price(raw_value) -> Decimal | None:
    """Normaliza un precio opcional (acepta punto o coma decimal) y valida >= 0."""
    if raw_value is None:
        return None
    if isinstance(raw_value, Decimal):
        val = raw_value
    else:
        text = str(raw_value).strip().replace("€", "").replace(" ", "").replace(",", ".")
        if not text:
            return None
        try:
            val = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError("Introduce un precio válido (ej. 2,50).") from exc
    if val < Decimal("0"):
        raise ValueError("El precio no puede ser negativo.")
    if val > Decimal("999999.99"):
        raise ValueError("El precio es demasiado alto.")
    return val.quantize(Decimal("0.01"))


@transaction.atomic
def start_trip(household: Household, user, supermarket: Supermarket) -> ShoppingTrip:
    """Inicia una compra en el hogar garantizando unicidad de compra activa."""
    if supermarket.household_id != household.id or not supermarket.is_active:
        raise ValueError("Selecciona un supermercado activo de tu hogar.")

    if get_active_trip(household) is not None:
        raise ValueError("Ya hay una compra en curso en este hogar.")

    try:
        return ShoppingTrip.objects.create(
            household=household,
            supermarket=supermarket,
            buyer=user,
            status=ShoppingTrip.STATUS_IN_PROGRESS,
        )
    except IntegrityError as exc:
        raise ValueError("Ya hay una compra en curso en este hogar.") from exc


def toggle_item_in_cart(item: ShoppingItem, user, in_cart: bool | None = None) -> ShoppingItem:
    """Marca o desmarca un artículo abierto en el carro."""
    if item.trip_id is not None:
        raise ValueError("Este artículo pertenece a una compra ya cerrada.")
    target = (not item.is_in_cart) if in_cart is None else bool(in_cart)
    item.is_in_cart = target
    if target:
        item.checked_by = user
        item.checked_at = timezone.now()
    else:
        item.checked_by = None
        item.checked_at = None
    item.save(update_fields=["is_in_cart", "checked_by", "checked_at", "updated_at"])
    return item


def set_item_price(item: ShoppingItem, raw_price) -> ShoppingItem:
    """Actualiza o borra el precio opcional de un artículo abierto."""
    if item.trip_id is not None:
        raise ValueError("Este artículo pertenece a una compra ya cerrada.")
    item.price = parse_optional_price(raw_price)
    item.save(update_fields=["price", "updated_at"])
    return item


def add_extra_item(
    household: Household,
    user,
    *,
    name: str,
    food: Food | None = None,
    category_name: str = "",
    quantity_text: str = "",
    price=None,
) -> ShoppingItem:
    """Añade un producto fuera de lista directamente al carro durante la compra."""
    clean_name = (name or "").strip()
    if not clean_name and food is not None:
        clean_name = food.name.strip()
    if not clean_name:
        raise ValueError("Introduce el nombre del artículo extra.")

    clean_category = (category_name or "").strip()
    if not clean_category and food is not None and food.category_id:
        clean_category = food.category.name

    parsed_price = parse_optional_price(price)
    return ShoppingItem.objects.create(
        household=household,
        food=food,
        name=clean_name,
        category_name=clean_category,
        quantity_text=(quantity_text or "").strip(),
        added_by=user,
        is_in_cart=True,
        checked_by=user,
        checked_at=timezone.now(),
        is_extra=True,
        price=parsed_price,
    )


@transaction.atomic
def complete_trip(
    trip: ShoppingTrip,
    *,
    total_amount: Decimal,
    notes: str = "",
) -> tuple[ShoppingTrip, int, int]:
    """Cierra la compra: vincula lo echado al carro y deja pendiente el resto."""
    if trip.status != ShoppingTrip.STATUS_IN_PROGRESS:
        raise ValueError("Esta compra ya no está en curso.")

    parsed_total = parse_optional_price(total_amount)
    if parsed_total is None:
        raise ValueError("Introduce el importe total de la compra.")

    in_cart_qs = ShoppingItem.objects.filter(
        household=trip.household,
        trip__isnull=True,
        is_in_cart=True,
    )
    bought_count = in_cart_qs.update(trip=trip)
    remaining_count = ShoppingItem.objects.filter(
        household=trip.household,
        trip__isnull=True,
        is_in_cart=False,
    ).count()

    trip.status = ShoppingTrip.STATUS_COMPLETED
    trip.completed_at = timezone.now()
    trip.total_amount = parsed_total
    trip.notes = (notes or "").strip()
    trip.save(update_fields=["status", "completed_at", "total_amount", "notes"])
    return trip, bought_count, remaining_count


@transaction.atomic
def cancel_trip(trip: ShoppingTrip) -> ShoppingTrip:
    """Cancela la compra activa y devuelve los artículos marcados a la lista pendiente."""
    if trip.status != ShoppingTrip.STATUS_IN_PROGRESS:
        raise ValueError("Esta compra ya no está en curso.")

    ShoppingItem.objects.filter(
        household=trip.household,
        trip__isnull=True,
    ).update(
        is_in_cart=False,
        checked_by=None,
        checked_at=None,
        is_extra=False,
    )

    trip.status = ShoppingTrip.STATUS_CANCELLED
    trip.completed_at = timezone.now()
    trip.save(update_fields=["status", "completed_at"])
    return trip


def aggregate_recipe_ingredients(
    user,
    recipe_ids: list[int],
    servings_overrides: dict[int, int] | None = None,
) -> dict:
    """Agrega y escala ingredientes de recetas visibles para el usuario, agrupados por categoría."""
    from recipes.models import Recipe

    visible_recipes = Recipe.objects.visible_for(user).order_by("name")
    overrides = servings_overrides or {}

    selected_recipes = []
    aggregated: dict[int, dict] = {}
    if recipe_ids:
        recipes_qs = (
            visible_recipes.filter(pk__in=recipe_ids)
            .prefetch_related("ingredients__food__category")
        )
        by_id = {r.id: r for r in recipes_qs}
        for rid in recipe_ids:
            recipe = by_id.get(rid)
            if recipe is None:
                continue
            base_servings = max(1, int(recipe.servings or 1))
            target_servings = max(1, int(overrides.get(rid) or base_servings))
            scale = target_servings / float(base_servings)

            selected_recipes.append(
                {
                    "recipe": recipe,
                    "target_servings": target_servings,
                }
            )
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

    grouped_map: dict[str, list[dict]] = defaultdict(list)
    for entry in aggregated.values():
        entry["total_g"] = round(entry["total_g"], 1)
        grouped_map[entry["category"]].append(entry)

    grouped_items = []
    for cat_name in sorted(grouped_map.keys(), key=_category_sort_key):
        items_sorted = sorted(grouped_map[cat_name], key=lambda x: x["food"].name.lower())
        grouped_items.append({"category": cat_name, "items": items_sorted})

    return {
        "available_recipes": visible_recipes,
        "selected_recipes": selected_recipes,
        "grouped_items": grouped_items,
        "aggregated": aggregated,
        "total_items_count": len(aggregated),
    }


@transaction.atomic
def import_recipes_to_household(
    household: Household,
    user,
    recipe_ids: list[int],
    servings_overrides: dict[int, int] | None = None,
    selected_food_ids: set[int] | None = None,
) -> tuple[int, int]:
    """Importa los ingredientes agregados de recetas a la lista pendiente del hogar."""
    data = aggregate_recipe_ingredients(user, recipe_ids, servings_overrides=servings_overrides)
    existing_by_food = {
        item.food_id: item
        for item in ShoppingItem.objects.filter(
            household=household,
            trip__isnull=True,
            food_id__isnull=False,
        )
    }

    created_count = 0
    updated_count = 0
    for food_id, entry in data["aggregated"].items():
        if selected_food_ids is not None and food_id not in selected_food_ids:
            continue
        food = entry["food"]
        grams_label = f"{int(round(entry['total_g']))} g"
        recipes_note = "Recetas: " + ", ".join(entry["recipes"])

        existing = existing_by_food.get(food_id)
        if existing is not None:
            if existing.quantity_text:
                existing.quantity_text = f"{existing.quantity_text} + {grams_label}"[:60]
            else:
                existing.quantity_text = grams_label
            if not existing.notes:
                existing.notes = recipes_note[:200]
            existing.save(update_fields=["quantity_text", "notes", "updated_at"])
            updated_count += 1
        else:
            ShoppingItem.objects.create(
                household=household,
                food=food,
                name=food.name,
                category_name=food.category.name if food.category else "",
                quantity_text=grams_label,
                notes=recipes_note[:200],
                added_by=user,
            )
            created_count += 1

    return created_count, updated_count
