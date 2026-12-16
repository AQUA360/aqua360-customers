import datetime
from unittest import mock

from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.conf import settings
from rest_framework.test import APIClient

from coredata.models import ConfigProject
from notification.models import CalendarTask, CalendarTaskRecurrence, Notification, NotificationPreference
from notification.tasks import notify_today_tasks, send_daily_tasks_email
from notification.utils import recurrence as recurrence_utils
from notification.utils.auto_tasks import CHANGE_METER_PENDING, sync_change_meter_task
from order.models import Order, OrderStatus, OrderType

TASK_URL = '/notification/calendar-task/'


def make_user(username, **kwargs):
    """Create a test user with calendar task model permissions."""
    user = User.objects.create_user(username=username, password='x', **kwargs)
    user.user_permissions.add(*Permission.objects.filter(content_type__app_label='notification', codename__endswith='calendartask'))
    return user


class TestRecurrenceRule(TestCase):

    def test_weekly_on_selected_weekdays(self):
        """Check that weekly recurrence generates only the selected weekdays."""
        # 2026-10-05 és dilluns
        recurrence = CalendarTaskRecurrence(
            frequency='weekly', interval=1, weekdays=[0, 2], start_date=datetime.date(2026, 10, 5),
        )
        dates = recurrence_utils.occurrence_dates(recurrence, datetime.date(2026, 10, 5), datetime.date(2026, 10, 18))
        self.assertEqual(dates, [
            datetime.date(2026, 10, 5), datetime.date(2026, 10, 7),
            datetime.date(2026, 10, 12), datetime.date(2026, 10, 14),
        ])

    def test_monthly_with_interval_and_end_date(self):
        """Check that monthly intervals respect the recurrence end date."""
        recurrence = CalendarTaskRecurrence(
            frequency='monthly', interval=2, start_date=datetime.date(2026, 1, 15), end_date=datetime.date(2026, 6, 1),
        )
        dates = recurrence_utils.occurrence_dates(recurrence, datetime.date(2026, 1, 1), datetime.date(2026, 12, 31))
        self.assertEqual(dates, [datetime.date(2026, 1, 15), datetime.date(2026, 3, 15), datetime.date(2026, 5, 15)])

    def test_generate_is_idempotent(self):
        """Check that repeated generation does not duplicate existing occurrences."""
        today = timezone.localdate()
        recurrence = CalendarTaskRecurrence.objects.create(frequency='daily', start_date=today, name='Diària')
        created = recurrence_utils.generate_occurrences(recurrence, until=today + datetime.timedelta(days=4))
        self.assertEqual(created, 5)
        recurrence.generated_until = None
        self.assertEqual(recurrence_utils.generate_occurrences(recurrence, until=today + datetime.timedelta(days=4)), 0)
        self.assertEqual(recurrence.tasks.count(), 5)


class TestCalendarTaskApi(TestCase):

    def setUp(self):
        """Authenticate a calendar task user and record today for API tests."""
        self.user = make_user('tasques')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.today = timezone.localdate()

    def test_create_recurring_task_generates_occurrences(self):
        """Check that creating a weekly series generates occurrences for its owner."""
        response = self.client.post(TASK_URL, {
            'name': 'Revisar dipòsit',
            'set_date': self.today.isoformat(),
            'recurrence_rule': {'frequency': 'weekly', 'interval': 1, 'weekdays': []},
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['set_date'], self.today.isoformat())
        recurrence = CalendarTaskRecurrence.objects.get()
        tasks = recurrence.tasks.order_by('set_date')
        self.assertGreater(tasks.count(), 10)
        self.assertEqual(tasks[1].set_date, self.today + datetime.timedelta(days=7))
        self.assertTrue(all(t.user_id == self.user.id for t in tasks))

    def test_update_series_changes_only_future_pending(self):
        """Check that series edits preserve earlier and completed occurrences."""
        self.client.post(TASK_URL, {
            'name': 'Original', 'set_date': self.today.isoformat(),
            'recurrence_rule': {'frequency': 'daily', 'interval': 1},
        }, format='json')
        tasks = list(CalendarTask.objects.order_by('set_date')[:4])
        CalendarTask.objects.filter(pk=tasks[3].pk).update(task_done=True)

        response = self.client.patch(f'{TASK_URL}{tasks[1].id}/', {'name': 'Nou', 'apply_to_series': True}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

        names = dict(CalendarTask.objects.values_list('id', 'name'))
        self.assertEqual(names[tasks[0].id], 'Original')
        self.assertEqual(names[tasks[1].id], 'Nou')
        self.assertEqual(names[tasks[2].id], 'Nou')
        self.assertEqual(names[tasks[3].id], 'Original')  # ja feta
        self.assertEqual(CalendarTaskRecurrence.objects.get().name, 'Nou')

    def test_delete_series_from_occurrence(self):
        """Check that deleting future occurrences also stops further generation."""
        self.client.post(TASK_URL, {
            'name': 'Diària', 'set_date': self.today.isoformat(),
            'recurrence_rule': {'frequency': 'daily', 'interval': 1},
        }, format='json')
        tasks = list(CalendarTask.objects.order_by('set_date')[:3])
        response = self.client.delete(f'{TASK_URL}{tasks[2].id}/?series=true')
        self.assertEqual(response.status_code, 204)
        self.assertEqual(CalendarTask.objects.count(), 2)
        recurrence = CalendarTaskRecurrence.objects.get()
        self.assertEqual(recurrence.end_date, tasks[1].set_date)
        # La generació diària ja no n'afegeix de noves
        self.assertEqual(recurrence_utils.generate_occurrences(recurrence), 0)

    def test_marking_done_records_who_and_when(self):
        """Check completion records the user and time and reopening clears the time."""
        task = CalendarTask.objects.create(name='Puntual', set_date=self.today, user=self.user)
        response = self.client.patch(f'{TASK_URL}{task.id}/', {'task_done': True}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        task.refresh_from_db()
        self.assertIsNotNone(task.done_at)
        self.assertEqual(task.done_by, self.user)

        self.client.patch(f'{TASK_URL}{task.id}/', {'task_done': False}, format='json')
        task.refresh_from_db()
        self.assertIsNone(task.done_at)

    def test_summary_and_overdue_filter(self):
        """Check summary counts and overdue filtering respect task visibility."""
        other = make_user('altre')
        CalendarTask.objects.create(name='Avui', set_date=self.today, user=self.user)
        CalendarTask.objects.create(name='Ahir', set_date=self.today - datetime.timedelta(days=1), user=None)
        CalendarTask.objects.create(name='D\'un altre', set_date=self.today, user=other)

        response = self.client.get(f'{TASK_URL}summary/')
        self.assertEqual(response.data, {'today': 1, 'overdue': 1})

        response = self.client.get(f'{TASK_URL}?overdue=true')
        self.assertEqual([t['name'] for t in response.data['results']], ['Ahir'])


class TestImmediateTaskNotification(TestCase):
    """Les tasques per a avui s'avisen just després de desar-les, sense esperar a la nit."""

    def setUp(self):
        """Authenticate a task user for notification tests with commit callbacks."""
        self.user = make_user('immediata')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.today = timezone.localdate()

    def post(self, data):
        """Create a task, execute commit callbacks and assert a successful response."""
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(TASK_URL, data, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response

    def notifications(self):
        """Return calendar notifications belonging to the test user."""
        return Notification.objects.filter(user=self.user, module='notification', entity='calendar')

    def test_task_for_today_notifies_on_save(self):
        """Check a task due today notifies on save and is not notified again nightly."""
        response = self.post({'name': 'Trucar al client', 'set_date': self.today.isoformat()})
        notification = self.notifications().get()
        self.assertIn('Trucar al client', notification.description)
        self.assertEqual(notification.object_id, self.today.isoformat())
        self.assertIsNotNone(CalendarTask.objects.get(pk=response.data['id']).notified_at)

        # La tasca nocturna ja no la torna a avisar
        self.assertEqual(notify_today_tasks()['notified_tasks'], 0)

    def test_future_task_notifies_when_moved_to_today(self):
        """Check moving a task to today notifies once despite later edits."""
        response = self.post({'name': 'Demà', 'set_date': (self.today + datetime.timedelta(days=1)).isoformat()})
        self.assertFalse(self.notifications().exists())

        with self.captureOnCommitCallbacks(execute=True):
            self.client.patch(f"{TASK_URL}{response.data['id']}/", {'set_date': self.today.isoformat()}, format='json')
        self.assertEqual(self.notifications().count(), 1)

        # Editar-la un altre cop no genera una altra notificació
        with self.captureOnCommitCallbacks(execute=True):
            self.client.patch(f"{TASK_URL}{response.data['id']}/", {'name': 'Avui'}, format='json')
        self.assertEqual(self.notifications().count(), 1)

    def test_recurring_task_starting_today_notifies_only_today(self):
        """Check a new series notifies only its occurrence due today."""
        self.post({
            'name': 'Diària', 'set_date': self.today.isoformat(),
            'recurrence_rule': {'frequency': 'daily', 'interval': 1},
        })
        self.assertEqual(self.notifications().count(), 1)
        self.assertEqual(CalendarTask.objects.filter(notified_at__isnull=False).count(), 1)
        self.assertGreater(CalendarTask.objects.filter(notified_at__isnull=True).count(), 1)

    def test_done_task_is_not_notified(self):
        """Check that creating an already completed task sends no notification."""
        self.post({'name': 'Ja feta', 'set_date': self.today.isoformat(), 'task_done': True})
        self.assertFalse(self.notifications().exists())


class TestTaskIsolation(TestCase):
    """Les tasques privades d'un usuari no són visibles ni modificables per a un altre."""

    def setUp(self):
        """Create private and shared tasks and authenticate a different user."""
        self.owner = make_user('propietari')
        self.other = make_user('altre_usuari')
        self.today = timezone.localdate()
        self.private = CalendarTask.objects.create(name='Privada', set_date=self.today, user=self.owner)
        self.shared = CalendarTask.objects.create(name='De tothom', set_date=self.today, user=None)
        self.client = APIClient()
        self.client.force_authenticate(self.other)

    def test_other_user_cannot_read_or_modify_private_task(self):
        """Check another user cannot read, change or delete a private task."""
        url = f'{TASK_URL}{self.private.id}/'
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.patch(url, {'task_done': True}, format='json').status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.private.refresh_from_db()
        self.assertFalse(self.private.task_done)

    def test_lists_and_summary_only_include_visible_tasks(self):
        """Check task lists and summary counts exclude other users private tasks."""
        names = [t['name'] for t in self.client.get(f'{TASK_URL}?set_date={self.today.isoformat()}').data['results']]
        self.assertEqual(names, ['De tothom'])
        self.assertEqual(self.client.get(f'{TASK_URL}summary/').data, {'today': 1, 'overdue': 0})
        self.assertEqual(self.client.get(f'{TASK_URL}summary/?assigned=me').data, {'today': 0, 'overdue': 0})

    def test_preferences_are_per_user(self):
        """Check enabling email for one user leaves another user preferences unchanged."""
        self.client.put('/notification/preference/', {'email_daily_tasks': True}, format='json')
        owner_client = APIClient()
        owner_client.force_authenticate(self.owner)
        self.assertFalse(owner_client.get('/notification/preference/').data['email_daily_tasks'])

    def test_anonymous_is_rejected(self):
        """Check task and preference endpoints reject anonymous requests."""
        anonymous = APIClient()
        self.assertIn(anonymous.get(TASK_URL).status_code, (401, 403))
        self.assertIn(anonymous.get('/notification/preference/').status_code, (401, 403))


class TestRecurrenceEdgeCases(TestCase):

    def setUp(self):
        """Create recurrence owners and authenticate the series owner."""
        self.owner = make_user('serie_a')
        self.other = make_user('serie_b')
        self.today = timezone.localdate()
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def create_series(self, **rule):
        """Create a series with optional rule overrides and execute commit callbacks."""
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(TASK_URL, {
                'name': 'Sèrie', 'set_date': rule.pop('start', self.today).isoformat(),
                'recurrence_rule': {'frequency': 'daily', 'interval': 1, **rule},
            }, format='json')
        return response

    def test_series_of_other_user_cannot_be_changed_from_shared_occurrence(self):
        """Check a shared occurrence grants no access to edit its private series."""
        self.create_series()
        shared = CalendarTask.objects.order_by('set_date')[1]
        CalendarTask.objects.filter(pk=shared.pk).update(user=None)

        other = APIClient()
        other.force_authenticate(self.other)
        url = f'{TASK_URL}{shared.id}/'
        response = other.patch(url, {'name': 'Canviat', 'apply_to_series': True, 'user_id': self.other.id}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(other.delete(f'{url}?series=true').status_code, 403)

        self.assertFalse(CalendarTask.objects.filter(user=self.other).exists())
        self.assertFalse(CalendarTask.objects.filter(name='Canviat').exists())
        self.assertEqual(CalendarTaskRecurrence.objects.get().user, self.owner)

        # Sí que pot editar només aquesta ocurrència, que és de tothom
        self.assertEqual(other.patch(url, {'name': 'Només aquesta'}, format='json').status_code, 200)

    def test_series_starting_beyond_horizon(self):
        """Check a series starting beyond the usual horizon still has an occurrence."""
        start = self.today + datetime.timedelta(days=200)
        response = self.create_series(start=start, frequency='yearly')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['set_date'], start.isoformat())

    def test_end_date_before_start_is_rejected(self):
        """Check recurrence validation rejects an end date before its start."""
        response = self.create_series(end_date=(self.today - datetime.timedelta(days=1)).isoformat())
        self.assertEqual(response.status_code, 400)

    def test_monthly_on_31st_uses_last_day_of_shorter_months(self):
        """Check monthly and yearly recurrence clamps dates to shorter month ends."""
        recurrence = CalendarTaskRecurrence(frequency='monthly', interval=1, start_date=datetime.date(2027, 1, 31))
        dates = recurrence_utils.occurrence_dates(recurrence, datetime.date(2027, 1, 1), datetime.date(2027, 5, 31))
        self.assertEqual(dates, [
            datetime.date(2027, 1, 31), datetime.date(2027, 2, 28), datetime.date(2027, 3, 31),
            datetime.date(2027, 4, 30), datetime.date(2027, 5, 31),
        ])
        leap = CalendarTaskRecurrence(frequency='yearly', interval=1, start_date=datetime.date(2028, 2, 29))
        self.assertEqual(
            recurrence_utils.occurrence_dates(leap, datetime.date(2028, 1, 1), datetime.date(2030, 12, 31)),
            [datetime.date(2028, 2, 29), datetime.date(2029, 2, 28), datetime.date(2030, 2, 28)],
        )

    def test_moved_task_is_notified_again(self):
        """Check moving an already notified task to today triggers a new notification."""
        task = CalendarTask.objects.create(
            name='Ja avisada', set_date=self.today - datetime.timedelta(days=5), user=self.owner, notified_at=timezone.now(),
        )
        with self.captureOnCommitCallbacks(execute=True):
            self.client.patch(f'{TASK_URL}{task.id}/', {'set_date': self.today.isoformat()}, format='json')
        self.assertEqual(Notification.objects.filter(user=self.owner).count(), 1)


class TestTaskNotifications(TestCase):

    def setUp(self):
        """Create a user with email and record today for scheduled notification tests."""
        self.user = make_user('avisos', email='avisos@example.com')
        self.today = timezone.localdate()

    def test_notifies_once_per_user_and_task(self):
        """Check due tasks are grouped per user and notified only once."""
        CalendarTask.objects.create(name='A', set_date=self.today, user=self.user)
        CalendarTask.objects.create(name='B', set_date=self.today - datetime.timedelta(days=3), user=self.user)
        CalendarTask.objects.create(name='Futura', set_date=self.today + datetime.timedelta(days=1), user=self.user)
        CalendarTask.objects.create(name='Feta', set_date=self.today, user=self.user, task_done=True)

        result = notify_today_tasks()
        self.assertEqual(result, {'notified_tasks': 2, 'notifications': 1})
        self.assertEqual(Notification.objects.filter(user=self.user).count(), 1)

        # L'endemà no es torna a avisar de les mateixes tasques
        self.assertEqual(notify_today_tasks(), {'notified_tasks': 0, 'notifications': 0})

    def test_daily_email_only_for_subscribed_users(self):
        """Check daily email includes only personal tasks for subscribed users."""
        unsubscribed = make_user('sense_correu', email='altre@example.com')
        NotificationPreference.objects.create(user=self.user, email_daily_tasks=True)
        CalendarTask.objects.create(name='A', set_date=self.today, user=self.user)
        CalendarTask.objects.create(name='B', set_date=self.today, user=unsubscribed)
        CalendarTask.objects.create(name='De tothom', set_date=self.today, user=None)

        with mock.patch('notification.utils.staff_email.send_staff_email') as send:
            result = send_daily_tasks_email()

        self.assertEqual(result, {'sent': 1})
        send.assert_called_once()
        to, subject, html = send.call_args.args
        self.assertEqual(to, 'avisos@example.com')
        self.assertIn('A', html)
        self.assertNotIn('De tothom', html)

    def test_preference_endpoint(self):
        """Check preference retrieval and updates for a user with email."""
        client = APIClient()
        client.force_authenticate(self.user)
        self.assertEqual(client.get('/notification/preference/').data, {'email_daily_tasks': False, 'has_email': True})
        response = client.put('/notification/preference/', {'email_daily_tasks': True}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(NotificationPreference.objects.get(user=self.user).email_daily_tasks)


class TestChangeMeterAutoTask(TestCase):

    def setUp(self):
        """Create order types, statuses and a creator for automatic task tests."""
        ConfigProject.objects.create(token='order_status_completed_token', value='10')
        self.creator = make_user('creador')
        self.completed = OrderStatus.objects.create(token='10', name='Tancada')
        self.in_progress = OrderStatus.objects.create(token='5', name='En curs')
        self.change_meter = OrderType.objects.create(token='change_meter', name='Canvi de comptador')
        self.other_type = OrderType.objects.create(token='read_meter', name='Lectura')

    def make_order(self, order_type):
        """Create an in-progress order of the requested type for the test creator."""
        return Order.objects.create(token=f'OT-{order_type.token}', type=order_type, status=self.in_progress, created_by=self.creator)

    def open_tasks(self, order):
        """Return unfinished meter change follow-up tasks for an order."""
        return CalendarTask.objects.filter(order=order, source_key=CHANGE_METER_PENDING, task_done=False)

    def test_closing_order_opens_task_and_applying_closes_it(self):
        """Check completing an order creates one follow-up and applying closes it."""
        order = self.make_order(self.change_meter)
        order.status = self.completed
        order.save()

        task = self.open_tasks(order).get()
        self.assertEqual(task.source, CalendarTask.SOURCE_AUTO)
        self.assertEqual(task.user, self.creator)

        # Tornar a desar l'ordre tancada no en crea una altra
        order.save()
        self.assertEqual(self.open_tasks(order).count(), 1)

        order.change_meter_applied_at = timezone.now()
        order.change_meter_applied_by = self.creator
        sync_change_meter_task(order)
        self.assertFalse(self.open_tasks(order).exists())
        task.refresh_from_db()
        self.assertTrue(task.task_done)
        self.assertEqual(task.done_by, self.creator)

    def test_task_closed_by_hand_is_not_recreated(self):
        """Check a manually completed follow-up is not recreated on another save."""
        order = self.make_order(self.change_meter)
        order.status = self.completed
        order.save()
        CalendarTask.objects.filter(order=order).update(task_done=True)

        order.save()  # qualsevol altre desat de l'ordre tancada
        self.assertEqual(CalendarTask.objects.filter(order=order).count(), 1)

    def test_other_order_types_do_not_create_tasks(self):
        """Check completing unrelated orders creates no meter change task."""
        order = self.make_order(self.other_type)
        order.status = self.completed
        order.save()
        self.assertFalse(CalendarTask.objects.filter(order=order).exists())
INCIDENT_URL = '/notification/incident/'
INCIDENT_REPORT_URL = '/notification/incident-report/'


class IncidentTestBase(TestCase):
    """Estats, tipus i usuaris comuns dels tests d'incidències."""

    def setUp(self):
        """Create incident statuses and types and authenticate a user with incident permissions."""
        from notification.models import IncidentStatus, IncidentType
        self.user = User.objects.create_user(username='incidencies', password='x')
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='notification', codename__contains='incident'))
        self.assignee = User.objects.create_user(username='assignat', password='x')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

        self.open_status = IncidentStatus.objects.create(token='1', name='Oberta', position=1, is_default=True, phase='registration')
        self.pending_status = IncidentStatus.objects.create(token='0', name='Pendent', position=2, phase='processing')
        self.closed_status = IncidentStatus.objects.create(token='2', name='Tancada', position=3, phase='closing')
        ConfigProject.objects.update_or_create(token='incident_status_closed_token', defaults={'value': '2'})
        self.business_type = IncidentType.objects.create(token='reclamacio', name='Reclamació', due_term=5, due_unit='business_days')
        self.natural_type = IncidentType.objects.create(token='altres', name='Altres', due_term=10, due_unit='natural_days')
        self.hours_type = IncidentType.objects.create(token='continuitat', name='Continuïtat', due_term=2, due_unit='hours')
        self.no_due_type = IncidentType.objects.create(token='sense', name='Sense termini')

    def create_incident(self, **data):
        """Create an incident through the API and return the response."""
        payload = {'name': 'Fuita al carrer', 'type': self.business_type.id}
        payload.update(data)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(INCIDENT_URL, payload, format='json')

    def incident(self, response):
        from notification.models import Incident
        return Incident.objects.get(pk=response.data['id'])


class TestIncidentLifecycle(IncidentTestBase):
    """Registre, venciment, assignació, tancament i esborrat lògic de les incidències."""

    def test_create_sets_creator_unique_token_and_business_due_date(self):
        """Check the creator, a non-truncated reference and the due date in business days."""
        from coredata.utils.working_days import add_working_days
        incident = self.incident(self.create_incident())
        self.assertEqual(incident.created_by, self.user)
        self.assertTrue(incident.token.endswith(f'{incident.id:03d}'))
        self.assertEqual(timezone.localtime(incident.due_at).date(),
                         add_working_days(timezone.localtime(incident.created_at).date(), 5))

    def test_default_channels(self):
        """Check the default channels: phone for new incidents and the reading app channel for app incidents."""
        from notification.models import IncidentChannel
        from notification.serializers.incident_serializer import IncidentAppSerializer
        self.assertEqual(
            set(IncidentChannel.objects.values_list('token', flat=True)),
            {'telefon', 'email', 'ov', 'presencial', 'postal', 'app'},
        )
        self.assertEqual(self.incident(self.create_incident()).channel.token, 'telefon')
        serializer = IncidentAppSerializer(data={'title': 'Comptador trencat'})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.save().channel.token, 'app')

    def test_holidays_are_skipped_in_business_days(self):
        """Check that configured holidays do not count as business days."""
        from coredata.models import Holiday
        from coredata.utils.working_days import add_working_days
        # 2026-10-05 és dilluns
        monday = datetime.date(2026, 10, 5)
        self.assertEqual(add_working_days(monday, 2), datetime.date(2026, 10, 7))
        Holiday.objects.create(date=datetime.date(2026, 10, 6), name='Festa')
        self.assertEqual(add_working_days(monday, 2), datetime.date(2026, 10, 8))

    def test_hours_and_explicit_due_and_type_without_term(self):
        """Check hour terms, explicit due dates and types without a term."""
        incident = self.incident(self.create_incident(type=self.hours_type.id))
        self.assertEqual(incident.due_at, incident.created_at + datetime.timedelta(hours=2))
        incident = self.incident(self.create_incident(due_at='2030-01-15T12:00:00Z'))
        self.assertEqual(incident.due_at.isoformat(), '2030-01-15T12:00:00+00:00')
        self.assertIsNone(self.incident(self.create_incident(type=self.no_due_type.id)).due_at)

    def test_type_change_recalculates_due_date_and_logs_change(self):
        """Check that changing the type recalculates the due date and is recorded in the change history."""
        from logger.models import LogIncidentChange
        incident_id = self.create_incident().data['id']
        response = self.client.patch(f'{INCIDENT_URL}{incident_id}/', {'type': self.natural_type.id}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        from notification.models import Incident
        incident = Incident.objects.get(pk=incident_id)
        self.assertEqual(timezone.localtime(incident.due_at).date(),
                         timezone.localtime(incident.created_at).date() + datetime.timedelta(days=10))
        log = LogIncidentChange.objects.get(object=incident, field='type')
        self.assertEqual((log.old_value, log.new_value, log.user), ('Reclamació', 'Altres', self.user))

    def test_assignment_notifies_assignee_once(self):
        """Check that assigning an incident notifies the assignee only when the assignee changes."""
        incident_id = self.create_incident().data['id']
        for _ in range(2):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.patch(f'{INCIDENT_URL}{incident_id}/', {'assigned_to': self.assignee.id}, format='json')
        notifications = Notification.objects.filter(user=self.assignee, entity='incidents')
        self.assertEqual(notifications.count(), 1)
        self.assertEqual(notifications.get().object_id, str(incident_id))

    def test_close_sets_closed_at_resolution_and_status_log_user(self):
        """Check closing data, the status log user, and that reopening clears the closing date."""
        from logger.models import LogIncidentStatusChange
        from notification.models import Incident
        incident_id = self.create_incident().data['id']
        response = self.client.put(f'{INCIDENT_URL}{incident_id}/', {
            'status': self.closed_status.id, 'reason': 'Reparada la canonada',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        incident = Incident.objects.get(pk=incident_id)
        self.assertIsNotNone(incident.closed_at)
        self.assertEqual(incident.resolution, 'Reparada la canonada')
        self.assertTrue(incident.closed_on_time)
        log = LogIncidentStatusChange.objects.get(object=incident, current_status=self.closed_status)
        self.assertEqual(log.user, self.user)

        self.client.put(f'{INCIDENT_URL}{incident_id}/', {'status': self.open_status.id}, format='json')
        self.assertIsNone(Incident.objects.get(pk=incident_id).closed_at)

    def test_allowed_transitions(self):
        """Check that configured transitions restrict status changes and empty ones allow any."""
        self.open_status.allowed_next.set([self.pending_status])
        incident_id = self.create_incident().data['id']
        response = self.client.put(f'{INCIDENT_URL}{incident_id}/', {'status': self.closed_status.id}, format='json')
        self.assertEqual(response.status_code, 400)
        response = self.client.put(f'{INCIDENT_URL}{incident_id}/', {'status': self.pending_status.id}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        response = self.client.put(f'{INCIDENT_URL}{incident_id}/', {'status': self.closed_status.id}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

    def test_pause_extends_due_date(self):
        """Check that a pausing status stops the term and extends the due date on resume."""
        from notification.models import Incident
        self.pending_status.pauses_due = True
        self.pending_status.save()
        incident = self.incident(self.create_incident(type=self.hours_type.id))
        original_due = incident.due_at
        self.client.put(f'{INCIDENT_URL}{incident.id}/', {'status': self.pending_status.id}, format='json')
        incident = Incident.objects.get(pk=incident.id)
        self.assertIsNotNone(incident.paused_at)
        Incident.objects.filter(pk=incident.id).update(paused_at=incident.paused_at - datetime.timedelta(hours=3))
        self.client.put(f'{INCIDENT_URL}{incident.id}/', {'status': self.open_status.id}, format='json')
        incident = Incident.objects.get(pk=incident.id)
        self.assertIsNone(incident.paused_at)
        self.assertGreaterEqual(incident.due_at - original_due, datetime.timedelta(hours=3))

    def test_create_with_pausing_default_status_starts_paused(self):
        """Check that an incident created in a status that stops the term is paused from the start."""
        from notification.models import IncidentStatus
        IncidentStatus.objects.filter(is_default=True).update(pauses_due=True)
        incident = self.incident(self.create_incident())
        self.assertIsNotNone(incident.paused_at)

    def test_delete_is_logical_and_records_who(self):
        """Check that deleting an incident only deactivates it and hides it from the list."""
        from django.core.exceptions import ValidationError
        incident_id = self.create_incident().data['id']
        response = self.client.delete(f'{INCIDENT_URL}{incident_id}/')
        self.assertEqual(response.status_code, 204)
        from notification.models import Incident
        incident = Incident.objects.get(pk=incident_id)
        self.assertFalse(incident.is_active)
        self.assertEqual(incident.deleted_by, self.user)
        self.assertEqual(self.client.get(INCIDENT_URL).data['count'], 0)
        self.assertEqual(self.client.get(f'{INCIDENT_URL}{incident_id}/').status_code, 404)
        # Dins del període de retenció no es pot eliminar físicament
        with self.assertRaises(ValidationError):
            incident.delete()

    def test_report_delete_requires_reason_and_report_is_first_response(self):
        """Check that a report sets the first response and deleting it needs a reason."""
        from notification.models import Incident, IncidentReport
        incident_id = self.create_incident().data['id']
        report_id = self.client.post(INCIDENT_REPORT_URL, {
            'incident': incident_id, 'incident_data': timezone.localdate().isoformat(), 'description': 'Visita',
        }, format='json').data['id']
        self.assertIsNotNone(Incident.objects.get(pk=incident_id).first_response_at)

        response = self.client.delete(f'{INCIDENT_REPORT_URL}{report_id}/', {'deletion_reason': ' '}, format='json')
        self.assertEqual(response.status_code, 400)
        response = self.client.delete(f'{INCIDENT_REPORT_URL}{report_id}/', {'deletion_reason': 'Duplicat'}, format='json')
        self.assertEqual(response.status_code, 204)
        report = IncidentReport.objects.get(pk=report_id)
        self.assertFalse(report.is_active)
        self.assertEqual((report.deletion_reason, report.deleted_by), ('Duplicat', self.user))
        self.assertEqual(self.client.get(f'{INCIDENT_URL}{incident_id}/').data['reports'], [])

    def test_list_filters(self):
        """Check the overdue, assigned-to-me and closed-out-of-term filters."""
        from notification.models import Incident
        past = timezone.now() - datetime.timedelta(days=5)
        overdue_id = self.create_incident(due_at=past.isoformat()).data['id']
        self.create_incident(due_at='2099-01-01T00:00:00Z')
        late_id = self.create_incident(due_at=past.isoformat()).data['id']
        Incident.objects.filter(pk=late_id).update(status=self.closed_status, closed_at=timezone.now())
        Incident.objects.filter(pk=overdue_id).update(assigned_to=self.user)

        response = self.client.get(INCIDENT_URL, {'overdue': 'true'})
        self.assertEqual([item['id'] for item in response.data['results']], [overdue_id])
        self.assertTrue(response.data['results'][0]['is_overdue'])
        response = self.client.get(INCIDENT_URL, {'assigned_to_me': 'true'})
        self.assertEqual([item['id'] for item in response.data['results']], [overdue_id])
        response = self.client.get(INCIDENT_URL, {'closed_out_of_term': 'true'})
        self.assertEqual([item['id'] for item in response.data['results']], [late_id])

    def test_timeline(self):
        """Check that the timeline joins registration, changes and reports."""
        incident_id = self.create_incident().data['id']
        self.client.patch(f'{INCIDENT_URL}{incident_id}/', {'name': 'Fuita gran'}, format='json')
        self.client.post(INCIDENT_REPORT_URL, {
            'incident': incident_id, 'incident_data': timezone.localdate().isoformat(),
        }, format='json')
        from coredata.models import CallRegister
        CallRegister.objects.create(incident_id=incident_id, channel='EMAIL', email='abonat@example.com', user=self.user)
        # Registre antic del client desat amb el sentit per defecte (sortint)
        CallRegister.objects.create(incident_id=incident_id, contacted_by_client=True, phone='600000000', user=self.user)
        with translation.override('en'), override_settings(LANGUAGE_CODE='en'):
            events = self.client.get(f'{INCIDENT_URL}{incident_id}/timeline/').data
        self.assertIn('Inbound call', [event['title'] for event in events if event['kind'] == 'call'])
        kinds = [event['kind'] for event in events]
        # Un correu no mostra l'estat d'atenció telefònica
        email = next(event for event in events if event['kind'] == 'call' and event['detail'] == 'abonat@example.com')
        self.assertEqual(email['detail'], 'abonat@example.com')
        self.assertIn('created', kinds)
        self.assertIn('change', kinds)
        self.assertIn('report', kinds)


# Els noms de les notificacions es comparen en anglès, independentment dels .mo compilats
@override_settings(LANGUAGE_CODE='en')
class TestIncidentDeadlines(IncidentTestBase):
    """Avisos de venciment, escalats i pauses."""

    def test_notify_due_incidents_groups_by_assignee(self):
        """Check that the daily task notifies each assignee of their due pending incidents."""
        from notification.models import Incident
        from notification.tasks import notify_due_incidents
        past = timezone.now() - datetime.timedelta(days=3)
        for due in [past, past - datetime.timedelta(days=1), timezone.now() + datetime.timedelta(days=30)]:
            incident_id = self.create_incident(due_at=due.isoformat()).data['id']
            Incident.objects.filter(pk=incident_id).update(assigned_to=self.assignee)
        closed_id = self.create_incident(due_at=past.isoformat()).data['id']
        Incident.objects.filter(pk=closed_id).update(assigned_to=self.user, status=self.closed_status)

        self.assertEqual(notify_due_incidents(), {'notifications': 1})
        self.assertIsNone(Notification.objects.get(user=self.assignee, name='Pending incidents').object_id)
        self.assertFalse(Notification.objects.filter(user=self.user, name='Pending incidents').exists())

    def test_warning_and_escalation_are_sent_once(self):
        """Check the warning before the due date and the escalation after it."""
        from django.contrib.auth.models import Group
        from notification.models import Incident
        from notification.utils.incident_utils import check_incident_deadlines
        supervisor = User.objects.create_user(username='supervisor', password='x')
        group = Group.objects.create(name='Supervisors SAC')
        supervisor.groups.add(group)
        self.hours_type.warning_before = 1
        self.hours_type.escalation_after = 1
        self.hours_type.escalation_group = group
        self.hours_type.save()
        incident = self.incident(self.create_incident(type=self.hours_type.id))
        Incident.objects.filter(pk=incident.pk).update(assigned_to=self.assignee)

        due = incident.due_at
        self.assertEqual(check_incident_deadlines(now=due - datetime.timedelta(hours=2)), {'warned': 0, 'escalated': 0, 'pause_warned': 0})
        self.assertEqual(check_incident_deadlines(now=due - datetime.timedelta(minutes=30))['warned'], 1)
        self.assertEqual(check_incident_deadlines(now=due - datetime.timedelta(minutes=20))['warned'], 0)
        self.assertEqual(check_incident_deadlines(now=due + datetime.timedelta(hours=2))['escalated'], 1)
        self.assertTrue(Notification.objects.filter(user=supervisor, name='Incident escalated').exists())
        self.assertTrue(Notification.objects.filter(user=self.assignee, name='Incident about to expire').exists())

    def test_long_pause_warning(self):
        """Check the warning when an incident stays paused longer than allowed."""
        from notification.models import Incident
        from notification.utils.incident_utils import check_incident_deadlines
        self.pending_status.pauses_due = True
        self.pending_status.max_pause_days = 10
        self.pending_status.save()
        incident = self.incident(self.create_incident())
        Incident.objects.filter(pk=incident.pk).update(
            status=self.pending_status, assigned_to=self.assignee,
            paused_at=timezone.now() - datetime.timedelta(days=30),
        )
        self.assertEqual(check_incident_deadlines()['pause_warned'], 1)
        self.assertEqual(check_incident_deadlines()['pause_warned'], 0)


class TestIncidentCustomerCommunications(IncidentTestBase):
    """Justificant, trucades i avís comercial."""

    @mock.patch('notification.utils.staff_email.send_staff_email')
    def test_receipt_is_generated_and_sent(self, send_email):
        """Check that a type with receipt generates the PDF and emails it to the contact."""
        from documentmanager.models import Document
        from notification.models import Incident
        self.business_type.send_receipt = True
        self.business_type.save()

        def fake_generate(incident):
            # Com generate_receipt: crea el document i el vincula a la incidència
            document = Document.objects.create(entity_id=incident.id, service='hdd', document_name='justificant.pdf')
            Incident.objects.filter(pk=incident.pk).update(receipt_document=document, receipt_sent_at=None)
            return document, b'%PDF'

        with mock.patch('notification.utils.incident_utils.generate_receipt', side_effect=fake_generate):
            with mock.patch('notification.tasks.send_incident_receipt.delay',
                            side_effect=lambda incident_id: __import__('notification.tasks', fromlist=['x']).send_incident_receipt(incident_id)):
                incident = self.incident(self.create_incident(contact_email='abonat@example.com'))
        send_email.assert_called_once()
        self.assertEqual(send_email.call_args.args[0], 'abonat@example.com')
        self.assertIsNotNone(incident.receipt_sent_at)

    def test_receipt_html_has_reference_and_channel(self):
        """Check that the receipt content includes the reference, the channel and the type text."""
        from notification.models import IncidentChannel
        from notification.utils.incident_utils import build_receipt_html
        channel = IncidentChannel.objects.create(token='tel', name='Telèfon')
        self.business_type.receipt_text = 'Hem registrat {referencia}.'
        self.business_type.save()
        incident = self.incident(self.create_incident(channel=channel.id))
        html = build_receipt_html(incident)
        self.assertIn(incident.token, html)
        self.assertIn('Telèfon', html)
        self.assertIn(f'Hem registrat {incident.token}.', html)

    def test_receipt_html_has_company_footer_and_data_protection_text(self):
        """Check that the receipt shows the company footer and data protection text from the base template."""
        from service.models import Company
        from notification.utils.incident_utils import build_receipt_html
        Company.objects.filter(is_default=True).update(is_default=False)
        Company.objects.create(
            name='Empresa', is_default=True,
            invoice_footer_text='PEU-EMPRESA-XYZ', data_protection_law_text='LLEI-PROTECCIO-XYZ',
        )
        html = build_receipt_html(self.incident(self.create_incident()))
        self.assertIn('PEU-EMPRESA-XYZ', html)
        self.assertIn('LLEI-PROTECCIO-XYZ', html)
        self.assertIn('id="footer_content"', html)

    def test_receipt_keeps_paired_rows_for_personalized_templates(self):
        """Check that the context keeps the four-element rows that the previous templates iterate."""
        from notification.utils.incident_utils import _pair_rows
        self.assertEqual(_pair_rows([('a', '1'), ('b', '2'), ('c', '3')]), [('a', '1', 'b', '2'), ('c', '3', '', '')])

    def test_receipt_rows_are_split_in_two_independent_columns(self):
        """Check that the request data is split in two columns, the first one being the longer."""
        from notification.utils.incident_utils import _split_columns
        self.assertEqual(_split_columns([('a', '1'), ('b', '2'), ('c', '3')]), ([('a', '1'), ('b', '2')], [('c', '3')]))
        self.assertEqual(_split_columns([]), ([], []))

    def test_receipt_html_has_timeline_without_internal_events(self):
        """Check that the receipt lists the timeline but not internal observations or the resolution while open."""
        from notification.models import IncidentObservation
        from notification.utils.incident_utils import build_receipt_html
        incident = self.incident(self.create_incident())
        IncidentObservation.objects.create(incident=incident, observation='NOTA-INTERNA-XYZ')
        incident.resolution = 'RESOLUCIO-XYZ'
        incident.save()
        html = build_receipt_html(incident)
        self.assertIn('<table class="timeline">', html)
        self.assertNotIn('NOTA-INTERNA-XYZ', html)
        self.assertNotIn('RESOLUCIO-XYZ', html)

    def test_call_register_links_incident_and_creates_callback_task(self):
        """Check call filtering by incident, first response and the callback task."""
        from coredata.filters.call_register_filter import CallRegisterFilter
        from coredata.models import CallRegister
        from coredata.serializers import CallRegisterSerializer
        from notification.models import Incident
        incident = self.incident(self.create_incident())
        request = mock.Mock(user=self.user)
        # Una trucada no contestada no compta com a primera resposta
        unanswered = CallRegisterSerializer(data={
            'incident': incident.id, 'comment': 'No contesta', 'time_call': timezone.now().isoformat(),
        }, context={'request': request})
        self.assertTrue(unanswered.is_valid(), unanswered.errors)
        unanswered = unanswered.save()
        self.assertIsNone(Incident.objects.get(pk=incident.pk).first_response_at)
        serializer = CallRegisterSerializer(data={
            'incident': incident.id, 'comment': 'Truca de nou', 'time_call': timezone.now().isoformat(),
            'answered': True, 'callback_requested': True,
        }, context={'request': request})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        call = serializer.save()
        CallRegister.objects.create(comment='Altra', user=self.user)
        result = CallRegisterFilter({'incident': str(incident.id)}, queryset=CallRegister.objects.all()).qs
        self.assertEqual(set(result), {call, unanswered})
        self.assertIsNotNone(Incident.objects.get(pk=incident.pk).first_response_at)
        self.assertIsNotNone(call.callback_task)
        self.assertIn(call.callback_task, incident.tasks.all())
        # Demanar que el truquin en modificar la trucada també crea la tasca, un sol cop
        for _ in range(2):
            update = CallRegisterSerializer(unanswered, data={'callback_requested': True}, partial=True, context={'request': request})
            self.assertTrue(update.is_valid(), update.errors)
            update.save()
        unanswered.refresh_from_db()
        self.assertIsNotNone(unanswered.callback_task)
        self.assertEqual(incident.tasks.count(), 2)

    def test_call_from_client_is_inbound_and_not_first_response(self):
        """Check that a call where the client contacted us is inbound and does not answer the incident."""
        from coredata.models import CallRegister
        from coredata.serializers import CallRegisterSerializer
        from notification.models import Incident
        incident = self.incident(self.create_incident())
        serializer = CallRegisterSerializer(data={
            'incident': incident.id, 'comment': 'Truca el client', 'time_call': timezone.now().isoformat(),
            'answered': True, 'contacted_by_client': True, 'direction': 'outbound',
        }, context={'request': mock.Mock(user=self.user)})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        call = serializer.save()
        self.assertEqual(call.direction, CallRegister.DIRECTION_INBOUND)
        self.assertIsNone(Incident.objects.get(pk=incident.pk).first_response_at)
        # Una actualització parcial que no torna a enviar el contacte del client la manté entrant
        update = CallRegisterSerializer(call, data={'direction': 'outbound'}, partial=True, context={'request': mock.Mock(user=self.user)})
        self.assertTrue(update.is_valid(), update.errors)
        self.assertEqual(update.save().direction, CallRegister.DIRECTION_INBOUND)

    def test_purged_incident_keeps_calls(self):
        """Check that purging an incident keeps its calls in the call history."""
        from coredata.models import CallRegister
        incident = self.incident(self.create_incident())
        from notification.models import Incident
        call = CallRegister.objects.create(incident=incident, comment='Truca', user=self.user)
        # Només es poden purgar les incidències fora del període de retenció
        Incident.objects.filter(pk=incident.pk).update(created_at=timezone.now() - datetime.timedelta(days=365 * 30))
        Incident.objects.get(pk=incident.pk).delete()
        call.refresh_from_db()
        self.assertIsNone(call.incident_id)

    def test_compliance_report_counts_form_calls(self):
        """Check that the compliance report counts calls registered with the call form fields."""
        from coredata.models import CallRegister
        from statistics.utils.report_incident_compliance_service import generate_incident_compliance_report
        now = timezone.now()
        base = {'user': self.user, 'contacted_by_client': True, 'direction': CallRegister.DIRECTION_INBOUND}
        CallRegister.objects.create(call_start=now, answered=True, wait_time=2, **base)
        CallRegister.objects.create(call_start=now, answered=True, wait_time=5, transfered_to_name='Oficina', **base)
        CallRegister.objects.create(call_start=now, abandoned_call=True, **base)
        CallRegister.objects.create(call_start=now, channel='EMAIL', answered=True, **base)
        CallRegister.objects.create(call_start=now, answered=True, user=self.user)  # sortint
        # Registre antic marcat com a contacte del client però desat com a sortint, atès i sense espera coneguda
        CallRegister.objects.create(call_start=now, answered=True, user=self.user, contacted_by_client=True)
        # Entrant sense cap data informada: es fa servir la de creació
        CallRegister.objects.create(user=self.user, direction=CallRegister.DIRECTION_INBOUND)
        saved = {}
        with mock.patch('statistics.utils.report_incident_compliance_service.save_report',
                        side_effect=lambda content, **kwargs: saved.setdefault('wb', content) and 1):
            today = timezone.localdate().isoformat()
            generate_incident_compliance_report(mock.Mock(data={'date_range': [today, today]}), None, None)
        sheet = saved['wb'].worksheets[-1]
        values = [row[1] for row in sheet.iter_rows(min_row=2, values_only=True)]
        # Entrants, ateses, abandonades, ateses en menys de 3 minuts, %, espera mitjana, transferides
        self.assertEqual(values[:3], [5, 3, 1])
        self.assertEqual(values[3], 1)
        self.assertEqual(values[4], 33.33)
        self.assertEqual(values[5], 210)
        self.assertEqual(values[6], 1)

    def test_call_without_incident_permission_does_not_touch_incident(self):
        """Check that a user without change_incident cannot add tasks or first response to the incident."""
        from coredata.serializers import CallRegisterSerializer
        from notification.models import Incident
        incident = self.incident(self.create_incident())
        agent = User.objects.create_user(username='agent', password='x')
        serializer = CallRegisterSerializer(data={
            'incident': incident.id, 'comment': 'Truca', 'time_call': timezone.now().isoformat(),
            'answered': True, 'callback_requested': True,
        }, context={'request': mock.Mock(user=agent)})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        call = serializer.save()
        self.assertIsNotNone(call.callback_task)
        self.assertEqual(incident.tasks.count(), 0)
        self.assertIsNone(Incident.objects.get(pk=incident.pk).first_response_at)

    def test_recording_url_only_accepts_web_links(self):
        """Check that the recording link only accepts http or https addresses."""
        from coredata.serializers import CallRegisterSerializer
        request = mock.Mock(user=self.user)
        for url, valid in (('javascript:alert(1)', False), ('https://example.com/a.mp3', True)):
            serializer = CallRegisterSerializer(data={'comment': 'Truca', 'recording_url': url}, context={'request': request})
            self.assertEqual(serializer.is_valid(), valid, url)

    @mock.patch('notification.utils.staff_email.send_staff_email', side_effect=Exception('SMTP'))
    def test_receipt_email_error_keeps_document(self, send_email):
        """Check that a failed email returns a warning and keeps the generated receipt."""
        from notification.utils.incident_utils import ReceiptEmailError, send_receipt
        incident = self.incident(self.create_incident(contact_email='abonat@example.com'))
        with mock.patch('notification.utils.incident_utils.generate_receipt') as generate:
            generate.return_value = (mock.Mock(document_name='justificant.pdf'), b'%PDF')
            with self.assertRaises(ReceiptEmailError):
                send_receipt(incident)
        generate.assert_called_once()
        incident.refresh_from_db()
        self.assertIsNone(incident.receipt_sent_at)

    def test_legacy_working_days_keep_input_type(self):
        """Check that claim requests and daily documents still get a datetime when they pass one."""
        import datetime
        from claimrequest.serializers.claim_request_save_serializer import add_working_days as claim_add
        from statistics.utils.daily_document_service import add_working_days as daily_add
        start = datetime.datetime(2026, 10, 23, 10, 30)  # divendres
        for add in (claim_add, daily_add):
            self.assertEqual(add(start, 1), datetime.datetime(2026, 10, 26, 10, 30))
            self.assertEqual(add(start.date(), 1), datetime.date(2026, 10, 26))

    def test_blocking_incident_on_contract(self):
        """Check that an open incident of a blocking type is exposed for the contract."""
        from contract.models import Contract
        from notification.models import Incident
        from notification.utils.incident_utils import blocking_incident
        contract = Contract.objects.bulk_create([Contract(token='C-TEST')])[0]
        self.business_type.blocks_commercial = True
        self.business_type.save()
        incident = self.incident(self.create_incident(contract=contract.id))
        self.assertEqual(blocking_incident(contract), incident)
        Incident.objects.filter(pk=incident.pk).update(status=self.closed_status)
        self.assertIsNone(blocking_incident(contract))


class TestIncidentSacLawChanges(IncidentTestBase):
    """Referència de verificació, dates, resolució, interacció, valoració i enviament del justificant en dos passos."""

    def setUp(self):
        super().setUp()
        self.business_type.is_customer_service = True
        self.business_type.save()

    def test_reference_is_unique_alphanumeric_and_read_only(self):
        """Check that each incident gets a random alphanumeric reference that the client cannot set."""
        first = self.incident(self.create_incident(reference='FALSE12345'))
        second = self.incident(self.create_incident())
        self.assertRegex(first.reference, r'^[A-HJ-NP-Z2-9]{10}$')
        self.assertNotEqual(first.reference, 'FALSE12345')
        self.assertNotEqual(first.reference, second.reference)

    def test_claim_date_is_stored_and_resolution_sets_resolved_at(self):
        """Check the claim date, that a resolution stamps the resolution date and closing the closing date."""
        claim = timezone.now() - datetime.timedelta(days=3)
        incident = self.incident(self.create_incident(claim_date=claim.isoformat()))
        self.assertEqual(incident.claim_date, claim)
        self.assertIsNone(incident.resolved_at)
        response = self.client.post(f'{INCIDENT_URL}{incident.id}/resolve/', {'resolution': 'Resolt'}, format='json')
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.resolution, 'Resolt')
        self.assertIsNotNone(incident.resolved_at)
        self.assertIsNone(incident.closed_at)
        self.client.patch(f'{INCIDENT_URL}{incident.id}/', {'status': self.closed_status.id}, format='json')
        incident.refresh_from_db()
        self.assertIsNotNone(incident.closed_at)

    def test_resolve_requires_text(self):
        """Check that an empty resolution is rejected."""
        incident = self.incident(self.create_incident())
        response = self.client.post(f'{INCIDENT_URL}{incident.id}/resolve/', {'resolution': '  '}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_interaction_records_observation_and_first_response_only_for_customer_service(self):
        """Check that an interaction is saved as an observation and sets the first response on SAC types."""
        sac = self.incident(self.create_incident())
        response = self.client.post(f'{INCIDENT_URL}{sac.id}/interaction/', {'observation': 'Trucat'}, format='json')
        self.assertEqual(response.status_code, 201)
        sac.refresh_from_db()
        self.assertIsNotNone(sac.first_response_at)
        self.assertEqual(sac.observations.count(), 1)
        general = self.incident(self.create_incident(type=self.natural_type.id))
        self.client.post(f'{INCIDENT_URL}{general.id}/interaction/', {'observation': 'Nota'}, format='json')
        general.refresh_from_db()
        self.assertIsNone(general.first_response_at)

    def test_rating_rules(self):
        """Check that only resolved customer-service incidents can be rated, from 1 to 5."""
        incident = self.incident(self.create_incident())
        url = f'{INCIDENT_URL}{incident.id}/rate/'
        self.assertEqual(self.client.post(url, {'rating': 4}, format='json').status_code, 400)
        self.client.post(f'{INCIDENT_URL}{incident.id}/resolve/', {'resolution': 'Ok'}, format='json')
        self.assertEqual(self.client.post(url, {'rating': 6}, format='json').status_code, 400)
        self.assertEqual(self.client.post(url, {'rating': 4, 'comment': 'Bé'}, format='json').status_code, 200)
        incident.refresh_from_db()
        self.assertEqual((incident.rating, incident.rating_comment), (4, 'Bé'))
        self.assertIsNotNone(incident.rated_at)
        general = self.incident(self.create_incident(type=self.natural_type.id))
        self.client.post(f'{INCIDENT_URL}{general.id}/resolve/', {'resolution': 'Ok'}, format='json')
        self.assertEqual(self.client.post(f'{INCIDENT_URL}{general.id}/rate/', {'rating': 4}, format='json').status_code, 400)

    def test_send_receipt_needs_confirmation(self):
        """Check that the receipt is only sent with an explicit confirmation."""
        incident = self.incident(self.create_incident())
        with mock.patch('notification.utils.incident_utils.send_receipt', return_value=True) as sender:
            self.assertEqual(self.client.post(f'{INCIDENT_URL}{incident.id}/send-receipt/', {}, format='json').status_code, 400)
            sender.assert_not_called()
            response = self.client.post(f'{INCIDENT_URL}{incident.id}/send-receipt/', {'confirm': True}, format='json')
            self.assertEqual(response.status_code, 200)
            sender.assert_called_once()

    def test_receipt_shows_reference_and_dates(self):
        """Check that the receipt includes the verification code and the claim, resolution and closing dates."""
        from notification.utils.incident_utils import build_receipt_html, format_reference
        incident = self.incident(self.create_incident(claim_date=timezone.now().isoformat()))
        self.client.post(f'{INCIDENT_URL}{incident.id}/resolve/', {'resolution': 'Ok'}, format='json')
        incident.refresh_from_db()
        html = build_receipt_html(incident)
        self.assertIn(format_reference(incident.reference), html)
        with translation.override(settings.LANGUAGE_CODE):
            self.assertIn(str(_('Resolution date')), html)

    def test_interaction_appears_on_receipt_but_internal_note_does_not(self):
        """Check that the receipt timeline includes interactions but not internal observations."""
        from notification.models import IncidentObservation
        from notification.utils.incident_utils import build_receipt_html
        incident = self.incident(self.create_incident())
        self.client.post(f'{INCIDENT_URL}{incident.id}/interaction/', {'observation': 'TEXT-INTERACCIO'}, format='json')
        IncidentObservation.objects.create(incident=incident, observation='NOTA-INTERNA', user=self.user)
        html = build_receipt_html(incident)
        self.assertIn('TEXT-INTERACCIO', html)
        self.assertNotIn('NOTA-INTERNA', html)
        IncidentObservation.objects.filter(observation='TEXT-INTERACCIO').update(is_active=False)
        self.assertNotIn('TEXT-INTERACCIO', build_receipt_html(incident))

    def test_rating_rejects_fractions_and_booleans(self):
        """Check that only whole numbers from 1 to 5 are accepted as a rating."""
        incident = self.incident(self.create_incident())
        self.client.post(f'{INCIDENT_URL}{incident.id}/resolve/', {'resolution': 'Ok'}, format='json')
        url = f'{INCIDENT_URL}{incident.id}/rate/'
        for value in (4.9, True, '4.9', None, 0, '²'):
            self.assertEqual(self.client.post(url, {'rating': value}, format='json').status_code, 400, value)
        self.assertEqual(self.client.post(url, {'rating': '4'}, format='json').status_code, 200)

    def test_resolve_rejects_invalid_date_and_logs_date_change(self):
        """Check that an impossible date returns 400 and that a date-only change is logged."""
        from logger.models import LogIncidentChange
        incident = self.incident(self.create_incident())
        url = f'{INCIDENT_URL}{incident.id}/resolve/'
        self.assertEqual(self.client.post(url, {'resolution': 'Ok', 'resolved_at': '2026-02-30T10:00:00'}, format='json').status_code, 400)
        self.client.post(url, {'resolution': 'Ok', 'resolved_at': '2026-02-27T10:00:00+01:00'}, format='json')
        self.client.post(url, {'resolution': 'Ok', 'resolved_at': '2026-02-28T10:00:00+01:00'}, format='json')
        self.assertEqual(LogIncidentChange.objects.filter(object_id=incident.id, field='resolved_at').count(), 2)

    def test_change_actions_need_change_permission(self):
        """Check that resolve, rate and interaction need change_incident, not just add_incident."""
        incident = self.incident(self.create_incident())
        adder = User.objects.create_user(username='nomesalta', password='x')
        adder.user_permissions.add(*Permission.objects.filter(content_type__app_label='notification', codename__in=['add_incident', 'view_incident']))
        client = APIClient()
        client.force_authenticate(adder)
        for action, payload in (('resolve', {'resolution': 'x'}), ('interaction', {'observation': 'x'}), ('rate', {'rating': 3})):
            self.assertEqual(client.post(f'{INCIDENT_URL}{incident.id}/{action}/', payload, format='json').status_code, 403, action)


class TestIncidentReports(IncidentTestBase):
    """Informes d'evidències per a l'avaluació i l'auditoria (Excel i PDF)."""

    def setUp(self):
        super().setUp()
        self.business_type.is_customer_service = True
        self.business_type.save()
        first = self.incident(self.create_incident())
        self.client.post(f'{INCIDENT_URL}{first.id}/interaction/', {'observation': 'Trucat a l\'abonat'}, format='json')
        self.client.post(f'{INCIDENT_URL}{first.id}/resolve/', {'resolution': 'Resolt'}, format='json')
        self.client.post(f'{INCIDENT_URL}{first.id}/rate/', {'rating': 5, 'comment': 'Perfecte'}, format='json')
        self.incident(self.create_incident(name='Segona', type=self.natural_type.id))

    def queryset(self):
        from notification.models import Incident
        return Incident.objects.filter(is_active=True)

    def test_every_report_builds_in_excel_and_pdf(self):
        """Check that all the reports render without errors in both formats."""
        from notification.utils.incident_reports import FORMATS, REPORT_KINDS, render_report
        for kind in REPORT_KINDS:
            for fmt in FORMATS:
                try:
                    content, extension = render_report(kind, fmt, self.queryset(), user=self.user, query_params={'search': 'x'})
                except Exception as error:
                    self.fail(f'{kind}/{fmt}: {type(error).__name__}')
                self.assertEqual(extension, fmt)
                self.assertTrue(content.startswith(b'%PDF') if fmt == 'pdf' else content[:2] == b'PK', (kind, fmt))

    def test_audit_reports_are_available_from_the_reports_page(self):
        """Check that every audit report is registered, generated and saved from the reports page."""
        from notification.utils.incident_reports import REPORT_KINDS
        from statistics.models import AvailableReport
        from statistics.utils.report_incident_audit_service import AUDIT_GENERATORS
        from statistics.tasks import execute_report
        today = timezone.localdate().isoformat()
        for kind in REPORT_KINDS:
            function_name = f'incident_audit_{kind}_report'
            available = AvailableReport.objects.get(function_name=function_name)
            self.assertTrue(available.allow_pdf_export)
            self.assertIn('date_range', available.required_fields)
            self.assertIn(function_name, AUDIT_GENERATORS)
            document_id, filename = execute_report(function_name, {'date_range': [today, today], 'name': available.name})
            self.assertTrue(document_id, kind)
            self.assertTrue(filename.endswith('.xlsx'), kind)

    def test_audit_report_filters_by_date_range(self):
        """Check that only the managements registered in the date range are included."""
        from statistics.utils.report_incident_audit_service import AUDIT_GENERATORS
        saved = {}
        generator = AUDIT_GENERATORS['incident_audit_registry_report']
        with mock.patch('statistics.utils.report_incident_audit_service.save_report',
                        side_effect=lambda content, **kwargs: saved.setdefault('wb', content) and 1):
            today = timezone.localdate()
            generator(mock.Mock(data={'date_range': [today.isoformat(), today.isoformat()]}), None, None)
            self.assertEqual(saved['wb'].worksheets[0].max_row - 1, 2)
            saved.clear()
            old = (today - datetime.timedelta(days=30)).isoformat()
            generator(mock.Mock(data={'date_range': [old, old]}), None, None)
            self.assertEqual(saved['wb'].worksheets[0].max_row - 1, 0)

    @override_settings(LANGUAGE_CODE='en')
    def test_satisfaction_summary_counts_only_customer_service(self):
        """Check the average rating, the response rate and that non-SAC types are left out."""
        from notification.utils.incident_reports import build_report
        report = build_report('satisfaction', self.queryset(), self.user)
        summary = dict(report.summary)
        self.assertEqual(len(report.rows), 1)
        self.assertEqual(summary['Average rating'], '5.0 / 5')
        self.assertEqual(summary['Rating rate'], '100.0 %')

    @override_settings(LANGUAGE_CODE='en')
    def test_compliance_and_indicators_totals(self):
        """Check the compliance summary and that the indicators add up to the total."""
        from notification.utils.incident_reports import build_report
        compliance = dict(build_report('compliance', self.queryset(), self.user).summary)
        self.assertEqual(compliance['Total managements'], 2)
        indicators = build_report('indicators', self.queryset(), self.user)
        by_type = [row for row in indicators.rows if row[0] == 'By type']
        self.assertEqual(sum(row[2] for row in by_type), 2)

    def test_tracking_and_traceability_include_interactions(self):
        """Check that the interaction text reaches the tracking and traceability reports."""
        from notification.utils.incident_reports import build_report
        tracking = build_report('tracking', self.queryset(), self.user)
        self.assertEqual(tracking.rows[0][6], 1)
        trace = build_report('traceability', self.queryset(), self.user)
        self.assertTrue(any('Trucat a l\'abonat' in row[3] for row in trace.rows))

    def test_export_endpoint_validates_report_and_format(self):
        """Check that the export endpoint rejects unknown reports or formats and accepts the valid ones."""
        with mock.patch('notification.tasks.export_incidents_csv_task.apply_async'):
            url = f'{INCIDENT_URL}export/excel/'
            self.assertEqual(self.client.get(url, {'report': 'nope'}).status_code, 400)
            self.assertEqual(self.client.get(url, {'report': 'compliance', 'file_format': 'doc'}).status_code, 400)
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.get(url, {'report': 'compliance', 'file_format': 'pdf'})
            self.assertEqual(response.status_code, 202)
