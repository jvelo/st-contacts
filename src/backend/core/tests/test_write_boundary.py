"""The write boundary: one transaction per write, locked per organization."""

# pylint: disable=missing-function-docstring

import base64
import threading
from contextlib import contextmanager

from django.conf import settings
from django.contrib import admin
from django.db import connection, transaction
from django.db.models.signals import pre_delete
from django.test import Client
from django.urls import reverse

import pytest
import responses
from rest_framework.test import APIClient

from core import factories, locks, models
from core.authentication.backends import _move_user, resolve_organization
from core.enums import ChannelScope, Scope
from core.tests.external_api.conftest import introspection

from carddav.models import ContactChange, SyncCounter
from carddav.views import CardDAVView

CONTACTS = "/api/v1.0/contacts/"
ADD = "/external_api/v1.0/contacts/"
INTERACTIONS = "/external_api/v1.0/interactions/"
CARDS = "/carddav/addressbooks/personal/"
TOKEN = "messages-access-token"
WAIT = 10


class Worker:
    """A call run in a thread, with its own database connection.

    ``get`` returns what the call returned, or raises what it raised.
    """

    def __init__(self, call):
        self.result = None
        self.error = None
        self._thread = threading.Thread(target=self._run, args=(call,))
        self._thread.start()

    def _run(self, call):
        try:
            self.result = call()
        except BaseException as error:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            self.error = error
        finally:
            connection.close()

    def blocked(self, seconds=0.5):
        """Whether the call is still running after *seconds*."""
        self._thread.join(seconds)
        return self._thread.is_alive()

    def get(self):
        self._thread.join(WAIT)
        assert not self._thread.is_alive(), "the call did not end"
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture(name="idp")
def fixture_idp():
    """A fake identity provider that introspects the token of the last user."""
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


def _external(idp, user):
    idp.upsert(
        responses.POST,
        settings.OIDC_OP_INTROSPECTION_ENDPOINT,
        json=introspection(user, audience="messages"),
    )
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
    return client


def _web(user):
    client = APIClient()
    client.force_login(user)
    return client


def _carddav(user):
    """A CardDAV client of *user*, with a channel of their own."""
    channel = models.Channel(
        name="Phone",
        type="carddav",
        scope_level="user",
        user=user,
        organization=user.organization,
        settings={"scopes": [ChannelScope.CARDDAV_WRITE.value]},
    )
    key = channel.generate_api_key()
    channel.save()
    token = base64.b64encode(f"{user.email}:{channel.pk.hex}{key}".encode()).decode()
    return Client(HTTP_AUTHORIZATION=f"Basic {token}")


def _vcard(name, email):
    return f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:{name}\r\nEMAIL:{email}\r\nEND:VCARD\r\n"


def _put(client, name, body):
    return client.put(f"{CARDS}{name}.vcf", body, content_type="text/vcard").status_code


def _cleanup():
    models.Contact.objects.all().delete()
    models.User.objects.all().delete()
    models.Organization.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_concurrent_adds_as_contact_make_one_contact(idp):
    user = factories.UserFactory()
    client = _external(idp, user)
    barrier = threading.Barrier(4)

    def add():
        barrier.wait(WAIT)
        return client.post(ADD, {"email": "sam@example.org"}, format="json").status_code

    workers = [Worker(add) for _ in range(4)]

    assert sorted(worker.get() for worker in workers) == [200, 200, 200, 201]
    assert models.Contact.objects.count() == 1
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_reports_and_contact_writes_lose_no_report(idp):
    user = factories.UserFactory()
    bob = factories.ContactFactory(
        owner=user, emails=[{"type": "work", "value": "bob@example.org"}]
    )
    external, web = _external(idp, user), _web(user)
    barrier = threading.Barrier(8)

    def report():
        barrier.wait(WAIT)
        return external.post(
            INTERACTIONS,
            {"kind": "email_sent", "items": [{"email": "bob@example.org"}]},
            format="json",
        ).status_code

    def rename(index):
        barrier.wait(WAIT)
        return web.patch(
            f"{CONTACTS}{bob.pk}/", {"full_name": f"Bob {index}"}, format="json"
        ).status_code

    reports = [Worker(report) for _ in range(5)]
    renames = [Worker(lambda index=index: rename(index)) for index in range(3)]

    assert [worker.get() for worker in reports] == [204] * 5
    assert [worker.get() for worker in renames] == [200] * 3
    assert models.Interaction.objects.get(contact=bob).count == 5
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_a_web_write_waits_for_a_carddav_write_and_journals_after_it(monkeypatch):
    user = factories.UserFactory()
    phone, web = _carddav(user), _web(user)
    writing, release = threading.Event(), threading.Event()
    original = CardDAVView._write  # pylint: disable=protected-access

    def phone_write(view, *args, **kwargs):
        card = original(view, *args, **kwargs)
        writing.set()
        release.wait(WAIT)
        return card

    monkeypatch.setattr(CardDAVView, "_write", phone_write)

    put = Worker(lambda: _put(phone, "ada", _vcard("Ada", "ada@example.org")))
    assert writing.wait(WAIT)
    create = Worker(
        lambda: web.post(CONTACTS, {"full_name": "Bob"}, format="json").status_code
    )
    assert create.blocked()

    release.set()

    assert (put.get(), create.get()) == (201, 201)
    ada = models.Contact.objects.get(full_name="Ada")
    bob = models.Contact.objects.get(full_name="Bob")
    seq = dict(ContactChange.objects.values_list("contact_id", "seq"))
    assert seq[ada.pk] < seq[bob.pk]
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_mixed_writes_of_one_organization_all_commit(idp):
    user = factories.UserFactory()
    phone, web, external = _carddav(user), _web(user), _external(idp, user)
    barrier = threading.Barrier(9)

    def run(call):
        def wrapped():
            barrier.wait(WAIT)
            return call()

        return Worker(wrapped)

    workers = [
        *(
            run(lambda i=i: _put(phone, f"p{i}", _vcard(f"P{i}", f"p{i}@example.org")))
            for i in range(3)
        ),
        *(
            run(
                lambda i=i: (
                    web.post(
                        CONTACTS,
                        {
                            "full_name": f"W{i}",
                            "emails": [{"value": f"p{i}@example.org"}],
                        },
                        format="json",
                    ).status_code
                )
            )
            for i in range(3)
        ),
        *(
            run(
                lambda i=i: (
                    external.post(
                        ADD, {"email": f"p{i}@example.org"}, format="json"
                    ).status_code
                )
            )
            for i in range(3)
        ),
    ]

    statuses = [worker.get() for worker in workers]

    assert statuses[:6] == [201] * 6
    assert set(statuses[6:]) <= {200, 201}
    contacts = models.Contact.objects.count()
    assert ContactChange.objects.count() == contacts
    counter = SyncCounter.objects.get(organization=user.organization)
    assert counter.seq == max(ContactChange.objects.values_list("seq", flat=True))
    _cleanup()


@pytest.mark.django_db
def test_a_carddav_delete_that_cannot_journal_keeps_the_card(monkeypatch):
    user = factories.UserFactory()
    phone = _carddav(user)
    assert _put(phone, "ada", _vcard("Ada", "ada@example.org")) == 201
    ada = models.Contact.objects.get()
    changes = list(ContactChange.objects.values_list("contact_id", "seq"))

    def fail(*_args, **_kwargs):
        raise RuntimeError("journal down")

    monkeypatch.setattr("carddav.signals.record_change", fail)

    with pytest.raises(RuntimeError):
        phone.delete(f"{CARDS}ada.vcf")

    ada.refresh_from_db()
    assert ada.deleted_at is None
    assert list(ContactChange.objects.values_list("contact_id", "seq")) == changes


def _hold(organization_id, entered, release):
    with locks.organization_write(organization_id):
        entered.set()
        release.wait(WAIT)


def _enter(organization_id):
    with locks.organization_write(organization_id):
        return True


@pytest.mark.django_db(transaction=True)
def test_organizations_do_not_share_a_lock():
    first, second = factories.OrganizationFactory(), factories.OrganizationFactory()
    entered, release = threading.Event(), threading.Event()
    holder = Worker(lambda: _hold(first.pk, entered, release))
    assert entered.wait(WAIT)

    other = Worker(lambda: _enter(second.pk))
    same = Worker(lambda: _enter(first.pk))

    assert not other.blocked()
    assert other.get()
    assert same.blocked()
    release.set()
    holder.get()
    assert same.get()
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_a_long_wait_is_logged(monkeypatch):
    organization = factories.OrganizationFactory()
    entered, release = threading.Event(), threading.Event()
    holder = Worker(lambda: _hold(organization.pk, entered, release))
    assert entered.wait(WAIT)
    monkeypatch.setattr(locks, "SLOW_WAIT", 0.1)
    warnings = []
    monkeypatch.setattr(locks.logger, "warning", lambda *args: warnings.append(args))

    waiter = Worker(lambda: _enter(organization.pk))
    assert waiter.blocked(0.3)
    release.set()
    holder.get()

    assert waiter.get()
    assert [args[0] for args in warnings] == [
        "Waited %.2fs for the write locks of organizations %s."
    ]
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_a_boundary_is_the_outermost_transaction():
    organization = factories.OrganizationFactory()

    with pytest.raises(RuntimeError), transaction.atomic():
        _enter(organization.pk)
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_a_nested_boundary_reuses_the_locks_it_holds():
    first, second = factories.OrganizationFactory(), factories.OrganizationFactory()

    with locks.organization_write(first.pk):
        assert _enter(first.pk)
        with pytest.raises(RuntimeError):
            _enter(second.pk)
    _cleanup()


@pytest.mark.django_db
def test_a_user_write_after_a_move_of_the_user_is_refused():
    user = factories.UserFactory()
    target = factories.OrganizationFactory()
    models.User.objects.filter(pk=user.pk).update(organization=target)

    with pytest.raises(locks.UserChanged), locks.user_write(user):
        pass


@pytest.mark.django_db(transaction=True)
def test_a_user_write_waiting_for_a_delete_of_the_user_is_refused():
    user = factories.UserFactory()
    entered, release = threading.Event(), threading.Event()

    def delete_user():
        with locks.organization_write(user.organization_id):
            models.User.objects.filter(pk=user.pk).delete()
            entered.set()
            release.wait(WAIT)

    def write():
        with locks.user_write(user):
            return True

    deleter = Worker(delete_user)
    assert entered.wait(WAIT)
    writer = Worker(write)
    assert writer.blocked()
    release.set()
    deleter.get()

    with pytest.raises(locks.UserChanged):
        writer.get()
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_every_spelling_of_an_organization_id_takes_the_same_lock():
    organization = factories.OrganizationFactory()
    entered, release = threading.Event(), threading.Event()
    holder = Worker(lambda: _hold(organization.pk, entered, release))
    assert entered.wait(WAIT)

    spellings = [
        str(organization.pk),
        organization.pk.hex,
        str(organization.pk).upper(),
    ]
    waiters = [
        Worker(lambda spelling=spelling: _enter(spelling)) for spelling in spellings
    ]

    assert all(waiter.blocked() for waiter in waiters)
    release.set()
    holder.get()
    assert all(waiter.get() for waiter in waiters)
    _cleanup()


def test_an_id_that_is_not_a_uuid_is_refused():
    with pytest.raises(ValueError), locks.organization_write("not-an-id"):
        pass


@pytest.mark.django_db(transaction=True)
def test_a_move_inside_another_transaction_runs_once_it_commits():
    user = factories.UserFactory(email="bob@example.com")
    factories.ContactFactory(owner=user)
    old = user.organization_id

    with transaction.atomic():
        resolve_organization(user, claims={}, entitlements={})
        assert models.Contact.objects.get().organization_id == old

    moved = models.User.objects.get(pk=user.pk).organization
    assert moved.external_id == "example.com"
    assert models.Contact.objects.get().organization_id == moved.pk
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_a_channel_write_for_a_user_who_moved_since_the_check_is_refused(monkeypatch):
    """An organization channel may act for its members only.

    A user who moves between the check of the channel and the lock is no
    longer one: the write is refused, and nothing is written in the new
    organization.
    """
    user = factories.UserFactory()
    target = factories.OrganizationFactory()
    contact = factories.ContactFactory(
        owner=None,
        organization=target,
        scope=Scope.ORGANIZATION,
        emails=[{"type": "work", "value": "sam@example.org"}],
    )
    channel = factories.ChannelFactory(
        user=None,
        organization=user.organization,
        scope_level="organization",
        settings={"scopes": ["interactions:write"]},
    )
    original = locks.user_write

    @contextmanager
    def move_then_lock(acting_user):
        _move_user(models.User.objects.get(pk=acting_user.pk), target)
        with original(acting_user):
            yield

    monkeypatch.setattr(locks, "user_write", move_then_lock)

    response = APIClient().post(
        INTERACTIONS,
        {
            "kind": "email_received",
            "on_behalf_of": user.email,
            "items": [{"email": "sam@example.org"}],
        },
        format="json",
        HTTP_X_CHANNEL_ID=str(channel.pk),
        HTTP_X_API_KEY=channel.raw_api_key,
    )

    assert response.status_code == 403
    assert not models.Interaction.objects.filter(contact=contact).exists()
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_an_admin_delete_holds_the_organization_the_row_moved_to(monkeypatch):
    """The admin reads the organizations again once it holds their locks."""
    user = factories.UserFactory()
    contact = factories.ContactFactory(owner=user)
    target = factories.OrganizationFactory()
    staff = factories.UserFactory(is_staff=True, is_superuser=True)
    model_admin = admin.site._registry[models.Contact]  # pylint: disable=protected-access
    original = model_admin._organizations  # pylint: disable=protected-access
    held, reads = [], []

    def move_after_the_first_read(request, object_id):
        organizations = original(request, object_id)
        if not reads:
            _move_user(models.User.objects.get(pk=user.pk), target)
        reads.append(organizations)
        return organizations

    def observe(sender, instance, **kwargs):  # pylint: disable=unused-argument
        if instance.pk == contact.pk:
            held.append(
                (str(instance.organization_id), set(getattr(connection, locks._HELD)))  # pylint: disable=protected-access
            )

    monkeypatch.setattr(model_admin, "_organizations", move_after_the_first_read)
    pre_delete.connect(observe, sender=models.Contact, weak=False)
    try:
        response = _web(staff).post(
            reverse("admin:core_contact_delete", args=[contact.pk]), {"post": "yes"}
        )
    finally:
        pre_delete.disconnect(observe, sender=models.Contact)

    assert response.status_code == 302
    assert held == [(str(target.pk), held[0][1])]
    assert str(target.pk) in held[0][1]
    _cleanup()


def _admin_delete(staff, url, data):
    return _web(staff).post(url, data).status_code


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("bulk", [False, True])
def test_an_admin_delete_of_a_user_waits_for_the_organization(bulk):
    """A deleted user takes their contacts along: the delete waits for the lock."""
    user = factories.UserFactory()
    factories.ContactFactory(owner=user)
    staff = factories.UserFactory(is_staff=True, is_superuser=True)
    if bulk:
        url = reverse("admin:core_user_changelist")
        data = {
            "action": "delete_selected",
            "_selected_action": [user.pk],
            "post": "yes",
        }
    else:
        url = reverse("admin:core_user_delete", args=[user.pk])
        data = {"post": "yes"}
    entered, release = threading.Event(), threading.Event()
    holder = Worker(lambda: _hold(user.organization_id, entered, release))
    assert entered.wait(WAIT)

    delete = Worker(lambda: _admin_delete(staff, url, data))

    assert delete.blocked()
    assert models.Contact.objects.filter(owner=user).exists()
    release.set()
    holder.get()
    assert delete.get() == 302
    assert not models.Contact.objects.exists()
    _cleanup()


@pytest.mark.django_db(transaction=True)
def test_an_admin_delete_of_an_organization_waits_for_its_lock():
    """A deleted organization takes its contacts along."""
    organization = factories.OrganizationFactory()
    factories.ContactFactory(
        owner=None, organization=organization, scope=Scope.ORGANIZATION
    )
    staff = factories.UserFactory(is_staff=True, is_superuser=True)
    url = reverse("admin:core_organization_delete", args=[organization.pk])
    entered, release = threading.Event(), threading.Event()
    holder = Worker(lambda: _hold(organization.pk, entered, release))
    assert entered.wait(WAIT)

    delete = Worker(lambda: _admin_delete(staff, url, {"post": "yes"}))

    assert delete.blocked()
    assert models.Contact.objects.exists()
    release.set()
    holder.get()
    assert delete.get() == 302
    assert not models.Contact.objects.exists()
    _cleanup()
