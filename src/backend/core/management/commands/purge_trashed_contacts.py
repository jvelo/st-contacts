"""Management command purging the contacts corbeille.

Permanently deletes contacts that have been in the trash for more than
``TRASHBIN_CUTOFF_DAYS`` days. Schedule it daily (cron).

Each organization is purged in its own write boundary (``core.locks``):
the purge of one organization commits or rolls back as a whole, and does
not hold the locks of the other organizations.
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from core import locks
from core.models import Contact


class Command(BaseCommand):
    """Hard-delete contacts trashed longer than the retention policy."""

    help = "Permanently delete contacts trashed for more than TRASHBIN_CUTOFF_DAYS."

    def handle(self, *args, **options):
        """Run the purge."""
        cutoff = timezone.now() - timedelta(days=int(settings.TRASHBIN_CUTOFF_DAYS))
        trashed = Contact.objects.filter(deleted_at__lt=cutoff)
        organizations = sorted(
            set(trashed.values_list("organization_id", flat=True)), key=str
        )
        deleted = 0
        for organization_id in organizations:
            with locks.organization_write(organization_id):
                count, _ = trashed.filter(organization_id=organization_id).delete()
            deleted += count
        self.stdout.write(self.style.SUCCESS(f"Purged {deleted} contact(s)."))
