"""Regression (13.11.2026): Admin-Eintrag auf der Warteliste MamiFit 22.11.
stand im Admin auf "ausgetragen". Der Ablauf aus dem Zugriffslog wird hier
nachgestellt: der Status folgt exakt den Klicks, eine abgelehnte Eintragung
veraendert keine anderen Eintraege, und der Admin zeigt den aktuellen Status.
"""
from datetime import time, timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from course.models import Category, Courses, WaitlistEntry
from users.models import Credits

BACKEND = 'django.contrib.auth.backends.ModelBackend'


class WaitlistStatusFlowTest(TestCase):
    def setUp(self):
        mamifit = Category.objects.create(name='MamiFit')
        day = timezone.now().date()
        self.c22 = Courses.objects.create(name='MamiFit', category=mamifit, topic='x',
                                          date=day + timedelta(days=9), start=time(9, 30), capacity=0)
        self.c25 = Courses.objects.create(name='MamiFit', category=mamifit, topic='y',
                                          date=day + timedelta(days=12), start=time(9, 30), capacity=0)
        self.admin = User.objects.create_superuser('admin', 'admin@example.com', 'pw',
                                                   first_name='Daniel', last_name='Admin')
        Credits.objects.filter(user=self.admin).update(number=1)
        self.admin.profile.phone = '+41791234567'
        self.admin.profile.save()
        self.client.force_login(self.admin, backend=BACKEND)

    def _post(self, name, course):
        return self.client.post(reverse(name), {'course': course.pk, 'filter': ''})

    def _status(self, course):
        return WaitlistEntry.objects.get(user=self.admin, course=course).status

    def _admin_status_cell(self, course):
        html = self.client.get(reverse('admin:course_courses_change', args=[course.pk])).content.decode()
        section = html[html.index('Warteliste'):]
        return section

    def test_join_shows_waiting_in_frontend_and_admin(self):
        self._post('waitlist-join', self.c22)
        self.assertEqual(self._status(self.c22), WaitlistEntry.WAITING)
        html = self.client.get(reverse('filter-courses')).content.decode()
        self.assertIn('Auf der Warteliste ✓', html)
        admin = self._admin_status_cell(self.c22)
        self.assertIn('wartet', admin)
        self.assertNotIn('ausgetragen', admin)

    def test_sequence_from_access_log(self):
        # 13:40 eintragen + austragen 22.11., 13:42 wieder eintragen
        self._post('waitlist-join', self.c22)
        self._post('waitlist-leave', self.c22)
        self.assertEqual(self._status(self.c22), WaitlistEntry.LEFT)
        self._post('waitlist-join', self.c22)
        self.assertEqual(self._status(self.c22), WaitlistEntry.WAITING)

        # 13:50:43/47 zweimal 25.11. -> abgelehnt (1 Credit, schon 1 Warteliste)
        for _ in range(2):
            resp = self._post('waitlist-join', self.c25)
            self.assertContains(resp, 'pro Warteliste 1 Credit')
        self.assertFalse(WaitlistEntry.objects.filter(user=self.admin, course=self.c25).exists())
        # die Ablehnung laesst den Eintrag vom 22.11. unangetastet
        self.assertEqual(self._status(self.c22), WaitlistEntry.WAITING)
        self.assertIn('wartet', self._admin_status_cell(self.c22))

        # 13:50:52 austragen 22.11., 13:50:53 eintragen 25.11. -> Endzustand wie auf Prod
        self._post('waitlist-leave', self.c22)
        self._post('waitlist-join', self.c25)
        self.assertEqual(self._status(self.c22), WaitlistEntry.LEFT)
        self.assertEqual(self._status(self.c25), WaitlistEntry.WAITING)
        self.assertIn('ausgetragen', self._admin_status_cell(self.c22))
        self.assertIn('wartet', self._admin_status_cell(self.c25))

    def test_leave_only_touches_the_clicked_course(self):
        Credits.objects.filter(user=self.admin).update(number=2)
        self._post('waitlist-join', self.c22)
        self._post('waitlist-join', self.c25)
        self._post('waitlist-leave', self.c25)
        self.assertEqual(self._status(self.c22), WaitlistEntry.WAITING)
        self.assertEqual(self._status(self.c25), WaitlistEntry.LEFT)

    def test_leave_of_other_user_does_not_touch_mine(self):
        self._post('waitlist-join', self.c22)
        other = User.objects.create_user('giulia', 'g@example.com', 'pw')
        Credits.objects.filter(user=other).update(number=1)
        other.profile.phone = '+41791234567'
        other.profile.save()
        self.client.force_login(other, backend=BACKEND)
        self._post('waitlist-join', self.c22)
        self._post('waitlist-leave', self.c22)
        self.assertEqual(self._status(self.c22), WaitlistEntry.WAITING)
