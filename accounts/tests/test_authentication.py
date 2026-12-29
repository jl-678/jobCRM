from django.contrib.auth import SESSION_KEY, get_user_model
from django.test import Client, TestCase
from django.urls import reverse

User = get_user_model()
PASSWORD = "test-password-for-login-772!"


class AuthenticationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("alex", password=PASSWORD)
        cls.inactive = User.objects.create_user(
            "inactive", password=PASSWORD, is_active=False
        )

    def test_login_form_has_csrf_and_accessible_fields(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, 'autocomplete="username"')
        self.assertContains(response, 'autocomplete="current-password"')

    def test_login_redirects_to_today_and_logout_ends_session(self):
        response = self.client.post(
            reverse("accounts:login"), {"username": "alex", "password": PASSWORD}
        )
        self.assertRedirects(response, reverse("dashboard:today"))
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))
        response = self.client.post(reverse("accounts:logout"))
        self.assertRedirects(response, reverse("accounts:login"))
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertRedirects(self.client.get("/"), "/login/?next=/")

    def test_login_returns_to_requested_local_page(self):
        response = self.client.post(
            reverse("accounts:login"),
            {"username": "alex", "password": PASSWORD, "next": "/contacts/"},
        )
        self.assertRedirects(response, "/contacts/")

    def test_login_rejects_external_redirect(self):
        response = self.client.post(
            reverse("accounts:login"),
            {"username": "alex", "password": PASSWORD, "next": "https://evil.example/"},
        )
        self.assertRedirects(response, "/")

    def test_invalid_password_and_inactive_user_cannot_log_in(self):
        for username, password in [("alex", "wrong"), ("inactive", PASSWORD)]:
            with self.subTest(username=username):
                response = self.client.post(
                    reverse("accounts:login"), {"username": username, "password": password}
                )
                self.assertContains(response, "could not be verified")
                self.assertNotIn(SESSION_KEY, self.client.session)

    def test_logout_rejects_get_without_ending_session(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("accounts:logout")).status_code, 405)
        self.assertIn(SESSION_KEY, self.client.session)

    def test_login_and_logout_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        data = {"username": "alex", "password": PASSWORD}
        self.assertEqual(client.post(reverse("accounts:login"), data).status_code, 403)
        client.get(reverse("accounts:login"))
        data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        self.assertRedirects(client.post(reverse("accounts:login"), data), "/")
        self.assertEqual(client.post(reverse("accounts:logout")).status_code, 403)
        # Logging in rotates the CSRF token.
        response = client.post(
            reverse("accounts:logout"),
            {"csrfmiddlewaretoken": client.cookies["csrftoken"].value},
        )
        self.assertRedirects(response, reverse("accounts:login"))

    def test_registration_is_unavailable(self):
        for url in ["/register/", "/signup/"]:
            self.assertEqual(self.client.get(url).status_code, 404)
