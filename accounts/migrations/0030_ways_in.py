"""Signing in and the API become permissions, each with a role of its own. In an update nobody loses a way
in: every group gets both roles, and a user without a group both permissions. The group that a sign-in
method asked for becomes a line of its mapping."""
from django.db import migrations

NAMES = {"sign_in": "Can sign in to the panel", "use_api": "Can use the API"}
ROLES = {"sign_in": "Panel sign-in", "use_api": "API access"}
API_GROUPS = ["Virtual machine administrators", "Panel administrators"]  # of a new installation


def fill(apps, schema_editor):
    db = schema_editor.connection.alias
    Role, Method = apps.get_model("accounts", "Role"), apps.get_model("accounts", "SignInMethod")
    Group, Permission = apps.get_model("auth", "Group"), apps.get_model("auth", "Permission")
    User = apps.get_model("auth", "User")
    kind = apps.get_model("contenttypes", "ContentType").objects.using(db).get_or_create(app_label="accounts", model="permissionset")[0]
    new = not User.objects.using(db).exists()
    for codename, name in NAMES.items():
        permission = Permission.objects.using(db).get_or_create(content_type=kind, codename=codename, defaults={"name": name})[0]
        taken = set(Role.objects.using(db).values_list("name", flat=True))
        title = next(title for title in (ROLES[codename], *(f"{ROLES[codename]} ({n})" for n in range(2, 1000))) if title not in taken)
        role = Role.objects.using(db).create(name=title)
        role.permissions.add(permission)
        groups = Group.objects.using(db).all()
        if new and codename == "use_api":
            groups = groups.filter(name__in=API_GROUPS)
        for group in groups:
            role.groups.add(group)
            group.permissions.add(permission)  # the group's own, as accounts.apps keeps them
        for user in User.objects.using(db).filter(groups=None, is_superuser=False):
            user.user_permissions.add(permission)

    for method in Method.objects.using(db).all():
        config = dict(method.config)
        access, first = config.pop("group_access", ""), config.pop("new_groups", None) or []
        config.pop("link_existing", None)
        if access:
            into = Group.objects.using(db).filter(pk__in=first) or Group.objects.using(db).filter(name="Users")
            rows = list(config.get("mapping") or [])
            config["mapping"] = rows + [row for row in ({"from": access, "to": str(group.pk)} for group in into) if row not in rows]
        if config != method.config:
            method.config = config
            method.save(update_fields=["config"])


class Migration(migrations.Migration):
    dependencies = [("accounts", "0029_sign_in_methods"), ("contenttypes", "0002_remove_content_type_name")]
    operations = [
        migrations.RunPython(fill, migrations.RunPython.noop),
        migrations.AlterModelOptions(
            name="permissionset",
            options={
                "default_permissions": (),
                "managed": False,
                "permissions": (
                    ("sign_in", "Can sign in to the panel"),
                    ("use_api", "Can use the API"),
                    ("change_password", "Can change password"),
                    ("monitor_hosts", "Read host health and hardware history"),
                    ("view_events", "Read system events"),
                    ("download_diagnostics", "Download system diagnostics"),
                    ("manage_settings", "Can change panel settings"),
                    ("manage_users", "Can manage users"),
                    ("read_logs", "Can read the audit log"),
                    ("manage_tags", "Can manage tags"),
                    ("manage_panel_backup", "Can manage panel backups"),
                    ("view_health", "Can see system health"),
                ),
            },
        ),
    ]
