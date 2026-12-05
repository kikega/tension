from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model

from .models import Household, ShoppingItem, ShoppingTrip, Supermarket
from .services import get_available_users_for_household


class HouseholdCreateForm(forms.Form):
    name = forms.CharField(
        label="Nombre del hogar",
        max_length=120,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Ej. Casa Gálvez",
                "autocomplete": "organization",
            }
        ),
    )


class HouseholdAddMemberForm(forms.Form):
    user = forms.ModelChoiceField(
        label="Usuario registrado",
        queryset=get_user_model().objects.none(),
        empty_label="Selecciona un usuario...",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = get_available_users_for_household()
        self.fields["user"].label_from_instance = self._format_user_label

    @staticmethod
    def _format_user_label(user) -> str:
        full_name = user.get_full_name().strip()
        if full_name:
            return f"{full_name} ({user.email})"
        return user.email


class HouseholdRenameForm(forms.ModelForm):
    class Meta:
        model = Household
        fields = ["name"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
        }


class SupermarketForm(forms.ModelForm):
    class Meta:
        model = Supermarket
        fields = ["name", "color", "is_active"]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ej. Mercadona, Carnicería...",
                }
            ),
            "color": forms.TextInput(
                attrs={
                    "type": "color",
                    "class": "form-control form-control-color",
                }
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, household=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.household = household

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Introduce el nombre del supermercado.")
        if self.household is not None:
            qs = Supermarket.objects.filter(household=self.household, name__iexact=name)
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("Ya existe un supermercado con ese nombre en tu hogar.")
        return name


class ShoppingItemForm(forms.ModelForm):
    food_id = forms.IntegerField(required=False, widget=forms.HiddenInput())

    class Meta:
        model = ShoppingItem
        fields = ["name", "category_name", "quantity_text", "notes"]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ej. Leche semidesnatada, papel higiénico...",
                    "autocomplete": "off",
                }
            ),
            "category_name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "list": "shopping-categories",
                    "placeholder": "Categoría (ej. Lácteos, Limpieza...)",
                    "autocomplete": "off",
                }
            ),
            "quantity_text": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ej. 2 kg, 1 pack, 6 uds",
                }
            ),
            "notes": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ej. Sin lactosa, marca blanca...",
                }
            ),
        }

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Introduce el nombre del artículo.")
        return name

    def clean_category_name(self):
        return (self.cleaned_data.get("category_name") or "").strip()

    def clean_quantity_text(self):
        return (self.cleaned_data.get("quantity_text") or "").strip()

    def clean_notes(self):
        return (self.cleaned_data.get("notes") or "").strip()


class TripStartForm(forms.Form):
    supermarket = forms.ModelChoiceField(
        label="Supermercado",
        queryset=Supermarket.objects.none(),
        empty_label="Selecciona supermercado...",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, household=None, **kwargs):
        super().__init__(*args, **kwargs)
        if household is not None:
            self.fields["supermarket"].queryset = household.supermarkets.filter(is_active=True).order_by("name")


class ExtraItemForm(forms.Form):
    food_id = forms.IntegerField(required=False, widget=forms.HiddenInput())
    name = forms.CharField(
        label="Producto extra",
        max_length=200,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Ej. Chocolate negro, pilas...",
                "autocomplete": "off",
            }
        ),
    )
    category_name = forms.CharField(
        label="Categoría",
        max_length=100,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "list": "shopping-categories",
                "placeholder": "Categoría (opcional)",
                "autocomplete": "off",
            }
        ),
    )
    quantity_text = forms.CharField(
        label="Cantidad",
        max_length=60,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Ej. 1 ud, 500 g",
            }
        ),
    )
    price = forms.DecimalField(
        label="Precio (€, opcional)",
        max_digits=8,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "step": "0.01",
                "min": "0",
                "inputmode": "decimal",
                "placeholder": "0,00",
            }
        ),
    )

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Introduce el nombre del producto extra.")
        return name


class TripFinishForm(forms.Form):
    total_amount = forms.DecimalField(
        label="Importe global de la compra (€)",
        max_digits=9,
        decimal_places=2,
        min_value=Decimal("0.00"),
        widget=forms.NumberInput(
            attrs={
                "class": "form-control form-control-lg",
                "step": "0.01",
                "min": "0",
                "inputmode": "decimal",
                "placeholder": "Ej. 45.80",
            }
        ),
    )
    notes = forms.CharField(
        label="Notas de la compra (opcional)",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 2,
                "placeholder": "Ej. Faltaba fruta fresca, ofertas aplicadas...",
            }
        ),
    )


class TripEditForm(forms.ModelForm):
    completed_at = forms.DateTimeField(
        label="Fecha y hora de compra",
        required=False,
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"],
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M",
            attrs={"type": "datetime-local", "class": "form-control"},
        ),
    )
    total_amount = forms.DecimalField(
        label="Importe global de la compra (€)",
        max_digits=9,
        decimal_places=2,
        min_value=Decimal("0.00"),
        widget=forms.NumberInput(
            attrs={
                "class": "form-control form-control-lg",
                "step": "0.01",
                "min": "0",
                "inputmode": "decimal",
            }
        ),
    )

    class Meta:
        model = ShoppingTrip
        fields = ["supermarket", "total_amount", "completed_at", "notes"]
        widgets = {
            "supermarket": forms.Select(attrs={"class": "form-select"}),
            "notes": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 2,
                    "placeholder": "Notas opcionales sobre la compra...",
                }
            ),
        }

    def __init__(self, *args, household=None, **kwargs):
        super().__init__(*args, **kwargs)
        if household is not None:
            self.fields["supermarket"].queryset = household.supermarkets.all().order_by("-is_active", "name")
