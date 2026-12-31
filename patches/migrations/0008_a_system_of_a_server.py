import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("patches", "0007_states_of_the_server")]

    operations = [
        migrations.AlterField(model_name="patchstate", name="server", field=models.ForeignKey(
            on_delete=django.db.models.deletion.CASCADE, related_name="states", to="patches.patchserver")),
        migrations.AddConstraint(model_name="patchstate", constraint=models.UniqueConstraint(fields=("server", "system"), name="one_system_of_a_server")),
    ]
