"""Protokoll der Abmeldungen (BookingCancellation): rechtzeitig vs. kurzfristig,
Verhalten bei der Kursabsage, Admin-Anzeige und POST/CSRF-Schutz."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from course.booking import cancel
from course.cancellation import SWISS_TZ, cancel_course
from course.models import Booking, BookingCancellation, Category, Courses
from users.models import Credits


def _course_starting_in(category, delta, capacity=5, name='MamiFit nach der Geburt'):
    start = timezone.localtime(timezone.now() + delta, SWISS_TZ)
    return Courses.objects.create(name=name, category=category, topic='Rückbildung',
                                  date=start.date(), start=start.time().replace(microsecond=0),
                                  capacity=capacity)


class Base(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name='MamiFit')
        self.soon = _course_starting_in(self.category, timedelta(hours=3))    # <24h
        self.later = _course_starting_in(self.category, timedelta(days=3))    # >24h
        self.anna = self._customer('anna', 'Anna', 1)
        self.berta = self._customer('berta', 'Berta', 1)
        self.admin = User.objects.create_superuser('team', 'team@example.com', 'pw',
                                                   first_name='Nina')

    def _customer(self, username, first_name, credits):
        user = User.objects.create_user(username, f'{username}@example.com', 'pw',
                                        first_name=first_name, last_name='Muster')
        Credits.objects.filter(user=user).update(number=credits)
        user.profile.phone = '+41791234567'  # sonst leitet RequirePhoneMiddleware um
        user.profile.save()
        return user

    def _book(self, user, course):
        course.capacity -= 1
        course.save(update_fields=['capacity'])
        return Booking.objects.create(user=user, course=course)

    def _credits(self, user):
        return Credits.objects.get(user=user).number


class SelfCancellationTest(Base):
    def test_early_cancellation_refunds_and_is_logged(self):
        booking = self._book(self.anna, self.later)
        log = cancel(self.anna, self.later.pk)

        self.assertEqual(log.kind, BookingCancellation.EARLY)
        self.assertTrue(log.credit_refunded)
        self.assertEqual(log.booked_at, booking.date)
        self.assertEqual(self._credits(self.anna), 2)
        self.assertFalse(Booking.objects.filter(pk=booking.pk).exists())
        self.later.refresh_from_db()
        self.assertEqual(self.later.capacity, 5)

    def test_late_cancellation_keeps_credit_charged_and_is_logged(self):
        self._book(self.anna, self.soon)
        log = cancel(self.anna, self.soon.pk)

        self.assertEqual(log.kind, BookingCancellation.LATE)
        self.assertFalse(log.credit_refunded)
        self.assertEqual(self._credits(self.anna), 1)
        self.soon.refresh_from_db()
        self.assertEqual(self.soon.capacity, 5)

    def test_without_booking_nothing_is_logged(self):
        self.assertIsNone(cancel(self.anna, self.later.pk))
        self.assertFalse(BookingCancellation.objects.exists())

    def test_view_requires_post(self):
        self._book(self.anna, self.later)
        self.client.force_login(self.anna)
        resp = self.client.get(reverse('cancel-booking'), {'course': self.later.pk})
        self.assertEqual(resp.status_code, 405)
        self.assertTrue(Booking.objects.filter(user=self.anna, course=self.later).exists())

    def test_post_without_csrf_token_is_rejected(self):
        self._book(self.anna, self.later)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.anna)
        for name in ('cancel-booking', 'create-booking', 'waitlist-join', 'waitlist-leave'):
            resp = client.post(reverse(name) + f'?course={self.later.pk}')
            self.assertEqual(resp.status_code, 403, name)
        self.assertTrue(Booking.objects.filter(user=self.anna, course=self.later).exists())

    def test_post_with_csrf_header_works(self):
        self._book(self.anna, self.later)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.anna)
        # Token so, wie ihn base.html per hx-headers mitschickt
        page = client.get(reverse('courses'))
        token = page.context['csrf_token']
        resp = client.post(reverse('cancel-booking') + f'?course={self.later.pk}',
                           {'filter': 'mamifit'}, HTTP_X_CSRFTOKEN=str(token))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'erfolgreich abgemeldet')
        self.assertFalse(Booking.objects.filter(user=self.anna, course=self.later).exists())


class CourseCancellationTest(Base):
    def test_late_canceller_gets_no_credit_when_course_is_cancelled(self):
        """Regel: wer sich kurzfristig abgemeldet hat, bezahlt den Credit auch,
        wenn der Kurs danach von uns abgesagt wird."""
        self._book(self.anna, self.soon)
        self._book(self.berta, self.soon)
        cancel(self.anna, self.soon.pk)            # kurzfristig: Credit weg
        self.assertEqual(self._credits(self.anna), 1)

        result = cancel_course(self.soon.pk, cancelled_by=self.admin)

        self.assertEqual(self._credits(self.anna), 1)   # keine Rueckerstattung
        self.assertEqual(self._credits(self.berta), 2)  # +1 Gutschrift
        self.assertEqual([u.username for u, _, _ in result.refunds], ['berta'])
        self.assertEqual([c.user.username for c in result.late_cancellations], ['anna'])

        logs = {c.user.username: c for c in BookingCancellation.objects.filter(course=self.soon)}
        self.assertEqual(logs['anna'].kind, BookingCancellation.LATE)
        self.assertEqual(logs['berta'].kind, BookingCancellation.COURSE_CANCELLED)
        self.assertTrue(logs['berta'].credit_refunded)
        self.assertEqual(logs['berta'].cancelled_by, self.admin)

        summary = next(m for m in mail.outbox if m.subject.startswith('Kurs abgesagt'))
        self.assertIn('Kurzfristig abgemeldet', summary.body)
        self.assertIn('Anna Muster', summary.body)
        self.assertIn('Anna Muster', summary.alternatives[0][0])


class AdminTest(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)

    def test_course_page_shows_cancellations_and_late_info_in_cancel_box(self):
        self._book(self.anna, self.soon)
        self._book(self.berta, self.soon)
        cancel(self.anna, self.soon.pk)
        resp = self.client.get(reverse('admin:course_courses_change', args=[self.soon.pk]))
        self.assertContains(resp, 'Abmeldungen')
        self.assertContains(resp, 'kurzfristig abgemeldet (Credit belastet)')
        self.assertContains(resp, 'erhalten <strong>keinen</strong> Credit zurück')

    def test_changelist_column_and_filter(self):
        self._book(self.anna, self.soon)
        self._book(self.berta, self.later)
        cancel(self.anna, self.soon.pk)
        cancel(self.berta, self.later.pk)
        url = reverse('admin:course_courses_changelist')
        resp = self.client.get(url)
        self.assertContains(resp, '1 kurzfristig')
        resp = self.client.get(url, {'kurzfristig': 'yes'})
        self.assertEqual(list(resp.context['cl'].queryset), [self.soon])
        resp = self.client.get(url, {'kurzfristig': 'no'})
        self.assertEqual(list(resp.context['cl'].queryset), [self.later])

    def test_cancellation_admin_lists_entries_read_only(self):
        self._book(self.anna, self.soon)
        cancel(self.anna, self.soon.pk)
        resp = self.client.get(reverse('admin:course_bookingcancellation_changelist'))
        self.assertContains(resp, 'Anna Muster')
        log = BookingCancellation.objects.get()
        resp = self.client.post(reverse('admin:course_bookingcancellation_change', args=[log.pk]),
                                {'kind': BookingCancellation.EARLY})
        log.refresh_from_db()
        self.assertEqual(log.kind, BookingCancellation.LATE)

    def test_booking_actions_are_logged(self):
        a = self._book(self.anna, self.later)
        b = self._book(self.berta, self.later)
        url = reverse('admin:course_booking_changelist')
        self.client.post(url, {'action': 'cancel_with_refund', '_selected_action': [a.pk]})
        self.client.post(url, {'action': 'cancel_without_refund', '_selected_action': [b.pk]})
        kinds = dict(BookingCancellation.objects.values_list('user__username', 'kind'))
        self.assertEqual(kinds, {'anna': BookingCancellation.ADMIN_REFUND,
                                 'berta': BookingCancellation.ADMIN_NO_REFUND})
        self.assertEqual(self._credits(self.anna), 2)
        self.assertEqual(self._credits(self.berta), 1)
        self.later.refresh_from_db()
        self.assertEqual(self.later.capacity, 5)

    def test_rebook_does_not_overbook_full_target(self):
        full = _course_starting_in(self.category, timedelta(days=5), capacity=0, name='Voll')
        b = self._book(self.anna, self.later)
        self.client.post(reverse('admin:course_booking_changelist'),
                         {'action': 'rebook_to_course', '_selected_action': [b.pk],
                          'apply': '1', 'target_course': full.pk})
        b.refresh_from_db()
        self.assertEqual(b.course, self.later)
        full.refresh_from_db()
        self.assertEqual(full.capacity, 0)
