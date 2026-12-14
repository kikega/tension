"""Servicios analíticos y comparador de precios para el dashboard de compras."""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.db.models import Avg, Count, Max, Min, Sum
from django.utils import timezone

from .models import Household, ShoppingItem, ShoppingTrip
from .services import category_sort_key

MONTH_NAMES_ES = [
    "",
    "Ene",
    "Feb",
    "Mar",
    "Abr",
    "May",
    "Jun",
    "Jul",
    "Ago",
    "Sep",
    "Oct",
    "Nov",
    "Dic",
]


def parse_iso_date(raw: str | None) -> date | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def get_filtered_completed_trips(
    household: Household,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    supermarket_id: int | None = None,
    buyer_id: int | None = None,
):
    """Devuelve las compras cerradas del hogar aplicando los filtros seleccionados."""
    qs = (
        ShoppingTrip.objects.filter(
            household=household,
            status=ShoppingTrip.STATUS_COMPLETED,
        )
        .select_related("supermarket", "buyer")
        .order_by("-completed_at", "-started_at")
    )
    if date_from:
        qs = qs.filter(completed_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(completed_at__date__lte=date_to)
    if supermarket_id:
        qs = qs.filter(supermarket_id=supermarket_id)
    if buyer_id:
        qs = qs.filter(buyer_id=buyer_id)
    return qs


def build_dashboard_analytics(
    household: Household,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    supermarket_id: int | None = None,
    buyer_id: int | None = None,
    product_query: str = "",
) -> dict:
    """Calcula KPIs, desglose por supermercado, evolución mensual y comparador de precios."""
    trips_qs = get_filtered_completed_trips(
        household,
        date_from=date_from,
        date_to=date_to,
        supermarket_id=supermarket_id,
        buyer_id=buyer_id,
    )

    agg = trips_qs.aggregate(
        total_spent=Sum("total_amount"),
        avg_ticket=Avg("total_amount"),
        trip_count=Count("id"),
    )
    total_spent = (agg["total_spent"] or Decimal("0.00")).quantize(Decimal("0.01"))
    avg_ticket = (agg["avg_ticket"] or Decimal("0.00")).quantize(Decimal("0.01"))
    trip_count = agg["trip_count"] or 0

    now_local = timezone.localtime(timezone.now())
    month_start = now_local.date().replace(day=1)
    current_month_spent = (
        ShoppingTrip.objects.filter(
            household=household,
            status=ShoppingTrip.STATUS_COMPLETED,
            completed_at__date__gte=month_start,
        ).aggregate(total=Sum("total_amount"))["total"]
        or Decimal("0.00")
    ).quantize(Decimal("0.01"))

    # Desglose por supermercado
    raw_by_super = (
        trips_qs.values("supermarket_id", "supermarket__name", "supermarket__color")
        .annotate(
            trip_count=Count("id"),
            total_spent=Sum("total_amount"),
            avg_ticket=Avg("total_amount"),
            min_ticket=Min("total_amount"),
            max_ticket=Max("total_amount"),
        )
        .order_by("-total_spent", "supermarket__name")
    )
    supermarket_stats = []
    for row in raw_by_super:
        sm_total = (row["total_spent"] or Decimal("0.00")).quantize(Decimal("0.01"))
        share_pct = float((sm_total / total_spent) * 100) if total_spent > 0 else 0.0
        supermarket_stats.append(
            {
                "id": row["supermarket_id"],
                "name": row["supermarket__name"],
                "color": row["supermarket__color"],
                "trip_count": row["trip_count"],
                "total_spent": sm_total,
                "avg_ticket": (row["avg_ticket"] or Decimal("0.00")).quantize(Decimal("0.01")),
                "min_ticket": (row["min_ticket"] or Decimal("0.00")).quantize(Decimal("0.01")),
                "max_ticket": (row["max_ticket"] or Decimal("0.00")).quantize(Decimal("0.01")),
                "share_pct": round(share_pct, 1),
            }
        )

    # Evolución mensual (agrupación en zona horaria local para consistencia SQLite/PostgreSQL)
    monthly_totals: dict[tuple[int, int], dict] = {}
    for row in trips_qs.values("completed_at", "started_at", "total_amount"):
        ref_dt = timezone.localtime(row["completed_at"] or row["started_at"])
        key = (ref_dt.year, ref_dt.month)
        if key not in monthly_totals:
            monthly_totals[key] = {
                "year": ref_dt.year,
                "month": ref_dt.month,
                "label": f"{MONTH_NAMES_ES[ref_dt.month]} {ref_dt.year}",
                "total_spent": Decimal("0.00"),
                "trip_count": 0,
            }
        monthly_totals[key]["total_spent"] += row["total_amount"] or Decimal("0.00")
        monthly_totals[key]["trip_count"] += 1

    monthly_series = [
        {
            "label": entry["label"],
            "total_spent": float(entry["total_spent"].quantize(Decimal("0.01"))),
            "trip_count": entry["trip_count"],
        }
        for _key, entry in sorted(monthly_totals.items())
    ]

    price_comparison = build_price_comparison(
        household,
        trips_qs,
        product_query=product_query,
    )
    price_comparison_groups = group_price_comparison_by_category(price_comparison)

    return {
        "trips_qs": trips_qs.annotate(items_count=Count("items")),
        "kpis": {
            "total_spent": total_spent,
            "avg_ticket": avg_ticket,
            "trip_count": trip_count,
            "current_month_spent": current_month_spent,
            "supermarkets_used": len(supermarket_stats),
            "last_trip": trips_qs.first(),
        },
        "supermarket_stats": supermarket_stats,
        "monthly_series": monthly_series,
        "price_comparison": price_comparison,
        "price_comparison_groups": price_comparison_groups,
        "chart_data": {
            "supermarkets": {
                "labels": [s["name"] for s in supermarket_stats],
                "totals": [float(s["total_spent"]) for s in supermarket_stats],
                "averages": [float(s["avg_ticket"]) for s in supermarket_stats],
                "colors": [s["color"] for s in supermarket_stats],
            },
            "monthly": {
                "labels": [m["label"] for m in monthly_series],
                "totals": [m["total_spent"] for m in monthly_series],
                "counts": [m["trip_count"] for m in monthly_series],
            },
        },
    }


def build_price_comparison(household: Household, trips_qs, *, product_query: str = "") -> list[dict]:
    """Compara precios opcionales anotados por producto entre supermercados."""
    items = (
        ShoppingItem.objects.filter(
            household=household,
            trip__in=trips_qs,
            price__isnull=False,
        )
        .select_related("trip", "trip__supermarket", "food")
        .order_by("trip__completed_at", "added_at")
    )

    clean_query = (product_query or "").strip().lower()
    products: dict[tuple[str, object], dict] = {}

    for item in items:
        if item.food_id:
            key = ("food", item.food_id)
            display_name = item.food.name
        else:
            normalized = item.name.strip().lower()
            key = ("text", normalized)
            display_name = item.name.strip()

        if clean_query and clean_query not in display_name.lower():
            continue

        if key not in products:
            products[key] = {
                "name": display_name,
                "category": item.display_category,
                "is_catalog_food": bool(item.food_id),
                "by_super": defaultdict(list),
            }
        products[key]["by_super"][item.trip.supermarket_id].append(
            {
                "supermarket": item.trip.supermarket,
                "price": item.price,
                "date": item.trip.completed_at or item.trip.started_at,
            }
        )

    rows = []
    for prod in products.values():
        super_entries = []
        for sm_id, records in prod["by_super"].items():
            sm = records[-1]["supermarket"]
            prices = [r["price"] for r in records]
            last_rec = records[-1]
            avg_price = (sum(prices, Decimal("0.00")) / Decimal(len(prices))).quantize(Decimal("0.01"))
            super_entries.append(
                {
                    "supermarket_id": sm_id,
                    "supermarket_name": sm.name,
                    "supermarket_color": sm.color,
                    "last_price": last_rec["price"],
                    "avg_price": avg_price,
                    "min_price": min(prices),
                    "samples": len(prices),
                    "last_date": last_rec["date"],
                }
            )
        super_entries.sort(key=lambda e: (e["last_price"], e["avg_price"], e["supermarket_name"].lower()))
        cheapest = super_entries[0]
        most_expensive = super_entries[-1]
        savings = (
            (most_expensive["last_price"] - cheapest["last_price"]).quantize(Decimal("0.01"))
            if len(super_entries) > 1
            else Decimal("0.00")
        )
        rows.append(
            {
                "name": prod["name"],
                "category": prod["category"],
                "is_catalog_food": prod["is_catalog_food"],
                "supermarkets": super_entries,
                "supermarkets_count": len(super_entries),
                "cheapest": cheapest,
                "savings": savings,
            }
        )

    # Priorizar productos comparables en 2+ supermercados, luego orden alfabético
    rows.sort(key=lambda r: (r["supermarkets_count"] < 2, -r["savings"], r["name"].lower()))
    return rows


def group_price_comparison_by_category(price_comparison: list[dict]) -> list[dict]:
    """Agrupa las filas del comparador de precios por categoría preservando el orden interno."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in price_comparison:
        cat = (row.get("category") or "").strip() or "Otros"
        groups[cat].append(row)

    result: list[dict] = []
    for cat in sorted(groups.keys(), key=category_sort_key):
        cat_products = groups[cat]
        comparable = [p for p in cat_products if p["supermarkets_count"] > 1]
        total_savings = sum(
            (p["savings"] for p in comparable),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"))
        result.append(
            {
                "category": cat,
                "products": cat_products,
                "count": len(cat_products),
                "comparable_count": len(comparable),
                "total_savings": total_savings,
            }
        )
    return result
