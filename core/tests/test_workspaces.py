from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from core.models import Workspace, WorkspaceMembership
from core.permissions import get_workspace_membership

User = get_user_model()


class WorkspaceModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("workspace-owner")
        cls.membership = cls.user.memberships.get()
        cls.workspace = cls.membership.workspace

    def test_workspace_requires_a_name(self):
        with self.assertRaises(ValidationError):
            Workspace(name="").full_clean()

    def test_duplicate_membership_is_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            WorkspaceMembership.objects.create(user=self.user, workspace=self.workspace)

    def test_second_workspace_membership_is_rejected(self):
        other = Workspace.objects.create(name="Other")
        with self.assertRaises(IntegrityError), transaction.atomic():
            WorkspaceMembership.objects.create(user=self.user, workspace=other)

    def test_invalid_role_fails_model_and_database_validation(self):
        self.membership.role = "administrator"
        with self.assertRaises(ValidationError):
            self.membership.full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.membership.save()

    def test_workspace_with_membership_is_protected(self):
        with self.assertRaises(ProtectedError):
            self.workspace.delete()
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_user_deletion_removes_membership_and_preserves_workspace(self):
        self.user.delete()
        self.assertFalse(WorkspaceMembership.objects.filter(pk=self.membership.pk).exists())
        self.assertTrue(Workspace.objects.filter(pk=self.workspace.pk).exists())

    def test_administrator_can_explicitly_reassign_membership(self):
        other = Workspace.objects.create(name="Assigned workspace")
        self.membership.workspace = other
        self.membership.role = WorkspaceMembership.Role.MEMBER
        self.membership.full_clean()
        self.membership.save()
        resolved = get_workspace_membership(self.user)
        self.assertEqual(resolved.workspace, other)
        self.assertEqual(resolved.role, WorkspaceMembership.Role.MEMBER)

    def test_anonymous_user_cannot_resolve_workspace(self):
        with self.assertRaises(PermissionDenied):
            get_workspace_membership(AnonymousUser())

    def test_missing_membership_fails_closed(self):
        self.membership.delete()
        with self.assertRaises(PermissionDenied):
            get_workspace_membership(self.user)
