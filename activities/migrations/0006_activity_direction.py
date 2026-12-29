from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('activities', '0005_alter_activity_networking_type')]
    operations = [
        # Schema migration backfills only existing rows with Unknown.
        migrations.AddField(model_name='activity', name='direction', field=models.CharField(choices=[('outbound', 'Outbound'), ('inbound', 'Inbound'), ('unknown', 'Unknown')], db_index=True, default='unknown', max_length=8), preserve_default=False),
        migrations.AlterField(model_name='activity', name='direction', field=models.CharField(choices=[('outbound', 'Outbound'), ('inbound', 'Inbound'), ('unknown', 'Unknown')], db_index=True, default='outbound', max_length=8)),
    ]
