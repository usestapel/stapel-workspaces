# Columns 0014 added (or relaxed) on workspaces_invitation carry their default
# in the database, not only in Python. A process still running the previous
# release does not name them in its INSERT; without a database default the
# NOT NULL column refuses the row. On PostgreSQL each operation is
# ALTER COLUMN ... SET DEFAULT: catalog only, no table rewrite.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('workspaces', '0014_membership_entry'),
    ]

    operations = [
        migrations.AlterField(
            model_name='workspaceinvitation',
            name='email',
            field=models.EmailField(blank=True, db_default='', default='', max_length=254),
        ),
        migrations.AlterField(
            model_name='workspaceinvitation',
            name='payload',
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
        migrations.AlterField(
            model_name='workspaceinvitation',
            name='phone',
            field=models.CharField(blank=True, db_default='', default='', max_length=16),
        ),
    ]
