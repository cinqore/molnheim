"""Users and access, Sign-in: the methods users sign in with (accounts.methods)."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import Group
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from accounts import methods
from accounts.method_forms import FORMS
from accounts.models import ExternalIdentity, SignInMethod
from accounts.sessions import forget_ways_in
from logs.audit import audit

from .decorators import superuser_only


def write_group(request, name):
    with audit(request, None, f"Group {name}", "add"):
        pass


class NobodyLeft(Exception):
    pass


NOBODY = "No administrator could sign in then. Give one of them a password first."


def _subject(method):
    return f"Sign-in method {method}"


def _row(method, known):
    kind = known[method.kind]
    return {"method": method, "kind": kind, "told": kind.told(method), "name": kind.title if method.kind == "internal" else method.name,
            "users": methods.users_of(method).count() if kind.many else None}


@superuser_only
def sign_in_list(request):
    known = methods.kinds()
    rows = [_row(method, known) for method in [methods.internal(), *SignInMethod.objects.exclude(kind="internal")] if method.kind in known]
    return render(request, "admin/sign_in_list.html", {
        "unjoined": [way for way in methods.connections(request.user) if way["by_password"] and not way["joined"]],
        "rows": rows, "configured": methods.of_environment(),
        "kinds": [kind for kind in known.values() if kind.many]})


@never_cache
@sensitive_post_parameters("secret")
@superuser_only
def sign_in_form(request, kind=None, pk=None):
    """A new method of a kind, or the settings of one."""
    method = get_object_or_404(SignInMethod.objects.exclude(kind="internal"), pk=pk) if pk else SignInMethod(kind=kind)
    if method.kind not in FORMS:
        raise Http404
    form = FORMS[method.kind](request.POST or None, instance=method)
    if form.is_valid():
        with audit(request, None, _subject(method), "change" if pk else "add"):
            was = dict(method.config)
            saved, made = form.method(), []
            with transaction.atomic():
                for row in saved.config["mapping"]:
                    if row["to"] == methods.SAME:
                        group, new = Group.objects.get_or_create(name=methods.short_name(row["from"]))
                        row["to"] = str(group.pk)
                        made += [group.name] if new else []
                saved.save()
                if pk and (not saved.config.get("keep_days") or was.get("uri") != saved.config.get("uri")):  # the kept passwords are of the server that was
                    methods.users_kept(saved).update(kept="", kept_as="", kept_at=None)
            for name in made:
                write_group(request, name)
        if made:
            messages.info(request, _("New groups: %(names)s. Give them roles and inventory under Users and access.") % {"names": ", ".join(made)})
        messages.success(request, _("%(name)s is saved.") % {"name": method} if pk else _("%(name)s is added, and users can sign in with it now.") % {"name": method})
        return redirect("admin:sign_in_list")
    known = methods.kinds()[method.kind]
    return render(request, "admin/sign_in_form.html", {
        "form": form, "kind": known, "method": method, "users": methods.users_of(method).count(),
        "title": SignInMethod.objects.get(pk=pk).name if pk else known.title, "no_ldap": method.kind == "ldap" and not settings.HAS_LDAP,
        "callback": request.build_absolute_uri(reverse("accounts:oidc_callback")) if method.kind == "oidc" else ""})


@never_cache
@sensitive_post_parameters("secret")
@superuser_only
@require_POST
def sign_in_try(request, kind=None, pk=None):
    """Asks the server with what the form says; nothing is saved."""
    method = get_object_or_404(SignInMethod.objects.exclude(kind="internal"), pk=pk) if pk else SignInMethod(kind=kind)
    if method.kind not in FORMS:
        raise Http404
    data, only_groups = request.POST.copy(), "groups" in request.POST
    if only_groups:  # the table may be half written while it is filled
        data.pop("map_from", None)
        data.pop("map_to", None)
    form = FORMS[method.kind](data, instance=method)
    if not form.is_valid():
        return JsonResponse({"rows": [[False, f"{form.fields[name].label if name in form.fields else ''}: {' '.join(errors)}"] for name, errors in form.errors.items()]})
    method = form.method()
    with audit(request, None, _subject(method), "test"):
        kind = methods.kinds()[method.kind]
        rows = kind.try_out(method, "" if only_groups else request.POST.get("who", "").strip()[:150])
    groups = kind.groups(method) if rows and all(row[0] is not False for row in rows[:2]) else []
    if only_groups and not groups and all(row[0] is not False for row in rows):
        rows = [(False, _("No groups were found there. Write under Where the groups are which part of the directory has them."))]
    return JsonResponse({"rows": rows, "groups": groups, "note": _("The server gives no more than these. To find others, write a narrower part of the directory under Where the groups are.") if groups and kind.cut else ""})


def _change(request, method, action, change):
    """Makes the change unless no administrator could sign in after it. Returns how many users have no other way in, or None when it was not made."""
    users = list(methods.users_of(method)) if method.kind != "internal" else []
    try:
        with audit(request, None, _subject(method), action), transaction.atomic():
            change()
            if not methods.administrator_left():
                raise NobodyLeft(NOBODY)
    except NobodyLeft:
        messages.error(request, _("No administrator could sign in then. Give one of them a password first."))
        return None
    if method.kind == "internal":
        from django.contrib.auth.models import User
        users = User.objects.filter(is_active=True, is_superuser=False).exclude(password__startswith="!")
    return methods.shut_out(users)


@superuser_only
@require_POST
def sign_in_switch(request, pk=None):
    method = get_object_or_404(SignInMethod, pk=pk) if pk else methods.internal()
    on = method.enabled = request.POST.get("on") == "1"
    out = _change(request, method, "turn on" if on else "turn off", method.save)
    if out is not None:
        name = _("Internal users") if method.kind == "internal" else method.name
        said = _("%(name)s is on.") % {"name": name} if on else _("%(name)s is off.") % {"name": name}
        if out:
            said += " " + ngettext("%(count)s user has no other way in, and was signed out.", "%(count)s users have no other way in, and were signed out.", out) % {"count": out}
        messages.success(request, said)
    return redirect("admin:sign_in_list")


@superuser_only
def sign_in_delete(request, pk):
    method = get_object_or_404(SignInMethod.objects.exclude(kind="internal"), pk=pk)
    users = [user for user in methods.users_of(method) if not user.has_usable_password()]
    if request.method != "POST":
        many = len(users)
        said = ngettext("%(count)s user signs in with it and has no password in the panel. They can no longer sign in; the account stays.",
                        "%(count)s users sign in with it and have no password in the panel. They can no longer sign in; the accounts stay.", many) % {"count": many}
        return render(request, "common/confirm_delete.html", {"object": method, "consequence": said if users else _("Nobody depends on it to sign in.")})

    def delete():
        # off first: those who have no other way in are found by it, and lose their tokens and passkeys with it
        SignInMethod.objects.filter(pk=pk).update(enabled=False)
        for user in [user for user in users if methods.closed(user)]:
            forget_ways_in(user, False)
        if not methods.administrator_left():
            raise NobodyLeft(NOBODY)
        methods.shut_out(users)
        if method.kind != "oidc":  # a provider is known by its address, also when it is added again
            ExternalIdentity.objects.filter(methods.kinds()[method.kind].issuers(method)).delete()
        method.delete()

    if _change(request, method, "delete", delete) is not None:
        messages.success(request, _("%(name)s was deleted.") % {"name": method.name})
    return redirect("admin:sign_in_list")
