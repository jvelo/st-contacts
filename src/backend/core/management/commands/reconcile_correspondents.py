"""Management command merging the correspondents that a contact now covers.

A contact write queues this merge in a task (see
``core.services.correspondents``). The command does it again for every
user, for example after a task got lost.
"""

from django.core.exceptions import PermissionDenied
from django.core.management.base import BaseCommand

from core.models import User
from core.services import correspondents


class Command(BaseCommand):
    """Merge each correspondent whose address now resolves to a contact."""

    help = "Merge the correspondents whose address now resolves to a contact."

    def handle(self, *args, **options):
        """Run the merge for each user with correspondents."""
        merged = 0
        for user in User.objects.filter(correspondents__isnull=False).distinct():
            try:
                merged += correspondents.reconcile(user)
            except PermissionDenied:
                continue
        self.stdout.write(self.style.SUCCESS(f"Merged {merged} correspondent(s)."))
