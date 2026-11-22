from django.shortcuts import render, redirect, get_object_or_404
from django.views.generic import TemplateView, CreateView, ListView, UpdateView, DeleteView, View
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse_lazy
from django.db import transaction
from django.core.serializers.json import DjangoJSONEncoder
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from datetime import timedelta
from decimal import Decimal
import json
import csv

from .models import (
    MeasurementSession,
    WeightMeasurement,
    Supplement,
    SupplementLog,
    PhysicalActivity,
    PhysicalActivityLog,
    FoodLog,
    DailyActivityLog,
)
from nutrition.models import NutritionalReference
from .forms import (
    MeasurementSessionForm,
    ReadingFormSet,
    WeightMeasurementForm,
    SupplementForm,
    SupplementLogForm,
    PhysicalActivityForm,
    PhysicalActivityLogForm,
    FoodLogForm,
    DailyActivityLogForm,
)
from .services.helpers import get_bmr_for_user


class DashboardView(LoginRequiredMixin, TemplateView):
    template_name = "tracking/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # --- Blood Pressure & Pulse Data ---
        sessions = MeasurementSession.objects.filter(user=self.request.user).order_by("-date", "-created_at")
        context["recent_sessions"] = sessions[:10]

        last_30_sessions = sessions[:30]
        chart_sessions = list(reversed(last_30_sessions))
        dates = [s.date.strftime("%d/%m") for s in chart_sessions]
        bp_data = [[s.avg_diastolic, s.avg_systolic] for s in chart_sessions]
        pulse_data = [s.avg_pulse for s in chart_sessions]

        context["chart_labels"] = json.dumps(dates)
        context["bp_data"] = json.dumps(bp_data)
        context["pulse_data"] = json.dumps(pulse_data)

        # --- Weight Data ---
        weights = WeightMeasurement.objects.filter(user=self.request.user).order_by("-date", "-created_at")
        last_30_weights = list(reversed(weights[:30]))
        weight_dates = [w.date.strftime("%d/%m") for w in last_30_weights]
        weight_values = [float(w.weight) for w in last_30_weights]

        context["weight_labels"] = json.dumps(weight_dates)
        context["weight_data"] = json.dumps(weight_values)

        last_activity = PhysicalActivityLog.objects.filter(user=self.request.user).order_by("-date", "-id").first()
        context["last_session"] = sessions.first()
        context["last_weight"] = weights.first()
        context["last_activity"] = last_activity

        # --- Today's Caloric Balance & Activity (Apple Watch + Karate) ---
        today = timezone.now().date()
        daily_log = DailyActivityLog.objects.filter(user=self.request.user, date=today).first()
        
        # Último peso para calcular el BMR si falta
        last_w = weights.first()
        weight_val = float(last_w.weight) if last_w else 70.0
        
        # Calcular BMR/TMB
        bmr = self.request.user.calculate_bmr(weight_val)
        
        # Ejercicios extras de hoy (Karate, etc. no monitorizados por el reloj)
        exercises_today = PhysicalActivityLog.objects.filter(
            user=self.request.user,
            date=today,
            not_tracked_by_watch=True
        )
        extra_cal = sum(log.estimated_calories or 0 for log in exercises_today)
        
        if not daily_log:
            total_burned_today = bmr + extra_cal
            active_cal = 0
            steps_today = 0
            dist_today = 0.0
        else:
            total_burned_today = daily_log.get_total_calories_burned()
            active_cal = daily_log.active_calories
            bmr = daily_log.resting_calories
            steps_today = daily_log.steps
            dist_today = float(daily_log.distance_km)

        # Si hoy no hay datos de actividad, mostrar el último día con datos reales
        steps_log_date = today if daily_log else None
        if steps_today == 0 and dist_today == 0.0:
            last_log = DailyActivityLog.objects.filter(
                user=self.request.user
            ).exclude(steps=0, distance_km=0.0).order_by("-date").first()
            if last_log:
                steps_today = last_log.steps
                dist_today = float(last_log.distance_km)
                active_cal = last_log.active_calories
                steps_log_date = last_log.date

        # Ingesta de hoy
        food_logs_today = FoodLog.objects.filter(
            user=self.request.user, date=today
        ).prefetch_related("items__food", "items__recipe__ingredients__food")
        total_intake_today = sum(log.get_total_calories() for log in food_logs_today)
        
        context["today_intake"] = total_intake_today
        context["today_burned"] = total_burned_today
        context["today_balance"] = total_intake_today - total_burned_today
        context["today_steps"] = steps_today
        context["today_distance"] = dist_today
        context["today_active_calories"] = active_cal
        context["today_resting_calories"] = bmr
        context["today_extra_calories"] = extra_cal
        context["has_daily_log_today"] = (daily_log is not None)
        context["steps_log_date"] = steps_log_date

        # --- Food Data (Last 10 Days) ---
        food_qs = FoodLog.objects.filter(user=self.request.user).prefetch_related(
            "items__food", "items__recipe__ingredients__food"
        )
        food_dates = food_qs.values_list("date", flat=True).distinct().order_by("-date")[:10]
        recent_food_days = []
        if food_dates:
            food_by_date = {}
            for log in food_qs.filter(date__in=list(food_dates)):
                food_by_date.setdefault(log.date, []).append(log)
            for d in food_dates:
                d_foods = food_by_date.get(d, [])
                totals = {"calories": 0.0, "proteins": 0.0, "lipids": 0.0, "carbs": 0.0}
                for log in d_foods:
                    macros = log.get_nutritional_totals()
                    for k in totals:
                        totals[k] += macros[k]
                recent_food_days.append({"date": d, "totals": totals})
        context["recent_food_days"] = recent_food_days

        return context


class AddMeasurementView(LoginRequiredMixin, CreateView):
    model = MeasurementSession
    form_class = MeasurementSessionForm
    template_name = "tracking/add_measurement.html"
    success_url = reverse_lazy("dashboard")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.request.POST:
            context["readings"] = ReadingFormSet(self.request.POST)
        else:
            context["readings"] = ReadingFormSet()
        return context

    def form_valid(self, form):
        context = self.get_context_data()
        readings = context["readings"]
        with transaction.atomic():
            form.instance.user = self.request.user
            self.object = form.save()
            if readings.is_valid():
                readings.instance = self.object
                readings.save()
                for i, reading in enumerate(self.object.readings.all(), start=1):
                    reading.order = i
                    reading.save(update_fields=["order"])
            else:
                return self.form_invalid(form)
        return super().form_valid(form)


class MeasurementSessionUpdateView(LoginRequiredMixin, UpdateView):
    model = MeasurementSession
    form_class = MeasurementSessionForm
    template_name = "tracking/edit_measurement.html"
    success_url = reverse_lazy("history")

    def get_queryset(self):
        return MeasurementSession.objects.filter(user=self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.request.POST:
            context["readings"] = ReadingFormSet(self.request.POST, instance=self.object)
        else:
            context["readings"] = ReadingFormSet(instance=self.object)
        return context

    def form_valid(self, form):
        context = self.get_context_data()
        readings = context["readings"]
        with transaction.atomic():
            form.instance.user = self.request.user
            self.object = form.save()
            if readings.is_valid():
                readings.save()
                for i, reading in enumerate(self.object.readings.all(), start=1):
                    reading.order = i
                    reading.save(update_fields=["order"])
            else:
                return self.form_invalid(form)
        return super().form_valid(form)


class HistoryListView(LoginRequiredMixin, ListView):
    model = MeasurementSession
    template_name = "tracking/history.html"
    context_object_name = "sessions"
    paginate_by = 20

    def get_queryset(self):
        qs = MeasurementSession.objects.filter(user=self.request.user).prefetch_related("readings")
        session_type = self.request.GET.get("type")
        if session_type:
            qs = qs.filter(session_type=session_type)
        return qs.order_by("-date", "-created_at")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Añadir errores estadísticos a cada lectura de cada sesión
        # Añadir errores estadísticos a cada lectura y calcular medias por sesión
        for session in context["sessions"]:
            if session.avg_systolic and session.avg_diastolic and session.avg_pulse:
                total_err_abs_sys = total_err_abs_dia = total_err_abs_pul = 0
                total_err_rel_sys = total_err_rel_dia = total_err_rel_pul = 0
                readings_count = 0
                
                for reading in session.readings.all():
                    readings_count += 1
                    # Error absoluto: |valor - media|
                    reading.err_abs_sys = abs(reading.systolic - session.avg_systolic)
                    reading.err_abs_dia = abs(reading.diastolic - session.avg_diastolic)
                    reading.err_abs_pul = abs(reading.pulse - session.avg_pulse)
                    # Error relativo: (|valor - media| / media) * 100
                    reading.err_rel_sys = (reading.err_abs_sys / session.avg_systolic * 100) if session.avg_systolic else 0
                    reading.err_rel_dia = (reading.err_abs_dia / session.avg_diastolic * 100) if session.avg_diastolic else 0
                    reading.err_rel_pul = (reading.err_abs_pul / session.avg_pulse * 100) if session.avg_pulse else 0
                    
                    # Acumular para medias de sesión
                    total_err_abs_sys += reading.err_abs_sys
                    total_err_abs_dia += reading.err_abs_dia
                    total_err_abs_pul += reading.err_abs_pul
                    
                    total_err_rel_sys += reading.err_rel_sys
                    total_err_rel_dia += reading.err_rel_dia
                    total_err_rel_pul += reading.err_rel_pul

                if readings_count > 0:
                    session.avg_err_abs_sys = total_err_abs_sys / readings_count
                    session.avg_err_abs_dia = total_err_abs_dia / readings_count
                    session.avg_err_abs_pul = total_err_abs_pul / readings_count
                    
                    session.avg_err_rel_sys = total_err_rel_sys / readings_count
                    session.avg_err_rel_dia = total_err_rel_dia / readings_count
                    session.avg_err_rel_pul = total_err_rel_pul / readings_count
                    
        return context


class MeasurementHistoryPrintView(HistoryListView):
    """Vista para exportar el historial completo a un formato imprimible."""
    template_name = "tracking/history_print.html"
    paginate_by = None


class WeightMeasurementCreateView(LoginRequiredMixin, CreateView):
    model = WeightMeasurement
    form_class = WeightMeasurementForm
    template_name = "tracking/add_weight.html"
    success_url = reverse_lazy("weight_history")

    def form_valid(self, form):
        form.instance.user = self.request.user
        return super().form_valid(form)


class WeightMeasurementListView(LoginRequiredMixin, ListView):
    model = WeightMeasurement
    template_name = "tracking/weight_list.html"
    context_object_name = "weight_measurements"
    paginate_by = 20

    def get_queryset(self):
        return (
            WeightMeasurement.objects.filter(user=self.request.user)
            .select_related("user")
            .order_by("-date", "-created_at")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        measurements = list(context["weight_measurements"])

        # Obtener también el registro inmediatamente anterior al último de la página actual
        next_older_measurement = None
        page_obj = context.get("page_obj")
        if page_obj and page_obj.has_next():
            next_idx = page_obj.end_index()  # 1-based index of last item on current page -> 0-based index of next item
            next_older_qs = self.get_queryset()[next_idx : next_idx + 1]
            next_older_measurement = next_older_qs[0] if next_older_qs else None

        for i, measurement in enumerate(measurements):
            measurement.peso_perdido = Decimal("0.0")
            measurement.porcentaje = Decimal("0.0")
            prev_measurement = measurements[i + 1] if i + 1 < len(measurements) else next_older_measurement
            if prev_measurement:
                perdido = prev_measurement.weight - measurement.weight
                measurement.peso_perdido = perdido
                if prev_measurement.weight > 0:
                    measurement.porcentaje = (perdido / prev_measurement.weight) * 100

        all_measurements = WeightMeasurement.objects.filter(user=self.request.user).order_by("date", "created_at")
        first_measurement = all_measurements.first()
        last_measurement = all_measurements.last()

        total_weight_diff = 0
        total_weight_diff_pct = 0

        if first_measurement and last_measurement and first_measurement != last_measurement:
            perdido = first_measurement.weight - last_measurement.weight
            total_weight_diff = perdido
            if first_measurement.weight > 0:
                total_weight_diff_pct = (perdido / first_measurement.weight) * 100

        context["total_weight_diff"] = total_weight_diff
        context["total_weight_diff_pct"] = total_weight_diff_pct
        context["last_weight"] = last_measurement.weight if last_measurement else None

        return context


class WeightMeasurementUpdateView(LoginRequiredMixin, UpdateView):
    model = WeightMeasurement
    form_class = WeightMeasurementForm
    template_name = "tracking/add_weight.html"
    success_url = reverse_lazy("weight_history")

    def get_queryset(self):
        return WeightMeasurement.objects.filter(user=self.request.user)


class WeightMeasurementDeleteView(LoginRequiredMixin, DeleteView):
    model = WeightMeasurement
    success_url = reverse_lazy("weight_history")

    def get_queryset(self):
        return WeightMeasurement.objects.filter(user=self.request.user)


# ── Suplementos ──────────────────────────────────────────────────────────────

class SupplementListView(LoginRequiredMixin, ListView):
    model = Supplement
    template_name = "tracking/supplements.html"
    context_object_name = "supplements"

    def get_queryset(self):
        return Supplement.objects.filter(user=self.request.user)


class SupplementCreateView(LoginRequiredMixin, CreateView):
    model = Supplement
    form_class = SupplementForm
    template_name = "tracking/supplement_form.html"
    success_url = reverse_lazy("supplement_list")

    def form_valid(self, form):
        form.instance.user = self.request.user
        return super().form_valid(form)


class SupplementUpdateView(LoginRequiredMixin, UpdateView):
    model = Supplement
    form_class = SupplementForm
    template_name = "tracking/supplement_form.html"
    success_url = reverse_lazy("supplement_list")

    def get_queryset(self):
        return Supplement.objects.filter(user=self.request.user)


class SupplementDeleteView(LoginRequiredMixin, DeleteView):
    model = Supplement
    success_url = reverse_lazy("supplement_list")

    def get_queryset(self):
        return Supplement.objects.filter(user=self.request.user)


class SupplementLogCreateView(LoginRequiredMixin, CreateView):
    model = SupplementLog
    form_class = SupplementLogForm
    template_name = "tracking/supplement_log_form.html"
    success_url = reverse_lazy("supplement_log_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        form.instance.user = self.request.user
        return super().form_valid(form)


class SupplementLogUpdateView(LoginRequiredMixin, UpdateView):
    model = SupplementLog
    form_class = SupplementLogForm
    template_name = "tracking/supplement_log_form.html"
    success_url = reverse_lazy("supplement_log_list")

    def get_queryset(self):
        return SupplementLog.objects.filter(user=self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs


class SupplementLogDeleteView(LoginRequiredMixin, DeleteView):
    model = SupplementLog
    success_url = reverse_lazy("supplement_log_list")

    def get_queryset(self):
        return SupplementLog.objects.filter(user=self.request.user)


class SupplementLogListView(LoginRequiredMixin, ListView):
    model = SupplementLog
    template_name = "tracking/supplement_log_list.html"
    context_object_name = "daily_supplement_data"
    paginate_by = 20

    def get_queryset(self):
        return (
            SupplementLog.objects.filter(user=self.request.user)
            .values_list("date", flat=True)
            .distinct()
            .order_by("-date")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        paginated_dates = list(context.get("daily_supplement_data", []))

        time_order = {"morning": 1, "noon": 2, "evening": 3, "night": 4}
        logs_qs = (
            SupplementLog.objects.filter(
                user=self.request.user,
                date__in=paginated_dates,
            )
            .select_related("supplement")
            .order_by("id")
        )

        logs_by_date = {}
        for log in logs_qs:
            logs_by_date.setdefault(log.date, []).append(log)

        grouped_data = []
        for d in paginated_dates:
            day_logs = sorted(
                logs_by_date.get(d, []),
                key=lambda x: (time_order.get(x.time_of_day, 99), x.id),
            )
            notes_list = [
                f"{log.supplement.name}: {log.notes}" if len(day_logs) > 1 else log.notes
                for log in day_logs
                if log.notes
            ]
            grouped_data.append({
                "date": d,
                "logs": day_logs,
                "total_count": len(day_logs),
                "notes_list": notes_list,
                "notes_summary": " · ".join(notes_list),
            })

        context["daily_supplement_data"] = grouped_data
        context["logs"] = grouped_data
        return context


# ── Actividades Físicas ───────────────────────────────────────────────────────

class PhysicalActivityListView(LoginRequiredMixin, ListView):
    model = PhysicalActivity
    template_name = "tracking/activities.html"
    context_object_name = "activities"

    def get_queryset(self):
        return PhysicalActivity.objects.filter(user=self.request.user)


class PhysicalActivityCreateView(LoginRequiredMixin, CreateView):
    model = PhysicalActivity
    form_class = PhysicalActivityForm
    template_name = "tracking/activity_form.html"
    success_url = reverse_lazy("activity_list")

    def form_valid(self, form):
        form.instance.user = self.request.user
        return super().form_valid(form)


class PhysicalActivityUpdateView(LoginRequiredMixin, UpdateView):
    model = PhysicalActivity
    form_class = PhysicalActivityForm
    template_name = "tracking/activity_form.html"
    success_url = reverse_lazy("activity_list")

    def get_queryset(self):
        return PhysicalActivity.objects.filter(user=self.request.user)


class PhysicalActivityDeleteView(LoginRequiredMixin, DeleteView):
    model = PhysicalActivity
    success_url = reverse_lazy("activity_list")

    def get_queryset(self):
        return PhysicalActivity.objects.filter(user=self.request.user)


class PhysicalActivityLogListView(LoginRequiredMixin, ListView):
    model = PhysicalActivityLog
    template_name = "tracking/activity_log_list.html"
    context_object_name = "daily_activity_logs"
    paginate_by = 20

    def get_queryset(self):
        return (
            PhysicalActivityLog.objects.filter(user=self.request.user)
            .values_list("date", flat=True)
            .distinct()
            .order_by("-date")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        paginated_dates = list(context.get("daily_activity_logs", []))

        logs_qs = (
            PhysicalActivityLog.objects.filter(
                user=self.request.user,
                date__in=paginated_dates,
            )
            .select_related("activity")
            .order_by("id")
        )

        logs_by_date = {}
        for log in logs_qs:
            logs_by_date.setdefault(log.date, []).append(log)

        grouped_data = []
        for d in paginated_dates:
            day_logs = logs_by_date.get(d, [])
            total_duration = sum(log.duration_minutes for log in day_logs)
            total_calories = sum(log.estimated_calories or 0 for log in day_logs)
            notes_list = [
                f"{log.activity.name}: {log.notes}" if len(day_logs) > 1 else log.notes
                for log in day_logs
                if log.notes
            ]
            grouped_data.append({
                "date": d,
                "logs": day_logs,
                "session_count": len(day_logs),
                "total_duration": total_duration,
                "total_calories": total_calories,
                "notes_list": notes_list,
                "notes_summary": " · ".join(notes_list),
            })

        context["daily_activity_logs"] = grouped_data
        context["activity_logs"] = grouped_data
        return context


class PhysicalActivityLogCreateView(LoginRequiredMixin, CreateView):
    model = PhysicalActivityLog
    form_class = PhysicalActivityLogForm
    template_name = "tracking/activity_log_form.html"
    success_url = reverse_lazy("activity_log_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        form.instance.user = self.request.user
        return super().form_valid(form)


class PhysicalActivityLogUpdateView(LoginRequiredMixin, UpdateView):
    model = PhysicalActivityLog
    form_class = PhysicalActivityLogForm
    template_name = "tracking/activity_log_form.html"
    success_url = reverse_lazy("activity_log_list")

    def get_queryset(self):
        return PhysicalActivityLog.objects.filter(user=self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        form.instance.estimated_calories = form.instance.calculate_estimated_calories()
        return super().form_valid(form)


class PhysicalActivityLogDeleteView(LoginRequiredMixin, DeleteView):
    model = PhysicalActivityLog
    success_url = reverse_lazy("activity_log_list")

    def get_queryset(self):
        return PhysicalActivityLog.objects.filter(user=self.request.user)


# ── Alimentación ──────────────────────────────────────────────────────────────

class FoodLogListView(LoginRequiredMixin, ListView):
    model = FoodLog
    template_name = "tracking/food_log_list.html"
    context_object_name = "food_logs"
    paginate_by = 30

    def get_queryset(self):
        return (
            FoodLog.objects.filter(user=self.request.user)
            .prefetch_related("items__food", "items__recipe__ingredients__food")
            .order_by("-date", "-id")
        )


class FoodLogDeleteView(LoginRequiredMixin, DeleteView):
    model = FoodLog
    success_url = reverse_lazy("food_daily_history")

    def get_queryset(self):
        return FoodLog.objects.filter(user=self.request.user)


class FoodLogCreateView(LoginRequiredMixin, CreateView):
    model = FoodLog
    form_class = FoodLogForm
    template_name = "tracking/food_log_form.html"
    success_url = reverse_lazy("food_daily_history")

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        from .forms import FoodLogItemFormSet
        from nutrition.models import Food, FoodCategory
        from recipes.models import Recipe
        from django.db.models import Q
        if self.request.POST:
            data['items'] = FoodLogItemFormSet(self.request.POST, form_kwargs={'user': self.request.user})
        else:
            initial_items = []
            prefilled_recipe = None
            raw_recipe_id = (self.request.GET.get("recipe") or "").strip()
            if raw_recipe_id.isdigit():
                prefilled_recipe = Recipe.objects.visible_for(self.request.user).filter(pk=int(raw_recipe_id)).first()
                if prefilled_recipe is not None:
                    raw_servings = (self.request.GET.get("servings") or "").strip()
                    try:
                        servings_val = max(0.25, float(raw_servings)) if raw_servings else 1.0
                    except ValueError:
                        servings_val = 1.0
                    initial_items.append({"recipe": prefilled_recipe.pk, "servings": servings_val})
            data['prefilled_recipe'] = prefilled_recipe
            data['items'] = FoodLogItemFormSet(initial=initial_items, form_kwargs={'user': self.request.user})
        data['categories'] = FoodCategory.objects.all()
        data['available_recipes'] = Recipe.objects.visible_for(self.request.user).order_by("name")
        foods_qs = Food.objects.filter(
            Q(user__isnull=True) | Q(user=self.request.user)
        ).select_related("category").order_by("name")
        data['available_foods'] = [
            {
                "id": f.id,
                "name": f.name,
                "category": f.category.name if f.category else "",
                "energy_kcal": float(f.energy_kcal or 0),
                "proteins_g": float(f.proteins_g or 0),
                "lipids_g": float(f.lipids_g or 0),
                "carbohydrates_g": float(f.carbohydrates_g or 0),
                "fiber_g": float(f.fiber_g or 0),
                "glycemic_index": float(f.glycemic_index) if f.glycemic_index is not None else None,
                "is_custom": (f.user_id is not None),
            }
            for f in foods_qs
        ]
        return data

    def form_valid(self, form):
        context = self.get_context_data()
        items = context['items']
        with transaction.atomic():
            form.instance.user = self.request.user
            self.object = form.save()
            if items.is_valid():
                items.instance = self.object
                items.save()
            else:
                return self.form_invalid(form)
        return super().form_valid(form)

class FoodLogUpdateView(LoginRequiredMixin, UpdateView):
    model = FoodLog
    form_class = FoodLogForm
    template_name = "tracking/food_log_form.html"
    success_url = reverse_lazy("food_daily_history")

    def get_queryset(self):
        return FoodLog.objects.filter(user=self.request.user)

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        from .forms import FoodLogItemFormSet
        from nutrition.models import Food, FoodCategory
        from recipes.models import Recipe
        from django.db.models import Q
        if self.request.POST:
            data['items'] = FoodLogItemFormSet(self.request.POST, instance=self.object, form_kwargs={'user': self.request.user})
        else:
            data['items'] = FoodLogItemFormSet(instance=self.object, form_kwargs={'user': self.request.user})
        data['categories'] = FoodCategory.objects.all()
        data['available_recipes'] = Recipe.objects.visible_for(self.request.user).order_by("name")
        foods_qs = Food.objects.filter(
            Q(user__isnull=True) | Q(user=self.request.user)
        ).select_related("category").order_by("name")
        data['available_foods'] = [
            {
                "id": f.id,
                "name": f.name,
                "category": f.category.name if f.category else "",
                "energy_kcal": float(f.energy_kcal or 0),
                "proteins_g": float(f.proteins_g or 0),
                "lipids_g": float(f.lipids_g or 0),
                "carbohydrates_g": float(f.carbohydrates_g or 0),
                "fiber_g": float(f.fiber_g or 0),
                "glycemic_index": float(f.glycemic_index) if f.glycemic_index is not None else None,
                "is_custom": (f.user_id is not None),
            }
            for f in foods_qs
        ]
        return data

    def form_valid(self, form):
        context = self.get_context_data()
        items = context['items']
        with transaction.atomic():
            self.object = form.save()
            if items.is_valid():
                items.instance = self.object
                items.save()
            else:
                return self.form_invalid(form)
        return super().form_valid(form)


class DailyFoodLogHistoryView(LoginRequiredMixin, ListView):
    template_name = "tracking/food_daily_history.html"
    context_object_name = "daily_food_data"
    paginate_by = 20

    def get_queryset(self):
        # Primero obtenemos las fechas distintas
        dates = FoodLog.objects.filter(user=self.request.user).values_list('date', flat=True).distinct().order_by('-date')
        return dates

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        paginated_dates = context.get('daily_food_data', [])
        
        # Recuperar todos los registros para las fechas paginadas
        food_logs = FoodLog.objects.filter(
            user=self.request.user, 
            date__in=paginated_dates
        ).prefetch_related('items__food', 'items__recipe')
        
        grouped_data = []
        for d in paginated_dates:
            logs_for_date = [log for log in food_logs if log.date == d]
            daily_totals = {
                "calories": 0.0,
                "proteins": 0.0,
                "lipids": 0.0,
                "carbs": 0.0,
            }
            for log in logs_for_date:
                macros = log.get_nutritional_totals()
                for key in daily_totals:
                    daily_totals[key] += macros[key]
            
            grouped_data.append({
                "date": d,
                "totals": daily_totals,
                "log_count": len(logs_for_date)
            })
            
        context['daily_food_data'] = grouped_data
        return context


class DailyFoodLogDetailView(LoginRequiredMixin, TemplateView):
    template_name = "tracking/partials/daily_food_modal.html"
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        date_str = self.kwargs.get('date')
        logs = FoodLog.objects.filter(
            user=self.request.user,
            date=date_str
        ).prefetch_related('items__food', 'items__recipe').order_by('id')
        
        context['food_logs'] = logs
        context['date_str'] = date_str
        return context


# ── Análisis y Dashboard Cruzado ──────────────────────────────────────────────

class AnalysisView(LoginRequiredMixin, TemplateView):
    template_name = "tracking/analysis.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        thirty_days_ago = timezone.now().date() - timedelta(days=30)

        sessions = list(MeasurementSession.objects.filter(user=user, date__gte=thirty_days_ago).order_by("date"))
        weights = list(WeightMeasurement.objects.filter(user=user, date__gte=thirty_days_ago).order_by("date"))
        activities = list(PhysicalActivityLog.objects.filter(user=user, date__gte=thirty_days_ago).order_by("date").select_related("activity"))
        daily_activities = list(DailyActivityLog.objects.filter(user=user, date__gte=thirty_days_ago).order_by("date"))

        # Prefetch all food data in 2 queries total
        foods = list(
            FoodLog.objects.filter(user=user, date__gte=thirty_days_ago)
            .prefetch_related("items__food", "items__recipe__ingredients__food")
            .order_by("date")
        )
        # Precompute nutrition for all recipes used in this period (with caching)
        from recipes.models import Recipe
        recipe_ids = set()
        for f in foods:
            for item in f.items.all():
                if item.recipe_id:
                    recipe_ids.add(item.recipe_id)
        recipe_nutrition_cache = {}
        recipe_weight_cache = {}
        if recipe_ids:
            for recipe in Recipe.objects.filter(id__in=recipe_ids).prefetch_related("ingredients__food"):
                recipe_nutrition_cache[recipe.id] = recipe.calculate_nutrition()
                recipe_weight_cache[recipe.id] = recipe.calculate_total_weight()

        # Group food logs by date for O(1) lookups
        foods_by_date = {}
        for f in foods:
            foods_by_date.setdefault(f.date, []).append(f)

        dates_set = set()
        for obj in sessions + weights + activities + daily_activities + foods:
            dates_set.add(obj.date)

        sorted_dates = sorted(dates_set)

        MICRO_FIELDS = [
            "cholesterol_mg", "fiber_g", "calcium_mg", "iron_mg", "iodine_ug",
            "magnesium_mg", "zinc_mg", "sodium_mg", "potassium_mg", "phosphorus_mg",
            "selenium_ug", "thiamine_mg", "riboflavin_mg", "vitamin_b6_mg",
            "folate_ug", "vitamin_b12_ug", "vitamin_c_mg", "vitamin_a_ug",
            "vitamin_d_ug", "vitamin_e_mg",
        ]

        daily_data = []
        for d in sorted_dates:
            d_sessions = [s for s in sessions if s.date == d]
            d_weights = [w for w in weights if w.date == d]
            d_acts = [a for a in activities if a.date == d]
            d_foods = foods_by_date.get(d, [])
            d_daily_acts = [da for da in daily_activities if da.date == d]

            daily_nutrition = {field: 0.0 for field in [
                "energy_kcal", "proteins_g", "lipids_g", "cholesterol_mg", "carbohydrates_g",
                "fiber_g", "calcium_mg", "iron_mg", "iodine_ug", "magnesium_mg", "zinc_mg",
                "sodium_mg", "potassium_mg", "phosphorus_mg", "selenium_ug", "thiamine_mg",
                "riboflavin_mg", "vitamin_b6_mg", "folate_ug", "vitamin_b12_ug", "vitamin_c_mg",
                "vitamin_a_ug", "vitamin_d_ug", "vitamin_e_mg"
            ]}

            for food_log in d_foods:
                fl_calories = 0.0
                for item in food_log.items.all():
                    if item.food and item.quantity_g is not None:
                        factor = float(item.quantity_g) / 100.0
                        if item.food.energy_kcal is not None:
                            fl_calories += float(item.food.energy_kcal) * factor
                        if item.food.proteins_g is not None:
                            daily_nutrition["proteins_g"] += float(item.food.proteins_g) * factor
                        if item.food.lipids_g is not None:
                            daily_nutrition["lipids_g"] += float(item.food.lipids_g) * factor
                        if item.food.carbohydrates_g is not None:
                            daily_nutrition["carbohydrates_g"] += float(item.food.carbohydrates_g) * factor
                        for field in MICRO_FIELDS:
                            val = getattr(item.food, field, None)
                            if val is not None:
                                daily_nutrition[field] += float(val) * factor
                    elif item.recipe:
                        rec_nut = recipe_nutrition_cache.get(item.recipe_id)
                        rec_weight = recipe_weight_cache.get(item.recipe_id, 0)
                        if rec_nut:
                            factor = 0
                            if item.quantity_g and rec_weight > 0:
                                factor = float(item.quantity_g) / rec_weight
                            elif item.servings:
                                servings_val = float(item.servings)
                                recipe_servings = float(item.recipe.servings or 1)
                                if servings_val > 0 and recipe_servings > 0:
                                    factor = servings_val / recipe_servings
                            if factor:
                                fl_calories += float(rec_nut.get("energy_kcal", 0) or 0) * factor
                                daily_nutrition["proteins_g"] += float(rec_nut.get("proteins_g", 0) or 0) * factor
                                daily_nutrition["lipids_g"] += float(rec_nut.get("lipids_g", 0) or 0) * factor
                                daily_nutrition["carbohydrates_g"] += float(rec_nut.get("carbohydrates_g", 0) or 0) * factor
                                for field in MICRO_FIELDS:
                                    daily_nutrition[field] += float(rec_nut.get(field, 0) or 0) * factor

                if food_log.eaten_out:
                    fl_calories = fl_calories * 1.30 + 500.0 if fl_calories > 0 else 800.0
                daily_nutrition["energy_kcal"] += fl_calories

            if d_daily_acts:
                da = d_daily_acts[0]
                resting_c = da.resting_calories
                active_c = da.active_calories
                steps_c = da.steps
                dist_c = float(da.distance_km)
                extra_exercise_c = da.extra_exercise_calories
                total_burned = da.get_total_calories_burned()
            else:
                w_val = 70.0
                w_meas = [w for w in weights if w.date <= d]
                if w_meas:
                    w_val = float(w_meas[-1].weight)
                elif weights:
                    w_val = float(weights[0].weight)

                resting_c = user.calculate_bmr(w_val)
                active_c = 0
                steps_c = 0
                dist_c = 0.0
                extra_exercise_c = sum(log.estimated_calories or 0 for log in d_acts if log.not_tracked_by_watch)
                total_burned = resting_c + active_c + extra_exercise_c

            total_intake = daily_nutrition["energy_kcal"]
            caloric_balance = total_intake - total_burned

            daily_data.append({
                "date": d,
                "sessions": d_sessions,
                "weight": d_weights[-1] if d_weights else None,
                "activities": d_acts,
                "foods": d_foods,
                "daily_nutrition": daily_nutrition,
                "steps": steps_c,
                "balance": caloric_balance,
                "intake": total_intake,
                "expenditure": total_burned,
                "avg_sys": sum(s.avg_systolic for s in d_sessions if s.avg_systolic) / len(d_sessions) if d_sessions and any(s.avg_systolic for s in d_sessions) else None,
                "avg_dia": sum(s.avg_diastolic for s in d_sessions if s.avg_diastolic) / len(d_sessions) if d_sessions and any(s.avg_diastolic for s in d_sessions) else None,
            })

        context["daily_data"] = daily_data
        context["chart_labels"] = json.dumps([d["date"].strftime("%d/%m") for d in daily_data])
        
        # Extract arrays for chartjs
        sys_data = [d["avg_sys"] for d in daily_data]
        dia_data = [d["avg_dia"] for d in daily_data]
        weight_data = [float(d["weight"].weight) if d["weight"] else None for d in daily_data]
        
        steps_data = [d["steps"] for d in daily_data]
        balance_data = [d["balance"] for d in daily_data]
        intake_data = [d["intake"] for d in daily_data]
        expenditure_data = [d["expenditure"] for d in daily_data]

        context["sys_data"] = json.dumps(sys_data)
        context["dia_data"] = json.dumps(dia_data)
        context["weight_data"] = json.dumps(weight_data)
        context["steps_data"] = json.dumps(steps_data)
        context["balance_data"] = json.dumps(balance_data)
        context["intake_data"] = json.dumps(intake_data)
        context["expenditure_data"] = json.dumps(expenditure_data)
        
        # Meal Planner base calibrado (rápido, sin combinatoria de 120 días)
        from tracking.services.meal_planner import AdaptiveMealPlanner
        planner = AdaptiveMealPlanner(user, build_preferences=False)

        # Generar referencias nutricionales serializadas
        nut_refs = NutritionalReference.objects.all()
        ref_dict = {}
        for r in nut_refs:
            ref_dict[r.gender] = {
                field: float(getattr(r, field) or 0)
                for field in [
                    "energy_kcal", "proteins_g", "lipids_g", "cholesterol_mg", "carbohydrates_g",
                    "fiber_g", "calcium_mg", "iron_mg", "iodine_ug", "magnesium_mg", "zinc_mg",
                    "sodium_mg", "potassium_mg", "phosphorus_mg", "selenium_ug", "thiamine_mg",
                    "riboflavin_mg", "vitamin_b6_mg", "folate_ug", "vitamin_b12_ug", "vitamin_c_mg",
                    "vitamin_a_ug", "vitamin_d_ug", "vitamin_e_mg"
                ]
            }
        daily_kcal = planner.daily_kcal
        if daily_kcal:
            if not ref_dict:
                ref_dict["male"] = {}
                ref_dict["female"] = {}
            for gender in ref_dict:
                ref_dict[gender]["energy_kcal"] = float(daily_kcal)
        context["nutritional_references"] = json.dumps(ref_dict)

        # kcal diaria recomendada por la IA para cada día concreto del periodo (aritmética rápida)
        for dd in daily_data:
            dd["recommended_kcal"] = planner.target_kcal_for(dd["date"])

        return context


class AnalysisMealPlanPartialView(LoginRequiredMixin, TemplateView):
    template_name = "tracking/partials/analysis_meal_plan.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        from tracking.services.meal_planner import AdaptiveMealPlanner
        planner = AdaptiveMealPlanner(user, build_preferences=True)
        weekly_plan = planner.get_weekly_plan()
        weekly_summary = planner.get_weekly_summary(weekly_plan)
        context["meal_plan"] = weekly_plan
        context["meal_ml_insights"] = planner.get_ml_insights()
        context["meal_planner_debug"] = weekly_summary
        context["weekly_summary"] = weekly_summary
        context["meal_learning"] = planner.slot_stats
        return context


class AnalysisInsightsView(LoginRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        from tracking.services.ai_analysis import generate_insights
        ai_data = generate_insights(request.user)
        return JsonResponse({
            "insights": ai_data.get("insights", []),
            "timeline_labels": ai_data.get("timeline_labels", []),
            "weight_data": ai_data.get("weight_data", []),
            "sport_data": ai_data.get("sport_data", []),
        })


# ── Actividad Diaria (Apple Watch) ───────────────────────────────────────────

class DailyActivityLogListView(LoginRequiredMixin, ListView):
    model = DailyActivityLog
    template_name = "tracking/daily_activity_list.html"
    context_object_name = "daily_activities"
    paginate_by = 30

    def get_queryset(self):
        return DailyActivityLog.objects.filter(user=self.request.user).order_by("-date")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        logs = list(context.get("daily_activities", []))
        if logs:
            dates = [log.date for log in logs]
            extra_exercises = PhysicalActivityLog.objects.filter(
                user=self.request.user,
                date__in=dates,
                not_tracked_by_watch=True,
            )
            extra_by_date = {}
            for ex in extra_exercises:
                extra_by_date[ex.date] = extra_by_date.get(ex.date, 0) + (ex.estimated_calories or 0)

            food_logs = FoodLog.objects.filter(
                user=self.request.user,
                date__in=dates,
            ).prefetch_related("items__food", "items__recipe__ingredients__food")
            intake_by_date = {}
            for fl in food_logs:
                intake_by_date[fl.date] = intake_by_date.get(fl.date, 0.0) + fl.get_total_calories()

            for log in logs:
                log._extra_exercise_calories = extra_by_date.get(log.date, 0)
                log._total_intake = intake_by_date.get(log.date, 0.0)
        return context


class DailyActivityLogCreateView(LoginRequiredMixin, CreateView):
    model = DailyActivityLog
    form_class = DailyActivityLogForm
    template_name = "tracking/daily_activity_form.html"
    success_url = reverse_lazy("daily_activity_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        form.instance.user = self.request.user
        if not form.instance.resting_calories or form.instance.resting_calories == 0:
            bmr, _ = get_bmr_for_user(self.request.user, date=form.instance.date)
            form.instance.resting_calories = bmr
        return super().form_valid(form)


class DailyActivityLogUpdateView(LoginRequiredMixin, UpdateView):
    model = DailyActivityLog
    form_class = DailyActivityLogForm
    template_name = "tracking/daily_activity_form.html"
    success_url = reverse_lazy("daily_activity_list")

    def get_queryset(self):
        return DailyActivityLog.objects.filter(user=self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        if not form.instance.resting_calories or form.instance.resting_calories == 0:
            bmr, _ = get_bmr_for_user(self.request.user, date=form.instance.date)
            form.instance.resting_calories = bmr
        return super().form_valid(form)


class ExportDataCSVView(LoginRequiredMixin, View):
    def get(self, request):
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = "attachment; filename=tension_export.csv"
        writer = csv.writer(response)
        writer.writerow(["Fecha", "Tipo", "Sistólica", "Diastólica", "Pulsaciones",
                         "Peso(kg)", "MasaMagra(kg)", "MasaGrasa(kg)",
                         "CaloríasIngeridas", "CaloríasActivas", "Pasos"])

        sessions = MeasurementSession.objects.filter(user=request.user).order_by("-date")
        weights = {w.date: w for w in WeightMeasurement.objects.filter(user=request.user).order_by("date", "created_at")}
        daily_logs = {d.date: d for d in DailyActivityLog.objects.filter(user=request.user).order_by("-date")}
        food_logs = FoodLog.objects.filter(user=request.user).prefetch_related(
            "items__food", "items__recipe__ingredients__food"
        )
        intake_by_date = {}
        for fl in food_logs:
            intake_by_date[fl.date] = intake_by_date.get(fl.date, 0.0) + fl.get_total_calories()

        for s in sessions:
            w = weights.get(s.date)
            d = daily_logs.get(s.date)
            intake = intake_by_date.get(s.date)
            writer.writerow([
                s.date, s.get_session_type_display(),
                round(s.avg_systolic, 1) if s.avg_systolic is not None else "",
                round(s.avg_diastolic, 1) if s.avg_diastolic is not None else "",
                round(s.avg_pulse, 1) if s.avg_pulse is not None else "",
                float(w.weight) if w else "",
                float(w.lean_mass_kg) if w and w.lean_mass_kg else "",
                float(w.fat_mass_kg) if w and w.fat_mass_kg else "",
                round(intake, 0) if intake is not None else "",
                d.active_calories if d else "",
                d.steps if d else "",
            ])

        return response

