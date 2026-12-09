"""Admin classes and registrations for the contacts core app."""

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import admin as auth_admin
from django.core.exceptions import ValidationError
from django.http import HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path

from core import locks, models
from core.enums import ChannelScopeLevel, ChannelType


class DeleteBoundaryAdmin(admin.ModelAdmin):
    """Runs the admin's deletes in the write boundary (``core.locks``).

    A delete of a user or an organization also deletes their contacts,
    groups and labels: it holds the lock of their organization.
    """

    # The lookup from the row to its organization id.
    organization_lookup = "organization_id"

    def _organizations_of(self, queryset):
        return locks.organization_keys(
            queryset.values_list(self.organization_lookup, flat=True)
        )

    def _organizations(self, request, object_id):
        ids = set()
        if object_id:
            try:
                ids |= self._organizations_of(self.model.objects.filter(pk=object_id))
            except ValidationError:
                pass
        return locks.organization_keys(ids | self._posted_organizations(request))

    def _posted_organizations(self, request):  # pylint: disable=unused-argument
        """The organization the form moves the row to."""
        return set()

    @staticmethod
    def _in_boundary(organizations, write):
        """Call *write* in the boundary of the organizations *organizations* gives.

        The organizations are read again under the locks. When a row moved
        while the write waited, the boundary starts again with the new
        organizations too.
        """
        held = organizations()
        while True:
            with locks.organization_write(*held):
                current = organizations()
                if current <= held:
                    return write()
            held |= current

    def delete_view(self, request, object_id, extra_context=None):
        """Delete a row in the write boundary."""
        delete = super().delete_view
        if request.method != "POST":
            return delete(request, object_id, extra_context)
        return self._in_boundary(
            lambda: self._organizations(request, object_id),
            lambda: delete(request, object_id, extra_context),
        )

    def delete_queryset(self, request, queryset):
        """Delete the selected rows in the write boundary."""
        delete = super().delete_queryset
        self._in_boundary(
            lambda: self._organizations_of(queryset),
            lambda: delete(request, queryset),
        )


class WriteBoundaryAdmin(DeleteBoundaryAdmin):
    """Also runs the admin's adds and changes in the write boundary.

    The boundary holds the organization of the row, and the one the form
    moves it to.
    """

    def _posted_organizations(self, request):
        """The organization the form moves the row to."""
        try:
            return locks.organization_keys([request.POST.get("organization")])
        except ValueError:
            # Not an organization id: the form refuses it.
            return set()

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        """Add or change a row in the write boundary."""
        change = super().changeform_view
        if request.method != "POST":
            return change(request, object_id, form_url, extra_context)
        return self._in_boundary(
            lambda: self._organizations(request, object_id),
            lambda: change(request, object_id, form_url, extra_context),
        )


@admin.register(models.Organization)
class OrganizationAdmin(DeleteBoundaryAdmin):
    """Admin class for the Organization model.

    Its delete holds the lock of the organization: its contacts go with it.
    """

    organization_lookup = "pk"

    list_display = ("name", "external_id", "created_at")
    search_fields = ("name", "external_id")


@admin.register(models.User)
class UserAdmin(DeleteBoundaryAdmin, auth_admin.UserAdmin):
    """Admin class for the User model.

    Its delete holds the lock of the user's organization: their contacts,
    groups and labels go with them. The add view of ``auth_admin.UserAdmin``
    opens its own transaction, and an add or a change writes no contact:
    they stay out of the boundary.
    """

    fieldsets = (
        (
            None,
            {
                "fields": (
                    "id",
                    "sub",
                    "admin_email",
                    "email",
                    "full_name",
                    "language",
                    "organization",
                    "password",
                )
            },
        ),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                ),
            },
        ),
        (
            "Important dates",
            {"fields": ("created_at", "updated_at")},
        ),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("admin_email", "password1", "password2"),
            },
        ),
    )
    list_display = (
        "id",
        "sub",
        "admin_email",
        "email",
        "full_name",
        "organization",
        "is_active",
        "is_staff",
        "is_superuser",
        "created_at",
        "updated_at",
    )
    list_filter = ("is_staff", "is_superuser", "is_active")
    list_select_related = ("organization",)
    ordering = (
        "is_active",
        "-is_superuser",
        "-is_staff",
        "-updated_at",
        "full_name",
    )
    # The organization is read-only: each login sets it again from the claims
    # of the identity provider.
    readonly_fields = (
        "id",
        "sub",
        "email",
        "full_name",
        "organization",
        "created_at",
        "updated_at",
    )
    search_fields = ("id", "sub", "admin_email", "email", "full_name")


@admin.register(models.ContactLabel)
class ContactLabelAdmin(WriteBoundaryAdmin):
    """Admin class for the ContactLabel model."""

    list_display = ("name", "color", "owner")
    list_select_related = ("owner",)
    search_fields = ("name",)
    raw_id_fields = ("owner",)
    organization_lookup = "owner__organization_id"

    def _posted_organizations(self, request):
        """The organization of the owner the form gives the label to."""
        try:
            return set(
                models.User.objects.filter(pk=request.POST.get("owner")).values_list(
                    "organization_id", flat=True
                )
            )
        except ValidationError:
            return set()


@admin.register(models.Contact)
class ContactAdmin(WriteBoundaryAdmin):
    """Admin class for the Contact model."""

    list_display = (
        "display_name",
        "owner",
        "organization",
        "company",
        "source",
        "deleted_at",
        "created_at",
    )
    list_select_related = ("owner", "organization", "overlay_of")
    search_fields = ("full_name", "given_name", "family_name", "search_text")
    raw_id_fields = ("owner", "organization", "overlay_of", "labels", "favorited_by")
    readonly_fields = ("search_text", "sort_key", "created_at", "updated_at")


class ContactGroupMembershipInline(admin.TabularInline):
    """Inline admin for group members."""

    model = models.ContactGroupMembership
    extra = 0
    raw_id_fields = ("contact",)


@admin.register(models.ContactGroup)
class ContactGroupAdmin(WriteBoundaryAdmin):
    """Admin class for the ContactGroup model."""

    list_display = ("name", "owner", "organization", "created_at")
    list_select_related = ("owner", "organization")
    search_fields = ("name",)
    raw_id_fields = ("owner", "organization", "favorited_by")
    inlines = (ContactGroupMembershipInline,)


@admin.register(models.Channel)
class ChannelAdmin(admin.ModelAdmin):
    """Admin class for the Channel model.

    Global and organization-scoped channels are created here: pick the
    type, scope level and scopes, save, then use "Rotate key" on the
    change page to mint the key (shown once).
    """

    list_display = (
        "name",
        "type",
        "scope_level",
        "user",
        "organization",
        "is_active",
        "last_used_at",
        "created_at",
    )
    list_filter = ("type", "scope_level", "is_active")
    list_select_related = ("user", "organization")
    search_fields = ("name", "user__email")
    raw_id_fields = ("user", "organization")
    readonly_fields = ("last_used_at", "created_at", "updated_at")
    exclude = ("encrypted_settings",)
    change_form_template = "admin/core/channel/change_form.html"

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """Offer the known values for the free-form type and scope level."""
        choices = {
            "type": ChannelType,
            "scope_level": ChannelScopeLevel,
        }.get(db_field.name)
        if choices is not None:
            kwargs["widget"] = forms.Select(
                choices=[(c.value, c.value) for c in choices]
            )
            return db_field.formfield(**kwargs)
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    def get_urls(self):
        return [
            path(
                "<path:object_id>/rotate-token/",
                self.admin_site.admin_view(self.rotate_token_view),
                name="core_channel_rotate_token",
            ),
            *super().get_urls(),
        ]

    def rotate_token_view(self, request, object_id):
        """Replace the channel's keys with a new one and show it once.

        The key is rendered in this response only, never stored in the
        session or the messages framework.
        """
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        channel = self.get_object(request, object_id)
        if channel is None:
            messages.error(request, "Channel not found.")
            return redirect("admin:core_channel_changelist")
        if not self.has_change_permission(request, channel):
            messages.error(request, "You cannot change this channel.")
            return redirect("admin:core_channel_changelist")
        try:
            api_key = channel.rotate_api_key()
        except ValidationError as exc:
            messages.error(request, f"Fix the channel before rotating: {exc}")
            return redirect("admin:core_channel_change", channel.pk)

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,  # noqa: SLF001  # pylint: disable=protected-access
            "original": channel,
            "title": "New channel key",
            "api_key": api_key,
            "carddav_password": channel.carddav_password(api_key),
        }
        return TemplateResponse(
            request, "admin/core/channel/rotated_token.html", context
        )
