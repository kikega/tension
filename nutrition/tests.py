import json
import pytest
from decimal import Decimal
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.utils import timezone

from nutrition.models import Food, FoodCategory
from recipes.models import Recipe, RecipeIngredient
from nutrition.services.nutrition_calculator import (
    normalize_nutrients_to_100g,
    scale_nutrients_for_weight,
    calculate_glycemic_load_for_portion,
)
from tracking.models import FoodLog, FoodLogItem

User = get_user_model()


@pytest.fixture
def user_a(db):
    return User.objects.create_user(email="user_a@example.com", password="password")


@pytest.fixture
def user_b(db):
    return User.objects.create_user(email="user_b@example.com", password="password")


@pytest.fixture
def staff_user(db):
    return User.objects.create_user(email="staff@example.com", password="password", is_staff=True)


# ==============================================================================
# 1. PRUEBAS DE SERVICIO CALCULADOR NUTRICIONAL
# ==============================================================================

class TestNutritionCalculatorService:
    def test_normalize_nutrients_to_100g(self):
        """Verifica que los nutrientes de una porción de 150g se escalen a 100g."""
        raw = {
            "energy_kcal": "300.0",
            "proteins_g": "30.0",
            "lipids_g": "15.0",
            "carbohydrates_g": "6.0",
            "sodium_mg": "150.0",
            "glycemic_index": "45.0",
        }
        # Factor: 100 / 150 = 2/3 ≈ 0.6667
        # 300 * (100/150) = 200.0
        # 30 * (100/150) = 20.0
        # 15 * (100/150) = 10.0
        # 6 * (100/150) = 4.0
        normalized = normalize_nutrients_to_100g(raw, portion_weight_g=150.0)

        assert normalized["energy_kcal"] == Decimal("200.00")
        assert normalized["proteins_g"] == Decimal("20.00")
        assert normalized["lipids_g"] == Decimal("10.00")
        assert normalized["carbohydrates_g"] == Decimal("4.00")
        assert normalized["sodium_mg"] == Decimal("100.00")
        assert normalized["glycemic_index"] == Decimal("45.00")  # IG no se escala

    def test_normalize_nutrients_invalid_weight(self):
        with pytest.raises(ValueError):
            normalize_nutrients_to_100g({"energy_kcal": 100}, portion_weight_g=0)
        with pytest.raises(ValueError):
            normalize_nutrients_to_100g({"energy_kcal": 100}, portion_weight_g=-50)

    def test_scale_nutrients_for_weight(self):
        base_100g = {
            "energy_kcal": 200.0,
            "proteins_g": 20.0,
            "lipids_g": 10.0,
            "carbohydrates_g": 30.0,
        }
        # Escalar a 250g -> Factor 2.5
        scaled = scale_nutrients_for_weight(base_100g, target_weight_g=250.0)
        assert scaled["energy_kcal"] == 500.0
        assert scaled["proteins_g"] == 50.0
        assert scaled["lipids_g"] == 25.0
        assert scaled["carbohydrates_g"] == 75.0

    def test_calculate_glycemic_load_for_portion(self):
        # 30g carbs con IG 50 -> (50 * 30)/100 = 15.0
        res = calculate_glycemic_load_for_portion(carbs_g=30.0, glycemic_index=50.0)
        assert res["cg"] == 15.0
        assert not res["has_missing_ig"]

        # Con carbohidratos pero sin IG
        res_no_ig = calculate_glycemic_load_for_portion(carbs_g=30.0, glycemic_index=None)
        assert res_no_ig["cg"] == 0.0
        assert res_no_ig["has_missing_ig"] is True

        # Sin carbohidratos
        res_no_carbs = calculate_glycemic_load_for_portion(carbs_g=0, glycemic_index=None)
        assert res_no_carbs["cg"] == 0.0
        assert res_no_carbs["has_missing_ig"] is False


# ==============================================================================
# 2. PRUEBAS DE CREACIÓN DE ALIMENTOS AL VUELO (QuickFoodCreateAPIView)
# ==============================================================================

@pytest.mark.django_db
class TestQuickFoodCreateAPIView:
    def test_create_food_with_custom_portion_weight(self, client, user_a):
        client.force_login(user_a)
        category = FoodCategory.objects.create(name="Pescados")
        url = reverse("api_food_create")

        payload = {
            "name": "Salmón Fresco al Horno",
            "category": category.id,
            "portion_type": "custom_weight",
            "portion_weight_g": 200.0,  # Filete de 200g
            "energy_kcal": 400.0,       # 400 kcal para 200g -> 200 kcal / 100g
            "proteins_g": 40.0,         # 40g prot para 200g -> 20g / 100g
            "lipids_g": 24.0,           # 24g grasa para 200g -> 12g / 100g
            "carbohydrates_g": 0.0,
            "sodium_mg": 120.0,         # 120mg para 200g -> 60mg / 100g
            "glycemic_index": 0,
        }

        response = client.post(url, data=json.dumps(payload), content_type="application/json")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["food"]["name"] == "Salmón Fresco al Horno"

        # Verificar en base de datos
        food = Food.objects.get(pk=data["food"]["id"])
        assert food.user == user_a
        assert food.category == category
        assert food.energy_kcal == Decimal("200.00")
        assert food.proteins_g == Decimal("20.00")
        assert food.lipids_g == Decimal("12.00")
        assert food.sodium_mg == Decimal("60.00")

    def test_create_food_standard_100g(self, client, user_a):
        client.force_login(user_a)
        url = reverse("api_food_create")

        payload = {
            "name": "Queso Fresco",
            "portion_type": "100g",
            "energy_kcal": 100.0,
            "proteins_g": 12.0,
            "lipids_g": 4.0,
            "carbohydrates_g": 3.0,
        }

        response = client.post(url, data=json.dumps(payload), content_type="application/json")
        assert response.status_code == 200
        food = Food.objects.get(name="Queso Fresco")
        assert food.user == user_a
        assert food.energy_kcal == Decimal("100.00")
        assert food.proteins_g == Decimal("12.00")

    def test_create_food_validation_empty_name(self, client, user_a):
        client.force_login(user_a)
        url = reverse("api_food_create")
        payload = {"name": "", "energy_kcal": 100}
        response = client.post(url, data=json.dumps(payload), content_type="application/json")
        assert response.status_code == 400
        assert response.json()["success"] is False


# ==============================================================================
# 3. PRUEBAS DE CREACIÓN DE RECETAS AL VUELO (QuickRecipeCreateAPIView)
# ==============================================================================

@pytest.mark.django_db
class TestQuickRecipeCreateAPIView:
    def test_create_recipe_on_the_fly(self, client, user_a):
        client.force_login(user_a)
        food1 = Food.objects.create(name="Arroz Integral", energy_kcal=Decimal("350.0"), proteins_g=Decimal("8.0"), carbohydrates_g=Decimal("75.0"), glycemic_index=Decimal("50.0"))
        food2 = Food.objects.create(name="Pechuga de Pollo", energy_kcal=Decimal("120.0"), proteins_g=Decimal("23.0"), lipids_g=Decimal("2.0"))

        url = reverse("api_recipe_create")
        payload = {
            "name": "Arroz con Pollo Express",
            "servings": 2,
            "description": "Comida rápida post-entreno",
            "instructions": "Hervir arroz y saltear pechuga",
            "ingredients": [
                {"food_id": food1.id, "quantity_g": 150.0},
                {"food_id": food2.id, "quantity_g": 200.0},
            ]
        }

        response = client.post(url, data=json.dumps(payload), content_type="application/json")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        recipe_id = data["recipe"]["id"]

        recipe = Recipe.objects.get(pk=recipe_id)
        assert recipe.user == user_a
        assert recipe.servings == 2
        assert recipe.calculate_total_weight() == 350.0  # 150 + 200
        assert recipe.ingredients.count() == 2

        # Nutrición:
        # Arroz (150g): 350 * 1.5 = 525 kcal, 8 * 1.5 = 12g prot
        # Pollo (200g): 120 * 2 = 240 kcal, 23 * 2 = 46g prot
        # Total: 765 kcal, 58g prot
        nutrition = recipe.calculate_nutrition()
        assert nutrition["energy_kcal"] == 765.0
        assert nutrition["proteins_g"] == 58.0

    def test_create_recipe_empty_ingredients(self, client, user_a):
        client.force_login(user_a)
        url = reverse("api_recipe_create")
        payload = {"name": "Receta Vacía", "ingredients": []}
        response = client.post(url, data=json.dumps(payload), content_type="application/json")
        assert response.status_code == 400
        assert response.json()["success"] is False


# ==============================================================================
# 4. PRUEBAS DE DETALLE Y BÚSQUEDA DE RECETAS/ALIMENTOS
# ==============================================================================

@pytest.mark.django_db
class TestRecipeAndFoodDetailAPIViews:
    def test_recipe_detail_api(self, client, user_a, user_b):
        food = Food.objects.create(name="Pasta", energy_kcal=Decimal("300.0"))
        recipe_a = Recipe.objects.create(user=user_a, name="Pasta User A", servings=1)
        RecipeIngredient.objects.create(recipe=recipe_a, food=food, quantity_g=Decimal("100.0"))

        client.force_login(user_a)
        url = reverse("api_recipe_detail", kwargs={"pk": recipe_a.pk})
        response = client.get(url)
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert len(data["recipe"]["ingredients"]) == 1
        assert data["recipe"]["ingredients"][0]["food_name"] == "Pasta"

        # User B sí puede consultar la receta publicada de User A
        client.force_login(user_b)
        response_b = client.get(url)
        assert response_b.status_code == 200

        # Pero NO puede acceder a una receta privada de User A
        recipe_private = Recipe.objects.create(
            user=user_a, name="Pasta Secreta", servings=1, status=Recipe.STATUS_PRIVATE
        )
        url_private = reverse("api_recipe_detail", kwargs={"pk": recipe_private.pk})
        assert client.get(url_private).status_code == 404

    def test_food_search_api_scoping(self, client, user_a, user_b):
        food_global = Food.objects.create(name="Manzana Global", energy_kcal=Decimal("52.0"))
        food_user_a = Food.objects.create(user=user_a, name="Batido Proteína User A", energy_kcal=Decimal("120.0"))
        food_user_b = Food.objects.create(user=user_b, name="Tarta Secreta User B", energy_kcal=Decimal("450.0"))

        client.force_login(user_a)
        url = reverse("api_food_search")
        response = client.get(url)
        assert response.status_code == 200
        foods = response.json()["foods"]
        food_names = [f["name"] for f in foods]

        assert "Manzana Global" in food_names
        assert "Batido Proteína User A" in food_names
        assert "Tarta Secreta User B" not in food_names


# ==============================================================================
# 5. PRUEBAS DE INTEGRACIÓN FOODLOG CON RECETA Y ALIMENTO PROPORCIONAL
# ==============================================================================

@pytest.mark.django_db
class TestFoodLogIntegrationWithProportions:
    def test_food_log_with_recipe_by_weight_and_custom_food(self, test_user=None):
        user = User.objects.create_user(email="cooker@example.com", password="password")
        
        # 1. Crear alimento al vuelo con porción
        raw_nutrients = {"energy_kcal": "200.0", "proteins_g": "20.0", "carbohydrates_g": "10.0"}
        norm = normalize_nutrients_to_100g(raw_nutrients, portion_weight_g=200.0) # 100 kcal / 100g, 10g prot / 100g
        custom_food = Food.objects.create(user=user, name="Ingrediente Especial", **norm)

        # 2. Crear receta al vuelo
        recipe = Recipe.objects.create(user=user, name="Guiso Familiar", servings=4)
        RecipeIngredient.objects.create(recipe=recipe, food=custom_food, quantity_g=Decimal("500.0"))
        # Peso total receta = 500g.
        # Calorías totales receta = 500g * (100kcal/100g) = 500 kcal. Proteínas = 50g.

        # 3. Registrar comida: el usuario comió 250g del guiso (la mitad)
        log = FoodLog.objects.create(user=user, date=timezone.localdate(), meal_type="Almuerzo")
        item = FoodLogItem.objects.create(
            food_log=log,
            recipe=recipe,
            quantity_g=Decimal("250.0")  # 250g de 500g -> factor 0.5
        )

        macros = item.get_nutritional_totals()
        assert macros["calories"] == 250.0  # 500 * 0.5
        assert macros["proteins"] == 25.0   # 50 * 0.5
        assert log.get_total_calories() == 250.0


# ==============================================================================
# 6. PRUEBAS DE PERMISOS Y MUTACIONES DE ALIMENTOS
# ==============================================================================

@pytest.mark.django_db
class TestFoodCustomMutationsAndPermissions:
    def test_user_can_edit_own_food(self, client, user_a):
        category = FoodCategory.objects.create(name="Carnes")
        food = Food.objects.create(user=user_a, name="Mi Alimento", category=category)

        client.force_login(user_a)
        url_edit = reverse("food_edit", kwargs={"pk": food.pk})
        response = client.post(url_edit, {
            "name": "Mi Alimento Modificado",
            "category": category.pk,
            "seasonality": "all"
        })
        assert response.status_code == 302
        food.refresh_from_db()
        assert food.name == "Mi Alimento Modificado"

    def test_user_cannot_edit_other_user_food(self, client, user_a, user_b):
        category = FoodCategory.objects.create(name="Carnes")
        food = Food.objects.create(user=user_b, name="Alimento B", category=category)

        client.force_login(user_a)
        url_edit = reverse("food_edit", kwargs={"pk": food.pk})
        response = client.post(url_edit, {
            "name": "Hackeado",
            "category": category.pk,
            "seasonality": "all"
        })
        assert response.status_code == 403

    def test_user_can_delete_own_food(self, client, user_a):
        category = FoodCategory.objects.create(name="Carnes")
        food = Food.objects.create(user=user_a, name="Mi Alimento Borrable", category=category)

        client.force_login(user_a)
        url_delete = reverse("food_delete", kwargs={"pk": food.pk})
        response = client.post(url_delete)
        assert response.status_code == 302
        assert not Food.objects.filter(pk=food.pk).exists()


# ==============================================================================
# 7. PRUEBAS DE RECIPE FORMSET Y CONTEXTO DE ALIMENTOS
# ==============================================================================

@pytest.mark.django_db
class TestRecipeIngredientFormsAndViews:
    def test_recipe_ingredient_form_filtering(self, user_a, user_b):
        from recipes.forms import RecipeIngredientForm
        food_a = Food.objects.create(user=user_a, name="Alimento Propio A")
        food_b = Food.objects.create(user=user_b, name="Alimento Privado B")
        food_global = Food.objects.create(name="Alimento Global")

        form = RecipeIngredientForm(user=user_a)
        qs = form.fields["food"].queryset
        assert food_a in qs
        assert food_global in qs
        assert food_b not in qs

    def test_recipe_create_view_context(self, client, user_a, settings):
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        Food.objects.create(user=user_a, name="Plátano Canario", energy_kcal=Decimal("90.0"))
        client.force_login(user_a)
        url = reverse("recipe_add", urlconf="config.urls_recetas")
        response = client.get(url, HTTP_HOST="recetas.egalvez.es")
        assert response.status_code == 200
        assert "available_foods" in response.context
        food_names = [f["name"] for f in response.context["available_foods"]]
        assert "Plátano Canario" in food_names

    def test_food_log_create_view_context(self, client, user_a):
        Food.objects.create(user=user_a, name="Avena Integral", energy_kcal=Decimal("380.0"))
        client.force_login(user_a)
        url = reverse("food_log_add")
        response = client.get(url)
        assert response.status_code == 200
        assert "available_foods" in response.context
        food_names = [f["name"] for f in response.context["available_foods"]]
        assert "Avena Integral" in food_names


# ==============================================================================
# 8. PRUEBAS DE VARIANTES Y CLONADO DE ALIMENTOS (base_food)
# ==============================================================================

@pytest.mark.django_db
class TestFoodVariantsAndDerivation:
    def _create_full_chicken(self, category=None, user=None):
        return Food.objects.create(
            user=user,
            category=category,
            name="Pechuga de Pollo",
            description="Carne blanca magra",
            seasonality="all",
            edible_portion=Decimal("100.00"),
            nutritional_rating="Alta en proteínas",
            data_source="bedca",
            external_id="BEDCA-1234",
            glycemic_index=Decimal("0.00"),
            energy_kcal=Decimal("120.00"),
            proteins_g=Decimal("23.00"),
            lipids_g=Decimal("2.50"),
            cholesterol_mg=Decimal("65.00"),
            carbohydrates_g=Decimal("0.00"),
            fiber_g=Decimal("0.00"),
            water_g=Decimal("74.00"),
            calcium_mg=Decimal("12.00"),
            iron_mg=Decimal("0.90"),
            iodine_ug=Decimal("6.00"),
            magnesium_mg=Decimal("28.00"),
            zinc_mg=Decimal("1.00"),
            sodium_mg=Decimal("70.00"),
            potassium_mg=Decimal("320.00"),
            phosphorus_mg=Decimal("210.00"),
            selenium_ug=Decimal("22.00"),
            thiamine_mg=Decimal("0.08"),
            riboflavin_mg=Decimal("0.15"),
            vitamin_b6_mg=Decimal("0.55"),
            folate_ug=Decimal("8.00"),
            vitamin_b12_ug=Decimal("0.35"),
            vitamin_c_mg=Decimal("0.00"),
            vitamin_a_ug=Decimal("10.00"),
            vitamin_d_ug=Decimal("0.20"),
            vitamin_e_mg=Decimal("0.30"),
        )

    def test_base_food_set_null_preserves_variant_nutrients(self):
        chicken = self._create_full_chicken()
        variant = Food.objects.create(
            base_food=chicken,
            name="Pollo marinado y rebozado",
            energy_kcal=Decimal("210.00"),
            carbohydrates_g=Decimal("14.00"),
            sodium_mg=Decimal("520.00"),
            selenium_ug=chicken.selenium_ug,
            vitamin_b12_ug=chicken.vitamin_b12_ug,
        )
        chicken.delete()
        variant.refresh_from_db()
        assert variant.base_food is None
        assert variant.selenium_ug == Decimal("22.00")
        assert variant.vitamin_b12_ug == Decimal("0.35")

    def test_non_staff_can_create_personal_food_and_cannot_forge_official(self, client, user_a):
        category = FoodCategory.objects.create(name="Carnes")
        client.force_login(user_a)
        url = reverse("food_add")

        resp_get = client.get(url)
        assert resp_get.status_code == 200
        assert "is_official" not in resp_get.context["form"].fields

        # Intentar enviar is_official=on como usuario no-staff debe ignorarse
        resp_post = client.post(url, {
            "name": "Pollo casero de User A",
            "category": category.pk,
            "seasonality": "all",
            "energy_kcal": "150.00",
            "is_official": "on",
        })
        assert resp_post.status_code == 302
        created = Food.objects.get(name="Pollo casero de User A")
        assert created.user == user_a

    def test_staff_can_choose_official_or_personal_on_create(self, client, staff_user):
        category = FoodCategory.objects.create(name="Carnes")
        client.force_login(staff_user)
        url = reverse("food_add")

        # Oficial (is_official=on)
        resp_official = client.post(url, {
            "name": "Pollo Oficial",
            "category": category.pk,
            "seasonality": "all",
            "is_official": "on",
        })
        assert resp_official.status_code == 302
        assert Food.objects.get(name="Pollo Oficial").user is None

        # Personal (sin is_official)
        resp_personal = client.post(url, {
            "name": "Pollo Personal Staff",
            "category": category.pk,
            "seasonality": "all",
        })
        assert resp_personal.status_code == 302
        assert Food.objects.get(name="Pollo Personal Staff").user == staff_user

    def test_food_create_from_base_prefills_all_nutrients_and_saves_variant(self, client, user_a):
        category = FoodCategory.objects.create(name="Carnes")
        chicken = self._create_full_chicken(category=category)

        client.force_login(user_a)
        url = f"{reverse('food_add')}?from={chicken.pk}"
        resp_get = client.get(url)
        assert resp_get.status_code == 200
        form = resp_get.context["form"]
        assert form.initial["base_food"] == chicken.pk
        assert form.initial.get("name") in (None, "")
        assert form.initial["selenium_ug"] == Decimal("22.00")
        assert form.initial["vitamin_b12_ug"] == Decimal("0.35")
        assert form.initial["potassium_mg"] == Decimal("320.00")
        assert resp_get.context["base_food"] == chicken

        # Enviar variante modificando solo hidratos, sodio y energía
        post_data = {
            "base_food": chicken.pk,
            "name": "Pollo marinado y rebozado",
            "category": category.pk,
            "description": chicken.description,
            "seasonality": chicken.seasonality,
            "edible_portion": "100.00",
            "nutritional_rating": chicken.nutritional_rating,
            "glycemic_index": "45.00",
            "energy_kcal": "215.00",
            "proteins_g": "23.00",
            "lipids_g": "6.50",
            "cholesterol_mg": "65.00",
            "carbohydrates_g": "15.00",
            "fiber_g": "0.50",
            "water_g": "60.00",
            "calcium_mg": "12.00",
            "iron_mg": "0.90",
            "iodine_ug": "6.00",
            "magnesium_mg": "28.00",
            "zinc_mg": "1.00",
            "sodium_mg": "540.00",
            "potassium_mg": "320.00",
            "phosphorus_mg": "210.00",
            "selenium_ug": "22.00",
            "thiamine_mg": "0.08",
            "riboflavin_mg": "0.15",
            "vitamin_b6_mg": "0.55",
            "folate_ug": "8.00",
            "vitamin_b12_ug": "0.35",
            "vitamin_c_mg": "0.00",
            "vitamin_a_ug": "10.00",
            "vitamin_d_ug": "0.20",
            "vitamin_e_mg": "0.30",
        }
        resp_post = client.post(reverse("food_add"), post_data)
        assert resp_post.status_code == 302
        variant = Food.objects.get(name="Pollo marinado y rebozado")
        assert variant.user == user_a
        assert variant.base_food == chicken
        assert variant.data_source == "manual"
        assert variant.external_id == ""
        assert variant.sodium_mg == Decimal("540.00")
        assert variant.carbohydrates_g == Decimal("15.00")
        assert variant.selenium_ug == Decimal("22.00")
        assert variant.vitamin_b12_ug == Decimal("0.35")

    def test_food_create_blocks_duplicate_name_and_idor_base_food(self, client, user_a, user_b):
        chicken = self._create_full_chicken()
        private_b = self._create_full_chicken(user=user_b)
        private_b.name = "Pollo Secreto B"
        private_b.save()

        client.force_login(user_a)

        # GET con ?from de alimento privado ajeno NO debe precargar nada
        resp_idor_get = client.get(f"{reverse('food_add')}?from={private_b.pk}")
        assert resp_idor_get.status_code == 200
        assert resp_idor_get.context["base_food"] is None
        assert "base_food" not in resp_idor_get.context["form"].initial

        # POST con base_food privado ajeno debe fallar validación
        resp_idor_post = client.post(reverse("food_add"), {
            "base_food": private_b.pk,
            "name": "Intento IDOR",
            "seasonality": "all",
        })
        assert resp_idor_post.status_code == 200
        assert "base_food" in resp_idor_post.context["form"].errors

        # POST con el mismo nombre exacto que el base_food debe fallar validación
        resp_dup = client.post(reverse("food_add"), {
            "base_food": chicken.pk,
            "name": "pechuga de pollo",
            "seasonality": "all",
        })
        assert resp_dup.status_code == 200
        assert "name" in resp_dup.context["form"].errors

    def test_food_update_blocks_self_reference_and_exposes_base_context(self, client, user_a):
        chicken = self._create_full_chicken()
        variant = Food.objects.create(
            user=user_a,
            base_food=chicken,
            name="Pollo Asado",
            energy_kcal=Decimal("160.00"),
            sodium_mg=Decimal("120.00"),
        )
        client.force_login(user_a)
        url = reverse("food_edit", kwargs={"pk": variant.pk})

        resp_get = client.get(url)
        assert resp_get.status_code == 200
        assert resp_get.context["base_food"] == chicken
        assert resp_get.context["base_food_payload"]["id"] == chicken.pk

        # Auto-referencia rechazada
        resp_self = client.post(url, {
            "base_food": variant.pk,
            "name": "Pollo Asado",
            "seasonality": "all",
        })
        assert resp_self.status_code == 200
        assert "base_food" in resp_self.context["form"].errors

    def test_food_detail_diff_and_scoped_variants(self, client, user_a, user_b):
        chicken = self._create_full_chicken()
        variant_a = Food.objects.create(
            user=user_a,
            base_food=chicken,
            name="Pollo Rebozado A",
            energy_kcal=Decimal("220.00"),
            proteins_g=Decimal("23.00"),
            sodium_mg=Decimal("520.00"),
            selenium_ug=Decimal("22.00"),
        )
        Food.objects.create(
            user=user_b,
            base_food=chicken,
            name="Pollo Privado B",
            energy_kcal=Decimal("300.00"),
        )

        client.force_login(user_a)
        # En la ficha del alimento base solo ve su propia variante (no la de user_b)
        resp_base = client.get(reverse("food_detail", kwargs={"pk": chicken.pk}))
        assert resp_base.status_code == 200
        variant_names = [v.name for v in resp_base.context["variants"]]
        assert "Pollo Rebozado A" in variant_names
        assert "Pollo Privado B" not in variant_names

        # En la ficha de la variante, los campos cambiados aparecen marcados
        resp_var = client.get(reverse("food_detail", kwargs={"pk": variant_a.pk}))
        assert resp_var.status_code == 200
        assert resp_var.context["visible_base_food"] == chicken
        rows_by_field = {r["field"]: r for r in resp_var.context["nutrient_rows"]}
        assert rows_by_field["energy_kcal"]["is_changed"] is True
        assert rows_by_field["energy_kcal"]["delta"] == Decimal("100.00")
        assert rows_by_field["sodium_mg"]["is_changed"] is True
        assert rows_by_field["sodium_mg"]["delta"] == Decimal("450.00")
        assert rows_by_field["proteins_g"]["is_changed"] is False
        assert rows_by_field["selenium_ug"]["is_changed"] is False

    def test_food_detail_api_scoping_and_recetas_urlconf(self, client, user_a, user_b, settings):
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        chicken = self._create_full_chicken()
        private_b = self._create_full_chicken(user=user_b)

        client.force_login(user_a)
        resp = client.get(reverse("api_food_detail", kwargs={"pk": chicken.pk}))
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["food"]["selenium_ug"] == 22.0
        assert data["food"]["vitamin_b12_ug"] == 0.35

        # IDOR -> 404
        resp_forbidden = client.get(reverse("api_food_detail", kwargs={"pk": private_b.pk}))
        assert resp_forbidden.status_code == 404

        # Mismo endpoint en subdominio recetas
        recetas_url = reverse("api_food_detail", kwargs={"pk": chicken.pk}, urlconf="config.urls_recetas")
        resp_rec = client.get(recetas_url, HTTP_HOST="recetas.egalvez.es")
        assert resp_rec.status_code == 200
        assert resp_rec.json()["food"]["potassium_mg"] == 320.0

    def test_quick_food_create_inherits_omitted_micronutrients_from_base(self, client, user_a, user_b):
        category = FoodCategory.objects.create(name="Carnes")
        chicken = self._create_full_chicken(category=category)
        private_b = self._create_full_chicken(user=user_b)

        client.force_login(user_a)
        url = reverse("api_food_create")

        # Payload parcial tipo modal de recetas (solo 6 nutrientes enviados)
        payload = {
            "name": "Pollo marinado express",
            "base_food_id": chicken.pk,
            "energy_kcal": 205.0,
            "proteins_g": 21.0,
            "carbohydrates_g": 12.0,
            "lipids_g": 8.0,
            "sodium_mg": 580.0,
            "fiber_g": 0.8,
        }
        resp = client.post(url, data=json.dumps(payload), content_type="application/json")
        assert resp.status_code == 200
        res_data = resp.json()
        assert res_data["success"] is True
        assert res_data["food"]["base_food_id"] == chicken.pk

        created = Food.objects.get(pk=res_data["food"]["id"])
        assert created.base_food == chicken
        assert created.category == category  # heredada
        assert created.energy_kcal == Decimal("205.00")  # sobrescrita
        assert created.sodium_mg == Decimal("580.00")    # sobrescrita
        # Micronutrientes omitidos en el payload heredados intactos
        assert created.selenium_ug == Decimal("22.00")
        assert created.vitamin_b12_ug == Decimal("0.35")
        assert created.potassium_mg == Decimal("320.00")
        assert created.iron_mg == Decimal("0.90")
        assert created.external_id == ""
        assert created.data_source == "manual"

        # También funciona con custom_weight: escala enviados y hereda omitidos a 100g
        payload_custom = {
            "name": "Pollo rebozado porción 200g",
            "base_food_id": chicken.pk,
            "portion_type": "custom_weight",
            "portion_weight_g": 200.0,
            "energy_kcal": 440.0,      # -> 220/100g
            "carbohydrates_g": 30.0,   # -> 15/100g
            "sodium_mg": 1000.0,       # -> 500/100g
        }
        resp_custom = client.post(url, data=json.dumps(payload_custom), content_type="application/json")
        assert resp_custom.status_code == 200
        created_custom = Food.objects.get(pk=resp_custom.json()["food"]["id"])
        assert created_custom.energy_kcal == Decimal("220.00")
        assert created_custom.carbohydrates_g == Decimal("15.00")
        assert created_custom.sodium_mg == Decimal("500.00")
        assert created_custom.selenium_ug == Decimal("22.00")
        assert created_custom.proteins_g == Decimal("23.00")

        # IDOR base_food_id -> 400
        resp_idor = client.post(
            url,
            data=json.dumps({"name": "Hack", "base_food_id": private_b.pk}),
            content_type="application/json",
        )
        assert resp_idor.status_code == 400

        # Nombre duplicado exacto con base_food -> 400
        resp_dup = client.post(
            url,
            data=json.dumps({"name": "Pechuga de Pollo", "base_food_id": chicken.pk}),
            content_type="application/json",
        )
        assert resp_dup.status_code == 400


