"""Interne API fuer den MCP-Server yoga-mcp (Claude-Connector).

Lesen: Kategorien, Kurse, Kundinnen samt Credits, Kauftransaktionen, Abmeldungen.
Schreiben: Kurs anlegen (juengster Kurs der Kategorie ist die Vorlage) und Kurs
absagen (ueber das bestehende ``course.cancellation.cancel_course``).

Zugriff nur
* mit eigenem Schluessel ``settings.MCP_API_KEY`` im ``X-API-KEY``-Header
  (getrennt vom Workbench-Key, damit beide einzeln rotierbar sind) und
* aus dem Docker-Netz: Requests ueber Traefik tragen ``X-Forwarded-For`` und
  werden abgewiesen. Die Endpunkte sind damit aus dem Internet nicht nutzbar,
  selbst wenn der Schluessel bekannt wuerde.

Antworten: JSON, Fehler als ``{"error": "...", ...}`` mit passendem HTTP-Status.
Zeiten in Europe/Zurich. ``capacity`` im Modell zaehlt die *freien* Plaetze
(Live-Zaehler); Gesamtplaetze = capacity + Buchungen.
"""
import hmac
import logging
from datetime import date, datetime, time, timedelta
from typing import Optional

from django.conf import settings
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from course.booking import active_waitlists
from course.cancellation import SWISS_TZ, CourseAlreadyCancelled, cancel_course
from course.models import (BookingCancellation, Booking, CancellationNotice, Category,
                           Courses, WaitlistEntry)
from users.models import Credits, PurchaseTransaction

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 100
MAX_LIMIT = 500
WEEKDAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So']
STATUS_LABELS = {'cancelled': 'abgesagt', 'past': 'stattgefunden', 'planned': 'geplant'}
MAX_PLACES = 50
MAX_DURATION = 8
MAX_DAYS_AHEAD = 2 * 365


class ApiError(Exception):
    def __init__(self, message, code=status.HTTP_400_BAD_REQUEST, **details):
        super().__init__(message)
        self.code = code
        self.details = details


# --------------------------------------------------------------------------- #
# Zugriff
# --------------------------------------------------------------------------- #

class HasMcpApiKey(BasePermission):
    """Eigener Shared Secret, constant-time, fail-closed, nur intern."""

    message = 'Ungueltiger oder fehlender API-Key.'

    def has_permission(self, request, view):
        expected = getattr(settings, 'MCP_API_KEY', '') or ''
        if not expected:
            return False
        if request.META.get('HTTP_X_FORWARDED_FOR') or request.META.get('HTTP_X_FORWARDED_HOST'):
            logger.warning('MCP-API: Zugriff ueber Proxy abgewiesen (%s)', request.path)
            return False
        provided = request.META.get('HTTP_X_API_KEY', '') or ''
        return hmac.compare_digest(provided.encode('utf-8'), expected.encode('utf-8'))


class McpView(APIView):
    permission_classes = [HasMcpApiKey]
    authentication_classes = []  # keine Session, kein CSRF: reiner Maschinenzugang

    def handle_exception(self, exc):
        if isinstance(exc, ApiError):
            return Response({'error': str(exc), **exc.details}, status=exc.code)
        response = super().handle_exception(exc)
        if response is not None and isinstance(response.data, dict) and 'detail' in response.data:
            response.data = {'error': str(response.data['detail'])}
        return response


# --------------------------------------------------------------------------- #
# Parameter
# --------------------------------------------------------------------------- #

def _today():
    return timezone.localdate(timezone=SWISS_TZ)


def _param_date(value, name):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise ApiError(f'{name} muss ein ISO-Datum sein (YYYY-MM-DD), nicht {value!r}.')


def _param_time(value, name):
    text = str(value or '').strip()
    try:
        hour, minute = text.split(':')[:2]
        return time(int(hour), int(minute))
    except (ValueError, TypeError):
        raise ApiError(f'{name} muss eine Uhrzeit HH:MM sein, nicht {value!r}.')


def _param_int(value, name, default=None, minimum=None, maximum=None):
    if value in (None, ''):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ApiError(f'{name} muss eine ganze Zahl sein, nicht {value!r}.')
    if minimum is not None and number < minimum:
        raise ApiError(f'{name} muss mindestens {minimum} sein.')
    if maximum is not None and number > maximum:
        raise ApiError(f'{name} darf hoechstens {maximum} sein.')
    return number


def _limit(request):
    return _param_int(request.query_params.get('limit'), 'limit', DEFAULT_LIMIT, 1, MAX_LIMIT)


def _text(value, name, max_length):
    text = ' '.join(str(value or '').split())
    if len(text) > max_length:
        raise ApiError(f'{name} darf hoechstens {max_length} Zeichen lang sein.')
    return text


def _range(request, field_from='date_from', field_to='date_to'):
    start = _param_date(request.query_params.get(field_from), field_from)
    end = _param_date(request.query_params.get(field_to), field_to)
    if start and end and end < start:
        raise ApiError(f'{field_to} liegt vor {field_from}.')
    return start, end


def resolve_category(value):
    """Kategorie per ID oder Name (``MamiFit``, ``mamifit``, ``Pila``)."""
    text = str(value or '').strip()
    if not text:
        raise ApiError('Kategorie fehlt.')
    if text.isdigit():
        found = Category.objects.filter(pk=int(text)).first()
        if found:
            return found
    exact = list(Category.objects.filter(name__iexact=text))
    if len(exact) == 1:
        return exact[0]
    partial = list(Category.objects.filter(name__icontains=text))
    if len(partial) == 1:
        return partial[0]
    available = [c.name for c in Category.objects.order_by('name')]
    if not partial:
        raise ApiError(f'Kategorie {text!r} unbekannt.', status.HTTP_404_NOT_FOUND,
                       available=available)
    raise ApiError(f'Kategorie {text!r} ist mehrdeutig.', status.HTTP_409_CONFLICT,
                   candidates=[c.name for c in partial])


def resolve_customer(value):
    """Kundin per ID, E-Mail oder Name. Mehrdeutig -> 409 mit Kandidatinnen."""
    text = str(value or '').strip()
    if not text:
        raise ApiError('Kundin fehlt.')
    if text.isdigit():
        found = User.objects.filter(pk=int(text)).first()
        if found:
            return found
    if '@' in text:
        found = User.objects.filter(email__iexact=text).first()
        if found:
            return found
        raise ApiError(f'Keine Kundin mit E-Mail {text!r}.', status.HTTP_404_NOT_FOUND)
    matches = list(_name_filter(User.objects.all(), text)[:11])
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ApiError(f'Keine Kundin passt zu {text!r}.', status.HTTP_404_NOT_FOUND)
    raise ApiError(f'{text!r} passt auf mehrere Kundinnen – bitte praezisieren.',
                   status.HTTP_409_CONFLICT, candidates=[_person(u) for u in matches[:10]])


def _name_filter(queryset, text):
    """Jedes Wort muss in Vor-, Nachname oder E-Mail vorkommen."""
    for word in text.split():
        queryset = queryset.filter(
            Q(first_name__icontains=word) | Q(last_name__icontains=word) | Q(email__icontains=word))
    return queryset


# --------------------------------------------------------------------------- #
# Darstellung
# --------------------------------------------------------------------------- #

def _swiss(moment):
    if not moment:
        return None
    return timezone.localtime(moment, SWISS_TZ).isoformat(timespec='minutes')


def _full_name(user):
    return f'{user.first_name} {user.last_name}'.strip() or user.username


def _person(user):
    return {'id': user.pk, 'name': _full_name(user), 'email': user.email}


def _credits(user):
    try:
        return user.credits.number
    except Credits.DoesNotExist:
        return 0


def _admin_url(request, name, pk):
    # Oeffentliche Adresse, nicht der interne Host, ueber den der MCP anfragt.
    return settings.SITE_URL.rstrip('/') + reverse(name, args=[pk])


def _course_status(course, today):
    if course.is_cancelled:
        return 'cancelled'
    return 'past' if course.date < today else 'planned'


def _annotated_courses():
    return Courses.objects.select_related('category').annotate(
        _booked=Count('bookings', distinct=True),
        _waiting=Count('waitlist_entries', distinct=True,
                       filter=Q(waitlist_entries__status=WaitlistEntry.WAITING)),
        _early=Count('booking_cancellations', distinct=True,
                     filter=Q(booking_cancellations__kind=BookingCancellation.EARLY)),
        _late=Count('booking_cancellations', distinct=True,
                    filter=Q(booking_cancellations__kind=BookingCancellation.LATE)),
    )


def course_row(course, request, today=None):
    today = today or _today()
    booked = getattr(course, '_booked', None)
    if booked is None:
        booked = course.bookings.count()
    end = (datetime.combine(course.date, course.start) + timedelta(hours=course.duration)).time()
    state = _course_status(course, today)
    row = {
        'id': course.pk,
        'category': course.category.name,
        'name': course.name,
        'topic': course.topic,
        'date': course.date.isoformat(),
        'weekday': WEEKDAYS[course.date.weekday()],
        'start': course.start.strftime('%H:%M'),
        'end': end.strftime('%H:%M'),
        'duration_hours': course.duration,
        'status': state,
        'status_label': STATUS_LABELS[state],
        'booked': booked,
        # Abgesagt: capacity enthaelt die zurueckgegebenen Plaetze, Buchungen sind 0.
        'free': 0 if course.is_cancelled else course.capacity,
        'places_total': course.capacity + booked,
        'admin_url': _admin_url(request, 'admin:course_courses_change', course.pk),
    }
    if hasattr(course, '_waiting'):
        row['waitlist_waiting'] = course._waiting
        row['cancellations_early'] = course._early
        row['cancellations_late'] = course._late
    if course.is_cancelled:
        row['cancelled_at'] = _swiss(course.cancelled_at)
    return row


def _cancellation_row(entry, with_course=False, request=None):
    row = {
        'id': entry.pk,
        'customer': _person(entry.user),
        'kind': entry.kind,
        'kind_label': entry.get_kind_display(),
        'credit_refunded': entry.credit_refunded,
        'booked_at': _swiss(entry.booked_at),
        'cancelled_at': _swiss(entry.cancelled_at),
    }
    if entry.cancelled_by_id:
        row['cancelled_by'] = _full_name(entry.cancelled_by)
    if with_course:
        row['course'] = _course_brief(entry.course)
    return row


def _course_brief(course):
    return {
        'id': course.pk, 'category': course.category.name, 'name': course.name,
        'date': course.date.isoformat(), 'start': course.start.strftime('%H:%M'),
        'is_cancelled': course.is_cancelled,
    }


def _purchase_row(purchase, with_customer=True):
    row = {
        'id': purchase.pk,
        'date': purchase.date.isoformat(),
        'credits': purchase.number,
        'status': purchase.status,
        'status_label': purchase.get_status_display(),
        'via_stripe': bool(purchase.stripe_checkout_session_id or purchase.stripe_payment_intent_id),
    }
    if with_customer:
        row['customer'] = _person(purchase.user)
    return row


# --------------------------------------------------------------------------- #
# Vorlage fuer neue Kurse
# --------------------------------------------------------------------------- #

def template_course(category):
    """Juengster nicht abgesagter Kurs der Kategorie (nach Datum, dann Zeit)."""
    return (Courses.objects.filter(category=category, is_cancelled=False)
            .select_related('category').annotate(_booked=Count('bookings'))
            .order_by('-date', '-start', '-pk').first())


def template_values(course):
    if course is None:
        return None
    return {
        'source_course_id': course.pk,
        'source_date': course.date.isoformat(),
        'name': course.name,
        'topic': course.topic,
        'duration_hours': course.duration,
        'places': course.capacity + course._booked,
        'usual_start': course.start.strftime('%H:%M'),
    }


def _actor():
    """Technischer Benutzer, unter dem Aenderungen im Admin-Verlauf erscheinen."""
    username = getattr(settings, 'MCP_ACTOR_USERNAME', '') or ''
    return User.objects.filter(username=username).first() if username else None


def _log_admin(actor, course, flag, message):
    if actor is None:
        return
    LogEntry.objects.log_action(
        user_id=actor.pk, content_type_id=ContentType.objects.get_for_model(Courses).pk,
        object_id=course.pk, object_repr=str(course)[:200], action_flag=flag,
        change_message=message)


# --------------------------------------------------------------------------- #
# Endpunkte – Lesen
# --------------------------------------------------------------------------- #

class CategoriesView(McpView):
    """GET /api/mcp/categories/ – Kategorien mit Kurszahlen und Vorlage."""

    def get(self, request):
        today = _today()
        result = []
        for category in Category.objects.order_by('pk'):
            courses = Courses.objects.filter(category=category)
            result.append({
                'id': category.pk,
                'name': category.name,
                'courses_total': courses.count(),
                'courses_upcoming': courses.filter(date__gte=today, is_cancelled=False).count(),
                'template': template_values(template_course(category)),
            })
        return Response({'today': today.isoformat(), 'categories': result})


class CoursesView(McpView):
    """GET /api/mcp/courses/?category=&date_from=&date_to=&status=&q=&only_free=&limit="""

    STATUSES = ('active', 'cancelled', 'planned', 'past', 'all')

    def get(self, request):
        params = request.query_params
        today = _today()
        start, end = _range(request)
        state = (params.get('status') or 'all').strip().lower()
        if state not in self.STATUSES:
            raise ApiError(f"status muss einer von {', '.join(self.STATUSES)} sein.")

        courses = _annotated_courses()
        if params.get('category'):
            courses = courses.filter(category=resolve_category(params['category']))
        if start:
            courses = courses.filter(date__gte=start)
        if end:
            courses = courses.filter(date__lte=end)
        if state == 'active':
            courses = courses.filter(is_cancelled=False)
        elif state == 'cancelled':
            courses = courses.filter(is_cancelled=True)
        elif state == 'planned':
            courses = courses.filter(is_cancelled=False, date__gte=today)
        elif state == 'past':
            courses = courses.filter(is_cancelled=False, date__lt=today)
        query = _text(params.get('q'), 'q', 100)
        if query:
            courses = courses.filter(Q(name__icontains=query) | Q(topic__icontains=query))
        if params.get('only_free') in ('1', 'true', 'True'):
            courses = courses.filter(is_cancelled=False, capacity__gt=0)

        courses = courses.order_by('date', 'start', 'pk')
        total = courses.count()
        limit = _limit(request)
        rows = [course_row(c, request, today) for c in courses[:limit]]
        return Response({
            'total_matches': total, 'count': len(rows), 'truncated': total > len(rows),
            'courses': rows,
        })


class CourseDetailView(McpView):
    """GET /api/mcp/courses/<id>/ – Kurs mit Buchungen, Abmeldungen, Warteliste."""

    def get(self, request, course_id):
        course = _annotated_courses().filter(pk=course_id).first()
        if course is None:
            raise ApiError(f'Kurs {course_id} nicht gefunden.', status.HTTP_404_NOT_FOUND)
        data = course_row(course, request)
        data['bookings'] = [
            {'customer': _person(b.user), 'booked_at': _swiss(b.date)}
            for b in course.bookings.select_related('user').order_by('date')
        ]
        data['cancellations'] = [
            _cancellation_row(c) for c in
            course.booking_cancellations.select_related('user', 'cancelled_by').order_by('cancelled_at')
        ]
        data['waitlist'] = [
            {'customer': _person(w.user), 'status': w.status, 'status_label': w.get_status_display(),
             'since': _swiss(w.created_at)}
            for w in course.waitlist_entries.select_related('user').order_by('created_at')
        ]
        if course.is_cancelled:
            data['cancellation_notices'] = [
                {'customer': _person(n.user), 'credits_before': n.credits_before,
                 'credits_after': n.credits_after, 'mail_sent': n.mail_sent,
                 'confirmed_at': _swiss(n.confirmed_at)}
                for n in course.cancellation_notices.select_related('user').order_by('notified_at')
            ]
        return Response(data)


class CustomersView(McpView):
    """GET /api/mcp/customers/?q=&min_credits=&limit= – Kundinnen mit Credits."""

    def get(self, request):
        params = request.query_params
        query = _text(params.get('q'), 'q', 100)
        min_credits = _param_int(params.get('min_credits'), 'min_credits')
        users = User.objects.select_related('credits')
        if query:
            users = _name_filter(users, query)
        if min_credits is not None:
            users = users.filter(credits__number__gte=min_credits)
        if not query and min_credits is None:
            raise ApiError('Suchbegriff q oder min_credits angeben – keine Komplettliste aller Kundinnen.')
        users = users.order_by('last_name', 'first_name', 'pk')
        total = users.count()
        today = _today()
        rows = []
        for user in users[:_limit(request)]:
            reserved = active_waitlists(user).count()
            credits = _credits(user)
            rows.append({
                **_person(user),
                'credits': credits,
                'reserved_for_waitlist': reserved,
                'available_credits': credits - reserved,
                'upcoming_bookings': Booking.objects.filter(
                    user=user, course__date__gte=today, course__is_cancelled=False).count(),
            })
        return Response({'total_matches': total, 'count': len(rows),
                         'truncated': total > len(rows), 'customers': rows})


class CustomerDetailView(McpView):
    """GET /api/mcp/customers/<ref>/ – ref = ID, E-Mail oder eindeutiger Name."""

    def get(self, request, ref):
        user = resolve_customer(ref)
        today = _today()
        credits = _credits(user)
        reserved = list(active_waitlists(user).select_related('course', 'course__category'))
        profile = getattr(user, 'profile', None)
        bookings = list(Booking.objects.filter(user=user)
                        .select_related('course', 'course__category').order_by('-course__date'))
        purchases = PurchaseTransaction.objects.filter(user=user).order_by('-date', '-pk')
        return Response({
            **_person(user),
            'phone': getattr(profile, 'phone', '') or '',
            'joined': _swiss(user.date_joined),
            'last_login': _swiss(user.last_login),
            'credits': credits,
            'reserved_for_waitlist': len(reserved),
            'available_credits': credits - len(reserved),
            'credits_purchased_final': purchases.filter(
                status=PurchaseTransaction.STATUS_FINAL).aggregate(s=Sum('number'))['s'] or 0,
            'upcoming_bookings': [
                {**_course_brief(b.course), 'booked_at': _swiss(b.date)}
                for b in reversed(bookings) if b.course.date >= today],
            'past_bookings': [
                {**_course_brief(b.course), 'booked_at': _swiss(b.date)}
                for b in bookings if b.course.date < today][:50],
            'waitlists': [_course_brief(w.course) for w in reserved],
            'cancellations': [
                _cancellation_row(c, with_course=True) for c in
                BookingCancellation.objects.filter(user=user)
                .select_related('user', 'course', 'course__category', 'cancelled_by')
                .order_by('-cancelled_at')[:50]],
            'purchases': [_purchase_row(p, with_customer=False) for p in purchases[:50]],
            'admin_url': _admin_url(request, 'admin:auth_user_change', user.pk),
        })


class PurchasesView(McpView):
    """GET /api/mcp/purchases/?date_from=&date_to=&customer=&status=&limit="""

    def get(self, request):
        params = request.query_params
        start, end = _range(request)
        purchases = PurchaseTransaction.objects.select_related('user')
        if start:
            purchases = purchases.filter(date__gte=start)
        if end:
            purchases = purchases.filter(date__lte=end)
        if params.get('customer'):
            purchases = purchases.filter(user=resolve_customer(params['customer']))
        state = (params.get('status') or '').strip().lower()
        if state:
            if state not in (PurchaseTransaction.STATUS_PENDING, PurchaseTransaction.STATUS_FINAL):
                raise ApiError("status muss 'pending' oder 'final' sein.")
            purchases = purchases.filter(status=state)
        purchases = purchases.order_by('-date', '-pk')
        # order_by() leeren: sonst gruppiert values().annotate() auch nach dem Sortierfeld
        summary = {
            row['status']: {'transactions': row['n'], 'credits': row['credits'] or 0}
            for row in purchases.order_by().values('status').annotate(n=Count('id'), credits=Sum('number'))
        }
        total = purchases.count()
        rows = [_purchase_row(p) for p in purchases[:_limit(request)]]
        return Response({'total_matches': total, 'count': len(rows), 'truncated': total > len(rows),
                         'summary_by_status': summary, 'purchases': rows})


class CancellationsView(McpView):
    """GET /api/mcp/cancellations/ – Abmeldungen (nach Abmeldedatum gefiltert)."""

    def get(self, request):
        params = request.query_params
        start, end = _range(request)
        entries = BookingCancellation.objects.select_related(
            'user', 'course', 'course__category', 'cancelled_by')
        if start:
            entries = entries.filter(cancelled_at__gte=datetime.combine(start, time.min, SWISS_TZ))
        if end:
            entries = entries.filter(
                cancelled_at__lt=datetime.combine(end + timedelta(days=1), time.min, SWISS_TZ))
        kind = (params.get('kind') or '').strip().lower()
        if kind:
            valid = [k for k, _ in BookingCancellation.KIND_CHOICES]
            if kind not in valid:
                raise ApiError(f"kind muss einer von {', '.join(valid)} sein.")
            entries = entries.filter(kind=kind)
        if params.get('category'):
            entries = entries.filter(course__category=resolve_category(params['category']))
        if params.get('customer'):
            entries = entries.filter(user=resolve_customer(params['customer']))
        course_id = _param_int(params.get('course_id'), 'course_id')
        if course_id:
            entries = entries.filter(course_id=course_id)
        entries = entries.order_by('-cancelled_at')
        summary = {row['kind']: row['n'] for row in entries.order_by().values('kind').annotate(n=Count('id'))}
        total = entries.count()
        rows = [_cancellation_row(e, with_course=True) for e in entries[:_limit(request)]]
        return Response({'total_matches': total, 'count': len(rows), 'truncated': total > len(rows),
                         'summary_by_kind': summary, 'cancellations': rows})


# --------------------------------------------------------------------------- #
# Endpunkte – Schreiben
# --------------------------------------------------------------------------- #

class CourseCreateView(McpView):
    """POST /api/mcp/courses/create/

    Body: category (Pflicht), date (ISO, Pflicht), start (HH:MM, Pflicht),
    optional name, topic, duration_hours, places, allow_duplicate.
    Fehlende Werte kommen vom juengsten Kurs derselben Kategorie.
    """

    def post(self, request):
        body = request.data if isinstance(request.data, dict) else {}
        category = resolve_category(body.get('category'))
        course_date = _param_date(body.get('date'), 'date')
        if course_date is None:
            raise ApiError('date fehlt.')
        start = _param_time(body.get('start'), 'start')
        today = _today()
        if course_date < today:
            raise ApiError(f'Das Datum {course_date.isoformat()} liegt in der Vergangenheit.')
        if course_date > today + timedelta(days=MAX_DAYS_AHEAD):
            raise ApiError('Das Datum liegt mehr als zwei Jahre in der Zukunft – Tippfehler?')

        template = template_course(category)
        defaults = template_values(template) or {}
        name = _text(body.get('name') or defaults.get('name'), 'name', 100)
        topic = _text(body.get('topic') or defaults.get('topic'), 'topic', 100)
        duration = _param_int(body.get('duration_hours'), 'duration_hours',
                              defaults.get('duration_hours'), 1, MAX_DURATION)
        places = _param_int(body.get('places'), 'places', defaults.get('places'), 1, MAX_PLACES)
        missing = [k for k, v in (('name', name), ('topic', topic), ('duration_hours', duration),
                                  ('places', places)) if not v]
        if missing:
            raise ApiError(f'Keine Vorlage in {category.name} – bitte angeben: {", ".join(missing)}.')

        duplicates = Courses.objects.filter(category=category, date=course_date, start=start,
                                            is_cancelled=False)
        if duplicates.exists() and not body.get('allow_duplicate'):
            raise ApiError(
                f'Am {course_date.strftime("%d.%m.%Y")} um {start.strftime("%H:%M")} gibt es in '
                f'{category.name} schon einen Kurs. Mit allow_duplicate=true trotzdem anlegen.',
                status.HTTP_409_CONFLICT,
                existing=[course_row(c, request, today) for c in duplicates])

        course = Courses.objects.create(
            name=name, category=category, topic=topic, date=course_date, start=start,
            duration=duration, capacity=places)
        _log_admin(_actor(), course, ADDITION, 'Über den Claude-Connector (yoga-mcp) angelegt.')
        logger.info('MCP: Kurs %s angelegt (%s)', course.pk, course)
        return Response({
            'created': course_row(course, request, today),
            'template': defaults or None,
            'hint': 'Der Kurs ist ab sofort auf kurse.mileja.ch buchbar.',
        }, status=status.HTTP_201_CREATED)


class CourseCancelView(McpView):
    """POST /api/mcp/courses/<id>/cancel/ – ohne confirm nur Vorschau."""

    def post(self, request, course_id):
        body = request.data if isinstance(request.data, dict) else {}
        course = _annotated_courses().filter(pk=course_id).first()
        if course is None:
            raise ApiError(f'Kurs {course_id} nicht gefunden.', status.HTTP_404_NOT_FOUND)
        if course.is_cancelled:
            raise ApiError('Der Kurs ist bereits abgesagt.', status.HTTP_409_CONFLICT,
                           course=course_row(course, request))
        if course.date < _today():
            raise ApiError('Der Kurs liegt in der Vergangenheit und kann hier nicht abgesagt '
                           'werden (bei Bedarf im Admin).', course=course_row(course, request))

        if body.get('confirm') is not True:
            bookings = course.bookings.select_related('user', 'user__credits')
            return Response({
                'preview': True,
                'course': course_row(course, request),
                'would_refund': [{**_person(b.user), 'credits_now': _credits(b.user),
                                  'credits_after': _credits(b.user) + 1} for b in bookings],
                'late_cancellations_without_refund': [
                    _person(c.user) for c in course.booking_cancellations
                    .filter(kind=BookingCancellation.LATE).select_related('user')],
                'waitlist_to_inform': course._waiting,
                'effects': ('Kurs wird abgesagt, jede Buchung storniert und mit 1 Credit '
                            'gutgeschrieben. Jede Kundin bekommt eine Absage-Mail, die '
                            'Warteliste eine Info-Mail, hebammen@mileja.ch eine Zusammenfassung. '
                            'Nicht rückgängig zu machen. Zum Ausführen confirm=true senden.'),
            })

        actor = _actor()
        try:
            result = cancel_course(course.pk, cancelled_by=actor)
        except CourseAlreadyCancelled:
            raise ApiError('Der Kurs war bereits abgesagt.', status.HTTP_409_CONFLICT)
        refunds = [{**_person(u), 'credits_before': before, 'credits_after': after}
                   for u, before, after in result.refunds]
        course = _annotated_courses().get(pk=course.pk)
        _log_admin(actor, course, CHANGE,
                   f'Über den Claude-Connector (yoga-mcp) abgesagt. {len(refunds)} Buchung(en) '
                   f'storniert, E-Mails versendet: {result.mails_sent}.')
        logger.info('MCP: Kurs %s abgesagt, %s Buchungen', course.pk, len(refunds))
        return Response({
            'cancelled': course_row(course, request),
            'refunds': refunds,
            'mails_sent': result.mails_sent,
            'mail_failures': [_person(u) for u in result.mail_failures],
            'waitlist_notified': result.waitlist_notified,
            'summary_sent': result.summary_sent,
            'late_cancellations_without_refund': [_person(c.user) for c in result.late_cancellations],
        })
