from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from core.models import WorkspaceMembership

User = get_user_model()


class AdministrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("admin", password="admin-test-password")
        cls.user = User.objects.create_user("ordinary")

    def test_admin_can_create_user_with_private_workspace(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("admin:accounts_user_add"), {
            "username": "created-in-admin",
            "password1": "unique-admin-created-password-729!",
            "password2": "unique-admin-created-password-729!",
            "usable_password": "true",
        })
        self.assertEqual(response.status_code, 302)
        created = User.objects.get(username="created-in-admin")
        self.assertEqual(created.memberships.get().role, WorkspaceMembership.Role.OWNER)
        self.assertNotEqual(
            created.memberships.get().workspace_id, self.admin.memberships.get().workspace_id
        )

    def test_normal_user_cannot_access_admin(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("admin:index"))
        self.assertRedirects(response, "/admin/login/?next=/admin/")

    def test_admin_membership_reassignment_is_explicit(self):
        self.client.force_login(self.admin)
        membership = self.user.memberships.get()
        target = self.admin.memberships.get().workspace
        response = self.client.post(
            reverse("admin:core_workspacemembership_change", args=[membership.pk]),
            {"workspace": target.pk, "role": WorkspaceMembership.Role.MEMBER},
        )
        self.assertEqual(response.status_code, 302)
        membership.refresh_from_db()
        self.assertEqual(membership.workspace, target)
        self.assertEqual(self.user.memberships.count(), 1)

    def test_admin_cannot_add_or_delete_memberships(self):
        self.client.force_login(self.admin)
        membership = self.user.memberships.get()
        self.assertEqual(
            self.client.get(reverse("admin:core_workspacemembership_add")).status_code, 403
        )
        self.assertEqual(self.client.post(reverse(
            "admin:core_workspacemembership_delete", args=[membership.pk]
        ), {"post": "yes"}).status_code, 403)
        self.assertTrue(WorkspaceMembership.objects.filter(pk=membership.pk).exists())
