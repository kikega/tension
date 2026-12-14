"""Tests de la app shopping: hogares, supermercados, lista compartida, compra y dashboard."""

from datetime import datetime
from decimal import Decimal
import json

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.sites import build_site_url, get_site_base_url
from nutrition.models import Food, FoodCategory
from shopping.analytics import build_dashboard_analytics
from shopping.models import (
    DEFAULT_SUPERMARKETS,
    Household,
    HouseholdMembership,
    ShoppingItem,
    ShoppingTrip,
    Supermarket,
)
from shopping.services import (
    add_member_to_household,
    add_shopping_item,
    create_household_for_user,
    get_active_trip,
    get_pending_items_grouped,
    get_user_household,
    leave_household,
    start_trip,
)

User = get_user_model()
COMPRA_HOST = "compra.egalvez.es"
ALLOWED = [
    "tension.egalvez.es",
    "recetas.egalvez.es",
    "compra.egalvez.es",
    "compra.localhost",
    "localhost",
    "testserver",
]


@override_settings(ALLOWED_HOSTS=ALLOWED)
class HouseholdAndSupermarketTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(
            email="ana@example.com",
            password="password123",
            first_name="Ana",
        )
        self.user_b = User.objects.create_user(
            email="bruno@example.com",
            password="password123",
            first_name="Bruno",
        )
        self.user_c = User.objects.create_user(
            email="carla@example.com",
            password="password123",
            first_name="Carla",
        )

    def _url(self, name, **kwargs):
        return reverse(name, urlconf="config.urls_compra", kwargs=kwargs or None)

    def test_usuario_sin_hogar_es_redirigido_a_setup(self):
        self.client.force_login(self.user_a)
        resp = self.client.get(self._url("shopping_home"), HTTP_HOST=COMPRA_HOST)
        self.assertRedirects(
            resp,
            self._url("household_setup"),
            fetch_redirect_response=False,
        )

    def test_crear_hogar_precarga_supermercados_y_asigna_owner(self):
        self.client.force_login(self.user_a)
        resp = self.client.post(
            self._url("household_setup"),
            {"name": "Casa Ana"},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], self._url("shopping_home"))

        household = get_user_household(self.user_a)
        self.assertIsNotNone(household)
        self.assertEqual(household.name, "Casa Ana")
        self.assertEqual(self.user_a.household_membership.role, HouseholdMembership.ROLE_OWNER)
        self.assertEqual(household.supermarkets.count(), len(DEFAULT_SUPERMARKETS))

        home = self.client.get(self._url("shopping_home"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "Casa Ana")

        supers = self.client.get(self._url("supermarket_list"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(supers.status_code, 200)
        self.assertContains(supers, "Mercadona")

    def test_admin_anade_y_quita_miembros_desde_usuarios_dados_de_alta(self):
        household_a = create_household_for_user(self.user_a, "Casa Familia")
        create_household_for_user(self.user_c, "Casa Carla")
        inactive_user = User.objects.create_user(
            email="inactivo@example.com",
            password="password123",
            first_name="Inactivo",
            is_active=False,
        )

        # El administrador ve solo usuarios activos sin hogar (Bruno), no a Carla ni al inactivo
        self.client.force_login(self.user_a)
        detail = self.client.get(self._url("household_detail"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(detail.status_code, 200)
        available_ids = list(detail.context["add_member_form"].fields["user"].queryset.values_list("id", flat=True))
        self.assertEqual(available_ids, [self.user_b.id])

        # Añadir a Bruno al hogar
        add_resp = self.client.post(
            self._url("household_detail"),
            {"action": "add_member", "user": str(self.user_b.id)},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(add_resp.status_code, 302)
        self.assertEqual(get_user_household(self.user_b), household_a)
        self.assertEqual(self.user_b.household_membership.role, HouseholdMembership.ROLE_MEMBER)

        # No puede añadir un usuario que ya pertenece a otro hogar ni a un usuario inactivo
        for forbidden_user in (self.user_c, inactive_user):
            bad_resp = self.client.post(
                self._url("household_detail"),
                {"action": "add_member", "user": str(forbidden_user.id)},
                HTTP_HOST=COMPRA_HOST,
            )
            self.assertEqual(bad_resp.status_code, 200)
            self.assertNotEqual(get_user_household(forbidden_user), household_a)

        # Quitar a Bruno del hogar
        rem_resp = self.client.post(
            self._url("household_detail"),
            {"action": "remove_member", "user_id": str(self.user_b.id)},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(rem_resp.status_code, 302)
        self.assertIsNone(get_user_household(self.user_b))

        # No puede quitar a un miembro de otro hogar
        self.client.post(
            self._url("household_detail"),
            {"action": "remove_member", "user_id": str(self.user_c.id)},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertIsNotNone(get_user_household(self.user_c))

    def test_permisos_hogar_owner_vs_member(self):
        household = create_household_for_user(self.user_a, "Hogar Original")
        add_member_to_household(household, self.user_b)

        # Miembro no puede renombrar, añadir ni quitar miembros
        self.client.force_login(self.user_b)
        self.client.post(
            self._url("household_detail"),
            {"action": "rename", "name": "Hogar Hack"},
            HTTP_HOST=COMPRA_HOST,
        )
        self.client.post(
            self._url("household_detail"),
            {"action": "add_member", "user": str(self.user_c.id)},
            HTTP_HOST=COMPRA_HOST,
        )
        self.client.post(
            self._url("household_detail"),
            {"action": "remove_member", "user_id": str(self.user_a.id)},
            HTTP_HOST=COMPRA_HOST,
        )
        household.refresh_from_db()
        self.assertEqual(household.name, "Hogar Original")
        self.assertIsNone(get_user_household(self.user_c))
        self.assertEqual(get_user_household(self.user_a), household)

        # Owner sí puede renombrar
        self.client.force_login(self.user_a)
        self.client.post(
            self._url("household_detail"),
            {"action": "rename", "name": "Hogar Nuevo"},
            HTTP_HOST=COMPRA_HOST,
        )
        household.refresh_from_db()
        self.assertEqual(household.name, "Hogar Nuevo")

    def test_salir_del_hogar_promueve_owner_y_elimina_si_queda_vacio(self):
        household = create_household_for_user(self.user_a, "Hogar Temporal")
        add_member_to_household(household, self.user_b)

        # Sale el owner -> user_b pasa a ser owner
        leave_household(self.user_a)
        self.assertIsNone(get_user_household(self.user_a))
        self.user_b.refresh_from_db()
        self.assertEqual(self.user_b.household_membership.role, HouseholdMembership.ROLE_OWNER)

        # Sale el último miembro -> el hogar se elimina
        leave_household(self.user_b)
        self.assertFalse(Household.objects.filter(pk=household.pk).exists())

    def test_crud_supermercados_y_duplicados(self):
        household = create_household_for_user(self.user_a, "Hogar Supers")
        self.client.force_login(self.user_a)

        # Alta válida
        resp = self.client.post(
            self._url("supermarket_list"),
            {"name": "Consum", "color": "#f97316", "is_active": "on"},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp.status_code, 302)
        consum = Supermarket.objects.get(household=household, name="Consum")
        self.assertEqual(consum.color, "#f97316")
        self.assertTrue(consum.is_active)

        # Duplicado case-insensitive rechazado
        dup_resp = self.client.post(
            self._url("supermarket_list"),
            {"name": "consum", "color": "#111111", "is_active": "on"},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(dup_resp.status_code, 200)
        self.assertContains(dup_resp, "Ya existe un supermercado con ese nombre")

        # Edición
        edit_resp = self.client.post(
            self._url("supermarket_edit", pk=consum.pk),
            {"name": "Consum Centro", "color": "#16a34a", "is_active": "on"},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(edit_resp.status_code, 302)
        consum.refresh_from_db()
        self.assertEqual(consum.name, "Consum Centro")
        self.assertEqual(consum.color, "#16a34a")

        # Desactivar y reactivar
        toggle_resp = self.client.post(
            self._url("supermarket_toggle", pk=consum.pk),
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(toggle_resp.status_code, 302)
        consum.refresh_from_db()
        self.assertFalse(consum.is_active)

    def test_aislamiento_entre_hogares_en_supermercados(self):
        household_a = create_household_for_user(self.user_a, "Hogar A")
        create_household_for_user(self.user_c, "Hogar C")
        super_a = household_a.supermarkets.first()

        # Usuario del hogar C no puede ver ni modificar supermercados del hogar A
        self.client.force_login(self.user_c)
        self.assertEqual(
            self.client.get(self._url("supermarket_edit", pk=super_a.pk), HTTP_HOST=COMPRA_HOST).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                self._url("supermarket_edit", pk=super_a.pk),
                {"name": "Hackeado", "color": "#000000", "is_active": "on"},
                HTTP_HOST=COMPRA_HOST,
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(self._url("supermarket_toggle", pk=super_a.pk), HTTP_HOST=COMPRA_HOST).status_code,
            404,
        )
        super_a.refresh_from_db()
        self.assertTrue(super_a.is_active)

    def test_site_urls_para_compra(self):
        self.assertEqual(get_site_base_url("compra"), "https://compra.egalvez.es")
        self.assertEqual(
            build_site_url("compra", "supermarket_list"),
            "https://compra.egalvez.es/supermercados/",
        )


@override_settings(ALLOWED_HOSTS=ALLOWED)
class ShoppingListTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(
            email="ana@example.com",
            password="password123",
            first_name="Ana",
        )
        self.user_b = User.objects.create_user(
            email="bruno@example.com",
            password="password123",
            first_name="Bruno",
        )
        self.user_c = User.objects.create_user(
            email="carla@example.com",
            password="password123",
            first_name="Carla",
        )
        self.household_ab = create_household_for_user(self.user_a, "Casa AB")
        add_member_to_household(self.household_ab, self.user_b)
        self.household_c = create_household_for_user(self.user_c, "Casa C")

        self.cat_lacteos = FoodCategory.objects.create(name="Lácteos")
        self.food_leche = Food.objects.create(
            name="Leche semidesnatada",
            category=self.cat_lacteos,
        )
        self.food_privado_c = Food.objects.create(
            user=self.user_c,
            name="Queso secreto de Carla",
            category=self.cat_lacteos,
        )

    def _url(self, name, **kwargs):
        return reverse(name, urlconf="config.urls_compra", kwargs=kwargs or None)

    def test_anadir_alimento_catalogo_hereda_categoria(self):
        self.client.force_login(self.user_a)
        resp = self.client.post(
            self._url("shopping_home"),
            {
                "food_id": str(self.food_leche.pk),
                "name": "Leche semidesnatada",
                "category_name": "",
                "quantity_text": "6 litros",
                "notes": "Sin lactosa",
            },
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp.status_code, 302)

        item = ShoppingItem.objects.get(household=self.household_ab)
        self.assertEqual(item.food, self.food_leche)
        self.assertEqual(item.category_name, "Lácteos")
        self.assertEqual(item.quantity_text, "6 litros")
        self.assertEqual(item.notes, "Sin lactosa")
        self.assertEqual(item.added_by, self.user_a)

    def test_anadir_producto_texto_libre_y_editar_nombre_desvincula_food(self):
        self.client.force_login(self.user_a)
        # Producto no alimentario
        resp = self.client.post(
            self._url("shopping_home"),
            {
                "food_id": "",
                "name": "Papel higiénico",
                "category_name": "Limpieza",
                "quantity_text": "12 rollos",
                "notes": "",
            },
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp.status_code, 302)
        item = ShoppingItem.objects.get(name="Papel higiénico")
        self.assertIsNone(item.food)
        self.assertEqual(item.category_name, "Limpieza")

        # Si envía food_id pero cambia el nombre manualmente, no fuerza vínculo
        self.client.post(
            self._url("shopping_home"),
            {
                "food_id": str(self.food_leche.pk),
                "name": "Detergente lavadora",
                "category_name": "Limpieza",
                "quantity_text": "",
                "notes": "",
            },
            HTTP_HOST=COMPRA_HOST,
        )
        detergente = ShoppingItem.objects.get(name="Detergente lavadora")
        self.assertIsNone(detergente.food)

    def test_no_vincula_alimento_privado_de_otro_usuario(self):
        self.client.force_login(self.user_a)
        self.client.post(
            self._url("shopping_home"),
            {
                "food_id": str(self.food_privado_c.pk),
                "name": "Queso secreto de Carla",
                "category_name": "",
                "quantity_text": "",
                "notes": "",
            },
            HTTP_HOST=COMPRA_HOST,
        )
        item = ShoppingItem.objects.get(household=self.household_ab, name="Queso secreto de Carla")
        self.assertIsNone(item.food)

    def test_lista_compartida_agrupacion_edicion_y_borrado_entre_miembros(self):
        add_shopping_item(self.household_ab, self.user_a, name="Pilas AA", category_name="")
        leche = add_shopping_item(
            self.household_ab,
            self.user_a,
            name="Leche semidesnatada",
            food=self.food_leche,
        )
        add_shopping_item(self.household_ab, self.user_b, name="Lejía", category_name="Limpieza")

        # Agrupación alfabética con "Otros" al final
        grouped = get_pending_items_grouped(self.household_ab)
        self.assertEqual([g["category"] for g in grouped], ["Lácteos", "Limpieza", "Otros"])

        # Bruno ve los artículos de Ana y puede editar/borrar
        self.client.force_login(self.user_b)
        home = self.client.get(self._url("shopping_home"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "Leche semidesnatada")
        self.assertContains(home, "Pilas AA")
        self.assertContains(home, "Ana")

        edit_resp = self.client.post(
            self._url("shopping_item_edit", pk=leche.pk),
            {
                "food_id": str(self.food_leche.pk),
                "name": "Leche semidesnatada",
                "category_name": "Lácteos",
                "quantity_text": "2 bricks",
                "notes": "Desnatada si no hay",
            },
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(edit_resp.status_code, 302)
        leche.refresh_from_db()
        self.assertEqual(leche.quantity_text, "2 bricks")
        self.assertEqual(leche.food, self.food_leche)

        del_resp = self.client.post(
            self._url("shopping_item_delete", pk=leche.pk),
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(del_resp.status_code, 302)
        self.assertFalse(ShoppingItem.objects.filter(pk=leche.pk).exists())

    def test_aislamiento_entre_hogares_en_articulos(self):
        item_ab = add_shopping_item(self.household_ab, self.user_a, name="Aceite de oliva")

        self.client.force_login(self.user_c)
        home_c = self.client.get(self._url("shopping_home"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(home_c.status_code, 200)
        self.assertNotContains(home_c, "Aceite de oliva")

        self.assertEqual(
            self.client.get(self._url("shopping_item_edit", pk=item_ab.pk), HTTP_HOST=COMPRA_HOST).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                self._url("shopping_item_edit", pk=item_ab.pk),
                {"name": "Robado", "category_name": "", "quantity_text": "", "notes": ""},
                HTTP_HOST=COMPRA_HOST,
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                self._url("shopping_item_delete", pk=item_ab.pk),
                HTTP_HOST=COMPRA_HOST,
            ).status_code,
            404,
        )
        self.assertTrue(ShoppingItem.objects.filter(pk=item_ab.pk).exists())

    def test_api_busqueda_alimentos_funciona_en_host_compra(self):
        self.client.force_login(self.user_a)
        resp = self.client.get("/api/foods/search/?q=leche", HTTP_HOST=COMPRA_HOST)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        names = [f["name"] for f in data["foods"]]
        self.assertIn("Leche semidesnatada", names)
        self.assertNotIn("Queso secreto de Carla", names)


@override_settings(ALLOWED_HOSTS=ALLOWED)
class ShoppingTripFlowTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(
            email="ana@example.com",
            password="password123",
            first_name="Ana",
        )
        self.user_b = User.objects.create_user(
            email="bruno@example.com",
            password="password123",
            first_name="Bruno",
        )
        self.user_c = User.objects.create_user(
            email="carla@example.com",
            password="password123",
            first_name="Carla",
        )
        self.household_ab = create_household_for_user(self.user_a, "Casa AB")
        add_member_to_household(self.household_ab, self.user_b)
        self.household_c = create_household_for_user(self.user_c, "Casa C")

        self.mercadona_ab = self.household_ab.supermarkets.get(name="Mercadona")
        self.lidl_ab = self.household_ab.supermarkets.get(name="Lidl")
        self.mercadona_c = self.household_c.supermarkets.get(name="Mercadona")

    def _url(self, name, **kwargs):
        return reverse(name, urlconf="config.urls_compra", kwargs=kwargs or None)

    def test_iniciar_compra_muestra_banner_y_bloquea_segunda_compra_simultanea(self):
        self.client.force_login(self.user_a)
        resp = self.client.post(
            self._url("trip_start"),
            {"supermarket": self.mercadona_ab.pk},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], self._url("trip_active"))

        # Bruno ve quién está comprando y en qué supermercado
        self.client.force_login(self.user_b)
        home_b = self.client.get(self._url("shopping_home"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(home_b.status_code, 200)
        self.assertContains(home_b, "Ana está comprando en Mercadona")

        # Bruno no puede iniciar una segunda compra simultánea en el mismo hogar
        second = self.client.post(
            self._url("trip_start"),
            {"supermarket": self.lidl_ab.pk},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(second.status_code, 302)
        self.assertEqual(
            ShoppingTrip.objects.filter(
                household=self.household_ab,
                status=ShoppingTrip.STATUS_IN_PROGRESS,
            ).count(),
            1,
        )
        self.assertEqual(get_active_trip(self.household_ab).supermarket, self.mercadona_ab)

        # Carla (otro hogar) SÍ puede iniciar su propia compra simultáneamente
        self.client.force_login(self.user_c)
        resp_c = self.client.post(
            self._url("trip_start"),
            {"supermarket": self.mercadona_c.pk},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp_c.status_code, 302)
        self.assertIsNotNone(get_active_trip(self.household_c))

    def test_marcar_desmarcar_y_precio_opcional_via_json(self):
        item = add_shopping_item(self.household_ab, self.user_a, name="Huevos camperos", category_name="Huevos")

        # Sin compra activa, los endpoints JSON rechazan con 400
        self.client.force_login(self.user_a)
        no_trip_resp = self.client.post(
            self._url("api_item_toggle", pk=item.pk),
            data=json.dumps({"in_cart": True}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(no_trip_resp.status_code, 400)

        # Iniciamos compra
        start_trip(self.household_ab, self.user_a, self.mercadona_ab)

        # Marcar en carro
        toggle_resp = self.client.post(
            self._url("api_item_toggle", pk=item.pk),
            data=json.dumps({"in_cart": True}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(toggle_resp.status_code, 200)
        payload = toggle_resp.json()
        self.assertTrue(payload["success"])
        self.assertTrue(payload["item"]["is_in_cart"])
        self.assertEqual(payload["stats"]["in_cart_count"], 1)

        # Guardar precio con coma decimal
        price_resp = self.client.post(
            self._url("api_item_price", pk=item.pk),
            data=json.dumps({"price": "2,85"}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(price_resp.status_code, 200)
        self.assertEqual(price_resp.json()["item"]["price"], "2.85")
        self.assertEqual(price_resp.json()["stats"]["priced_subtotal"], "2.85")

        # Rechazar precio negativo
        bad_price = self.client.post(
            self._url("api_item_price", pk=item.pk),
            data=json.dumps({"price": "-1.50"}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(bad_price.status_code, 400)

        # Borrar precio opcional
        clear_price = self.client.post(
            self._url("api_item_price", pk=item.pk),
            data=json.dumps({"price": ""}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(clear_price.status_code, 200)
        item.refresh_from_db()
        self.assertIsNone(item.price)

        # Aislamiento: usuario de otro hogar con su propia compra activa recibe 404
        start_trip(self.household_c, self.user_c, self.mercadona_c)
        self.client.force_login(self.user_c)
        cross_resp = self.client.post(
            self._url("api_item_toggle", pk=item.pk),
            data=json.dumps({"in_cart": False}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(cross_resp.status_code, 404)

    def test_anadir_extras_y_cerrar_compra_conservando_pendientes(self):
        item_comprado = add_shopping_item(self.household_ab, self.user_a, name="Manzanas", category_name="Frutas")
        item_pendiente = add_shopping_item(self.household_ab, self.user_b, name="Detergente", category_name="Limpieza")

        trip = start_trip(self.household_ab, self.user_a, self.mercadona_ab)
        self.client.force_login(self.user_a)

        # Marcar solo las manzanas y añadir precio
        self.client.post(
            self._url("api_item_toggle", pk=item_comprado.pk),
            data=json.dumps({"in_cart": True}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.client.post(
            self._url("api_item_price", pk=item_comprado.pk),
            data=json.dumps({"price": "3.20"}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )

        # Añadir producto extra fuera de lista
        extra_resp = self.client.post(
            self._url("trip_add_extra"),
            {
                "name": "Chocolate negro 85%",
                "category_name": "Otros",
                "quantity_text": "1 tableta",
                "price": "1.80",
            },
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(extra_resp.status_code, 302)
        extra = ShoppingItem.objects.get(household=self.household_ab, name="Chocolate negro 85%")
        self.assertTrue(extra.is_extra)
        self.assertTrue(extra.is_in_cart)
        self.assertEqual(extra.price, Decimal("1.80"))

        # Cerrar compra con importe total del ticket
        finish_resp = self.client.post(
            self._url("trip_finish"),
            {"total_amount": "15.50", "notes": "Todo bien"},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(finish_resp.status_code, 302)
        self.assertEqual(finish_resp["Location"], self._url("shopping_home"))

        trip.refresh_from_db()
        item_comprado.refresh_from_db()
        item_pendiente.refresh_from_db()
        extra.refresh_from_db()

        self.assertEqual(trip.status, ShoppingTrip.STATUS_COMPLETED)
        self.assertEqual(trip.total_amount, Decimal("15.50"))
        self.assertIsNotNone(trip.completed_at)
        self.assertEqual(item_comprado.trip, trip)
        self.assertEqual(extra.trip, trip)

        # El artículo no marcado queda pendiente para la próxima compra
        self.assertIsNone(item_pendiente.trip)
        self.assertFalse(item_pendiente.is_in_cart)
        pending_names = [
            it.name
            for grp in get_pending_items_grouped(self.household_ab)
            for it in grp["items"]
        ]
        self.assertEqual(pending_names, ["Detergente"])

        # Los artículos ya cerrados no se pueden editar/borrar desde la lista pendiente
        self.assertEqual(
            self.client.get(self._url("shopping_item_edit", pk=item_comprado.pk), HTTP_HOST=COMPRA_HOST).status_code,
            404,
        )

        # La portada muestra la última compra cerrada
        home = self.client.get(self._url("shopping_home"), HTTP_HOST=COMPRA_HOST)
        self.assertContains(home, "Última compra")
        self.assertContains(home, "Mercadona")

    def test_finalizar_compra_no_prerellena_importe_con_suma_de_articulos(self):
        item = add_shopping_item(self.household_ab, self.user_a, name="Queso")
        trip = start_trip(self.household_ab, self.user_a, self.mercadona_ab)
        self.client.force_login(self.user_a)

        self.client.post(
            self._url("api_item_toggle", pk=item.pk),
            data=json.dumps({"in_cart": True}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.client.post(
            self._url("api_item_price", pk=item.pk),
            data=json.dumps({"price": "4.50"}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )

        # GET /compra/activa/finalizar/ NO debe pre-rellenar total_amount con 4.50
        finish_get = self.client.get(self._url("trip_finish"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(finish_get.status_code, 200)
        self.assertIsNone(finish_get.context["finish_form"].initial.get("total_amount"))

        # Al cerrar con un gasto global independiente, se guarda exactamente ese importe
        self.client.post(
            self._url("trip_finish"),
            {"total_amount": "58.90", "notes": "Ticket global"},
            HTTP_HOST=COMPRA_HOST,
        )
        trip.refresh_from_db()
        self.assertEqual(trip.total_amount, Decimal("58.90"))

    def test_cancelar_compra_devuelve_articulos_a_pendientes(self):
        item = add_shopping_item(self.household_ab, self.user_a, name="Pan integral")
        trip = start_trip(self.household_ab, self.user_a, self.lidl_ab)
        self.client.force_login(self.user_a)

        self.client.post(
            self._url("api_item_toggle", pk=item.pk),
            data=json.dumps({"in_cart": True}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        cancel_resp = self.client.post(self._url("trip_cancel"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(cancel_resp.status_code, 302)

        trip.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(trip.status, ShoppingTrip.STATUS_CANCELLED)
        self.assertIsNone(item.trip)
        self.assertFalse(item.is_in_cart)
        self.assertIsNone(get_active_trip(self.household_ab))


@override_settings(ALLOWED_HOSTS=ALLOWED)
class ShoppingDashboardTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(
            email="ana@example.com",
            password="password123",
            first_name="Ana",
        )
        self.user_b = User.objects.create_user(
            email="bruno@example.com",
            password="password123",
            first_name="Bruno",
        )
        self.user_c = User.objects.create_user(
            email="carla@example.com",
            password="password123",
            first_name="Carla",
        )
        self.household_ab = create_household_for_user(self.user_a, "Casa AB")
        add_member_to_household(self.household_ab, self.user_b)
        self.household_c = create_household_for_user(self.user_c, "Casa C")

        self.mercadona = self.household_ab.supermarkets.get(name="Mercadona")
        self.lidl = self.household_ab.supermarkets.get(name="Lidl")
        self.mercadona_c = self.household_c.supermarkets.get(name="Mercadona")

        self.cat_lacteos = FoodCategory.objects.create(name="Lácteos")
        self.food_leche = Food.objects.create(name="Leche entera", category=self.cat_lacteos)

        # 3 compras cerradas en Casa AB (2 Mercadona, 1 Lidl)
        self.trip1 = ShoppingTrip.objects.create(
            household=self.household_ab,
            supermarket=self.mercadona,
            buyer=self.user_a,
            status=ShoppingTrip.STATUS_COMPLETED,
            completed_at=timezone.make_aware(datetime(2026, 10, 15, 18, 0)),
            total_amount=Decimal("60.00"),
            notes="Compra grande octubre",
        )
        self.trip2 = ShoppingTrip.objects.create(
            household=self.household_ab,
            supermarket=self.mercadona,
            buyer=self.user_b,
            status=ShoppingTrip.STATUS_COMPLETED,
            completed_at=timezone.make_aware(datetime(2026, 11, 10, 19, 0)),
            total_amount=Decimal("40.00"),
        )
        self.trip3 = ShoppingTrip.objects.create(
            household=self.household_ab,
            supermarket=self.lidl,
            buyer=self.user_a,
            status=ShoppingTrip.STATUS_COMPLETED,
            completed_at=timezone.make_aware(datetime(2026, 11, 20, 12, 0)),
            total_amount=Decimal("20.00"),
        )
        # Compra cancelada (no debe contar en métricas)
        self.trip_cancelled = ShoppingTrip.objects.create(
            household=self.household_ab,
            supermarket=self.lidl,
            buyer=self.user_a,
            status=ShoppingTrip.STATUS_CANCELLED,
            completed_at=timezone.make_aware(datetime(2026, 11, 21, 12, 0)),
            total_amount=Decimal("999.00"),
        )
        # Compra en otro hogar (no debe mezclarse)
        self.trip_c = ShoppingTrip.objects.create(
            household=self.household_c,
            supermarket=self.mercadona_c,
            buyer=self.user_c,
            status=ShoppingTrip.STATUS_COMPLETED,
            completed_at=timezone.make_aware(datetime(2026, 11, 22, 12, 0)),
            total_amount=Decimal("500.00"),
        )

        # Artículos con y sin precio
        ShoppingItem.objects.create(
            household=self.household_ab,
            trip=self.trip1,
            food=self.food_leche,
            name="Leche entera",
            category_name="Lácteos",
            is_in_cart=True,
            price=Decimal("1.15"),
        )
        ShoppingItem.objects.create(
            household=self.household_ab,
            trip=self.trip2,
            food=self.food_leche,
            name="Leche entera",
            category_name="Lácteos",
            is_in_cart=True,
            price=Decimal("1.20"),
        )
        ShoppingItem.objects.create(
            household=self.household_ab,
            trip=self.trip3,
            food=self.food_leche,
            name="Leche entera",
            category_name="Lácteos",
            is_in_cart=True,
            price=Decimal("0.95"),
        )
        ShoppingItem.objects.create(
            household=self.household_ab,
            trip=self.trip1,
            name="Papel higiénico",
            category_name="Limpieza",
            is_in_cart=True,
            is_extra=True,
            price=Decimal("4.50"),
        )
        ShoppingItem.objects.create(
            household=self.household_ab,
            trip=self.trip1,
            name="Sal marina",
            category_name="Otros",
            is_in_cart=True,
            price=None,
        )

    def _url(self, name, **kwargs):
        return reverse(name, urlconf="config.urls_compra", kwargs=kwargs or None)

    def test_dashboard_metricas_supermercados_y_filtros(self):
        analytics = build_dashboard_analytics(self.household_ab)
        self.assertEqual(analytics["kpis"]["trip_count"], 3)
        self.assertEqual(analytics["kpis"]["total_spent"], Decimal("120.00"))
        self.assertEqual(analytics["kpis"]["avg_ticket"], Decimal("40.00"))
        self.assertEqual(len(analytics["supermarket_stats"]), 2)

        # Mercadona: 2 compras, 100.00 €, media 50.00 €
        sm_merc = analytics["supermarket_stats"][0]
        self.assertEqual(sm_merc["name"], "Mercadona")
        self.assertEqual(sm_merc["total_spent"], Decimal("100.00"))
        self.assertEqual(sm_merc["avg_ticket"], Decimal("50.00"))
        self.assertEqual(sm_merc["min_ticket"], Decimal("40.00"))
        self.assertEqual(sm_merc["max_ticket"], Decimal("60.00"))

        # Serie mensual: Oct 2026 (60€) y Nov 2026 (60€)
        self.assertEqual(
            [(m["label"], m["total_spent"]) for m in analytics["monthly_series"]],
            [("Oct 2026", 60.0), ("Nov 2026", 60.0)],
        )

        # Vista HTTP con filtros por supermercado, comprador y fechas
        self.client.force_login(self.user_a)
        resp = self.client.get(
            self._url("shopping_dashboard") + f"?supermercado={self.lidl.pk}",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["kpis"]["total_spent"], Decimal("20.00"))
        self.assertEqual(resp.context["kpis"]["trip_count"], 1)

        resp_nov = self.client.get(
            self._url("shopping_dashboard") + "?desde=2026-11-01&hasta=2026-11-30",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp_nov.context["kpis"]["total_spent"], Decimal("60.00"))
        self.assertEqual(resp_nov.context["kpis"]["trip_count"], 2)

        resp_bruno = self.client.get(
            self._url("shopping_dashboard") + f"?comprador={self.user_b.pk}",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp_bruno.context["kpis"]["total_spent"], Decimal("40.00"))

    def test_comparador_precios_por_producto_y_busqueda(self):
        analytics = build_dashboard_analytics(self.household_ab)
        comp = analytics["price_comparison"]

        # Solo aparecen productos con precio anotado (Sal marina excluida)
        self.assertEqual([c["name"] for c in comp], ["Leche entera", "Papel higiénico"])

        leche = comp[0]
        self.assertEqual(leche["supermarkets_count"], 2)
        self.assertEqual(leche["cheapest"]["supermarket_name"], "Lidl")
        self.assertEqual(leche["cheapest"]["last_price"], Decimal("0.95"))
        self.assertEqual(leche["savings"], Decimal("0.25"))

        merc_entry = next(s for s in leche["supermarkets"] if s["supermarket_name"] == "Mercadona")
        self.assertEqual(merc_entry["last_price"], Decimal("1.20"))
        self.assertEqual(merc_entry["avg_price"], Decimal("1.18"))
        self.assertEqual(merc_entry["samples"], 2)

        # Filtro de búsqueda por producto
        self.client.force_login(self.user_a)
        resp = self.client.get(
            self._url("shopping_dashboard") + "?q=papel",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([c["name"] for c in resp.context["price_comparison"]], ["Papel higiénico"])

    def test_detalle_ticket_y_aislamiento_entre_hogares(self):
        self.client.force_login(self.user_a)
        detail = self.client.get(self._url("trip_detail", pk=self.trip1.pk), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Mercadona")
        self.assertContains(detail, "Leche entera")
        self.assertContains(detail, "Papel higiénico")
        self.assertContains(detail, "Compra grande octubre")

        # Compra cancelada devuelve 404 en detalle
        self.assertEqual(
            self.client.get(self._url("trip_detail", pk=self.trip_cancelled.pk), HTTP_HOST=COMPRA_HOST).status_code,
            404,
        )

        # Usuario de otro hogar no puede ver el ticket de Casa AB ni sus métricas
        self.client.force_login(self.user_c)
        self.assertEqual(
            self.client.get(self._url("trip_detail", pk=self.trip1.pk), HTTP_HOST=COMPRA_HOST).status_code,
            404,
        )
        dash_c = self.client.get(self._url("shopping_dashboard"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(dash_c.context["kpis"]["total_spent"], Decimal("500.00"))
        self.assertEqual(dash_c.context["kpis"]["trip_count"], 1)

    def test_comparador_precios_agrupado_por_categoria_y_acordeones(self):
        # Añadir un artículo sin categoría (cae en "Otros") para comprobar el orden final
        ShoppingItem.objects.create(
            household=self.household_ab,
            trip=self.trip1,
            name="Pilas AA",
            category_name="",
            is_in_cart=True,
            price=Decimal("3.20"),
        )
        analytics = build_dashboard_analytics(self.household_ab)
        groups = analytics["price_comparison_groups"]
        self.assertEqual([g["category"] for g in groups], ["Lácteos", "Limpieza", "Otros"])
        self.assertEqual(groups[0]["count"], 1)
        self.assertEqual(groups[0]["comparable_count"], 1)
        self.assertEqual(groups[0]["total_savings"], Decimal("0.25"))
        self.assertEqual(groups[1]["comparable_count"], 0)
        self.assertEqual(groups[1]["total_savings"], Decimal("0.00"))

        # Por defecto (sin filtro de texto q), los acordeones aparecen plegados
        self.client.force_login(self.user_a)
        resp = self.client.get(self._url("shopping_dashboard"), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            [g["category"] for g in resp.context["price_comparison_groups"]],
            ["Lácteos", "Limpieza", "Otros"],
        )
        self.assertContains(resp, 'id="price-comparison-accordion"')
        self.assertContains(resp, 'commandfor="price-comparison-accordion"')
        self.assertContains(resp, 'aria-expanded="false"')
        self.assertContains(resp, '<details class="shop-accordion-item">')
        self.assertNotContains(resp, '<details class="shop-accordion-item" open>')

        # Con filtro de producto (?q=papel), los acordeones coincidentes se abren automáticamente
        resp_q = self.client.get(self._url("shopping_dashboard") + "?q=papel", HTTP_HOST=COMPRA_HOST)
        self.assertEqual(resp_q.status_code, 200)
        self.assertEqual([g["category"] for g in resp_q.context["price_comparison_groups"]], ["Limpieza"])
        self.assertContains(resp_q, 'aria-expanded="true"')
        self.assertContains(resp_q, '<details class="shop-accordion-item" open>')

    def test_detalle_ticket_agrupado_por_categoria_y_acordeones(self):
        # Añadir un segundo lácteo con precio para verificar subtotal por categoría
        ShoppingItem.objects.create(
            household=self.household_ab,
            trip=self.trip1,
            name="Mantequilla",
            category_name="Lácteos",
            is_in_cart=True,
            price=Decimal("2.35"),
        )
        self.client.force_login(self.user_a)
        resp = self.client.get(self._url("trip_detail", pk=self.trip1.pk), HTTP_HOST=COMPRA_HOST)
        self.assertEqual(resp.status_code, 200)

        list_groups = resp.context["list_item_groups"]
        extra_groups = resp.context["extra_item_groups"]

        # "Otros" siempre al final y subtotal de Lácteos = 1.15 + 2.35 = 3.50
        self.assertEqual([g["category"] for g in list_groups], ["Lácteos", "Otros"])
        self.assertEqual([i.name for i in list_groups[0]["items"]], ["Leche entera", "Mantequilla"])
        self.assertEqual(list_groups[0]["count"], 2)
        self.assertEqual(list_groups[0]["priced_count"], 2)
        self.assertEqual(list_groups[0]["subtotal"], Decimal("3.50"))
        self.assertEqual(list_groups[1]["priced_count"], 0)
        self.assertEqual(list_groups[1]["subtotal"], Decimal("0.00"))

        self.assertEqual([g["category"] for g in extra_groups], ["Limpieza"])
        self.assertEqual(extra_groups[0]["subtotal"], Decimal("4.50"))

        # HTML: acordeones plegados por defecto y botones Expandir/Contraer todo
        self.assertContains(resp, 'id="trip-list-accordion"')
        self.assertContains(resp, 'commandfor="trip-list-accordion"')
        self.assertContains(resp, 'id="trip-extra-accordion"')
        self.assertContains(resp, 'commandfor="trip-extra-accordion"')
        self.assertContains(resp, 'command="--toggle-all"')
        self.assertContains(resp, '<details class="shop-accordion-item">')
        self.assertNotContains(resp, '<details class="shop-accordion-item" open>')

    def test_editar_compra_cerrada_datos_globales_y_articulos(self):
        self.client.force_login(self.user_a)
        edit_url = self._url("trip_edit", pk=self.trip1.pk)

        # GET carga el formulario de edición
        get_resp = self.client.get(edit_url, HTTP_HOST=COMPRA_HOST)
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, "Editar compra cerrada")

        # Editar datos globales (supermercado, importe global y notas)
        post_trip = self.client.post(
            edit_url,
            {
                "action": "update_trip",
                "supermarket": str(self.lidl.pk),
                "total_amount": "73.40",
                "completed_at": "2026-10-15T19:30",
                "notes": "Importe corregido",
            },
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(post_trip.status_code, 302)
        self.trip1.refresh_from_db()
        self.assertEqual(self.trip1.supermarket, self.lidl)
        self.assertEqual(self.trip1.total_amount, Decimal("73.40"))
        self.assertEqual(self.trip1.notes, "Importe corregido")

        # Añadir un artículo olvidado al ticket cerrado (no altera el importe global)
        add_resp = self.client.post(
            edit_url,
            {
                "action": "add_item",
                "name": "Yogur natural",
                "quantity_text": "pack 4",
                "category_name": "Lácteos",
                "price": "1.60",
            },
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(add_resp.status_code, 302)
        yogur = ShoppingItem.objects.get(trip=self.trip1, name="Yogur natural")
        self.assertEqual(yogur.price, Decimal("1.60"))
        self.trip1.refresh_from_db()
        self.assertEqual(self.trip1.total_amount, Decimal("73.40"))

        # Editar un artículo del ticket cerrado
        upd_resp = self.client.post(
            edit_url,
            {
                "action": "update_item",
                "item_id": str(yogur.pk),
                "name": "Yogur griego",
                "quantity_text": "pack 6",
                "category_name": "Lácteos",
                "price": "2,10",
            },
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(upd_resp.status_code, 302)
        yogur.refresh_from_db()
        self.assertEqual(yogur.name, "Yogur griego")
        self.assertEqual(yogur.price, Decimal("2.10"))

        # Eliminar un artículo del ticket cerrado
        del_resp = self.client.post(
            edit_url,
            {"action": "delete_item", "item_id": str(yogur.pk)},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(del_resp.status_code, 302)
        self.assertFalse(ShoppingItem.objects.filter(pk=yogur.pk).exists())

        # Compra cancelada devuelve 404 y otro hogar recibe 404
        self.assertEqual(
            self.client.get(self._url("trip_edit", pk=self.trip_cancelled.pk), HTTP_HOST=COMPRA_HOST).status_code,
            404,
        )
        self.client.force_login(self.user_c)
        self.assertEqual(
            self.client.get(edit_url, HTTP_HOST=COMPRA_HOST).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                edit_url,
                {"action": "update_trip", "supermarket": str(self.mercadona_c.pk), "total_amount": "1.00"},
                HTTP_HOST=COMPRA_HOST,
            ).status_code,
            404,
        )


@override_settings(ALLOWED_HOSTS=ALLOWED + ["recetas.localhost"])
class RecipeImportIntegrationTests(TestCase):
    def setUp(self):
        from recipes.models import Recipe, RecipeIngredient

        self.Recipe = Recipe
        self.RecipeIngredient = RecipeIngredient

        self.user_a = User.objects.create_user(
            email="ana@example.com",
            password="password123",
            first_name="Ana",
        )
        self.user_other = User.objects.create_user(
            email="otro@example.com",
            password="password123",
            first_name="Otro",
        )
        self.household = create_household_for_user(self.user_a, "Casa Recetas")

        self.cat_veg = FoodCategory.objects.create(name="Verduras")
        self.cat_meat = FoodCategory.objects.create(name="Carnes")
        self.tomato = Food.objects.create(name="Tomate", category=self.cat_veg)
        self.chicken = Food.objects.create(name="Pollo", category=self.cat_meat)
        self.oil = Food.objects.create(name="Aceite oliva", category=None)

        self.r1 = Recipe.objects.create(user=self.user_a, name="Pollo con tomate", servings=2)
        RecipeIngredient.objects.create(recipe=self.r1, food=self.chicken, quantity_g=Decimal("300"))
        RecipeIngredient.objects.create(recipe=self.r1, food=self.tomato, quantity_g=Decimal("200"))
        RecipeIngredient.objects.create(recipe=self.r1, food=self.oil, quantity_g=Decimal("20"))

        self.r2 = Recipe.objects.create(user=self.user_a, name="Ensalada de tomate", servings=1)
        RecipeIngredient.objects.create(recipe=self.r2, food=self.tomato, quantity_g=Decimal("150"))

        self.r_private = Recipe.objects.create(
            user=self.user_other,
            name="Receta privada ajena",
            servings=1,
            status=Recipe.STATUS_DRAFT,
        )
        RecipeIngredient.objects.create(recipe=self.r_private, food=self.oil, quantity_g=Decimal("500"))

    def _url(self, name, **kwargs):
        return reverse(name, urlconf="config.urls_compra", kwargs=kwargs or None)

    def test_redireccion_301_local_y_produccion_desde_recetas(self):
        rec_url = reverse("shopping_list", urlconf="config.urls_recetas")

        resp_local = self.client.get(
            f"{rec_url}?r={self.r1.pk}",
            HTTP_HOST="recetas.localhost:8000",
        )
        self.assertEqual(resp_local.status_code, 301)
        self.assertEqual(
            resp_local["Location"],
            f"http://compra.localhost:8000/importar-recetas/?r={self.r1.pk}",
        )

    def test_importar_recetas_escala_agrupa_e_ignora_privadas(self):
        self.client.force_login(self.user_a)
        url = self._url("import_from_recipes")

        # GET: escala r1 (2 -> 4 raciones) + r2 + ignora r_private
        resp = self.client.get(
            f"{url}?r={self.r1.pk}&r={self.r2.pk}&r={self.r_private.pk}&s_{self.r1.pk}=4",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp.status_code, 200)
        grouped = resp.context["grouped_items"]
        self.assertEqual([g["category"] for g in grouped], ["Carnes", "Verduras", "Otros"])
        totals = {entry["food"].name: entry["total_g"] for g in grouped for entry in g["items"]}
        self.assertAlmostEqual(totals["Pollo"], 600.0)
        self.assertAlmostEqual(totals["Tomate"], 550.0)
        self.assertAlmostEqual(totals["Aceite oliva"], 40.0)  # Los 500g privados NO se incluyen

        # Pre-existía Tomate en la lista pendiente -> se actualiza sin duplicar
        add_shopping_item(
            self.household,
            self.user_a,
            name="Tomate",
            food=self.tomato,
            quantity_text="200 g",
        )

        # POST: importa Pollo y Tomate (dejando Aceite desmarcado)
        post_resp = self.client.post(
            url,
            {
                "r": [str(self.r1.pk), str(self.r2.pk)],
                f"s_{self.r1.pk}": "4",
                "food_id": [str(self.chicken.pk), str(self.tomato.pk)],
            },
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(post_resp.status_code, 302)
        self.assertEqual(post_resp["Location"], self._url("shopping_home"))

        # Pollo creado, Tomate actualizado (sin duplicado), Aceite no importado
        self.assertEqual(ShoppingItem.objects.filter(household=self.household, food=self.tomato).count(), 1)
        tomate_item = ShoppingItem.objects.get(household=self.household, food=self.tomato)
        self.assertEqual(tomate_item.quantity_text, "200 g + 550 g")

        pollo_item = ShoppingItem.objects.get(household=self.household, food=self.chicken)
        self.assertEqual(pollo_item.quantity_text, "600 g")
        self.assertEqual(pollo_item.category_name, "Carnes")
        self.assertFalse(ShoppingItem.objects.filter(household=self.household, food=self.oil).exists())


@override_settings(ALLOWED_HOSTS=ALLOWED)
class ShoppingSecurityAndPWATests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(
            email="sec_a@example.com",
            password="password123",
            first_name="Ana",
        )
        self.user_b = User.objects.create_user(
            email="sec_b@example.com",
            password="password123",
            first_name="Bruno",
        )
        self.household_a = create_household_for_user(self.user_a, "Hogar A")
        self.household_b = create_household_for_user(self.user_b, "Hogar B")
        self.sm_a = self.household_a.supermarkets.first()
        self.sm_b = self.household_b.supermarkets.first()

    def _url(self, name, **kwargs):
        return reverse(name, urlconf="config.urls_compra", kwargs=kwargs or None)

    def test_todas_las_vistas_privadas_requieren_autenticacion(self):
        protected_names = [
            "shopping_home",
            "shopping_dashboard",
            "supermarket_list",
            "household_detail",
            "household_setup",
            "import_from_recipes",
            "trip_active",
            "trip_finish",
        ]
        for name in protected_names:
            with self.subTest(url_name=name):
                resp = self.client.get(self._url(name), HTTP_HOST=COMPRA_HOST)
                self.assertEqual(resp.status_code, 302)
                self.assertIn("/accounts/login/", resp["Location"])

    def test_csrf_enforced_en_endpoints_json(self):
        from django.test import Client

        item = add_shopping_item(self.household_a, self.user_a, name="Pan")
        start_trip(self.household_a, self.user_a, self.sm_a)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user_a)

        resp_toggle = csrf_client.post(
            self._url("api_item_toggle", pk=item.pk),
            data=json.dumps({"in_cart": True}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp_toggle.status_code, 403)

        resp_price = csrf_client.post(
            self._url("api_item_price", pk=item.pk),
            data=json.dumps({"price": "1.20"}),
            content_type="application/json",
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertEqual(resp_price.status_code, 403)

    def test_manifest_es_json_valido_y_completo(self):
        resp = self.client.get("/manifest.webmanifest", HTTP_HOST=COMPRA_HOST)
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content.decode("utf-8"))
        self.assertEqual(data["short_name"], "Compra")
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["start_url"], "/")
        self.assertTrue(len(data["icons"]) >= 1)

    def test_no_se_puede_iniciar_compra_en_supermercado_ajeno_o_inactivo(self):
        self.client.force_login(self.user_a)

        # Supermercado de otro hogar
        self.client.post(
            self._url("trip_start"),
            {"supermarket": self.sm_b.pk},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertIsNone(get_active_trip(self.household_a))

        # Supermercado propio pero inactivo
        self.sm_a.is_active = False
        self.sm_a.save(update_fields=["is_active"])
        self.client.post(
            self._url("trip_start"),
            {"supermarket": self.sm_a.pk},
            HTTP_HOST=COMPRA_HOST,
        )
        self.assertIsNone(get_active_trip(self.household_a))
