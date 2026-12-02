import secrets

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
HEX_COLOR_VALIDATOR = RegexValidator(
    regex=r"^#[0-9A-Fa-f]{6}$",
    message=_("Introduce un color hexadecimal válido (ej. #0f766e)."),
)

DEFAULT_SUPERMARKETS = [
    ("Mercadona", "#008542"),
    ("Carrefour", "#004e9e"),
    ("Lidl", "#0050aa"),
    ("Aldi", "#1d4f91"),
    ("Alcampo", "#d62828"),
    ("Día", "#e63946"),
    ("Frutería / Mercado", "#2a9d8f"),
]

NON_FOOD_CATEGORIES = [
    "Limpieza",
    "Higiene y cuidado",
    "Bebidas",
    "Mascotas",
    "Hogar y ferretería",
    "Otros",
]


def generate_invite_code(length: int = 8) -> str:
    """Genera un código de invitación alfanumérico sin caracteres ambiguos."""
    return "".join(secrets.choice(INVITE_ALPHABET) for _ in range(length))


class Household(models.Model):
    """Hogar o grupo familiar que comparte lista de la compra e histórico."""

    name = models.CharField(_("Nombre del hogar"), max_length=120)
    invite_code = models.CharField(
        _("Código de invitación"),
        max_length=12,
        unique=True,
        default=generate_invite_code,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_households",
        verbose_name=_("Creado por"),
    )
    created_at = models.DateTimeField(_("Creado el"), auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _("Hogar")
        verbose_name_plural = _("Hogares")

    def __str__(self) -> str:
        return self.name

    def regenerate_invite_code(self) -> str:
        """Genera y persiste un nuevo código de invitación único."""
        for _ in range(10):
            candidate = generate_invite_code()
            if not Household.objects.filter(invite_code=candidate).exists():
                self.invite_code = candidate
                self.save(update_fields=["invite_code"])
                return candidate
        raise RuntimeError("No se pudo generar un código de invitación único.")

    def seed_default_supermarkets(self) -> None:
        """Precarga supermercados habituales si el hogar aún no tiene ninguno."""
        if self.supermarkets.exists():
            return
        Supermarket.objects.bulk_create(
            [
                Supermarket(household=self, name=name, color=color, is_active=True)
                for name, color in DEFAULT_SUPERMARKETS
            ]
        )


class HouseholdMembership(models.Model):
    """Pertenencia de un usuario a un hogar."""

    ROLE_OWNER = "owner"
    ROLE_MEMBER = "member"
    ROLE_CHOICES = [
        (ROLE_OWNER, _("Administrador")),
        (ROLE_MEMBER, _("Miembro")),
    ]

    household = models.ForeignKey(
        Household,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name=_("Hogar"),
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="household_membership",
        verbose_name=_("Usuario"),
    )
    role = models.CharField(_("Rol"), max_length=12, choices=ROLE_CHOICES, default=ROLE_MEMBER)
    joined_at = models.DateTimeField(_("Se unió el"), auto_now_add=True)

    class Meta:
        ordering = ["joined_at"]
        verbose_name = _("Miembro de hogar")
        verbose_name_plural = _("Miembros de hogar")

    def __str__(self) -> str:
        return f"{self.user} ({self.household})"


class Supermarket(models.Model):
    """Supermercado o comercio disponible dentro de un hogar."""

    household = models.ForeignKey(
        Household,
        on_delete=models.CASCADE,
        related_name="supermarkets",
        verbose_name=_("Hogar"),
    )
    name = models.CharField(_("Nombre"), max_length=100)
    color = models.CharField(
        _("Color"),
        max_length=7,
        default="#0f766e",
        validators=[HEX_COLOR_VALIDATOR],
    )
    is_active = models.BooleanField(_("Activo"), default=True)
    created_at = models.DateTimeField(_("Creado el"), auto_now_add=True)

    class Meta:
        ordering = ["-is_active", "name"]
        verbose_name = _("Supermercado")
        verbose_name_plural = _("Supermercados")
        constraints = [
            models.UniqueConstraint(
                fields=["household", "name"],
                name="uniq_supermarket_name_per_household",
            )
        ]

    def __str__(self) -> str:
        return self.name


class ShoppingTrip(models.Model):
    """Sesión de compra en un supermercado (como máximo una activa por hogar)."""

    STATUS_IN_PROGRESS = "in_progress"
    STATUS_COMPLETED = "completed"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_IN_PROGRESS, _("En curso")),
        (STATUS_COMPLETED, _("Finalizada")),
        (STATUS_CANCELLED, _("Cancelada")),
    ]

    household = models.ForeignKey(
        Household,
        on_delete=models.CASCADE,
        related_name="trips",
        verbose_name=_("Hogar"),
    )
    supermarket = models.ForeignKey(
        Supermarket,
        on_delete=models.PROTECT,
        related_name="trips",
        verbose_name=_("Supermercado"),
    )
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shopping_trips",
        verbose_name=_("Comprador"),
    )
    status = models.CharField(
        _("Estado"),
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_IN_PROGRESS,
    )
    started_at = models.DateTimeField(_("Iniciada el"), auto_now_add=True)
    completed_at = models.DateTimeField(_("Finalizada el"), null=True, blank=True)
    total_amount = models.DecimalField(
        _("Importe total (€)"),
        max_digits=9,
        decimal_places=2,
        null=True,
        blank=True,
    )
    notes = models.TextField(_("Notas"), blank=True, default="")

    class Meta:
        ordering = ["-started_at"]
        verbose_name = _("Compra")
        verbose_name_plural = _("Compras")
        constraints = [
            models.UniqueConstraint(
                fields=["household"],
                condition=models.Q(status="in_progress"),
                name="uniq_active_trip_per_household",
            )
        ]

    def __str__(self) -> str:
        return f"{self.supermarket.name} — {self.get_status_display()} ({self.household})"

    @property
    def buyer_display(self) -> str:
        if not self.buyer:
            return "Usuario"
        full_name = self.buyer.get_full_name().strip()
        return full_name or self.buyer.email


class ShoppingItem(models.Model):
    """Artículo en la lista de la compra del hogar (alimento del catálogo o texto libre)."""

    household = models.ForeignKey(
        Household,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name=_("Hogar"),
    )
    trip = models.ForeignKey(
        ShoppingTrip,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="items",
        verbose_name=_("Compra"),
    )
    food = models.ForeignKey(
        "nutrition.Food",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shopping_items",
        verbose_name=_("Alimento del catálogo"),
    )
    name = models.CharField(_("Artículo"), max_length=200)
    category_name = models.CharField(_("Categoría"), max_length=100, blank=True, default="")
    quantity_text = models.CharField(_("Cantidad"), max_length=60, blank=True, default="")
    notes = models.CharField(_("Notas"), max_length=200, blank=True, default="")
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="added_shopping_items",
        verbose_name=_("Añadido por"),
    )
    added_at = models.DateTimeField(_("Añadido el"), auto_now_add=True)
    updated_at = models.DateTimeField(_("Actualizado el"), auto_now=True)
    is_in_cart = models.BooleanField(_("En el carro"), default=False)
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="checked_shopping_items",
        verbose_name=_("Marcado por"),
    )
    checked_at = models.DateTimeField(_("Marcado el"), null=True, blank=True)
    is_extra = models.BooleanField(_("Extra fuera de lista"), default=False)
    price = models.DecimalField(
        _("Precio (€)"),
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["category_name", "name", "added_at"]
        verbose_name = _("Artículo de compra")
        verbose_name_plural = _("Artículos de compra")
        indexes = [
            models.Index(fields=["household", "is_in_cart"]),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.household})"

    @property
    def display_category(self) -> str:
        return self.category_name.strip() or "Otros"

    @property
    def added_by_display(self) -> str:
        if not self.added_by:
            return "Usuario"
        full_name = self.added_by.get_full_name().strip()
        return full_name or self.added_by.email
