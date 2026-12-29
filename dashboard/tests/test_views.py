from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from core.models import Workspace, WorkspaceMembership

User = get_user_model()
SCREENS = [
    "dashboard:today", "contacts:list", "companies:list", "jobs:list",
    "activities:list", "tasks:list", "accounts:detail",
]


class FoundationViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.first = User.objects.create_user("first")
        cls.second = User.objects.create_user("second")
        cls.admin = User.objects.create_superuser("admin", password="admin-test-password")
        cls.first_workspace = cls.first.memberships.get().workspace
        cls.second_workspace = cls.second.memberships.get().workspace

    def test_all_application_screens_require_login(self):
        for screen in SCREENS:
            with self.subTest(screen=screen):
                url = reverse(screen)
                self.assertRedirects(self.client.get(url), f"/login/?next={url}")

    def test_all_screens_only_use_authenticated_users_workspace(self):
        for user, own, other in [
            (self.first, self.first_workspace, self.second_workspace),
            (self.second, self.second_workspace, self.first_workspace),
        ]:
            self.client.force_login(user)
            for screen in SCREENS:
                with self.subTest(user=user.username, screen=screen):
                    response = self.client.get(
                        reverse(screen), {"workspace": other.pk, "workspace_id": other.pk}
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.context["workspace"], own)
                    self.assertContains(response, escape(own.name))
                    self.assertNotContains(response, escape(other.name))

    def test_missing_membership_blocks_all_screens_including_superuser(self):
        for user in [self.first, self.admin]:
            user.memberships.all().delete()
            self.client.force_login(user)
            for screen in SCREENS:
                with self.subTest(user=user.username, screen=screen):
                    self.assertEqual(self.client.get(reverse(screen)).status_code, 403)

    def test_navigation_links_and_post_logout_are_present(self):
        self.client.force_login(self.first)
        response = self.client.get("/")
        for screen in SCREENS:
            self.assertContains(response, f'href="{reverse(screen)}"')
        self.assertContains(response, 'method="post" action="/logout/"')
        self.assertContains(response, 'vendor/bootstrap/bootstrap.min.css')
        self.assertNotContains(response, 'href="/admin/"')
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/"), 'href="/admin/"')

    def test_workspace_names_are_escaped(self):
        self.first_workspace.name = '<script>alert("unsafe")</script>'
        self.first_workspace.save()
        self.client.force_login(self.first)
        response = self.client.get("/")
        self.assertNotContains(response, '<script>alert(')
        self.assertContains(response, "&lt;script&gt;")

    def test_rendering_foundation_does_not_mutate_workspace_data(self):
        self.client.force_login(self.first)
        before = (
            list(Workspace.objects.values()), list(WorkspaceMembership.objects.values())
        )
        for screen in SCREENS:
            self.client.get(reverse(screen))
        self.assertEqual(
            before,
            (list(Workspace.objects.values()), list(WorkspaceMembership.objects.values())),
        )
