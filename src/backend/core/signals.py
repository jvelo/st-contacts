"""
Declare and configure the signals for the contacts core application
"""

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from core.models import NAME_PARTS, Contact
from core.services import correspondents
from core.tasks import reconcile_correspondents_later

# Fields feeding Contact.compute_search_fields.
_SEARCH_SOURCE_FIELDS = frozenset(
    {
        "full_name",
        *NAME_PARTS,
        "nickname",
        "company",
        "department",
        "emails",
        "phones",
    }
)


@receiver(post_save, sender=Contact, dispatch_uid="core_refresh_overlay_search")
def refresh_overlay_search_fields(sender, instance, created, raw=False, **kwargs):  # pylint: disable=unused-argument
    """Recompute the search fields of the overlays of a saved contact.

    An overlay's ``search_text`` and ``sort_key`` include fields read from
    its parent, so they go stale when the parent changes. Written with
    ``QuerySet.update``, which fires no signal. Bulk updates of parents
    (``QuerySet.update``) are not covered.
    """
    if raw or created or instance.overlay_of_id is not None:
        return
    update_fields = kwargs.get("update_fields")
    if update_fields is not None and not _SEARCH_SOURCE_FIELDS & set(update_fields):
        return
    for overlay in instance.overlays.all():
        overlay.overlay_of = instance
        search_text, sort_key = overlay.compute_search_fields()
        if (search_text, sort_key) != (overlay.search_text, overlay.sort_key):
            Contact.objects.filter(pk=overlay.pk).update(
                search_text=search_text, sort_key=sort_key
            )


@receiver(post_save, sender=Contact, dispatch_uid="core_reconcile_on_save")
def reconcile_on_save(sender, instance, raw=False, **kwargs):  # pylint: disable=unused-argument
    """Queue the merge of the correspondents the saved contact now covers.

    Only when the save can change the card a user sees under an address.
    """
    if raw or instance.deleted_at is not None:
        return
    update_fields = kwargs.get("update_fields")
    if update_fields is not None and not correspondents.RESOLUTION_FIELDS & set(
        update_fields
    ):
        return
    reconcile_correspondents_later(contact_id=instance.pk)


@receiver(post_delete, sender=Contact, dispatch_uid="core_reconcile_on_delete")
def reconcile_on_overlay_delete(sender, instance, **kwargs):  # pylint: disable=unused-argument
    """Queue a merge when a user's overlay goes: they see its parent again."""
    if instance.overlay_of_id is None or instance.owner_id is None:
        return
    reconcile_correspondents_later(
        contact_id=instance.overlay_of_id, user_id=instance.owner_id
    )
