"""Tests der internen API fuer den Claude-Connector yoga-mcp (api/mcp_views.py)."""
from datetime import date, datetime, time, timedelta

from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from course.cancellation import SWISS_TZ
from course.models import Booking, BookingCancellation, Category, Courses, WaitlistEntry
from users.models import PurchaseTransaction

KEY = 'test-mcp-key-0123456789'
TODAY = timezone.localdate(timezone=SWISS_TZ)


def _user(username, first, last, email, credits=0, phone=''):
    user = User.objects.create_user(username=username, email=email, first_name=first, last_name=last)
    user.credits.number = credits
    user.credits.save()
    user.profile.phone = phone
    user.profile.save()
    return user


def _course(category, days, start=time(18, 0), places=7, name=None, topic=None, booked=()):
    course = Courses.objects.create(
        name=name or f'{category.name} Kurs', topic=topic or f'{category.name} Thema',
        category=category, date=TODAY + timedelta(days=days), start=start, duration=1,
        capacity=places - len(booked))
    for user in booked:
        Booking.objects.create(user=user, course=course)
    return course


@override_settings(MCP_API_KEY=KEY, MCP_ACTOR_USERNAME='')
class McpApiBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.yoga = Category.objects.create(name='Yoga')
        cls.pilates = Category.objects.create(name='Pilates')
        cls.mamifit = Category.objects.create(name='MamiFit')
        cls.anna = _user('anna', 'Anna', 'Muster', 'anna@example.com', credits=3, phone='+41791111111')
        cls.berta = _user('berta', 'Berta', 'Beispiel', 'berta@example.com', credits=0)
        cls.anja = _user('anja', 'Anja', 'Muster', 'anja@example.com', credits=1)
        # MamiFit: alter Kurs, juengster Kurs (Vorlage) mit 2 Buchungen, 4 Plaetze gesamt
        cls.mami_old = _course(cls.mamifit, -10, name='MamiFit alt', topic='alt', places=9)
        cls.mami_new = _course(cls.mamifit, 5, start=time(9, 30), name='MamiFit nach der Geburt',
                               topic='MamiFit nach der Geburt', places=4, booked=[cls.anna, cls.berta])
        cls.mami_cancelled = _course(cls.mamifit, 9, name='MamiFit abgesagt', places=6)
        cls.mami_cancelled.is_cancelled = True
        cls.mami_cancelled.cancelled_at = timezone.now()
        cls.mami_cancelled.save()
        cls.pilates_course = _course(cls.pilates, 2, start=time(12, 0), places=7, booked=[cls.anna])

    def get(self, path, key=KEY, **headers):
        if key is not None:
            headers['HTTP_X_API_KEY'] = key
        return self.client.get(f'/api/mcp/{path}', **headers)

    def post(self, path, body, key=KEY):
        return self.client.post(f'/api/mcp/{path}', body, content_type='application/json',
                                HTTP_X_API_KEY=key)


class AccessTest(McpApiBase):
    def test_ohne_key_gesperrt(self):
        self.assertEqual(self.get('categories/', key=None).status_code, 403)

    def test_falscher_key_gesperrt(self):
        self.assertEqual(self.get('categories/', key='falsch').status_code, 403)

    def test_workbench_key_oeffnet_nichts(self):
        with self.settings(WORKBENCH_API_KEY='wb-key'):
            self.assertEqual(self.get('categories/', key='wb-key').status_code, 403)

    def test_ohne_konfigurierten_key_fail_closed(self):
        with self.settings(MCP_API_KEY=''):
            self.assertEqual(self.get('categories/', key='').status_code, 403)

    def test_ueber_traefik_gesperrt_trotz_key(self):
        response = self.get('categories/', HTTP_X_FORWARDED_FOR='203.0.113.9')
        self.assertEqual(response.status_code, 403)

    def test_schreiben_ohne_key_gesperrt(self):
        response = self.post('courses/create/', {'category': 'Yoga', 'date': str(TODAY), 'start': '18:00'},
                             key='falsch')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Courses.objects.filter(category=self.yoga).count(), 0)

    def test_mit_key_ok(self):
        self.assertEqual(self.get('categories/').status_code, 200)


class ReadTest(McpApiBase):
    def test_kategorien_mit_vorlage(self):
        data = self.get('categories/').json()
        mami = next(c for c in data['categories'] if c['name'] == 'MamiFit')
        self.assertEqual(mami['courses_total'], 3)
        self.assertEqual(mami['courses_upcoming'], 1)
        template = mami['template']
        self.assertEqual(template['source_course_id'], self.mami_new.pk)  # abgesagter zaehlt nicht
        self.assertEqual(template['places'], 4)  # 2 frei + 2 gebucht
        self.assertEqual(template['usual_start'], '09:30')
        yoga = next(c for c in data['categories'] if c['name'] == 'Yoga')
        self.assertIsNone(yoga['template'])

    def test_kurse_nach_kategorie_und_status(self):
        data = self.get('courses/?category=mamifit&status=active').json()
        self.assertEqual([c['id'] for c in data['courses']], [self.mami_old.pk, self.mami_new.pk])
        data = self.get('courses/?category=MamiFit&status=cancelled').json()
        self.assertEqual([c['id'] for c in data['courses']], [self.mami_cancelled.pk])
        self.assertEqual(data['courses'][0]['free'], 0)
        self.assertEqual(data['courses'][0]['status_label'], 'abgesagt')
        data = self.get('courses/?status=planned').json()
        self.assertEqual({c['id'] for c in data['courses']}, {self.mami_new.pk, self.pilates_course.pk})

    def test_kurs_zahlen(self):
        data = self.get(f'courses/?date_from={TODAY}&date_to={TODAY + timedelta(days=5)}').json()
        row = next(c for c in data['courses'] if c['id'] == self.mami_new.pk)
        self.assertEqual((row['booked'], row['free'], row['places_total']), (2, 2, 4))
        self.assertEqual((row['start'], row['end']), ('09:30', '10:30'))
        self.assertTrue(row['admin_url'].startswith('https://kurse.mileja.ch/admin/'))

    def test_unbekannte_kategorie(self):
        response = self.get('courses/?category=Zumba')
        self.assertEqual(response.status_code, 404)
        self.assertIn('MamiFit', response.json()['available'])

    def test_ungueltige_parameter(self):
        self.assertEqual(self.get('courses/?status=bla').status_code, 400)
        self.assertEqual(self.get('courses/?date_from=12.08.2026').status_code, 400)
        self.assertEqual(self.get('courses/?limit=9999').status_code, 400)
        self.assertEqual(self.get('courses/?date_from=2026-12-10&date_to=2026-12-01').status_code, 400)

    def test_kursdetail_ohne_telefon(self):
        BookingCancellation.objects.create(course=self.mami_new, user=self.anja,
                                           kind=BookingCancellation.LATE, credit_refunded=False)
        WaitlistEntry.objects.create(course=self.mami_new, user=self.anja)
        data = self.get(f'courses/{self.mami_new.pk}/').json()
        self.assertEqual({b['customer']['email'] for b in data['bookings']},
                         {'anna@example.com', 'berta@example.com'})
        self.assertEqual(data['cancellations'][0]['kind'], 'late')
        self.assertEqual(data['waitlist'][0]['status'], 'waiting')
        self.assertNotIn('+41791111111', str(data))
        self.assertEqual(self.get('courses/999999/').status_code, 404)

    def test_kundinnen_suche_braucht_filter(self):
        self.assertEqual(self.get('customers/').status_code, 400)

    def test_kundinnen_mit_credits(self):
        WaitlistEntry.objects.create(course=self.pilates_course, user=self.anja)
        data = self.get('customers/?min_credits=1').json()
        by_mail = {c['email']: c for c in data['customers']}
        self.assertEqual(set(by_mail), {'anna@example.com', 'anja@example.com'})
        self.assertEqual(by_mail['anja@example.com']['reserved_for_waitlist'], 1)
        self.assertEqual(by_mail['anja@example.com']['available_credits'], 0)
        self.assertEqual(by_mail['anna@example.com']['upcoming_bookings'], 2)
        self.assertNotIn('phone', by_mail['anna@example.com'])

    def test_kundinnen_suche_name(self):
        data = self.get('customers/?q=muster').json()
        self.assertEqual(data['total_matches'], 2)

    def test_kundin_detail_per_mail_und_name(self):
        data = self.get('customers/ANNA@example.com/').json()
        self.assertEqual(data['phone'], '+41791111111')
        self.assertEqual(data['credits'], 3)
        self.assertEqual(len(data['upcoming_bookings']), 2)
        self.assertEqual(self.get('customers/Berta Beispiel/').json()['id'], self.berta.pk)

    def test_kundin_mehrdeutig(self):
        response = self.get('customers/Muster/')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(len(response.json()['candidates']), 2)
        self.assertEqual(self.get('customers/niemand@example.com/').status_code, 404)

    def test_kauftransaktionen(self):
        PurchaseTransaction.objects.create(user=self.anna, number=5, status='final', date=TODAY)
        PurchaseTransaction.objects.create(user=self.anna, number=10, status='pending', date=TODAY)
        PurchaseTransaction.objects.create(user=self.berta, number=1, status='final',
                                           date=TODAY - timedelta(days=40))
        credits_before = User.objects.get(pk=self.anna.pk).credits.number
        data = self.get(f'purchases/?date_from={TODAY - timedelta(days=7)}').json()
        self.assertEqual(data['total_matches'], 2)
        self.assertEqual(data['summary_by_status']['final'], {'transactions': 1, 'credits': 5})
        data = self.get('purchases/?customer=berta@example.com&status=final').json()
        self.assertEqual([p['credits'] for p in data['purchases']], [1])
        self.assertEqual(self.get('purchases/?status=bezahlt').status_code, 400)
        # Lesen veraendert keine Credits
        self.assertEqual(User.objects.get(pk=self.anna.pk).credits.number, credits_before)

    def test_summen_ueber_mehrere_tage(self):
        # Regression: order_by vor values().annotate() gruppierte pro Datensatz
        for days, number, state in ((0, 5, 'final'), (1, 10, 'final'), (2, 1, 'final'), (3, 5, 'pending')):
            PurchaseTransaction.objects.create(user=self.anna, number=number, status=state,
                                               date=TODAY - timedelta(days=days))
        data = self.get(f'purchases/?date_from={TODAY - timedelta(days=7)}').json()
        self.assertEqual(data['summary_by_status'], {'final': {'transactions': 3, 'credits': 16},
                                                     'pending': {'transactions': 1, 'credits': 5}})
        for minutes, user in ((1, self.anja), (2, self.berta)):
            entry = BookingCancellation.objects.create(course=self.mami_new, user=user,
                                                       kind=BookingCancellation.LATE, credit_refunded=False)
            entry.cancelled_at = timezone.now() - timedelta(minutes=minutes)
            entry.save()
        data = self.get(f'cancellations/?date_from={TODAY - timedelta(days=1)}').json()
        self.assertEqual(data['summary_by_kind'], {'late': 2})

    def test_abmeldungen(self):
        BookingCancellation.objects.create(course=self.mami_new, user=self.anja,
                                           kind=BookingCancellation.EARLY, credit_refunded=True)
        old = BookingCancellation.objects.create(course=self.mami_old, user=self.berta,
                                                 kind=BookingCancellation.LATE, credit_refunded=False)
        old.cancelled_at = timezone.now() - timedelta(days=30)
        old.save()
        data = self.get('cancellations/?kind=late').json()
        self.assertEqual(data['total_matches'], 1)
        self.assertEqual(data['cancellations'][0]['course']['id'], self.mami_old.pk)
        data = self.get(f'cancellations/?date_from={TODAY - timedelta(days=2)}').json()
        self.assertEqual(data['summary_by_kind'], {'early': 1})
        self.assertEqual(self.get('cancellations/?kind=bla').status_code, 400)


class CreateTest(McpApiBase):
    def test_anlegen_mit_vorlage(self):
        target = TODAY + timedelta(days=20)
        response = self.post('courses/create/', {'category': 'MamiFit', 'date': str(target),
                                                 'start': '10:45'})
        self.assertEqual(response.status_code, 201, response.content)
        created = response.json()['created']
        course = Courses.objects.get(pk=created['id'])
        self.assertEqual((course.name, course.topic, course.duration, course.capacity),
                         ('MamiFit nach der Geburt', 'MamiFit nach der Geburt', 1, 4))
        self.assertEqual((course.date, course.start), (target, time(10, 45)))
        self.assertFalse(course.is_cancelled)
        self.assertEqual(response.json()['template']['source_course_id'], self.mami_new.pk)

    def test_anlegen_mit_ueberschreiben(self):
        response = self.post('courses/create/', {
            'category': 'pilates', 'date': str(TODAY + timedelta(days=3)), 'start': '17:30',
            'name': 'Pilates in der Schwangerschaft', 'places': 5, 'duration_hours': 2})
        self.assertEqual(response.status_code, 201, response.content)
        course = Courses.objects.get(pk=response.json()['created']['id'])
        self.assertEqual((course.name, course.capacity, course.duration),
                         ('Pilates in der Schwangerschaft', 5, 2))

    def test_ohne_vorlage_braucht_felder(self):
        body = {'category': 'Yoga', 'date': str(TODAY + timedelta(days=3)), 'start': '18:00'}
        response = self.post('courses/create/', body)
        self.assertEqual(response.status_code, 400)
        self.assertIn('name', response.json()['error'])
        body.update(name='Yoga Abend', topic='Yin', duration_hours=1, places=8)
        self.assertEqual(self.post('courses/create/', body).status_code, 201)

    def test_validierung(self):
        base = {'category': 'MamiFit', 'start': '18:00'}
        cases = [
            {**base, 'date': str(TODAY - timedelta(days=1))},
            {**base, 'date': str(TODAY + timedelta(days=900))},
            {**base, 'date': 'morgen'},
            {**base, 'date': str(TODAY), 'start': '25:00'},
            {**base, 'date': str(TODAY), 'places': 0},
            {**base, 'date': str(TODAY), 'places': 500},
            {**base, 'date': str(TODAY), 'name': 'x' * 101},
            {'date': str(TODAY), 'start': '18:00'},
        ]
        before = Courses.objects.count()
        for body in cases:
            with self.subTest(body=body):
                self.assertEqual(self.post('courses/create/', body).status_code, 400)
        self.assertEqual(Courses.objects.count(), before)

    def test_dublette(self):
        body = {'category': 'MamiFit', 'date': str(self.mami_new.date), 'start': '09:30'}
        response = self.post('courses/create/', body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['existing'][0]['id'], self.mami_new.pk)
        body['allow_duplicate'] = True
        self.assertEqual(self.post('courses/create/', body).status_code, 201)

    def test_admin_verlauf_mit_actor(self):
        User.objects.create_user(username='admin', is_staff=True)
        with self.settings(MCP_ACTOR_USERNAME='admin'):
            response = self.post('courses/create/', {'category': 'MamiFit',
                                                     'date': str(TODAY + timedelta(days=4)),
                                                     'start': '18:00'})
        entry = LogEntry.objects.get(object_id=str(response.json()['created']['id']))
        self.assertEqual(entry.action_flag, ADDITION)
        self.assertIn('yoga-mcp', entry.change_message)


class CancelTest(McpApiBase):
    def test_vorschau_aendert_nichts(self):
        response = self.post(f'courses/{self.mami_new.pk}/cancel/', {})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['preview'])
        self.assertEqual({p['email'] for p in data['would_refund']},
                         {'anna@example.com', 'berta@example.com'})
        # confirm muss echtes true sein, nicht "true"
        self.assertTrue(self.post(f'courses/{self.mami_new.pk}/cancel/', {'confirm': 'true'}).json()['preview'])
        self.mami_new.refresh_from_db()
        self.assertFalse(self.mami_new.is_cancelled)
        self.assertEqual(self.mami_new.bookings.count(), 2)
        self.assertEqual(len(mail.outbox), 0)

    def test_absagen(self):
        User.objects.create_user(username='admin', first_name='Admin', is_staff=True)
        with self.settings(MCP_ACTOR_USERNAME='admin'):
            response = self.post(f'courses/{self.mami_new.pk}/cancel/', {'confirm': True})
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data['cancelled']['status'], 'cancelled')
        refunds = {r['email']: (r['credits_before'], r['credits_after']) for r in data['refunds']}
        self.assertEqual(refunds, {'anna@example.com': (3, 4), 'berta@example.com': (0, 1)})
        self.assertEqual(data['mails_sent'], 2)
        self.assertTrue(data['summary_sent'])
        self.mami_new.refresh_from_db()
        self.assertTrue(self.mami_new.is_cancelled)
        self.assertEqual(self.mami_new.bookings.count(), 0)
        self.assertEqual(User.objects.get(pk=self.anna.pk).credits.number, 4)
        self.assertEqual(len(mail.outbox), 3)  # 2 Kundinnen + Zusammenfassung
        self.assertEqual(BookingCancellation.objects.filter(
            course=self.mami_new, kind=BookingCancellation.COURSE_CANCELLED).count(), 2)
        self.assertTrue(LogEntry.objects.filter(object_id=str(self.mami_new.pk),
                                                action_flag=CHANGE).exists())
        # zweites Mal: Konflikt, keine weiteren Credits
        self.assertEqual(self.post(f'courses/{self.mami_new.pk}/cancel/', {'confirm': True}).status_code, 409)
        self.assertEqual(User.objects.get(pk=self.anna.pk).credits.number, 4)

    def test_vergangener_kurs(self):
        response = self.post(f'courses/{self.mami_old.pk}/cancel/', {'confirm': True})
        self.assertEqual(response.status_code, 400)
        self.mami_old.refresh_from_db()
        self.assertFalse(self.mami_old.is_cancelled)

    def test_unbekannter_kurs(self):
        self.assertEqual(self.post('courses/999999/cancel/', {'confirm': True}).status_code, 404)
