"""The owner of an account joins it to a directory that asks for a name and a password (accounts.methods.ByPassword): with their password there, on their profile."""
from axes.handlers.proxy import AxesProxyHandler
from django.contrib import messages
from django.contrib.auth.signals import user_login_failed
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from logs.audit import audit

from .lockout import lockout_response
from .methods import ByPassword, kinds
from .models import ExternalIdentity, SignInMethod


def _method(pk):
    method = get_object_or_404(SignInMethod, pk=pk)
    kind = kinds().get(method.kind)
    if not isinstance(kind, ByPassword):
        raise Http404
    return method, kind


@sensitive_post_parameters("password")
@require_POST
def join(request, pk):
    method, kind = _method(pk)
    if not method.enabled:
        raise Http404
    credentials = {"username": request.user.get_username()}
    if not AxesProxyHandler.is_allowed(request, credentials):  # a wrong password counts as at the sign-in
        return lockout_response(request, None, credentials)
    subject = kind.proves(method, request.user.get_username(), request.POST.get("password", ""))
    if not subject:
        user_login_failed.send(sender=__name__, credentials=credentials, request=request)
        messages.error(request, _("%(name)s does not know you by this name and password, or you may not use the panel with it.") % {"name": method})
    elif ExternalIdentity.objects.filter(kind.issuers(method), subject=subject).exclude(user=request.user).exists():
        messages.error(request, _("Another user of the panel is connected to this sign-in."))
    else:
        with audit(request, None, f"User {request.user.username}", f"connect {method}"):
            ExternalIdentity.objects.update_or_create(user=request.user, issuer=kind.issuer(method), defaults={"subject": subject})
        messages.success(request, _("Connected: you can now sign in with your password of %(name)s too.") % {"name": method})
    return redirect("accounts:profile")


@require_POST
def leave(request, pk):
    method, kind = _method(pk)
    if not request.user.has_usable_password():
        messages.error(request, _("Without it you could not sign in: the account has no password in the panel."))
        return redirect("accounts:profile")
    with audit(request, None, f"User {request.user.username}", f"disconnect {method}"):
        ExternalIdentity.objects.filter(kind.issuers(method), user=request.user).delete()
    messages.success(request, _("%(name)s is disconnected from your account.") % {"name": method})
    return redirect("accounts:profile")
