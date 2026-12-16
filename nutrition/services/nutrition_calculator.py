"""Servicio de cálculo y normalización nutricional.

Proporciona funciones puras para calcular, escalar y normalizar valores
nutricionales de alimentos y recetas según el peso o las raciones consumidas.
"""

from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple, Union

# Lista completa de campos de nutrientes disponibles en el modelo Food
NUTRIENT_FIELDS: List[str] = [
    "energy_kcal",
    "proteins_g",
    "lipids_g",
    "cholesterol_mg",
    "carbohydrates_g",
    "fiber_g",
    "water_g",
    "calcium_mg",
    "iron_mg",
    "iodine_ug",
    "magnesium_mg",
    "zinc_mg",
    "sodium_mg",
    "potassium_mg",
    "phosphorus_mg",
    "selenium_ug",
    "thiamine_mg",
    "riboflavin_mg",
    "vitamin_b6_mg",
    "folate_ug",
    "vitamin_b12_ug",
    "vitamin_c_mg",
    "vitamin_a_ug",
    "vitamin_d_ug",
    "vitamin_e_mg",
]

# Campos generales que se copian al derivar un alimento desde otro base
FOOD_GENERAL_COPY_FIELDS: List[str] = [
    "category",
    "description",
    "seasonality",
    "edible_portion",
    "nutritional_rating",
    "glycemic_index",
]

# Metadatos ordenados de nutrientes: (field_name, label, unit, is_macro, color_class)
FOOD_NUTRIENT_METADATA: List[Tuple[str, str, str, bool, str]] = [
    ("energy_kcal", "Energía", "kcal", True, "fw-bold text-warning"),
    ("proteins_g", "Proteínas", "g", True, "text-info"),
    ("lipids_g", "Grasas / Lípidos", "g", True, "text-danger"),
    ("cholesterol_mg", "Colesterol", "mg", True, ""),
    ("carbohydrates_g", "Hidratos de carbono", "g", True, "text-success"),
    ("fiber_g", "Fibra dietética", "g", True, ""),
    ("water_g", "Agua", "g", True, ""),
    ("calcium_mg", "Calcio", "mg", False, ""),
    ("iron_mg", "Hierro", "mg", False, ""),
    ("iodine_ug", "Yodo", "µg", False, ""),
    ("magnesium_mg", "Magnesio", "mg", False, ""),
    ("zinc_mg", "Zinc", "mg", False, ""),
    ("sodium_mg", "Sodio", "mg", False, ""),
    ("potassium_mg", "Potasio", "mg", False, ""),
    ("phosphorus_mg", "Fósforo", "mg", False, ""),
    ("selenium_ug", "Selenio", "µg", False, ""),
    ("thiamine_mg", "Tiamina (B1)", "mg", False, ""),
    ("riboflavin_mg", "Riboflavina (B2)", "mg", False, ""),
    ("vitamin_b6_mg", "Vitamina B6", "mg", False, ""),
    ("folate_ug", "Folatos (B9)", "µg", False, ""),
    ("vitamin_b12_ug", "Vitamina B12", "µg", False, ""),
    ("vitamin_c_mg", "Vitamina C", "mg", False, ""),
    ("vitamin_a_ug", "Vitamina A", "µg", False, ""),
    ("vitamin_d_ug", "Vitamina D", "µg", False, ""),
    ("vitamin_e_mg", "Vitamina E", "mg", False, ""),
]


def _decimal_to_float(value: Optional[Decimal]) -> Optional[float]:
    """Convierte un Decimal opcional a float seguro para serialización JSON."""
    if value is None:
        return None
    return float(value)


def serialize_food_for_copy(food: Any) -> Dict[str, Any]:
    """Serializa un objeto Food con todos sus datos generales y 25 nutrientes para clonado/edición."""
    payload: Dict[str, Any] = {
        "id": food.id,
        "name": food.name,
        "category": food.category_id,
        "category_name": food.category.name if food.category_id and food.category else "",
        "description": food.description or "",
        "seasonality": food.seasonality or "all",
        "edible_portion": _decimal_to_float(food.edible_portion),
        "nutritional_rating": food.nutritional_rating or "",
        "glycemic_index": _decimal_to_float(food.glycemic_index),
    }
    for field in NUTRIENT_FIELDS:
        payload[field] = _decimal_to_float(getattr(food, field))
    return payload


def build_food_nutrient_diff_rows(
    food: Any,
    base_food: Optional[Any] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Construye las filas de composición nutricional comparando opcionalmente contra un alimento base."""
    rows: List[Dict[str, Any]] = []
    changed_count = 0

    for field, label, unit, is_macro, color_class in FOOD_NUTRIENT_METADATA:
        value = getattr(food, field)
        base_value = getattr(base_food, field) if base_food is not None else None

        is_changed = False
        delta: Optional[Decimal] = None
        if base_food is not None:
            if value is None and base_value is None:
                is_changed = False
            elif value is None or base_value is None:
                is_changed = True
            else:
                is_changed = Decimal(value) != Decimal(base_value)
                if is_changed:
                    delta = Decimal(value) - Decimal(base_value)

        if is_changed:
            changed_count += 1

        rows.append({
            "field": field,
            "label": label,
            "unit": unit,
            "value": value,
            "base_value": base_value,
            "is_macro": is_macro,
            "color_class": color_class,
            "is_changed": is_changed,
            "delta": delta,
        })

    return rows, changed_count


def normalize_nutrients_to_100g(
    raw_nutrients: Dict[str, Any],
    portion_weight_g: Union[float, Decimal, int],
) -> Dict[str, Optional[Decimal]]:
    """Normaliza los valores de nutrientes especificados para una porción al equivalente estándar por 100g.

    Args:
        raw_nutrients: Diccionario con nombres de campos y sus valores brutos.
        portion_weight_g: Peso de la porción en gramos (> 0).

    Returns:
        Diccionario con los valores recalculados para 100g en Decimal (redondeados a 2 decimales).
    """
    weight = float(portion_weight_g)
    if weight <= 0:
        raise ValueError("El peso de la porción debe ser mayor que 0 gramos.")

    factor = 100.0 / weight
    normalized: Dict[str, Optional[Decimal]] = {}

    for field in NUTRIENT_FIELDS:
        val = raw_nutrients.get(field)
        if val is not None and str(val).strip() != "":
            try:
                num_val = float(val)
                scaled = num_val * factor
                normalized[field] = Decimal(str(round(scaled, 2)))
            except (ValueError, TypeError):
                normalized[field] = None
        else:
            normalized[field] = None

    # Índice glucémico se preserva sin escalar si existe
    gi = raw_nutrients.get("glycemic_index")
    if gi is not None and str(gi).strip() != "":
        try:
            normalized["glycemic_index"] = Decimal(str(round(float(gi), 2)))
        except (ValueError, TypeError):
            normalized["glycemic_index"] = None
    else:
        normalized["glycemic_index"] = None

    return normalized


def scale_nutrients_for_weight(
    base_nutrients_100g: Dict[str, Any],
    target_weight_g: Union[float, Decimal, int],
) -> Dict[str, Optional[float]]:
    """Escala los nutrientes de una base de 100g al peso consumido objetivo.

    Args:
        base_nutrients_100g: Diccionario con valores nutricionales por 100g.
        target_weight_g: Peso objetivo en gramos.

    Returns:
        Diccionario con valores nutricionales escalados al peso objetivo.
    """
    weight = float(target_weight_g)
    if weight < 0:
        weight = 0.0

    factor = weight / 100.0
    scaled: Dict[str, Optional[float]] = {}

    for field in NUTRIENT_FIELDS:
        val = base_nutrients_100g.get(field)
        if val is not None and str(val).strip() != "":
            try:
                scaled[field] = round(float(val) * factor, 2)
            except (ValueError, TypeError):
                scaled[field] = None
        else:
            scaled[field] = None

    return scaled


def calculate_glycemic_load_for_portion(
    carbs_g: Optional[Union[float, Decimal]],
    glycemic_index: Optional[Union[float, Decimal]],
) -> Dict[str, Any]:
    """Calcula la carga glucémica (CG) de una porción con carbohidratos.

    Fórmula: CG = (IG * Carbohidratos_porción_g) / 100

    Args:
        carbs_g: Carbohidratos en gramos para la porción consumida.
        glycemic_index: Índice glucémico del alimento (0-100).

    Returns:
        Diccionario con 'cg' (float) y 'has_missing_ig' (bool).
    """
    if carbs_g is None or float(carbs_g) <= 0:
        return {"cg": 0.0, "has_missing_ig": False}

    if glycemic_index is None:
        return {"cg": 0.0, "has_missing_ig": True}

    cg = (float(glycemic_index) * float(carbs_g)) / 100.0
    return {"cg": round(cg, 2), "has_missing_ig": False}
