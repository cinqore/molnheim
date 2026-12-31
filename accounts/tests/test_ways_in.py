"""Signing in and the API need a role each (accounts.gate). The other tests' users have no groups: there it is off."""
from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import Group, User
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.gate import NO_API, NO_PAGES, PASSWORD, barred
from accounts.models import ApiToken, Role, SignInMethod, UserAttributes

API = "/api/v1/computes/"


@override_settings(ACCESS_NEEDS_ROLE=True)
class WaysInTests(TestCase):
    def setUp(self):
        self.people, self.scripts = Group.objects.create(name="people"), Group.objects.create(name="scripts")
        self.people.roles.set([Role.objects.get(name="Panel sign-in")])
        self.scripts.roles.set([Role.objects.get(name="API access")])
        self.boss = User.objects.create_superuser("boss", password="pw")

    def user(self, name, *groups):
        user = User.objects.create_user(name, password="pw")
        user.groups.set(groups)
        return user

    def sign_in(self, name):
        self.client.logout()
        answer = self.client.post(reverse("accounts:login"), {"username": name, "password": "pw"})
        return answer, "_auth_user_id" in self.client.session

    def token(self, user):
        return {"HTTP_AUTHORIZATION": f"Token {ApiToken.objects.create(user, name='t')[1]}"}

    def test_each_way_needs_its_role(self):
        both = self.user("both", self.people, self.scripts)
        for user, pages, api in ((self.user("ann", self.people), True, False), (self.user("bot", self.scripts), False, True),
                                 (self.user("none"), False, False), (both, True, True), (self.boss, True, True)):
            with self.subTest(user.username):
                answer, inside = self.sign_in(user.username)
                self.assertEqual(inside, pages)
                if not pages:
                    self.assertContains(answer, "may not sign in to the panel yet")
                self.assertEqual(self.client_class().get(API, **self.token(user)).status_code != 401, api)

    def test_who_loses_the_role_is_signed_out(self):
        ann = self.user("ann", self.people)
        self.assertTrue(self.sign_in("ann")[1])
        self.assertEqual(self.client.get(reverse("accounts:profile")).status_code, 200)
        ann.groups.clear()
        page = self.client.get(reverse("accounts:profile"), follow=True)
        self.assertContains(page, "may not sign in to the panel yet")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_api_in_a_session_needs_its_role_too(self):
        self.client.force_login(self.user("ann", self.people))
        self.assertContains(self.client.get(API), "may not use the API", status_code=403)
        page = self.client.get(reverse("accounts:profile"))
        self.assertContains(page, "None of your groups has a role with Use the API")
        self.assertNotContains(page, "create-api-token")
        self.assertNotContains(page, 'title="API"')
        self.assertEqual(self.client.post(reverse("accounts:api_token_create"), {"name": "x", "days": "90"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("accounts:pair"), secure=True).status_code, 403)

    def test_a_superuser_makes_the_token_of_a_script(self):
        bot, ann = self.user("bot", self.scripts), self.user("ann", self.people)
        UserAttributes.objects.create(user=bot, must_change_password=True)
        make = reverse("accounts:account_api_token_create", args=[bot.pk])
        self.client.force_login(ann)
        self.assertEqual(self.client.post(make, {"name": "x", "days": "90"}).status_code, 403)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("accounts:account", args=[bot.pk])), make)
        self.assertNotContains(self.client.get(reverse("accounts:account", args=[ann.pk])), "create-api-token")
        self.assertEqual(self.client.post(reverse("accounts:account_api_token_create", args=[ann.pk]), {"name": "x", "days": "90"}).status_code, 403)
        page = self.client.post(make, {"name": "x", "days": "90"}, follow=True)
        self.assertContains(page, "can use the REST API as bot")
        key = page.context["key"]
        self.assertEqual(ApiToken.objects.get().user, bot)
        self.assertNotEqual(self.client_class().get(API, HTTP_AUTHORIZATION=f"Token {key}").status_code, 401)  # it has no page to change a password on

    def test_a_password_alone_gives_a_script_no_token(self):
        bot = self.user("bot", self.scripts)
        UserAttributes.objects.create(user=bot, must_change_password=True)
        self.assertEqual([barred(bot, api=True), barred(bot, pages=False, api=True)], [NO_PAGES, None])
        ann = self.user("ann", self.people)
        self.assertEqual([barred(ann), barred(ann, api=True)], [None, NO_API])
        UserAttributes.objects.create(user=ann, must_change_password=True)
        self.assertEqual(barred(ann), PASSWORD)

    def test_the_user_list_tells_who_cannot_sign_in(self):
        self.user("ann", self.people), self.user("bot", self.scripts), self.user("none")
        self.client.force_login(self.boss)
        page = self.client.get(reverse("admin:user_list"))
        self.assertEqual([page.content.decode().count(text) for text in ("API only<", "No role to sign in<")], [1, 1])

    def test_a_person_of_a_directory_without_a_group_waits(self):
        from accounts.tests.test_sign_in_methods import BASE, Directory

        method = SignInMethod.objects.create(kind="ldap", name="Work", config={"uri": "ldaps://dc.example.com", "user_base": BASE, "mapping": [
            {"from": "CN=staff,DC=example,DC=com", "to": str(self.people.pk)}]})
        directory = Directory(self, cleo=[])
        answer, inside = self.sign_in("cleo")
        self.assertFalse(inside)
        self.client.logout()
        self.assertFalse(self.client.post(reverse("accounts:login"), {"username": "cleo", "password": "right"}).wsgi_request.user.is_authenticated)
        self.assertFalse(User.objects.get(username="cleo").groups.exists())  # the account is there, to be put in a group
        directory.people["cleo"] = ["staff"]
        self.client.post(reverse("accounts:login"), {"username": "cleo", "password": "right"})
        self.assertIn("_auth_user_id", self.client.session)
        self.assertTrue(method.pk)


class MigrationTests(TestCase):
    def fill(self):
        import_module("accounts.migrations.0030_ways_in").fill(apps, type("Editor", (), {"connection": connection}))

    def test_an_update_locks_nobody_out(self):
        Role.objects.filter(name__in=("Panel sign-in", "API access")).delete()
        group, alone = Group.objects.create(name="old"), User.objects.create_user("alone")
        User.objects.create_user("member").groups.add(group)
        users = str(Group.objects.get(name="Users").pk)
        SignInMethod.objects.create(kind="ldap", name="a", config={"group_access": "CN=in,DC=x", "new_groups": [], "link_existing": True, "mapping": []})
        SignInMethod.objects.create(kind="ldap", name="b", config={"group_access": "CN=in,DC=x", "new_groups": [group.pk]})
        self.fill()
        with override_settings(ACCESS_NEEDS_ROLE=True):
            for name in ("alone", "member"):
                self.assertIsNone(barred(User.objects.get(username=name), api=True), name)
        self.assertEqual(alone.groups.count(), 0)
        self.assertEqual([method.config for method in SignInMethod.objects.order_by("name")], [
            {"mapping": [{"from": "CN=in,DC=x", "to": users}]}, {"mapping": [{"from": "CN=in,DC=x", "to": str(group.pk)}]}])

    def test_a_new_installation_gives_the_api_to_administrators_only(self):
        Role.objects.filter(name__in=("Panel sign-in", "API access")).delete()
        with patch("django.db.models.query.QuerySet.exists", return_value=False):
            self.fill()
        self.assertEqual(set(Role.objects.get(name="API access").groups.values_list("name", flat=True)), {"Virtual machine administrators", "Panel administrators"})
