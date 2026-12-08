# FEAT-04 of docs/roadmap-2026-11-analyse-optimisations.md: the announcements, written by a superuser in the admin.

import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0005_series_counters'),
    ]

    operations = [
        migrations.CreateModel(
            name='Announcement',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title_en', models.CharField(max_length=200, verbose_name='title (English)')),
                ('title_fr', models.CharField(blank=True, max_length=200, verbose_name='title (French)')),
                ('title_de', models.CharField(blank=True, max_length=200, verbose_name='title (German)')),
                ('body_en', models.TextField(blank=True, help_text='Markdown: **bold**, *italics*, [link](https://…), lists. No HTML.', verbose_name='text (English)')),
                ('body_fr', models.TextField(blank=True, verbose_name='text (French)')),
                ('body_de', models.TextField(blank=True, verbose_name='text (German)')),
                (
                    'level',
                    models.CharField(
                        choices=[('info', 'Information'), ('warning', 'Warning'), ('maintenance', 'Maintenance')], default='info', max_length=16, verbose_name='level'
                    ),
                ),
                ('starts_at', models.DateTimeField(default=django.utils.timezone.now, verbose_name='shown from')),
                ('ends_at', models.DateTimeField(blank=True, help_text='Empty: until it is deactivated.', null=True, verbose_name='shown until')),
                ('everywhere', models.BooleanField(default=False, help_text='Else on the projects page only.', verbose_name='on every page')),
                (
                    'dismissible',
                    models.BooleanField(default=True, help_text='Each browser remembers that it was closed, until the announcement is edited.', verbose_name='dismissible'),
                ),
                ('active', models.BooleanField(default=True, verbose_name='active')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': 'Announcement',
                'verbose_name_plural': 'Announcements',
                'ordering': ('-starts_at', '-pk'),
                'constraints': [
                    models.CheckConstraint(
                        condition=models.Q(('ends_at__isnull', True), ('ends_at__gt', models.F('starts_at')), _connector='OR'), name='announcement_ends_after_it_starts'
                    )
                ],
            },
        ),
    ]
