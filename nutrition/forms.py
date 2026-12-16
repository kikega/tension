from django import forms
from django.db.models import Q
from .models import Food, FoodCategory


class FoodForm(forms.ModelForm):
    """Formulario para dar de alta o editar un alimento con su composición nutricional."""

    class Meta:
        model = Food
        fields = [
            "base_food",
            "category", "name", "description", "seasonality",
            "edible_portion", "nutritional_rating", "glycemic_index",
            "energy_kcal", "proteins_g", "lipids_g", "cholesterol_mg",
            "carbohydrates_g", "fiber_g", "water_g",
            "calcium_mg", "iron_mg", "iodine_ug", "magnesium_mg",
            "zinc_mg", "sodium_mg", "potassium_mg", "phosphorus_mg", "selenium_ug",
            "thiamine_mg", "riboflavin_mg", "vitamin_b6_mg", "folate_ug",
            "vitamin_b12_ug", "vitamin_c_mg", "vitamin_a_ug", "vitamin_d_ug", "vitamin_e_mg",
        ]
        widgets = {
            "base_food": forms.HiddenInput(),
            "category": forms.Select(attrs={"class": "form-select"}),
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "seasonality": forms.Select(attrs={"class": "form-select"}),
            "edible_portion": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "nutritional_rating": forms.TextInput(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, user=None, allow_official_toggle: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

        # Restringir base_food a alimentos visibles por el usuario (prevención IDOR)
        if user is not None and getattr(user, "is_authenticated", False):
            base_qs = Food.objects.filter(Q(user__isnull=True) | Q(user=user))
        else:
            base_qs = Food.objects.filter(user__isnull=True)
        if self.instance and self.instance.pk:
            base_qs = base_qs.exclude(pk=self.instance.pk)
        self.fields["base_food"].queryset = base_qs
        self.fields["base_food"].required = False

        if allow_official_toggle and user is not None and getattr(user, "is_staff", False):
            self.fields["is_official"] = forms.BooleanField(
                required=False,
                initial=True,
                label="Guardar como alimento oficial del catálogo",
                help_text="Si lo desactivas, el alimento se guardará solo en tu catálogo personal.",
                widget=forms.CheckboxInput(attrs={"class": "form-check-input", "role": "switch"}),
            )

        nutrient_fields = [
            "glycemic_index", "energy_kcal", "proteins_g", "lipids_g", "cholesterol_mg",
            "carbohydrates_g", "fiber_g", "water_g",
            "calcium_mg", "iron_mg", "iodine_ug", "magnesium_mg",
            "zinc_mg", "sodium_mg", "potassium_mg", "phosphorus_mg", "selenium_ug",
            "thiamine_mg", "riboflavin_mg", "vitamin_b6_mg", "folate_ug",
            "vitamin_b12_ug", "vitamin_c_mg", "vitamin_a_ug", "vitamin_d_ug", "vitamin_e_mg",
        ]
        for field in nutrient_fields:
            self.fields[field].widget = forms.NumberInput(attrs={"class": "form-control", "step": "0.01"})
            self.fields[field].required = False

    def clean(self):
        cleaned_data = super().clean()
        base_food = cleaned_data.get("base_food")
        name = (cleaned_data.get("name") or "").strip()

        if self.instance and self.instance.pk and base_food and base_food.pk == self.instance.pk:
            self.add_error("base_food", "Un alimento no puede tomarse a sí mismo como alimento base.")

        if base_food and name and name.lower() == base_food.name.strip().lower():
            self.add_error(
                "name",
                "El nombre de la variante debe ser distinto al del alimento base (añade el formato o preparación).",
            )

        return cleaned_data
