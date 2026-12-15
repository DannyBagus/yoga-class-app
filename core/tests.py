from datetime import date

from django.test import TestCase
from django.urls import reverse

from core.models import News


class NewsItemTest(TestCase):
    def test_paragraphs_and_line_breaks_are_kept(self):
        news = News.objects.create(title='Neu', publish_date=date(2026, 11, 13),
                                   news_text='Absatz eins.\r\n\r\nSo geht\'s:\r\n1. Schritt\r\n2. <b>Schritt</b>')
        html = self.client.get(reverse('news-item'), {'item': news.pk}).content.decode()
        self.assertIn('<p>Absatz eins.</p>', html)
        self.assertIn('So geht&#x27;s:<br>1. Schritt<br>', html)
        self.assertIn('&lt;b&gt;Schritt&lt;/b&gt;', html)  # weiterhin escaped


class AdresseGeaendertTest(TestCase):
    """Zwischenseite für die alte Adresse kurse.mileja.duckdns.org (Abschaltung 22.12.2026)."""

    def ziel(self, query):
        html = self.client.get('/adresse-geaendert/?' + query).content.decode()
        self.assertIn('22.12.2026', html)
        self.assertIn('kurse.mileja.duckdns.org', html)
        return self.client.get('/adresse-geaendert/?' + query).context['ziel']

    def test_pfad_mit_query_bleibt_erhalten(self):
        self.assertEqual(self.ziel('next=/kurse/?typ=yoga&tag=mo'), '/kurse/?typ=yoga&tag=mo')

    def test_admin_pfad(self):
        self.assertEqual(self.ziel('next=/admin/users/purchasetransaction/'),
                         '/admin/users/purchasetransaction/')

    def test_ohne_next_auf_startseite(self):
        self.assertEqual(self.ziel(''), '/')

    def test_kein_open_redirect(self):
        for boese in ('next=https://evil.example/', 'next=//evil.example/', 'next=/\\evil.example'):
            self.assertEqual(self.ziel(boese), '/', boese)

    def test_countdown_knopf_startet_gesperrt(self):
        html = self.client.get('/adresse-geaendert/?next=/').content.decode()
        self.assertIn('id="weiter" type="button" disabled', html)
