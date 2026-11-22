"""Tests de la app recipes (Fase 1): cálculos nutricionales corregidos y vistas."""

from decimal import Decimal
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from nutrition.models import Food
from recipes.models import Recipe, RecipeIngredient

User = get_user_model()


@pytest.mark.django_db
class TestRecipeNutritionCalculations:
    def test_cholesterol_calculated_from_mg_per_1000kcal(self):
        """cholesterol_mg está en mg/1000 kcal y debe convertirse a mg reales según kcal."""
        # Alimento con 250 kcal/100g y 400 mg colesterol por 1000 kcal.
        # 200 g aportan 500 kcal → 400 * (500 / 1000) = 200 mg de colesterol.
        egg = Food.objects.create(
            name="Huevo test",
            energy_kcal=Decimal("250.00"),
            proteins_g=Decimal("12.00"),
            cholesterol_mg=Decimal("400.00"),
        )
        recipe = Recipe.objects.create(name="Tortilla", servings=1)
        RecipeIngredient.objects.create(recipe=recipe, food=egg, quantity_g=Decimal("200.00"))

        nutrition = recipe.calculate_nutrition()
        assert nutrition["energy_kcal"] == pytest.approx(500.0)
        assert nutrition["proteins_g"] == pytest.approx(24.0)
        assert nutrition["cholesterol_mg"] == pytest.approx(200.0)

    def test_cholesterol_zero_when_energy_is_none(self):
        food = Food.objects.create(
            name="Sin kcal",
            energy_kcal=None,
            cholesterol_mg=Decimal("300.00"),
        )
        recipe = Recipe.objects.create(name="Test", servings=1)
        RecipeIngredient.objects.create(recipe=recipe, food=food, quantity_g=Decimal("100.00"))

        nutrition = recipe.calculate_nutrition()
        assert nutrition["cholesterol_mg"] == pytest.approx(0.0)

    def test_edible_portion_scales_nutrients_and_glycemic_load(self):
        """edible_portion (%) reduce el peso útil en nutrición y carga glucémica."""
        # Plátano con 70% porción comestible, 100 kcal/100g, 20g HC/100g, IG 50.
        # 200 g brutos → 140 g comestibles (factor 1.4):
        #   kcal = 140, carbs = 28 g, CG = 50 * 28 / 100 = 14.0
        banana = Food.objects.create(
            name="Plátano con piel",
            edible_portion=Decimal("70.00"),
            energy_kcal=Decimal("100.00"),
            carbohydrates_g=Decimal("20.00"),
            glycemic_index=Decimal("50.00"),
            cholesterol_mg=Decimal("100.00"),
        )
        recipe = Recipe.objects.create(name="Batido", servings=1)
        RecipeIngredient.objects.create(recipe=recipe, food=banana, quantity_g=Decimal("200.00"))

        nutrition = recipe.calculate_nutrition()
        cg = recipe.calculate_glycemic_load()

        assert nutrition["energy_kcal"] == pytest.approx(140.0)
        assert nutrition["carbohydrates_g"] == pytest.approx(28.0)
        # Colesterol sobre 140 kcal efectivas: 100 * 140 / 1000 = 14.0 mg
        assert nutrition["cholesterol_mg"] == pytest.approx(14.0)
        assert cg["total_cg"] == pytest.approx(14.0)
        assert cg["has_missing_ig"] is False

    def test_edible_portion_none_defaults_to_100_percent(self):
        rice = Food.objects.create(
            name="Arroz blanco",
            edible_portion=None,
            energy_kcal=Decimal("350.00"),
        )
        recipe = Recipe.objects.create(name="Arroz cocido", servings=1)
        RecipeIngredient.objects.create(recipe=recipe, food=rice, quantity_g=Decimal("100.00"))

        assert recipe.calculate_nutrition()["energy_kcal"] == pytest.approx(350.0)


@pytest.mark.django_db
class TestRecipeViewsOnSubdomain:
    def test_detail_view_links_ingredients_to_local_food_page_and_food_links_to_tension(self, client, settings):
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "tension.egalvez.es", "testserver"]
        user = User.objects.create_user(email="chef@example.com", password="password123")
        food = Food.objects.create(name="Tomate", energy_kcal=Decimal("20.00"))
        recipe = Recipe.objects.create(user=user, name="Ensalada", servings=2)
        RecipeIngredient.objects.create(recipe=recipe, food=food, quantity_g=Decimal("150.00"))

        client.force_login(user)
        url = reverse("recipe_detail", urlconf="config.urls_recetas", kwargs={"pk": recipe.pk})
        response = client.get(url, HTTP_HOST="recetas.egalvez.es", secure=True)

        assert response.status_code == 200
        food_local_url = reverse("recetas_food_detail", urlconf="config.urls_recetas", kwargs={"pk": food.pk})
        assert food_local_url in response.content.decode()

        food_resp = client.get(food_local_url, HTTP_HOST="recetas.egalvez.es", secure=True)
        assert food_resp.status_code == 200
        assert f"https://tension.egalvez.es/nutrition/foods/{food.pk}/" in food_resp.content.decode()
        assert "Ensalada" in food_resp.content.decode()


@pytest.mark.django_db
class TestPhase2EnrichedModels:
    def test_eu_allergens_seeded(self):
        from nutrition.models import Allergen

        assert Allergen.objects.count() == 14
        assert Allergen.objects.filter(code="gluten").exists()
        assert Allergen.objects.filter(code="milk").exists()

    def test_slug_autogenerated_and_unique(self):
        r1 = Recipe.objects.create(name="Lentejas con Verduras", servings=2)
        r2 = Recipe.objects.create(name="Lentejas con Verduras", servings=4)
        assert r1.slug == "lentejas-con-verduras"
        assert r2.slug == "lentejas-con-verduras-2"

    def test_youtube_url_validation_and_embed_url(self):
        from django.core.exceptions import ValidationError
        from recipes.validators import extract_youtube_id, validate_youtube_url

        valid_urls = [
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://youtu.be/dQw4w9WgXcQ",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ",
            "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ",
        ]
        for url in valid_urls:
            validate_youtube_url(url)
            assert extract_youtube_id(url) == "dQw4w9WgXcQ"

        r = Recipe.objects.create(name="Con Vídeo", video_url="https://youtu.be/dQw4w9WgXcQ")
        assert r.youtube_embed_url == "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0"

        for bad_url in [
            "https://evil.example.com/watch?v=dQw4w9WgXcQ",
            "javascript:alert(1)",
            "https://www.youtube.com/watch?v=corto",
        ]:
            with pytest.raises(ValidationError):
                validate_youtube_url(bad_url)

    def test_household_measure_auto_computes_grams_and_display(self):
        from nutrition.models import HouseholdMeasure

        egg = Food.objects.create(name="Huevo M", energy_kcal=Decimal("155.00"))
        measure = HouseholdMeasure.objects.create(food=egg, name="huevo M", grams=Decimal("53.00"))
        recipe = Recipe.objects.create(name="Revuelto", servings=1)
        ing = RecipeIngredient.objects.create(
            recipe=recipe,
            food=egg,
            household_measure=measure,
            household_quantity=Decimal("2"),
            quantity_g=Decimal("0"),
        )
        assert ing.quantity_g == Decimal("106.00")
        assert "2 huevo M" in ing.display_quantity
        assert "106 g" in ing.display_quantity

    def test_allergens_propagate_from_ingredients_to_recipe(self):
        from nutrition.models import Allergen

        gluten = Allergen.objects.get(code="gluten")
        milk = Allergen.objects.get(code="milk")
        flour = Food.objects.create(name="Harina trigo", energy_kcal=Decimal("364.00"))
        flour.allergens.add(gluten)
        cheese = Food.objects.create(name="Queso fresco", energy_kcal=Decimal("174.00"))
        cheese.allergens.add(milk)

        recipe = Recipe.objects.create(name="Tosta con queso", servings=1)
        RecipeIngredient.objects.create(recipe=recipe, food=flour, quantity_g=Decimal("50"))
        RecipeIngredient.objects.create(recipe=recipe, food=cheese, quantity_g=Decimal("40"))

        codes = set(recipe.get_allergens().values_list("code", flat=True))
        assert codes == {"gluten", "milk"}

    def test_nutrition_cache_updates_via_signals_and_cooked_weight(self):
        from recipes.services.recipe_nutrition import calculate_recipe_nutrition_summary

        chicken = Food.objects.create(
            name="Pechuga pollo",
            energy_kcal=Decimal("165.00"),
            proteins_g=Decimal("31.00"),
            sodium_mg=Decimal("74.00"),
            potassium_mg=Decimal("256.00"),
        )
        recipe = Recipe.objects.create(
            name="Pollo a la plancha",
            servings=2,
            prep_time_min=5,
            cook_time_min=15,
            cooked_weight_g=Decimal("300.00"),  # pierde agua al cocinar (400g -> 300g)
        )
        assert recipe.total_time_min == 20

        ing = RecipeIngredient.objects.create(recipe=recipe, food=chicken, quantity_g=Decimal("400.00"))
        recipe.refresh_from_db()

        # 400 g = 660 kcal totales → 330 kcal/ración, 62 g proteína/ración
        assert recipe.cached_total_weight_g == Decimal("400.00")
        assert recipe.cached_kcal_per_serving == Decimal("330.00")
        assert recipe.cached_proteins_per_serving == Decimal("62.00")
        assert recipe.is_dash_friendly is True
        assert recipe.sodium_potassium_ratio == pytest.approx(0.29)

        # Valores por 100 g de plato terminado usan cooked_weight_g (300 g), no 400 g:
        # 660 kcal / 300 g * 100 = 220 kcal / 100 g
        summary = calculate_recipe_nutrition_summary(recipe)
        assert summary["per_100g"]["energy_kcal"] == pytest.approx(220.0)

        # Al cambiar servings a 4, la señal recalcula la caché automáticamente
        recipe.servings = 4
        recipe.save()
        recipe.refresh_from_db()
        assert recipe.cached_kcal_per_serving == Decimal("165.00")

        # Al actualizar el alimento, la señal recalcula las recetas afectadas
        chicken.energy_kcal = Decimal("200.00")
        chicken.save()
        recipe.refresh_from_db()
        assert recipe.cached_kcal_per_serving == Decimal("200.00")

        # Al borrar el ingrediente, la caché vuelve a 0
        ing.delete()
        recipe.refresh_from_db()
        assert recipe.cached_kcal_per_serving == Decimal("0.00")

    def test_groups_and_steps_ordering(self):
        from recipes.models import IngredientGroup, RecipeStep

        recipe = Recipe.objects.create(name="Guiso", servings=4)
        g2 = IngredientGroup.objects.create(recipe=recipe, name="Para la salsa", order=2)
        g1 = IngredientGroup.objects.create(recipe=recipe, name="Base", order=1)
        assert list(recipe.ingredient_groups.all()) == [g1, g2]

        s2 = RecipeStep.objects.create(recipe=recipe, order=2, instruction="Cocer", timer_seconds=900)
        s1 = RecipeStep.objects.create(recipe=recipe, order=1, instruction="Sofreír", tip="Fuego medio")
        assert list(recipe.steps.all()) == [s1, s2]
        assert s2.timer_minutes == 15.0


def _make_test_image(width: int = 2000, height: int = 1200, fmt: str = "JPEG", name: str = "plato.jpg"):
    from io import BytesIO
    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    buf = BytesIO()
    img = Image.new("RGB", (width, height), color=(180, 90, 50))
    img.save(buf, format=fmt)
    content_type = "image/jpeg" if fmt == "JPEG" else f"image/{fmt.lower()}"
    return SimpleUploadedFile(name, buf.getvalue(), content_type=content_type)


@pytest.mark.django_db
class TestPhase3Multimedia:
    def test_recipe_media_generates_webp_variants_and_srcset(self, settings, tmp_path):
        from PIL import Image
        from recipes.models import RecipeMedia

        settings.MEDIA_ROOT = tmp_path
        recipe = Recipe.objects.create(name="Salmorejo", servings=2)
        media = RecipeMedia.objects.create(
            recipe=recipe,
            image=_make_test_image(2000, 1200, "JPEG", "salmorejo.jpg"),
            is_cover=True,
            alt_text="Bol de salmorejo con huevo",
        )

        assert media.image.name.endswith(".webp")
        assert media.image_medium.name.endswith(".webp")
        assert media.image_thumb.name.endswith(".webp")
        assert media.width == 1600
        assert media.height == 960

        with Image.open(media.image.path) as im:
            assert im.format == "WEBP"
            assert im.size == (1600, 960)
        with Image.open(media.image_medium.path) as im:
            assert im.size == (800, 480)
        with Image.open(media.image_thumb.path) as im:
            assert im.size == (400, 240)

        assert "400w" in media.srcset
        assert "800w" in media.srcset
        assert "1600w" in media.srcset
        assert recipe.cover_media == media

    def test_small_image_is_not_upscaled(self, settings, tmp_path):
        from recipes.models import RecipeMedia

        settings.MEDIA_ROOT = tmp_path
        recipe = Recipe.objects.create(name="Tostada", servings=1)
        media = RecipeMedia.objects.create(
            recipe=recipe,
            image=_make_test_image(300, 200, "PNG", "peque.png"),
        )
        assert media.width == 300
        assert media.height == 200

    def test_only_one_cover_photo_per_recipe(self, settings, tmp_path):
        from recipes.models import RecipeMedia

        settings.MEDIA_ROOT = tmp_path
        recipe = Recipe.objects.create(name="Paella", servings=4)
        m1 = RecipeMedia.objects.create(recipe=recipe, image=_make_test_image(600, 400), is_cover=True)
        m2 = RecipeMedia.objects.create(recipe=recipe, image=_make_test_image(600, 400), is_cover=True)

        m1.refresh_from_db()
        m2.refresh_from_db()
        assert m1.is_cover is False
        assert m2.is_cover is True
        assert recipe.cover_media == m2

    def test_invalid_file_and_svg_rejected(self):
        from django.core.exceptions import ValidationError
        from django.core.files.uploadedfile import SimpleUploadedFile
        from recipes.services.media_processor import validate_uploaded_image

        fake_svg = SimpleUploadedFile("xss.svg", b"<svg><script>alert(1)</script></svg>", content_type="image/svg+xml")
        with pytest.raises(ValidationError):
            validate_uploaded_image(fake_svg)

        corrupt = SimpleUploadedFile("bad.jpg", b"not an image at all", content_type="image/jpeg")
        with pytest.raises(ValidationError):
            validate_uploaded_image(corrupt)

    def test_deleting_media_removes_files_from_disk(self, settings, tmp_path):
        from pathlib import Path
        from recipes.models import RecipeMedia

        settings.MEDIA_ROOT = tmp_path
        recipe = Recipe.objects.create(name="Gazpacho", servings=2)
        media = RecipeMedia.objects.create(recipe=recipe, image=_make_test_image(900, 600))
        paths = [Path(media.image.path), Path(media.image_medium.path), Path(media.image_thumb.path)]
        assert all(p.exists() for p in paths)

        media.delete()
        assert all(not p.exists() for p in paths)

    def test_recipe_step_photo_processed_and_cleaned_up(self, settings, tmp_path):
        from pathlib import Path
        from recipes.models import RecipeStep

        settings.MEDIA_ROOT = tmp_path
        recipe = Recipe.objects.create(name="Tortilla", servings=2)
        step = RecipeStep.objects.create(
            recipe=recipe,
            order=1,
            instruction="Batir los huevos",
            image=_make_test_image(1500, 1000),
            image_alt="Huevos batidos",
        )
        assert step.image.name.endswith(".webp")
        assert step.image_thumb.name.endswith(".webp")
        p1, p2 = Path(step.image.path), Path(step.image_thumb.path)
        assert p1.exists() and p2.exists()

        step.delete()
        assert not p1.exists() and not p2.exists()

    def test_detail_view_renders_photo_and_youtube_popup(self, client, settings, tmp_path):
        from recipes.models import RecipeMedia

        settings.MEDIA_ROOT = tmp_path
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="media@example.com", password="password123")
        recipe = Recipe.objects.create(
            user=user,
            name="Crema de calabaza",
            servings=3,
            video_url="https://youtu.be/dQw4w9WgXcQ",
        )
        RecipeMedia.objects.create(
            recipe=recipe,
            image=_make_test_image(1000, 600),
            is_cover=True,
            alt_text="Crema caliente",
        )

        client.force_login(user)
        url = reverse("recipe_detail", urlconf="config.urls_recetas", kwargs={"pk": recipe.pk})
        response = client.get(url, HTTP_HOST="recetas.egalvez.es")
        html = response.content.decode()

        assert response.status_code == 200
        assert "recipeVideoModal" in html
        assert "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0" in html
        assert "Crema caliente" in html
        assert "400w" in html


@pytest.mark.django_db
class TestPhase4CatalogNavigationAndFilters:
    def test_combinable_filters_on_recipe_list(self, client, settings):
        from nutrition.models import Allergen
        from recipes.models import RecipeCategory, RecipeTag

        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="nav@example.com", password="password123")
        gluten = Allergen.objects.get(code="gluten")
        dinner = RecipeCategory.objects.get(slug="cena")
        airfryer = RecipeTag.objects.get(slug="airfryer")

        chicken = Food.objects.create(name="Pollo", energy_kcal=Decimal("160"), proteins_g=Decimal("30"), sodium_mg=Decimal("70"))
        bread = Food.objects.create(name="Pan", energy_kcal=Decimal("260"), sodium_mg=Decimal("600"))
        bread.allergens.add(gluten)

        r_ok = Recipe.objects.create(user=user, name="Pollo Airfryer", servings=1, prep_time_min=5, cook_time_min=15, difficulty="easy")
        r_ok.categories.add(dinner)
        r_ok.tags.add(airfryer)
        RecipeIngredient.objects.create(recipe=r_ok, food=chicken, quantity_g=Decimal("200"))

        r_high_na = Recipe.objects.create(user=user, name="Bocadillo Salado", servings=1, prep_time_min=5, difficulty="easy")
        r_high_na.categories.add(dinner)
        RecipeIngredient.objects.create(recipe=r_high_na, food=bread, quantity_g=Decimal("150"))

        client.force_login(user)
        base = reverse("recipe_list", urlconf="config.urls_recetas")

        # Filtro combinado: categoría cena + DASH + excluir gluten + tiempo <= 30 + máx 400 kcal
        resp = client.get(
            f"{base}?category=cena&dash=1&exclude_allergen=gluten&max_time=30&max_kcal=400&tag=airfryer",
            HTTP_HOST="recetas.egalvez.es",
        )
        assert resp.status_code == 200
        names = [r.name for r in resp.context["recipes"]]
        assert names == ["Pollo Airfryer"]

        # Búsqueda por nombre de ingrediente
        resp_q = client.get(f"{base}?q=Pollo", HTTP_HOST="recetas.egalvez.es")
        assert [r.name for r in resp_q.context["recipes"]] == ["Pollo Airfryer"]

    def test_what_can_i_cook_ranks_by_match(self, client, settings):
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="cook@example.com", password="password123")
        f_egg = Food.objects.create(name="Huevo", energy_kcal=Decimal("155"))
        f_tomato = Food.objects.create(name="Tomate", energy_kcal=Decimal("20"))
        f_cheese = Food.objects.create(name="Queso", energy_kcal=Decimal("300"))

        r_full = Recipe.objects.create(user=user, name="Revuelto de tomate", servings=1)
        RecipeIngredient.objects.create(recipe=r_full, food=f_egg, quantity_g=Decimal("100"))
        RecipeIngredient.objects.create(recipe=r_full, food=f_tomato, quantity_g=Decimal("100"))

        r_partial = Recipe.objects.create(user=user, name="Tortilla con queso", servings=1)
        RecipeIngredient.objects.create(recipe=r_partial, food=f_egg, quantity_g=Decimal("100"))
        RecipeIngredient.objects.create(recipe=r_partial, food=f_cheese, quantity_g=Decimal("50"))

        client.force_login(user)
        url = reverse("what_can_i_cook", urlconf="config.urls_recetas")
        resp = client.get(f"{url}?food={f_egg.id}&food={f_tomato.id}", HTTP_HOST="recetas.egalvez.es")
        assert resp.status_code == 200
        results = resp.context["results"]
        assert len(results) == 2
        assert results[0]["recipe"] == r_full
        assert results[0]["match_pct"] == 100
        assert results[1]["recipe"] == r_partial
        assert results[1]["match_pct"] == 50
        assert results[1]["missing"] == ["Queso"]

    def test_recipe_detail_by_slug_renders_steps_groups_and_lcp_priority(self, client, settings, tmp_path):
        from recipes.models import IngredientGroup, RecipeMedia, RecipeStep

        settings.MEDIA_ROOT = tmp_path
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="slug@example.com", password="password123")
        f_rice = Food.objects.create(name="Arroz", energy_kcal=Decimal("350"))
        recipe = Recipe.objects.create(user=user, name="Arroz Meloso", servings=2, prep_time_min=10, cook_time_min=20)
        grp = IngredientGroup.objects.create(recipe=recipe, name="Base", order=1)
        RecipeIngredient.objects.create(recipe=recipe, group=grp, food=f_rice, quantity_g=Decimal("200"))
        RecipeStep.objects.create(recipe=recipe, order=1, instruction="Cocer el arroz", tip="Remover despacio", timer_seconds=900)
        RecipeMedia.objects.create(recipe=recipe, image=_make_test_image(1200, 800), is_cover=True, alt_text="Plato de arroz")

        client.force_login(user)
        url = reverse("recipe_detail_slug", urlconf="config.urls_recetas", kwargs={"slug": recipe.slug})
        resp = client.get(url, HTTP_HOST="recetas.egalvez.es")
        html = resp.content.decode()

        assert resp.status_code == 200
        assert "Base" in html
        assert "Cocer el arroz" in html
        assert "Remover despacio" in html
        assert 'data-seconds="900"' in html
        assert 'fetchpriority="high"' in html
        assert 'id="servings-input"' in html

    def test_food_list_on_recetas_subdomain(self, client, settings):
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="foods@example.com", password="password123")
        Food.objects.create(name="Salmón fresco", energy_kcal=Decimal("208"))

        client.force_login(user)
        url = reverse("recetas_food_list", urlconf="config.urls_recetas")
        resp = client.get(f"{url}?q=Salmón", HTTP_HOST="recetas.egalvez.es")
        assert resp.status_code == 200
        assert "Salmón fresco" in resp.content.decode()


@pytest.mark.django_db
class TestPhase5RecipeEditorAndDuplicate:
    def test_create_full_recipe_with_steps_measures_and_photo(self, client, settings, tmp_path):
        from nutrition.models import HouseholdMeasure
        from recipes.models import RecipeCategory, RecipeTag, Utensil

        settings.MEDIA_ROOT = tmp_path
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="editor@example.com", password="password123")
        egg = Food.objects.create(name="Huevo L", energy_kcal=Decimal("155"), proteins_g=Decimal("13"))
        measure = HouseholdMeasure.objects.create(food=egg, name="unidad L", grams=Decimal("63"))
        cat = RecipeCategory.objects.get(slug="desayuno")
        tag = RecipeTag.objects.get(slug="alta-proteina")
        utensil = Utensil.objects.get(slug="sarten")

        client.force_login(user)
        url = reverse("recipe_add", urlconf="config.urls_recetas")
        payload = {
            "name": "Tortilla francesa proteica",
            "status": "published",
            "servings": "1",
            "description": "Rápida y saciante",
            "prep_time_min": "3",
            "cook_time_min": "4",
            "difficulty": "easy",
            "cost_level": "low",
            "seasonality": "all",
            "video_url": "https://youtu.be/dQw4w9WgXcQ",
            "categories": [str(cat.id)],
            "tags": [str(tag.id)],
            "utensils": [str(utensil.id)],
            # Ingredients formset (default prefix 'ingredients')
            "ingredients-TOTAL_FORMS": "1",
            "ingredients-INITIAL_FORMS": "0",
            "ingredients-MIN_NUM_FORMS": "0",
            "ingredients-MAX_NUM_FORMS": "1000",
            "ingredients-0-food": str(egg.id),
            "ingredients-0-quantity_g": "",
            "ingredients-0-household_measure": str(measure.id),
            "ingredients-0-household_quantity": "2",
            "ingredients-0-notes": "batidos",
            "ingredients-0-order": "1",
            # Steps formset (prefix 'steps')
            "steps-TOTAL_FORMS": "2",
            "steps-INITIAL_FORMS": "0",
            "steps-MIN_NUM_FORMS": "0",
            "steps-MAX_NUM_FORMS": "1000",
            "steps-0-order": "1",
            "steps-0-instruction": "Batir los huevos con una pizca de pimienta.",
            "steps-0-tip": "No batir en exceso",
            "steps-0-timer_seconds": "60",
            "steps-1-order": "2",
            "steps-1-instruction": "Cuajar en sartén caliente.",
            "steps-1-timer_seconds": "180",
            # Media formset (prefix 'media')
            "media-TOTAL_FORMS": "1",
            "media-INITIAL_FORMS": "0",
            "media-MIN_NUM_FORMS": "0",
            "media-MAX_NUM_FORMS": "1000",
            "media-0-image": _make_test_image(800, 600, "JPEG", "tortilla.jpg"),
            "media-0-is_cover": "on",
            "media-0-alt_text": "Tortilla recién hecha",
        }

        resp = client.post(url, data=payload, HTTP_HOST="recetas.egalvez.es")
        assert resp.status_code == 302

        recipe = Recipe.objects.get(name="Tortilla francesa proteica")
        assert recipe.user == user
        assert recipe.total_time_min == 7
        assert cat in recipe.categories.all()
        assert tag in recipe.tags.all()
        assert utensil in recipe.utensils.all()
        assert recipe.ingredients.count() == 1
        assert recipe.ingredients.first().quantity_g == Decimal("126.00")
        assert recipe.steps.count() == 2
        assert recipe.media.count() == 1
        assert recipe.cover_media.image.name.endswith(".webp")

    def test_duplicate_recipe_clones_as_draft_for_request_user(self, client, settings):
        from recipes.models import IngredientGroup, RecipeCategory, RecipeStep

        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        author = User.objects.create_user(email="author@example.com", password="password123")
        other = User.objects.create_user(email="other@example.com", password="password123")
        food = Food.objects.create(name="Avena", energy_kcal=Decimal("380"))
        cat = RecipeCategory.objects.get(slug="desayuno")

        src = Recipe.objects.create(user=author, name="Porridge", servings=2, status="published", prep_time_min=5)
        src.categories.add(cat)
        grp = IngredientGroup.objects.create(recipe=src, name="Base", order=1)
        RecipeIngredient.objects.create(recipe=src, group=grp, food=food, quantity_g=Decimal("60"))
        RecipeStep.objects.create(recipe=src, order=1, instruction="Calentar la avena", timer_seconds=300)

        # Otro usuario puede duplicar la receta publicada del autor
        client.force_login(other)
        dup_url = reverse("recipe_duplicate", urlconf="config.urls_recetas", kwargs={"pk": src.pk})
        resp = client.post(dup_url, HTTP_HOST="recetas.egalvez.es")
        assert resp.status_code == 302

        copy = Recipe.objects.filter(user=other).get()
        assert copy.name == "Porridge (copia)"
        assert copy.status == Recipe.STATUS_DRAFT
        assert copy.categories.filter(pk=cat.pk).exists()
        assert copy.ingredient_groups.count() == 1
        assert copy.ingredients.count() == 1
        assert copy.steps.count() == 1
        assert resp["Location"] == reverse("recipe_edit", urlconf="config.urls_recetas", kwargs={"pk": copy.pk})

        # No se puede duplicar una receta privada de otro usuario
        priv = Recipe.objects.create(user=author, name="Secreta", status=Recipe.STATUS_PRIVATE)
        priv_dup_url = reverse("recipe_duplicate", urlconf="config.urls_recetas", kwargs={"pk": priv.pk})
        assert client.post(priv_dup_url, HTTP_HOST="recetas.egalvez.es").status_code == 404


@pytest.mark.django_db
class TestPhase6AdvancedNutritionAndBedca:
    def test_daily_reference_uses_user_gender(self):
        from nutrition.models import NutritionalReference
        from recipes.services.recipe_nutrition import calculate_recipe_nutrition_summary

        NutritionalReference.objects.create(gender="male", energy_kcal=Decimal("2500"), proteins_g=Decimal("60"), sodium_mg=Decimal("2000"))
        NutritionalReference.objects.create(gender="female", energy_kcal=Decimal("2000"), proteins_g=Decimal("50"), sodium_mg=Decimal("2000"))

        male_user = User.objects.create_user(email="m@example.com", password="password123", gender="male")
        female_user = User.objects.create_user(email="f@example.com", password="password123", gender="female")

        food = Food.objects.create(name="Pechuga", energy_kcal=Decimal("500"), proteins_g=Decimal("30"), sodium_mg=Decimal("100"))
        recipe = Recipe.objects.create(name="Plato Proteico", servings=1)
        RecipeIngredient.objects.create(recipe=recipe, food=food, quantity_g=Decimal("100"))

        s_male = calculate_recipe_nutrition_summary(recipe, user=male_user)
        s_female = calculate_recipe_nutrition_summary(recipe, user=female_user)

        assert s_male["daily_reference"]["by_field"]["energy_kcal"] == pytest.approx(20.0)   # 500/2500
        assert s_female["daily_reference"]["by_field"]["energy_kcal"] == pytest.approx(25.0)  # 500/2000
        assert s_male["daily_reference"]["by_field"]["proteins_g"] == pytest.approx(50.0)     # 30/60
        assert s_female["daily_reference"]["by_field"]["proteins_g"] == pytest.approx(60.0)   # 30/50

    def test_traffic_lights_levels(self):
        from recipes.services.recipe_nutrition import calculate_traffic_lights

        low = calculate_traffic_lights(
            per_100g={"lipids_g": 2.0, "sodium_mg": 80.0, "energy_kcal": 90.0},
            per_serving={"sodium_mg": 150.0},
            cg_per_serving=5.0,
        )
        assert {t["key"]: t["level"] for t in low} == {
            "fat": "green",
            "salt": "green",
            "glycemic_load": "green",
            "energy_density": "green",
        }

        high = calculate_traffic_lights(
            per_100g={"lipids_g": 25.0, "sodium_mg": 900.0, "energy_kcal": 350.0},
            per_serving={"sodium_mg": 900.0},
            cg_per_serving=28.0,
        )
        assert {t["key"]: t["level"] for t in high} == {
            "fat": "red",
            "salt": "red",
            "glycemic_load": "red",
            "energy_density": "red",
        }

    def test_recipe_compare_view(self, client, settings):
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="cmp@example.com", password="password123")
        other = User.objects.create_user(email="cmp2@example.com", password="password123")

        f_light = Food.objects.create(name="Merluza", energy_kcal=Decimal("90"), proteins_g=Decimal("18"), sodium_mg=Decimal("80"))
        f_heavy = Food.objects.create(name="Chorizo", energy_kcal=Decimal("450"), proteins_g=Decimal("22"), sodium_mg=Decimal("1100"))

        r1 = Recipe.objects.create(user=user, name="Merluza al vapor", servings=1)
        RecipeIngredient.objects.create(recipe=r1, food=f_light, quantity_g=Decimal("200"))

        r2 = Recipe.objects.create(user=user, name="Bocata chorizo", servings=1)
        RecipeIngredient.objects.create(recipe=r2, food=f_heavy, quantity_g=Decimal("100"))

        r_priv = Recipe.objects.create(user=other, name="Privada ajena", servings=1, status=Recipe.STATUS_PRIVATE)

        client.force_login(user)
        url = reverse("recipe_compare", urlconf="config.urls_recetas")
        resp = client.get(f"{url}?r={r1.pk}&r={r2.pk}&r={r_priv.pk}", HTTP_HOST="recetas.egalvez.es")
        assert resp.status_code == 200
        assert len(resp.context["compared"]) == 2
        assert resp.context["best"]["min_kcal"] == pytest.approx(180.0)
        assert resp.context["best"]["max_protein"] == pytest.approx(36.0)
        assert resp.context["best"]["min_sodium"] == pytest.approx(160.0)
        assert "Privada ajena" not in resp.content.decode()

    def test_import_bedca_is_non_destructive_and_preserves_existing_foods(self, tmp_path):
        import json
        from django.core.management import call_command

        # Alimento ya existente en producción con macros propios y sin vitamina C ni potasio
        existing = Food.objects.create(
            user=None,
            name="Plátano",
            energy_kcal=Decimal("99.99"),
            proteins_g=Decimal("1.50"),
            sodium_mg=Decimal("2.00"),
            potassium_mg=None,
            vitamin_c_mg=None,
            data_source="manual",
        )
        untouched = Food.objects.create(user=None, name="Mi Alimento Único", energy_kcal=Decimal("123.00"))

        bedca_file = tmp_path / "bedca.json"
        bedca_file.write_text(
            json.dumps([
                {
                    "bedca_id": "BEDCA-001",
                    "nombre": "Platano",  # mismo alimento sin tilde
                    "categoria": "Frutas",
                    "energia_kcal": "89",
                    "proteinas": "1.1",
                    "potasio_mg": "358",
                    "vitamina_c_mg": "8.7",
                },
                {
                    "bedca_id": "BEDCA-002",
                    "nombre": "Lenteja seca",
                    "categoria": "Legumbres",
                    "energia_kcal": "353",
                    "proteinas": "24.6",
                    "hierro_mg": "6.5",
                    "allergens": [],
                },
            ]),
            encoding="utf-8",
        )

        # 1. Dry-run no escribe nada
        call_command("import_bedca", file=str(bedca_file), mode="skip", dry_run=True)
        assert not Food.objects.filter(name="Lenteja seca").exists()

        # 2. Modo skip (por defecto): crea Lenteja, NO toca Plátano ni borra Mi Alimento Único
        call_command("import_bedca", file=str(bedca_file), mode="skip")
        assert Food.objects.filter(name="Lenteja seca", data_source="bedca", external_id="BEDCA-002").exists()
        assert Food.objects.filter(pk=untouched.pk).exists()
        existing.refresh_from_db()
        assert existing.energy_kcal == Decimal("99.99")
        assert existing.potassium_mg is None

        # 3. Modo fill-missing: completa SOLO los huecos (potasio, vit C, external_id) SIN sobrescribir kcal/proteínas
        call_command("import_bedca", file=str(bedca_file), mode="fill-missing")
        existing.refresh_from_db()
        assert existing.energy_kcal == Decimal("99.99")  # preservado!
        assert existing.proteins_g == Decimal("1.50")    # preservado!
        assert existing.potassium_mg == Decimal("358.00")  # hueco completado
        assert existing.vitamin_c_mg == Decimal("8.70")    # hueco completado
        assert existing.external_id == "BEDCA-001"


@pytest.mark.django_db
class TestPhase8TensionIntegration:
    def test_log_in_diary_link_and_food_log_prefill(self, client, settings):
        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "tension.egalvez.es", "testserver"]
        user = User.objects.create_user(email="int@example.com", password="password123")
        other = User.objects.create_user(email="int2@example.com", password="password123")

        food = Food.objects.create(name="Pavo", energy_kcal=Decimal("135"))
        recipe = Recipe.objects.create(user=user, name="Pavo a la plancha", servings=2)
        RecipeIngredient.objects.create(recipe=recipe, food=food, quantity_g=Decimal("200"))

        priv = Recipe.objects.create(user=other, name="Secreta", servings=1, status=Recipe.STATUS_PRIVATE)

        client.force_login(user)

        # 1. El detalle de receta en recetas.egalvez.es enlaza a food_log_add en tension.egalvez.es
        detail_url = reverse("recipe_detail", urlconf="config.urls_recetas", kwargs={"pk": recipe.pk})
        detail_resp = client.get(detail_url, HTTP_HOST="recetas.egalvez.es", secure=True)
        assert detail_resp.status_code == 200
        assert f"https://tension.egalvez.es/food/add/?recipe={recipe.pk}&servings=2" in detail_resp.content.decode()

        # 2. food_log_add en tension.egalvez.es pre-rellena el formset con la receta y las raciones
        add_url = reverse("food_log_add")
        add_resp = client.get(f"{add_url}?recipe={recipe.pk}&servings=2", HTTP_HOST="tension.egalvez.es", secure=True)
        assert add_resp.status_code == 200
        assert add_resp.context["prefilled_recipe"] == recipe
        first_initial = add_resp.context["items"].forms[0].initial
        assert first_initial["recipe"] == recipe.pk
        assert first_initial["servings"] == 2.0

        # 3. Una receta privada de otro usuario NO se pre-rellena
        priv_resp = client.get(f"{add_url}?recipe={priv.pk}&servings=1", HTTP_HOST="tension.egalvez.es", secure=True)
        assert priv_resp.status_code == 200
        assert priv_resp.context["prefilled_recipe"] is None

    def test_shopping_list_aggregates_and_scales_by_category(self, client, settings):
        from nutrition.models import FoodCategory

        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="shop@example.com", password="password123")
        cat_veg = FoodCategory.objects.create(name="Verduras")
        cat_meat = FoodCategory.objects.create(name="Carnes")

        tomato = Food.objects.create(name="Tomate", category=cat_veg, energy_kcal=Decimal("20"))
        chicken = Food.objects.create(name="Pollo", category=cat_meat, energy_kcal=Decimal("165"))
        oil = Food.objects.create(name="Aceite oliva", category=None, energy_kcal=Decimal("884"))

        r1 = Recipe.objects.create(user=user, name="Pollo con tomate", servings=2)
        RecipeIngredient.objects.create(recipe=r1, food=chicken, quantity_g=Decimal("300"))
        RecipeIngredient.objects.create(recipe=r1, food=tomato, quantity_g=Decimal("200"))
        RecipeIngredient.objects.create(recipe=r1, food=oil, quantity_g=Decimal("20"))

        r2 = Recipe.objects.create(user=user, name="Ensalada de tomate", servings=1)
        RecipeIngredient.objects.create(recipe=r2, food=tomato, quantity_g=Decimal("150"))

        client.force_login(user)
        url = reverse("shopping_list", urlconf="config.urls_recetas")
        # Escalamos r1 de 2 a 4 raciones (x2) -> pollo 600g, tomate 400g + 150g = 550g, aceite 40g
        resp = client.get(f"{url}?r={r1.pk}&r={r2.pk}&s_{r1.pk}=4", HTTP_HOST="recetas.egalvez.es")
        assert resp.status_code == 200
        grouped = resp.context["grouped_items"]
        assert [g["category"] for g in grouped] == ["Carnes", "Verduras", "Otros"]

        totals = {item["food"].name: item["total_g"] for g in grouped for item in g["items"]}
        assert totals["Pollo"] == pytest.approx(600.0)
        assert totals["Tomate"] == pytest.approx(550.0)
        assert totals["Aceite oliva"] == pytest.approx(40.0)

    def test_meal_planner_prioritizes_dash_recipes_and_exposes_planned_ids(self):
        from tracking.services.meal_planner import AdaptiveMealPlanner

        user = User.objects.create_user(email="plan@example.com", password="password123", gender="male")
        f_dash = Food.objects.create(name="Salmón", energy_kcal=Decimal("220"), proteins_g=Decimal("22"), sodium_mg=Decimal("60"))
        f_salty = Food.objects.create(name="Bacalao salado", energy_kcal=Decimal("220"), proteins_g=Decimal("25"), sodium_mg=Decimal("900"))

        r_dash = Recipe.objects.create(user=user, name="Salmón al vapor", servings=1)
        RecipeIngredient.objects.create(recipe=r_dash, food=f_dash, quantity_g=Decimal("200"))

        r_salty = Recipe.objects.create(user=user, name="Bacalao muy salado", servings=1)
        RecipeIngredient.objects.create(recipe=r_salty, food=f_salty, quantity_g=Decimal("200"))

        planner = AdaptiveMealPlanner(user)
        plans = planner.get_weekly_plan()
        summary = planner.get_weekly_summary(plans)

        # El primer día debe priorizar la receta DASH sobre la alta en sodio
        day0_lunch = plans[0]["meals"]["comida"]["foods"]
        assert day0_lunch[0]["recipe_id"] == r_dash.pk
        assert r_dash.pk in summary["planned_recipe_ids"]


@pytest.mark.django_db
class TestPhase9ExtrasFavoritesNotesCollectionsCookMode:
    def test_favorites_toggle_and_filter(self, client, settings):
        from recipes.models import RecipeFavorite

        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="fav@example.com", password="password123")
        r1 = Recipe.objects.create(user=user, name="Receta Estrella", servings=2)
        r2 = Recipe.objects.create(user=user, name="Receta Normal", servings=2)

        client.force_login(user)
        fav_url = reverse("recipe_favorite", urlconf="config.urls_recetas", kwargs={"pk": r1.pk})

        # Marcar favorita
        resp = client.post(fav_url, HTTP_HOST="recetas.egalvez.es")
        assert resp.status_code == 302
        assert RecipeFavorite.objects.filter(user=user, recipe=r1).exists()

        # Filtrar por favoritas en el listado
        list_url = reverse("recipe_list", urlconf="config.urls_recetas")
        list_resp = client.get(f"{list_url}?favorites=1", HTTP_HOST="recetas.egalvez.es")
        assert [r.name for r in list_resp.context["recipes"]] == ["Receta Estrella"]

        # Desmarcar favorita (vía AJAX)
        resp2 = client.post(fav_url, HTTP_HOST="recetas.egalvez.es", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        assert resp2.status_code == 200
        assert resp2.json()["is_favorite"] is False
        assert not RecipeFavorite.objects.filter(user=user, recipe=r1).exists()

    def test_private_personal_notes_isolated_per_user(self, client, settings):
        from recipes.models import RecipeNote

        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        u1 = User.objects.create_user(email="n1@example.com", password="password123")
        u2 = User.objects.create_user(email="n2@example.com", password="password123")
        recipe = Recipe.objects.create(user=u1, name="Crema de verduras", servings=2)

        client.force_login(u1)
        note_url = reverse("recipe_note", urlconf="config.urls_recetas", kwargs={"pk": recipe.pk})
        client.post(note_url, {"rating": "5", "note": "Con un toque de jengibre queda brutal"}, HTTP_HOST="recetas.egalvez.es")

        note = RecipeNote.objects.get(user=u1, recipe=recipe)
        assert note.rating == 5
        assert "jengibre" in note.note

        # El usuario 2 ve la receta pero NO ve la nota privada del usuario 1
        client.force_login(u2)
        detail_url = reverse("recipe_detail", urlconf="config.urls_recetas", kwargs={"pk": recipe.pk})
        resp = client.get(detail_url, HTTP_HOST="recetas.egalvez.es")
        assert resp.status_code == 200
        assert resp.context["user_note"] is None
        assert "jengibre" not in resp.content.decode()

    def test_collections_create_toggle_and_filter(self, client, settings):
        from recipes.models import RecipeCollection

        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="col@example.com", password="password123")
        r1 = Recipe.objects.create(user=user, name="Ensalada rápida", servings=1)
        r2 = Recipe.objects.create(user=user, name="Cocido largo", servings=4)

        client.force_login(user)
        toggle_url = reverse("recipe_collection_toggle", urlconf="config.urls_recetas", kwargs={"pk": r1.pk})
        client.post(toggle_url, {"new_collection_name": "Cenas rápidas"}, HTTP_HOST="recetas.egalvez.es")

        col = RecipeCollection.objects.get(user=user, name="Cenas rápidas")
        assert col.recipes.filter(pk=r1.pk).exists()

        # Filtrar catálogo por colección
        list_url = reverse("recipe_list", urlconf="config.urls_recetas")
        resp = client.get(f"{list_url}?collection={col.id}", HTTP_HOST="recetas.egalvez.es")
        assert [r.name for r in resp.context["recipes"]] == ["Ensalada rápida"]

        # Página de gestión de colecciones
        cols_url = reverse("recipe_collections", urlconf="config.urls_recetas")
        cols_resp = client.get(cols_url, HTTP_HOST="recetas.egalvez.es")
        assert cols_resp.status_code == 200
        assert "Cenas rápidas" in cols_resp.content.decode()

    def test_cook_mode_and_pwa_manifest(self, client, settings):
        from recipes.models import RecipeStep

        settings.ALLOWED_HOSTS = ["recetas.egalvez.es", "testserver"]
        user = User.objects.create_user(email="cookmode@example.com", password="password123")
        recipe = Recipe.objects.create(user=user, name="Sopa miso", servings=2)
        RecipeStep.objects.create(recipe=recipe, order=1, instruction="Calentar el caldo", timer_seconds=300)

        client.force_login(user)
        cook_url = reverse("recipe_cook_mode", urlconf="config.urls_recetas", kwargs={"pk": recipe.pk})
        resp = client.get(cook_url, HTTP_HOST="recetas.egalvez.es")
        html = resp.content.decode()
        assert resp.status_code == 200
        assert "Calentar el caldo" in html
        assert "wakeLock" in html
        assert 'data-seconds="300"' in html

        manifest_url = reverse("recetas_manifest", urlconf="config.urls_recetas")
        m_resp = client.get(manifest_url, HTTP_HOST="recetas.egalvez.es")
        assert m_resp.status_code == 200
        assert "application/manifest+json" in m_resp["Content-Type"]
        assert "standalone" in m_resp.content.decode()
