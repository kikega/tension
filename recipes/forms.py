from django import forms
from django.db.models import Q
from django.forms import inlineformset_factory

from nutrition.models import Food, HouseholdMeasure

from .models import (
    Recipe,
    RecipeCategory,
    RecipeIngredient,
    RecipeMedia,
    RecipeStep,
    RecipeTag,
    Utensil,
)


class RecipeIngredientForm(forms.ModelForm):
    class Meta:
        model = RecipeIngredient
        fields = ("food", "quantity_g", "household_measure", "household_quantity", "notes", "order")
        widgets = {
            "food": forms.Select(attrs={"class": "form-select form-select-sm ing-food-select"}),
            "quantity_g": forms.NumberInput(
                attrs={"class": "form-control form-control-sm ing-grams-input", "placeholder": "g", "step": "0.1", "min": "0"}
            ),
            "household_measure": forms.Select(attrs={"class": "form-select form-select-sm ing-measure-select"}),
            "household_quantity": forms.NumberInput(
                attrs={"class": "form-control form-control-sm ing-hh-qty-input", "placeholder": "uds.", "step": "0.25", "min": "0"}
            ),
            "notes": forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "ej. picado, sin piel"}),
            "order": forms.HiddenInput(attrs={"class": "ing-order-input"}),
        }

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)
        self.fields["quantity_g"].required = False
        self.fields["order"].required = False
        if user:
            food_qs = Food.objects.filter(Q(user__isnull=True) | Q(user=user)).order_by("name")
        else:
            food_qs = Food.objects.order_by("name")
        self.fields["food"].queryset = food_qs
        self.fields["household_measure"].queryset = HouseholdMeasure.objects.filter(food__in=food_qs).select_related("food")
        self.fields["household_measure"].required = False

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("DELETE"):
            return cleaned
        food = cleaned.get("food")
        qty = cleaned.get("quantity_g")
        hh_measure = cleaned.get("household_measure")
        hh_qty = cleaned.get("household_quantity")

        if food and (qty is None or qty <= 0):
            if hh_measure and hh_qty and hh_qty > 0:
                cleaned["quantity_g"] = round(hh_qty * hh_measure.grams, 2)
            else:
                self.add_error("quantity_g", "Indica los gramos o una medida casera válida.")
        if cleaned.get("order") is None:
            cleaned["order"] = 0
        return cleaned


RecipeIngredientFormSet = inlineformset_factory(
    Recipe,
    RecipeIngredient,
    form=RecipeIngredientForm,
    extra=1,
    can_delete=True,
)


class RecipeStepForm(forms.ModelForm):
    class Meta:
        model = RecipeStep
        fields = ("order", "instruction", "tip", "timer_seconds", "image", "image_alt")
        widgets = {
            "order": forms.HiddenInput(attrs={"class": "step-order-input"}),
            "instruction": forms.Textarea(
                attrs={"class": "form-control form-control-sm", "rows": 2, "placeholder": "Describe este paso…"}
            ),
            "tip": forms.TextInput(
                attrs={"class": "form-control form-control-sm", "placeholder": "Consejo opcional (ej. fuego medio)"}
            ),
            "timer_seconds": forms.NumberInput(
                attrs={"class": "form-control form-control-sm", "placeholder": "Segundos (ej. 600)", "min": "0", "step": "30"}
            ),
            "image": forms.ClearableFileInput(
                attrs={"class": "form-control form-control-sm", "accept": "image/jpeg,image/png,image/webp"}
            ),
            "image_alt": forms.TextInput(
                attrs={"class": "form-control form-control-sm", "placeholder": "Texto alternativo de la foto"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["order"].required = False

    def clean_order(self):
        return self.cleaned_data.get("order") or 1


RecipeStepFormSet = inlineformset_factory(
    Recipe,
    RecipeStep,
    form=RecipeStepForm,
    extra=1,
    can_delete=True,
)


class RecipeMediaForm(forms.ModelForm):
    class Meta:
        model = RecipeMedia
        fields = ("image", "is_cover", "alt_text", "caption", "credits", "order")
        widgets = {
            "image": forms.ClearableFileInput(
                attrs={"class": "form-control form-control-sm", "accept": "image/jpeg,image/png,image/webp"}
            ),
            "is_cover": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "alt_text": forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Descripción de la foto"}),
            "caption": forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Pie de foto opcional"}),
            "credits": forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Autor / créditos"}),
            "order": forms.NumberInput(attrs={"class": "form-control form-control-sm", "min": 0}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["order"].required = False

    def clean_order(self):
        return self.cleaned_data.get("order") or 0


RecipeMediaFormSet = inlineformset_factory(
    Recipe,
    RecipeMedia,
    form=RecipeMediaForm,
    extra=1,
    can_delete=True,
)


class RecipeForm(forms.ModelForm):
    categories = forms.ModelMultipleChoiceField(
        queryset=RecipeCategory.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Categorías",
    )
    tags = forms.ModelMultipleChoiceField(
        queryset=RecipeTag.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Etiquetas",
    )
    utensils = forms.ModelMultipleChoiceField(
        queryset=Utensil.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Utensilios",
    )

    class Meta:
        model = Recipe
        fields = [
            "name",
            "status",
            "servings",
            "description",
            "prep_time_min",
            "cook_time_min",
            "rest_time_min",
            "difficulty",
            "cost_level",
            "seasonality",
            "cooked_weight_g",
            "video_url",
            "categories",
            "tags",
            "utensils",
            "instructions",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "required": True, "placeholder": "ej. Salmón al horno con verduras"}),
            "status": forms.Select(attrs={"class": "form-select"}),
            "servings": forms.NumberInput(attrs={"class": "form-control", "min": 1, "max": 50, "required": True}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 2, "placeholder": "Resumen breve de la receta…"}),
            "prep_time_min": forms.NumberInput(attrs={"class": "form-control", "min": 0, "placeholder": "min"}),
            "cook_time_min": forms.NumberInput(attrs={"class": "form-control", "min": 0, "placeholder": "min"}),
            "rest_time_min": forms.NumberInput(attrs={"class": "form-control", "min": 0, "placeholder": "min"}),
            "difficulty": forms.Select(attrs={"class": "form-select"}),
            "cost_level": forms.Select(attrs={"class": "form-select"}),
            "seasonality": forms.Select(attrs={"class": "form-select"}),
            "cooked_weight_g": forms.NumberInput(attrs={"class": "form-control", "step": "0.1", "min": "0", "placeholder": "Opcional (g)"}),
            "video_url": forms.URLInput(attrs={"class": "form-control", "placeholder": "https://www.youtube.com/watch?v=..."}),
            "instructions": forms.Textarea(attrs={"class": "form-control", "rows": 4, "placeholder": "Notas generales o preparación en texto libre…"}),
        }
