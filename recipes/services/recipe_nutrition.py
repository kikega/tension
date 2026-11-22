"""Servicio de cálculo nutricional avanzado, semáforo, % IR y caché para recetas."""

from decimal import Decimal
from typing import Any, Dict, List, Optional

from nutrition.models import NutritionalReference
from recipes.models import Recipe

# Valores de referencia diarios UE (Reglamento 1169/2011) como respaldo si no hay NutritionalReference en BD
EU_DEFAULT_REFERENCE: Dict[str, float] = {
    "energy_kcal": 2000.0,
    "proteins_g": 50.0,
    "carbohydrates_g": 260.0,
    "lipids_g": 70.0,
    "fiber_g": 25.0,
    "sodium_mg": 2000.0,
    "potassium_mg": 3500.0,
    "calcium_mg": 800.0,
    "iron_mg": 14.0,
    "magnesium_mg": 375.0,
    "zinc_mg": 10.0,
    "vitamin_c_mg": 80.0,
    "vitamin_a_ug": 800.0,
    "vitamin_d_ug": 5.0,
    "vitamin_b12_ug": 2.5,
    "folate_ug": 200.0,
}

REFERENCE_DISPLAY_FIELDS = [
    ("energy_kcal", "Energía", "kcal"),
    ("proteins_g", "Proteínas", "g"),
    ("carbohydrates_g", "Hidratos", "g"),
    ("lipids_g", "Grasas", "g"),
    ("fiber_g", "Fibra", "g"),
    ("sodium_mg", "Sodio", "mg"),
    ("potassium_mg", "Potasio", "mg"),
    ("calcium_mg", "Calcio", "mg"),
    ("iron_mg", "Hierro", "mg"),
    ("magnesium_mg", "Magnesio", "mg"),
    ("vitamin_c_mg", "Vitamina C", "mg"),
    ("vitamin_d_ug", "Vitamina D", "µg"),
    ("vitamin_b12_ug", "Vitamina B12", "µg"),
    ("folate_ug", "Folatos", "µg"),
]


def _to_decimal(value: float) -> Decimal:
    return Decimal(str(round(float(value or 0.0), 2)))


def _resolve_reference(user=None) -> tuple[Dict[str, float], str]:
    """Devuelve diccionario de valores diarios de referencia y etiqueta descriptiva."""
    gender = getattr(user, "gender", "") if user and getattr(user, "is_authenticated", False) else ""
    ref_obj = None
    if gender in ("male", "female"):
        ref_obj = NutritionalReference.objects.filter(gender=gender).first()
    if ref_obj is None:
        ref_obj = NutritionalReference.objects.first()

    values = dict(EU_DEFAULT_REFERENCE)
    if ref_obj is not None:
        for field in EU_DEFAULT_REFERENCE:
            val = getattr(ref_obj, field, None)
            if val is not None and float(val) > 0:
                values[field] = float(val)
        label = f"Referencia {ref_obj.get_gender_display().lower()}"
    else:
        label = "Referencia diaria estándar (2000 kcal)"
    return values, label


def calculate_daily_reference_percentages(per_serving: Dict[str, float], user=None) -> Dict[str, Any]:
    """Calcula el % de ingesta diaria de referencia (% IR) por ración según el perfil del usuario."""
    ref_values, ref_label = _resolve_reference(user)
    items: List[Dict[str, Any]] = []
    pct_map: Dict[str, float] = {}

    for field, label, unit in REFERENCE_DISPLAY_FIELDS:
        ref_val = ref_values.get(field)
        amount = float(per_serving.get(field, 0.0) or 0.0)
        if not ref_val or ref_val <= 0:
            continue
        pct = round((amount / ref_val) * 100.0, 1)
        pct_map[field] = pct
        items.append({
            "field": field,
            "label": label,
            "unit": unit,
            "amount": round(amount, 1),
            "reference": round(ref_val, 1),
            "pct": pct,
            "bar_pct": min(100.0, pct),
        })

    return {
        "reference_label": ref_label,
        "items": items,
        "by_field": pct_map,
    }


def calculate_traffic_lights(
    per_100g: Dict[str, float],
    per_serving: Dict[str, float],
    cg_per_serving: float,
) -> List[Dict[str, str]]:
    """Semáforo nutricional (Grasas, Sal/Sodio, Carga Glucémica y Densidad Calórica)."""
    lights: List[Dict[str, str]] = []

    # 1. Grasas totales (g / 100 g — umbrales FSA/AESAN)
    fat_100 = float(per_100g.get("lipids_g", 0.0) or 0.0)
    if fat_100 <= 3.0:
        fat_lvl, fat_txt = "green", "Bajo"
    elif fat_100 <= 17.5:
        fat_lvl, fat_txt = "amber", "Medio"
    else:
        fat_lvl, fat_txt = "red", "Alto"
    lights.append({
        "key": "fat",
        "label": "Grasas",
        "value": f"{fat_100:.1f} g / 100 g",
        "level": fat_lvl,
        "level_label": fat_txt,
    })

    # 2. Sal / Sodio (1 g sal ≈ 400 mg sodio; tope por ración relevante para hipertensión)
    na_100 = float(per_100g.get("sodium_mg", 0.0) or 0.0)
    na_srv = float(per_serving.get("sodium_mg", 0.0) or 0.0)
    salt_100 = (na_100 * 2.5) / 1000.0
    if salt_100 <= 0.3 and na_srv <= 300.0:
        salt_lvl, salt_txt = "green", "Bajo"
    elif salt_100 <= 1.5 and na_srv <= 600.0:
        salt_lvl, salt_txt = "amber", "Medio"
    else:
        salt_lvl, salt_txt = "red", "Alto"
    lights.append({
        "key": "salt",
        "label": "Sal / Sodio",
        "value": f"{salt_100:.2f} g sal / 100 g ({na_srv:.0f} mg Na/rac.)",
        "level": salt_lvl,
        "level_label": salt_txt,
    })

    # 3. Carga glucémica por ración (<= 10 baja, 11-19 media, >= 20 alta)
    cg = float(cg_per_serving or 0.0)
    if cg <= 10.0:
        cg_lvl, cg_txt = "green", "Baja"
    elif cg < 20.0:
        cg_lvl, cg_txt = "amber", "Media"
    else:
        cg_lvl, cg_txt = "red", "Alta"
    lights.append({
        "key": "glycemic_load",
        "label": "Carga glucémica",
        "value": f"{cg:.1f} / ración",
        "level": cg_lvl,
        "level_label": cg_txt,
    })

    # 4. Densidad calórica (kcal / 100 g)
    kcal_100 = float(per_100g.get("energy_kcal", 0.0) or 0.0)
    if kcal_100 <= 125.0:
        kcal_lvl, kcal_txt = "green", "Baja"
    elif kcal_100 <= 250.0:
        kcal_lvl, kcal_txt = "amber", "Media"
    else:
        kcal_lvl, kcal_txt = "red", "Alta"
    lights.append({
        "key": "energy_density",
        "label": "Densidad calórica",
        "value": f"{kcal_100:.0f} kcal / 100 g",
        "level": kcal_lvl,
        "level_label": kcal_txt,
    })

    return lights


def calculate_recipe_nutrition_summary(recipe: Recipe, user=None) -> Dict[str, Any]:
    """Calcula nutrición total, por ración, por 100 g, % IR, semáforo, CG y alérgenos."""
    totals = recipe.calculate_nutrition()
    servings = max(1, int(recipe.servings or 1))
    total_weight_g = recipe.calculate_total_weight()
    effective_weight_g = recipe.get_effective_weight_g()

    per_serving = {k: round(v / servings, 2) for k, v in totals.items()}
    if effective_weight_g > 0:
        factor_100g = 100.0 / effective_weight_g
        per_100g = {k: round(v * factor_100g, 2) for k, v in totals.items()}
    else:
        per_100g = {k: 0.0 for k in totals}

    cg_data = recipe.calculate_glycemic_load()
    cg_per_serving = round(cg_data["total_cg"] / servings, 2)

    sodium_srv = per_serving.get("sodium_mg", 0.0)
    potassium_srv = per_serving.get("potassium_mg", 0.0)
    na_k_ratio = round(sodium_srv / potassium_srv, 2) if potassium_srv > 0 else None

    daily_ref = calculate_daily_reference_percentages(per_serving, user=user)
    traffic_lights = calculate_traffic_lights(per_100g, per_serving, cg_per_serving)

    return {
        "totals": totals,
        "per_serving": per_serving,
        "per_100g": per_100g,
        "total_weight_g": round(total_weight_g, 2),
        "effective_weight_g": round(effective_weight_g, 2),
        "servings": servings,
        "glycemic_load": cg_data,
        "glycemic_load_per_serving": cg_per_serving,
        "sodium_potassium_ratio": na_k_ratio,
        "is_dash_friendly": sodium_srv <= 500.0,
        "allergens": list(recipe.get_allergens()),
        "daily_reference": daily_ref,
        "traffic_lights": traffic_lights,
    }


def recalculate_recipe_cache(recipe: Recipe) -> Dict[str, Decimal]:
    """Recalcula y persiste los campos ``cached_*`` de una receta sin disparar señales ``post_save``."""
    summary = calculate_recipe_nutrition_summary(recipe)
    ps = summary["per_serving"]

    updates = {
        "cached_total_weight_g": _to_decimal(summary["total_weight_g"]),
        "cached_kcal_per_serving": _to_decimal(ps.get("energy_kcal", 0.0)),
        "cached_proteins_per_serving": _to_decimal(ps.get("proteins_g", 0.0)),
        "cached_carbs_per_serving": _to_decimal(ps.get("carbohydrates_g", 0.0)),
        "cached_lipids_per_serving": _to_decimal(ps.get("lipids_g", 0.0)),
        "cached_fiber_per_serving": _to_decimal(ps.get("fiber_g", 0.0)),
        "cached_sodium_mg_per_serving": _to_decimal(ps.get("sodium_mg", 0.0)),
        "cached_potassium_mg_per_serving": _to_decimal(ps.get("potassium_mg", 0.0)),
        "cached_glycemic_load_per_serving": _to_decimal(summary["glycemic_load_per_serving"]),
    }

    Recipe.objects.filter(pk=recipe.pk).update(**updates)
    for field, val in updates.items():
        setattr(recipe, field, val)
    return updates
