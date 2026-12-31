from datetime import timedelta
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.contrib.sessions.models import Session
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import methods
from accounts.gate import needs_otp
from accounts.models import ApiToken, ExternalIdentity, Role, SignInMethod

BASE = "ou=people,dc=example,dc=com"


class Directory:
    """In place of a server: people, whose password is "right", and their groups."""

    def __init__(self, test, **people):
        from django_auth_ldap.backend import _LDAPUser

        self.people, self.asked = people, 0

        def who(found):
            return found._username.lower().removesuffix("@example.com")

        def bind(found, password):
            self.asked += 1
            if password != "right" or who(found) not in self.people:
                raise _LDAPUser.AuthenticationFailed("no")

        def groups(found):
            names = self.people.get(who(found), [])
            return SimpleNamespace(get_group_dns=lambda: {f"CN={name},DC=example,DC=com" for name in names}, get_group_names=lambda: set(names))
        for name, value in {"_authenticate_user_dn": bind, "_get_groups": groups, "_load_user_attrs": lambda found: setattr(found, "_user_attrs", {"sAMAccountName": [who(found)], "mail": [f"{who(found)}@example.com"]}),
                            "_load_user_dn": lambda found: setattr(found, "_user_dn", f"uid={who(found)},{BASE}")}.items():
            test.enterContext(patch.object(_LDAPUser, name, value))


@skipUnless(settings.HAS_LDAP, "python-ldap is not installed")
class MethodsTests(TestCase):
    def setUp(self):
        User.objects.all().delete()
        self.boss = User.objects.create_superuser("boss", password="pw")
        self.group = Group.objects.create(name="ops")
        self.method = SignInMethod.objects.create(kind="ldap", name="Work", secret="s", config={
            "uri": "ldaps://dc.example.com", "user_base": BASE, "bind_dn": "cn=svc,dc=example,dc=com", "mapping": [{"from": "CN=ops,DC=example,DC=com", "to": str(self.group.pk)}]})
        self.directory = Directory(self, anna=["ops"], ben=[], boss=[])

    def sign_in(self, name, password="right"):
        self.client.logout()
        self.directory.asked = 0
        self.client.post(reverse("accounts:login"), {"username": name, "password": password})
        self.asked = self.directory.asked
        return self.client.session.get("_auth_user_id")

    def change(self, view, args=(), **data):
        self.client.force_login(self.boss)
        return self.client.post(reverse(f"admin:{view}", args=args), data, follow=True)

    def test_a_user_of_a_server_gets_an_account(self):
        self.assertIsNone(self.sign_in("anna", "wrong"))
        self.assertFalse(User.objects.filter(username="anna").exists())
        self.assertTrue(self.sign_in("anna"))
        anna = User.objects.get(username="anna")
        self.assertFalse(anna.has_usable_password())
        self.assertEqual(list(anna.groups.all()), [self.group])
        self.assertEqual(anna.identities.get().issuer, f"ldap:{self.method.pk}")
        hand = Group.objects.create(name="by hand")
        anna.groups.add(hand)
        self.assertTrue(self.sign_in("ANNA"))  # the same one, and what an administrator added stays
        self.assertEqual(set(anna.groups.all()), {self.group, hand})
        self.assertEqual(User.objects.count(), 2)
        Role.objects.create(name="r", require_otp=True).groups.add(self.group)
        anna.groups.add(self.group)
        with override_settings(OTP_ENABLED=True):
            self.assertTrue(needs_otp(anna))  # a directory asks for no second factor

    def test_an_email_address_will_do(self):
        self.assertTrue(self.sign_in("Anna@Example.com"))  # the first time, too: the account has the directory's name
        anna = User.objects.get(username="anna")
        self.assertEqual((anna.email, User.objects.count()), ("anna@example.com", 2))
        self.assertEqual(self.sign_in("anna@example.com"), str(anna.pk))
        self.assertEqual(self.sign_in("anna"), str(anna.pk))
        User.objects.filter(pk=anna.pk).update(email="")
        SignInMethod.objects.update(config={**self.method.config, "create_users": False})
        self.assertEqual(self.sign_in("anna@example.com"), str(anna.pk))
        self.assertIsNone(self.sign_in("ben@example.com"))
        # those of the panel; a password of theirs goes to no directory
        User.objects.filter(pk=self.boss.pk).update(email="Boss@work.example")
        self.assertEqual(self.sign_in("boss@WORK.example", "pw"), str(self.boss.pk))
        self.assertIsNone(self.sign_in("boss@work.example", "wrong"))
        self.assertEqual(self.asked, 0)
        User.objects.create_user("other", "boss@work.example", "pw")
        self.assertIsNone(self.sign_in("boss@work.example", "pw"))  # of two: it says not who

    def test_a_name_and_its_address_share_the_lock(self):
        User.objects.filter(pk=self.boss.pk).update(email="boss@work.example")
        for name in ("boss", "boss@work.example", "boss", "BOSS@work.example", "boss"):
            self.sign_in(name, "wrong")
        self.assertIsNone(self.sign_in("boss@work.example", "pw"))
        self.assertIsNone(self.sign_in("boss", "pw"))

    def test_a_panel_user_is_not_taken_over_and_their_password_goes_nowhere(self):
        self.assertIsNone(self.sign_in("boss"))
        self.assertEqual(self.asked, 0)
        ben = User.objects.create_user("ben", password="pw")
        self.assertIsNone(self.sign_in("ben"))
        self.assertEqual(self.asked, 0)
        ben.set_unusable_password()  # one that waits for its first sign-in
        ben.save()
        self.assertEqual(self.sign_in("ben"), str(ben.pk))
        anna = User(username="anna", is_superuser=True)
        anna.set_unusable_password()
        anna.save()
        self.assertIsNone(self.sign_in("anna"))  # never an administrator

    def test_a_server_that_is_down(self):
        import ldap
        from django_auth_ldap.backend import _LDAPUser

        def down(error):
            return patch.object(_LDAPUser, "_authenticate_user_dn", side_effect=error)
        self.assertTrue(self.sign_in("anna@example.com"))
        with down(ldap.SERVER_DOWN()):
            self.assertIsNone(self.sign_in("anna"))  # not unless it is chosen
        SignInMethod.objects.update(config={**self.method.config, "keep_days": 7})
        self.assertTrue(self.sign_in("anna@example.com"))
        anna = User.objects.get(username="anna")
        kept = anna.identities.get()
        self.assertNotIn("right", kept.kept)
        User.objects.filter(pk=anna.pk).update(email="")  # the panel knows the name alone, and what was written the last time
        with down(ldap.SERVER_DOWN()):
            self.assertEqual([self.sign_in(name) for name in ("anna", "anna@example.com")], [str(anna.pk)] * 2)
            self.assertIsNone(self.sign_in("anna", "wrong"))
            self.assertIsNone(self.sign_in("ben"))
            anna.identities.update(kept_at=timezone.now() - timedelta(days=8))
            self.assertIsNone(self.sign_in("anna"))
            anna.identities.update(kept_at=timezone.now())
            User.objects.filter(pk=anna.pk).update(is_active=False)
            self.assertIsNone(self.sign_in("anna"))
            User.objects.filter(pk=anna.pk).update(is_active=True)
        for said in (_LDAPUser.AuthenticationFailed("no"), ldap.INSUFFICIENT_ACCESS()):  # it answers, and says no
            with down(said):
                self.assertIsNone(self.sign_in("anna"))
        data = {"name": "Work", "uri": "ldaps://dc.example.com", "schema": "ad", "user_base": BASE, "bind_dn": "cn=svc,dc=example,dc=com", "create_users": "on"}
        self.change("sign_in_change", [self.method.pk], **data, keep_days="7")
        self.assertTrue(anna.identities.get().kept)
        self.change("sign_in_change", [self.method.pk], **data, keep_days="0")
        self.assertEqual(anna.identities.get().kept, "")

    def test_no_accounts_made(self):
        SignInMethod.objects.update(config={**self.method.config, "create_users": False})
        self.assertIsNone(self.sign_in("anna"))
        self.assertFalse(User.objects.filter(username="anna").exists())

    def test_turned_off(self):
        self.sign_in("anna")
        anna = User.objects.get(username="anna")
        _row, token = ApiToken.objects.create(anna, name="script")
        api = {"HTTP_AUTHORIZATION": f"Token {token}"}
        self.assertEqual(self.client_class().get("/api/v1/computes/", **api).status_code, 403)  # known, though without rights
        before = Session.objects.count()
        page = self.change("sign_in_switch", [self.method.pk], on="0")
        self.assertContains(page, "1 user has no other way in, and was signed out.")
        self.assertEqual(Session.objects.count(), before)  # the administrator's in place of anna's
        self.assertEqual(self.client_class().get("/api/v1/computes/", **api).status_code, 401)
        self.assertIsNone(self.sign_in("anna"))
        self.change("sign_in_switch", [self.method.pk], on="1")
        self.assertTrue(self.sign_in("anna"))

    def test_internal_users_off_leaves_administrators_a_way_in(self):
        User.objects.create_user("ben", password="pw")
        self.change("sign_in_switch_internal", on="0")
        self.assertIsNone(self.sign_in("ben", "pw"))
        self.assertTrue(self.sign_in("boss", "pw"))
        self.change("sign_in_switch", [methods.internal().pk], on="1")
        self.assertTrue(self.sign_in("ben", "pw"))

    def test_the_last_administrator_stays_able_to_sign_in(self):
        self.sign_in("anna")
        anna = User.objects.get(username="anna")
        User.objects.filter(pk=anna.pk).update(is_superuser=True)
        self.client.force_login(self.boss)
        self.boss.set_unusable_password()
        self.boss.save()
        self.client.force_login(self.boss)
        for name, data in (("sign_in_switch", {"on": "0"}), ("sign_in_delete", {})):
            page = self.client.post(reverse(f"admin:{name}", args=[self.method.pk]), data, follow=True)
            self.assertContains(page, "No administrator could sign in then")
            self.assertTrue(SignInMethod.objects.get(pk=self.method.pk).enabled)
        self.assertTrue(anna.identities.exists())

    def test_deleting_one(self):
        self.sign_in("anna")
        anna = User.objects.get(username="anna")
        ApiToken.objects.create(anna, name="script")
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("admin:sign_in_delete", args=[self.method.pk])), "1 user signs in with it")
        self.change("sign_in_delete", [self.method.pk])
        self.assertFalse(SignInMethod.objects.exists() or ApiToken.objects.exists() or ExternalIdentity.objects.exists())
        self.assertTrue(User.objects.filter(pk=anna.pk).exists())

    def test_the_pages(self):
        self.sign_in("anna")
        self.client.force_login(self.boss)
        page = self.client.get(reverse("admin:sign_in_list"))
        self.assertContains(page, "ldaps://dc.example.com")
        for kind in ("ldap", "oidc"):
            self.assertEqual(self.client.get(reverse("admin:sign_in_new", args=[kind])).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:sign_in_new", args=["internal"])).status_code, 404)
        self.client.force_login(User.objects.get(username="anna"))
        self.assertEqual(self.client.get(reverse("admin:sign_in_list")).status_code, 403)

    def test_the_secret_is_kept_and_goes_to_no_other_server(self):
        data = {"name": "Work", "uri": "ldaps://dc.example.com", "schema": "ad", "user_base": BASE, "bind_dn": "cn=svc,dc=example,dc=com", "create_users": "on"}
        page = self.change("sign_in_change", [self.method.pk], **data)
        self.assertEqual(page.redirect_chain[-1][0], reverse("admin:sign_in_list"))
        self.method.refresh_from_db()
        self.assertEqual(self.method.secret, "s")
        page = self.change("sign_in_change", [self.method.pk], **{**data, "uri": "ldaps://evil.example.com"})
        self.assertContains(page, "Write it again for another server.")
        with patch("accounts.directory.Ldap._server") as server:
            first, last = SimpleNamespace(controlType="1.2.840.113556.1.4.319", cookie=b"more"), SimpleNamespace(controlType="1.2.840.113556.1.4.319", cookie=b"")
            server.return_value.result3.side_effect = [(101, [("CN=ops,DC=example,DC=com", {"description": [b"Operators"]}), (None, [])], 1, [first]), (101, [("CN=audit,DC=example,DC=com", {})], 2, [last])]
            told = self.change("sign_in_try", [self.method.pk], **data).json()
            self.assertTrue(told["rows"][0][0])
            self.assertEqual((told["groups"], server.call_args.args[0].secret), ([["CN=audit,DC=example,DC=com", ""], ["CN=ops,DC=example,DC=com", "Operators"]], "s"))
            server.reset_mock()
            self.assertFalse(self.change("sign_in_try", [self.method.pk], **{**data, "uri": "ldaps://evil.example.com"}).json()["rows"][0][0])
            server.assert_not_called()
        self.assertNotContains(self.client.get(reverse("admin:sign_in_change", args=[self.method.pk])), 'value="s"')

    def test_a_place_that_does_not_exist_is_told_with_those_beside_it(self):
        import ldap

        def search(base, *_args, **_more):
            if base.startswith("OU=goups"):
                raise ldap.NO_SUCH_OBJECT()
            return [("OU=users,OU=site,DC=x", {}), ("OU=groups,OU=site,DC=x", {}), (None, [])]
        data = {"name": "Work", "uri": "ldaps://dc.example.com", "schema": "ad", "user_base": BASE, "group_base": "OU=goups,OU=site,DC=x", "bind_dn": "cn=svc,dc=example,dc=com", "groups": "1"}
        with patch("accounts.directory.Ldap._server") as server:
            server.return_value.search_s.side_effect = server.return_value.search_ext_s.side_effect = search
            told = self.change("sign_in_try", [self.method.pk], **data).json()
        self.assertEqual((told["rows"][-1], told["groups"]), ([False, "There is nothing at OU=goups,OU=site,DC=x. In OU=site,DC=x there are: OU=groups, OU=users."], []))

    def test_groups_there_give_roles(self):
        other, hand = Group.objects.create(name="auditors"), Group.objects.create(name="by hand")
        Role.objects.create(name="Operator").groups.add(self.group)
        name = "CN={},DC=example,DC=com".format
        page = self.change("sign_in_change", [self.method.pk], **{
            "name": "Work", "uri": "ldaps://dc.example.com", "schema": "ad", "user_base": BASE, "bind_dn": "cn=svc,dc=example,dc=com", "create_users": "on",
            "map_from": [name("ops"), name("audit"), name("ADMINS"), ""], "map_to": [str(self.group.pk), str(other.pk), "superuser", ""]})
        self.assertEqual(page.redirect_chain[-1][0], reverse("admin:sign_in_list"))
        self.assertContains(self.client.get(reverse("admin:sign_in_change", args=[self.method.pk])), "Directory groups and internal groups")
        self.assertContains(self.client.get(reverse("admin:group_update", args=[self.group.pk])), "Members of CN=ops,DC=example,DC=com at Work")

        self.assertTrue(self.sign_in("anna"))
        anna = User.objects.get(username="anna")
        anna.groups.add(hand)
        self.assertEqual((set(anna.groups.all()), anna.is_superuser), ({self.group, hand}, False))
        self.directory.people["anna"] = ["Audit", "admins"]
        self.assertTrue(self.sign_in("anna"))
        anna.refresh_from_db()
        self.assertEqual((set(anna.groups.all()), anna.is_superuser, anna.is_staff), ({other, hand}, True, True))
        self.directory.people["anna"] = ["staff"]
        self.sign_in("anna")
        anna.refresh_from_db()
        self.assertEqual((set(anna.groups.all()), anna.is_superuser, anna.is_staff), ({hand}, False, False))

    def test_groups_are_taken_over_by_their_names(self):
        self.assertEqual([methods.short_name(name) for name in ("CN=ops,OU=x,DC=y", "cn = A\\, B,DC=y", "ops")], ["ops", "A, B", "ops"])
        page = self.change("sign_in_change", [self.method.pk], **{
            "name": "Work", "uri": "ldaps://dc.example.com", "schema": "ad", "user_base": BASE, "bind_dn": "cn=svc,dc=example,dc=com", "create_users": "on",
            "map_from": ["CN=ops,DC=example,DC=com", "CN=new ones,DC=example,DC=com"], "map_to": ["same", "same"]})
        self.assertContains(page, "New groups: new ones.")
        self.assertEqual(methods.title_of({"from": "CN=ops,DC=y", "to": "same"}), "ops")
        self.method.refresh_from_db()
        self.assertEqual([row["to"] for row in self.method.config["mapping"]], [str(self.group.pk), str(Group.objects.get(name="new ones").pk)])

    def test_the_owner_of_an_account_joins_it(self):
        self.client.force_login(self.boss)
        join, leave = (reverse(f"accounts:directory_{what}", args=[self.method.pk]) for what in ("join", "leave"))
        self.assertContains(self.client.get(reverse("accounts:profile")), join)
        self.client.post(join, {"password": "wrong"})
        self.assertFalse(self.boss.identities.exists())
        self.client.post(join, {"password": "right"})
        self.assertEqual(self.boss.identities.get().subject, f"uid=boss,{BASE}")
        self.assertTrue(self.sign_in("boss"))
        self.assertTrue(self.sign_in("boss", "pw"))
        self.boss.refresh_from_db()
        self.assertTrue(self.boss.is_superuser)  # the directory's groups change nothing for an account with a password
        self.client.post(leave)
        self.assertIsNone(self.sign_in("boss"))
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("admin:sign_in_list")), "is not connected to Work")

    def test_wrong_passwords_lock_the_joining_too(self):
        self.client.force_login(self.boss)
        join = reverse("accounts:directory_join", args=[self.method.pk])
        for _n in range(5):
            answer = self.client.post(join, {"password": "wrong"})
        self.assertEqual(answer.status_code if answer.status_code == 429 else self.client.post(join, {"password": "right"}).status_code, 429)
        self.assertFalse(self.boss.identities.exists())

    def test_the_table_of_groups_is_checked(self):
        data = {"name": "Work", "uri": "ldaps://dc.example.com", "schema": "ad", "user_base": BASE, "bind_dn": "cn=svc,dc=example,dc=com"}
        for there, to, why in (("CN=a,DC=b", "", "Each line needs"), ("", "superuser", "Each line needs"), ("CN=a,DC=b", "999999", "Each line needs"), ("ops", "superuser", "Write the whole name")):
            with self.subTest(there=there, to=to):
                self.assertContains(self.change("sign_in_change", [self.method.pk], **data, map_from=there, map_to=to), why)

    def test_a_provider_that_administration_manages(self):
        from accounts import oidc

        method = SignInMethod.objects.create(kind="oidc", name="Provider", secret="c", config={"issuer": "https://idp.example.com", "client_id": "panel", "mapping": [{"from": "ops", "to": str(self.group.pk)}]})
        found = {"issuer": "https://idp.example.com", "authorization_endpoint": "https://idp.example.com/auth"}
        self.client.logout()
        self.assertContains(self.client.get(reverse("accounts:login")), "Sign in with Provider")
        with patch.object(oidc, "provider", return_value=(found, MagicMock())), \
                patch.object(oidc, "_claims", return_value={"iss": found["issuer"], "sub": "1", "preferred_username": "cleo", "groups": ["ops"]}) as claims:
            self.client.get(reverse("accounts:oidc_start_with", args=[method.pk]))
            state = self.client.session["oidc"]["state"]
            self.client.get(reverse("accounts:oidc_callback"), {"code": "c", "state": state, "iss": "https://evil.example.com"})
            self.assertNotIn("_auth_user_id", self.client.session)  # an answer of another provider
            self.client.get(reverse("accounts:oidc_start_with", args=[method.pk]))
            self.client.get(reverse("accounts:oidc_callback"), {"code": "c", "state": self.client.session["oidc"]["state"], "iss": found["issuer"]})
        self.assertEqual(claims.call_args.args[1]["client_secret"], "c")
        cleo = User.objects.get(username="cleo")
        self.assertEqual(list(cleo.groups.all()), [self.group])
        self.assertEqual(self.client.session["_auth_user_id"], str(cleo.pk))
        self.assertContains(self.client.get(reverse("accounts:profile")), "Connected")
        method.enabled = False
        method.save()
        self.assertTrue(methods.closed(cleo))
        self.assertEqual(self.client.get(reverse("accounts:oidc_start_with", args=[method.pk])).status_code, 404)


@skipUnless(settings.HAS_LDAP, "python-ldap is not installed")
class DirectoryTests(TestCase):
    CONFIG = {"uri": "ldaps://dc.example.com", "schema": "names", "user_base": "ou=people,dc=example,dc=com"}

    def test_the_settings_are_the_methods_own(self):
        from accounts import directory

        first = SignInMethod(pk=1, kind="ldap", name="A", secret="a", config=self.CONFIG)
        second = SignInMethod(pk=2, kind="ldap", name="B", secret="b", config={**self.CONFIG, "uri": "ldap://two.example.com", "tls_verify": False})
        one, two = directory._backend(first).settings, directory._backend(second).settings
        self.assertEqual((one.SERVER_URI, one.BIND_PASSWORD, two.SERVER_URI, two.BIND_PASSWORD), ("ldaps://dc.example.com", "a", "ldap://two.example.com", "b"))
        self.assertNotEqual(one.CONNECTION_OPTIONS, two.CONNECTION_OPTIONS)

    def test_the_filter_for_an_address(self):
        from accounts.directory import _filter

        for conf, name, wanted in (({"schema": "ad"}, "a", "(sAMAccountName=%(user)s)"),
                                   ({"schema": "ad"}, "a@b", "(|(sAMAccountName=%(user)s)(mail=%(user)s)(userPrincipalName=%(user)s))"),
                                   ({"schema": "names", "user_filter": "(&(cn=%(user)s)(l=x))"}, "a@b", "(&(|(cn=%(user)s)(mail=%(user)s))(l=x))")):
            self.assertEqual(_filter(SignInMethod(kind="ldap", config=conf), name), wanted)

    def test_the_form(self):
        from accounts.method_forms import LdapForm
        from django.http import QueryDict

        def form(data):
            sent = QueryDict(mutable=True)
            sent.update(data)
            return LdapForm(sent, instance=SignInMethod(kind="ldap"))

        good = {"name": "Work", "uri": "ldaps://a ldaps://b", "schema": "ad", "user_base": "DC=example,DC=com", "tls_verify": "on"}
        self.assertTrue(form(good).is_valid())
        for wrong in ({"uri": "http://a"}, {"user_base": "people"}, {"user_filter": "(uid=x)"}, {"user_filter": "(uid=%(user)s"}, {"user_filter": "(uid=%s)"},
                      {"group_base": "admins"}, {"start_tls": "on"}, {"bind_dn": "CN=x,DC=y"}):
            with self.subTest(wrong=wrong):
                self.assertFalse(form({**good, **wrong}).is_valid())
