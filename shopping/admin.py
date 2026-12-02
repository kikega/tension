from django.contrib import admin

from .models import Household, HouseholdMembership, ShoppingItem, ShoppingTrip, Supermarket


class HouseholdMembershipInline(admin.TabularInline):
    model = HouseholdMembership
    extra = 0
    raw_id_fields = ("user",)


class SupermarketInline(admin.TabularInline):
    model = Supermarket
    extra = 0


@admin.register(Household)
class HouseholdAdmin(admin.ModelAdmin):
    list_display = ("name", "invite_code", "created_by", "created_at")
    search_fields = ("name", "invite_code")
    readonly_fields = ("created_at",)
    inlines = [HouseholdMembershipInline, SupermarketInline]


@admin.register(HouseholdMembership)
class HouseholdMembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "household", "role", "joined_at")
    list_filter = ("role", "household")
    search_fields = ("user__email", "household__name")


@admin.register(Supermarket)
class SupermarketAdmin(admin.ModelAdmin):
    list_display = ("name", "household", "color", "is_active", "created_at")
    list_filter = ("is_active", "household")
    search_fields = ("name", "household__name")


@admin.register(ShoppingTrip)
class ShoppingTripAdmin(admin.ModelAdmin):
    list_display = ("household", "supermarket", "buyer", "status", "total_amount", "started_at", "completed_at")
    list_filter = ("status", "household", "supermarket")
    search_fields = ("household__name", "supermarket__name", "buyer__email", "notes")
    raw_id_fields = ("buyer",)


@admin.register(ShoppingItem)
class ShoppingItemAdmin(admin.ModelAdmin):
    list_display = ("name", "household", "trip", "category_name", "quantity_text", "is_in_cart", "is_extra", "price", "added_by")
    list_filter = ("household", "category_name", "is_in_cart", "is_extra")
    search_fields = ("name", "notes", "household__name", "added_by__email")
    raw_id_fields = ("food", "trip", "added_by", "checked_by")
