"""Importador no destructivo de alimentos BEDCA (Base de Datos Española de Composición de Alimentos).

Garantías de seguridad para producción:
  - NUNCA elimina alimentos existentes.
  - NUNCA sobrescribe campos que ya tengan valor en alimentos existentes.
  - Modo por defecto (``skip``): si ya existe un alimento global con el mismo
    ``external_id`` o el mismo nombre normalizado (sin distinción de mayúsculas
    ni tildes), lo omite por completo.
  - Modo ``fill-missing``: para alimentos existentes, únicamente completa los
    campos actualmente vacíos / ``None`` (por ejemplo micronutrientes faltantes).
  - ``--dry-run``: simula toda la importación y deshace la transacción al final.

Uso:
  python manage.py import_bedca --file ruta/bedca.json --dry-run
  python manage.py import_bedca --file ruta/bedca.csv --mode fill-missing
"""

from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
import unicodedata

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from nutrition.models import Allergen, Food, FoodCategory
from nutrition.services.nutrition_calculator import NUTRIENT_FIELDS

# Alias habituales en ficheros BEDCA (español / inglés) -> campo del modelo Food
FIELD_ALIASES: Dict[str, List[str]] = {
    "external_id": ["external_id", "bedca_id", "id", "f_id", "codigo"],
    "name": ["name", "nombre", "f_ori_name", "alimento"],
    "category": ["category", "categoria", "foodgroup", "grupo"],
    "description": ["description", "descripcion"],
    "edible_portion": ["edible_portion", "porcion_comestible", "edible"],
    "glycemic_index": ["glycemic_index", "indice_glucemico", "ig"],
    "energy_kcal": ["energy_kcal", "energia_kcal", "energia", "kcal", "ENERC"],
    "proteins_g": ["proteins_g", "proteinas_g", "proteinas", "PROT"],
    "lipids_g": ["lipids_g", "lipidos_g", "grasas_g", "grasas", "lipidos", "FAT"],
    "cholesterol_mg": ["cholesterol_mg", "colesterol_mg", "colesterol", "CHOLE"],
    "carbohydrates_g": ["carbohydrates_g", "hidratos_g", "hidratos_carbono", "carbohidratos", "CHO"],
    "fiber_g": ["fiber_g", "fibra_g", "fibra", "FIBT"],
    "water_g": ["water_g", "agua_g", "agua", "WATER"],
    "calcium_mg": ["calcium_mg", "calcio_mg", "calcio", "CA"],
    "iron_mg": ["iron_mg", "hierro_mg", "hierro", "FE"],
    "iodine_ug": ["iodine_ug", "yodo_ug", "yodo", "ID"],
    "magnesium_mg": ["magnesium_mg", "magnesio_mg", "magnesio", "MG"],
    "zinc_mg": ["zinc_mg", "zinc", "ZN"],
    "sodium_mg": ["sodium_mg", "sodio_mg", "sodio", "NA"],
    "potassium_mg": ["potassium_mg", "potasio_mg", "potasio", "K"],
    "phosphorus_mg": ["phosphorus_mg", "fosforo_mg", "fosforo", "P"],
    "selenium_ug": ["selenium_ug", "selenio_ug", "selenio", "SE"],
    "thiamine_mg": ["thiamine_mg", "tiamina_mg", "tiamina", "THIA"],
    "riboflavin_mg": ["riboflavin_mg", "riboflavina_mg", "riboflavina", "RIBF"],
    "vitamin_b6_mg": ["vitamin_b6_mg", "vitamina_b6_mg", "vitamina_b6", "VITB6"],
    "folate_ug": ["folate_ug", "folatos_ug", "folatos", "FOL"],
    "vitamin_b12_ug": ["vitamin_b12_ug", "vitamina_b12_ug", "vitamina_b12", "VITB12"],
    "vitamin_c_mg": ["vitamin_c_mg", "vitamina_c_mg", "vitamina_c", "VITC"],
    "vitamin_a_ug": ["vitamin_a_ug", "vitamina_a_ug", "vitamina_a", "VITA"],
    "vitamin_d_ug": ["vitamin_d_ug", "vitamina_d_ug", "vitamina_d", "VITD"],
    "vitamin_e_mg": ["vitamin_e_mg", "vitamina_e_mg", "vitamina_e", "VITE"],
}

NUMERIC_FOOD_FIELDS = list(NUTRIENT_FIELDS) + ["edible_portion", "glycemic_index"]


def normalize_food_name(name: str) -> str:
    """Normaliza un nombre para detección de duplicados (minúsculas, sin tildes ni espacios extra)."""
    nfkd = unicodedata.normalize("NFKD", (name or "").strip().lower())
    without_accents = "".join(c for c in nfkd if not unicodedata.combining(c))
    return " ".join(without_accents.split())


def _extract_value(row: Dict[str, Any], field: str) -> Any:
    for alias in FIELD_ALIASES.get(field, [field]):
        if alias in row and row[alias] not in (None, ""):
            return row[alias]
    return None


def _parse_decimal(raw: Any) -> Optional[Decimal]:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", ".")
    if not text or text.lower() in ("tr", "trazas", "n/a", "-", "—", "null", "none"):
        return None
    try:
        val = Decimal(text)
        if val < 0:
            return None
        return val.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _load_records(file_path: Path) -> List[Dict[str, Any]]:
    suffix = file_path.suffix.lower()
    if suffix == ".json":
        data = json.loads(file_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("foods"), list):
            return data["foods"]
        if isinstance(data, list):
            return data
        raise CommandError("El JSON debe ser una lista de alimentos o un objeto con la clave 'foods'.")
    if suffix == ".csv":
        with file_path.open("r", encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))
    raise CommandError("Formato no soportado. Usa un fichero .json o .csv.")


class Command(BaseCommand):
    help = "Importa alimentos BEDCA desde JSON/CSV sin eliminar ni sobrescribir alimentos ya existentes."

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Ruta al fichero BEDCA (.json o .csv).")
        parser.add_argument(
            "--mode",
            choices=["skip", "fill-missing"],
            default="skip",
            help=(
                "'skip' (por defecto): omite alimentos existentes sin tocarlos. "
                "'fill-missing': solo rellena campos vacíos/nulos en alimentos existentes."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Simula la importación sin guardar cambios en la base de datos.",
        )

    def handle(self, *args, **options):
        file_path = Path(options["file"])
        if not file_path.is_file():
            raise CommandError(f"No existe el fichero: {file_path}")

        mode: str = options["mode"]
        dry_run: bool = options["dry_run"]
        records = _load_records(file_path)

        # Indexar alimentos globales existentes por external_id y por nombre normalizado
        existing_global = list(Food.objects.filter(user__isnull=True))
        by_ext_id = {f.external_id: f for f in existing_global if f.external_id}
        by_norm_name = {normalize_food_name(f.name): f for f in existing_global}
        categories_cache = {normalize_food_name(c.name): c for c in FoodCategory.objects.all()}
        allergens_cache = {a.code: a for a in Allergen.objects.all()}

        created_count = 0
        skipped_count = 0
        filled_count = 0
        invalid_count = 0

        class _DryRunRollback(Exception):
            pass

        try:
            with transaction.atomic():
                for row in records:
                    raw_name = _extract_value(row, "name")
                    if not raw_name or not str(raw_name).strip():
                        invalid_count += 1
                        continue
                    name = str(raw_name).strip()[:200]
                    norm_name = normalize_food_name(name)
                    ext_id = str(_extract_value(row, "external_id") or "").strip()[:64]

                    existing = (by_ext_id.get(ext_id) if ext_id else None) or by_norm_name.get(norm_name)

                    # Resolver categoría si viene informada
                    cat_obj = None
                    raw_cat = _extract_value(row, "category")
                    if raw_cat and str(raw_cat).strip():
                        cat_name = str(raw_cat).strip()[:100]
                        cat_key = normalize_food_name(cat_name)
                        cat_obj = categories_cache.get(cat_key)
                        if cat_obj is None:
                            cat_obj = FoodCategory.objects.create(name=cat_name)
                            categories_cache[cat_key] = cat_obj

                    parsed_nums = {
                        field: _parse_decimal(_extract_value(row, field))
                        for field in NUMERIC_FOOD_FIELDS
                    }
                    description = str(_extract_value(row, "description") or "").strip()

                    if existing is not None:
                        if mode == "skip":
                            skipped_count += 1
                            continue

                        # mode == "fill-missing": NUNCA sobrescribir valores ya presentes
                        changed_fields: List[str] = []
                        if not existing.external_id and ext_id:
                            existing.external_id = ext_id
                            changed_fields.append("external_id")
                        if existing.category_id is None and cat_obj is not None:
                            existing.category = cat_obj
                            changed_fields.append("category")
                        if not existing.description and description:
                            existing.description = description
                            changed_fields.append("description")
                        for field, val in parsed_nums.items():
                            if val is not None and getattr(existing, field) is None:
                                setattr(existing, field, val)
                                changed_fields.append(field)

                        if changed_fields:
                            existing.save(update_fields=changed_fields)
                            filled_count += 1
                        else:
                            skipped_count += 1
                        continue

                    # Alimento nuevo (global, fuente BEDCA)
                    food = Food.objects.create(
                        user=None,
                        name=name,
                        category=cat_obj,
                        description=description,
                        data_source="bedca",
                        external_id=ext_id,
                        **parsed_nums,
                    )

                    # Alérgenos opcionales (lista de códigos o cadena separada por comas)
                    raw_allergens = row.get("allergens")
                    if raw_allergens:
                        codes = (
                            raw_allergens
                            if isinstance(raw_allergens, list)
                            else [c.strip() for c in str(raw_allergens).split(",") if c.strip()]
                        )
                        matched_allergens = [allergens_cache[c] for c in codes if c in allergens_cache]
                        if matched_allergens:
                            food.allergens.set(matched_allergens)

                    by_norm_name[norm_name] = food
                    if ext_id:
                        by_ext_id[ext_id] = food
                    created_count += 1

                if dry_run:
                    raise _DryRunRollback()
        except _DryRunRollback:
            pass

        prefix = "[DRY-RUN] " if dry_run else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"{prefix}Importación BEDCA ({mode}): "
                f"{created_count} creados, {filled_count} completados (solo huecos), "
                f"{skipped_count} omitidos, {invalid_count} inválidos."
            )
        )
