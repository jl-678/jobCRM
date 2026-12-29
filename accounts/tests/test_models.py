import uuid
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase

from core.models import Workspace, WorkspaceMembership

User = get_user_model()


class UserProvisioningTests(TestCase):
    def test_create_user_initializes_private_owner_workspace(self):
        user = User.objects.create_user("alex", password="long-test-password")
        membership = user.memberships.get()
        self.assertIsInstance(user.pk, uuid.UUID)
        self.assertIsInstance(membership.pk, uuid.UUID)
        self.assertIsInstance(membership.workspace.pk, uuid.UUID)
        self.assertEqual(membership.role, WorkspaceMembership.Role.OWNER)
        self.assertEqual(membership.workspace.name, "alex's workspace")
        self.assertIsNotNone(membership.workspace.created_at.utcoffset())
        self.assertTrue(user.check_password("long-test-password"))
        self.assertNotEqual(user.password, "long-test-password")

    def test_direct_save_initializes_workspace(self):
        user = User(username="direct")
        user.set_unusable_password()
        user.save()
        self.assertEqual(user.memberships.get().role, WorkspaceMembership.Role.OWNER)

    def test_users_receive_distinct_workspaces(self):
        first = User.objects.create_user("first")
        second = User.objects.create_user("second")
        self.assertNotEqual(
            first.memberships.get().workspace_id, second.memberships.get().workspace_id
        )

    def test_update_does_not_create_another_workspace(self):
        user = User.objects.create_user("original")
        workspace_id = user.memberships.get().workspace_id
        user.username = "renamed"
        user.save(update_fields=["username"])
        self.assertEqual(Workspace.objects.count(), 1)
        self.assertEqual(user.memberships.get().workspace_id, workspace_id)

    def test_createsuperuser_command_initializes_workspace(self):
        call_command(
            "createsuperuser", username="admin", email="admin@example.com",
            interactive=False, stdout=StringIO(),
        )
        user = User.objects.get(username="admin")
        self.assertTrue(user.is_superuser)
        self.assertEqual(user.memberships.get().role, WorkspaceMembership.Role.OWNER)

    def test_failed_provisioning_rolls_back_user_and_workspace(self):
        with patch(
            "core.models.WorkspaceMembership.save", side_effect=IntegrityError("failure")
        ):
            with self.assertRaises(IntegrityError):
                User.objects.create_user("failed")
        self.assertFalse(User.objects.filter(username="failed").exists())
        self.assertEqual(Workspace.objects.count(), 0)
        self.assertEqual(WorkspaceMembership.objects.count(), 0)

    def test_duplicate_username_does_not_leave_extra_workspace(self):
        User.objects.create_user("duplicate")
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user("duplicate")
        self.assertEqual(Workspace.objects.count(), 1)
