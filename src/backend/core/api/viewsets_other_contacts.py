"""API of the user's other contacts: addresses collected from interactions."""

from django.db import transaction
from django.db.models import OuterRef, Subquery, Value
from django.db.models.functions import Coalesce

from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import mixins, response, viewsets
from rest_framework.decorators import action

from core import models
from core.api import permissions, serializers
from core.api.viewsets import Pagination, _search_filter, visible_contacts


@extend_schema_view(
    list=extend_schema(
        parameters=[
            OpenApiParameter("q", str, description="Search text (name, email)."),
        ]
    ),
)
class OtherContactViewSet(
    mixins.ListModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet
):
    """The acting user's collected rows ("Other contacts").

    An address the user interacted with in another Suite app, outside the
    address book. The list puts the most used first. A delete removes the
    row at once: it has no trash. ``promote`` moves the row into the
    address book.
    """

    permission_classes = [permissions.IsEntitledToAccess]
    serializer_class = serializers.OtherContactSerializer
    pagination_class = Pagination
    # Only tells the schema generator the model; get_queryset scopes rows.
    queryset = models.Contact.all_objects.none()

    def get_queryset(self):
        user = self.request.user
        rank = (
            models.Interaction.objects.filter(user=user, contact=OuterRef("pk"))
            .with_rank()
            .values("rank")[:1]
        )
        rows = models.Contact.all_objects.filter(
            collected=True, owner=user, organization_id=user.organization_id
        )
        if query := self.request.query_params.get("q", "").strip():
            rows = rows.filter(_search_filter("search_text", query))
        return rows.annotate(rank=Coalesce(Subquery(rank), Value(0.0))).order_by(
            "-rank", "sort_key", "pk"
        )

    @extend_schema(
        request=serializers.ContactSerializer,
        responses=serializers.ContactSerializer,
    )
    @action(detail=True, methods=["post"], url_path="promote")
    def promote(self, request, pk=None):  # pylint: disable=unused-argument
        """Move the row into the address book, with the fields of the body.

        The body is a partial contact, as for a contact update. The row
        keeps its id and its interactions.
        """
        row = self.get_object()
        serializer = serializers.ContactSerializer(
            row, data=request.data, partial=True, context=self.get_serializer_context()
        )
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            contact = serializer.save(collected=False)
        return response.Response(
            serializers.ContactSerializer(
                visible_contacts(request.user).get(pk=contact.pk),
                context=self.get_serializer_context(),
            ).data
        )
