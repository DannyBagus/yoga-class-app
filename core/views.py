from django.shortcuts import render

def home(request):
    return render(request, 'core/home.html')

def yoga(request):
    return render(request, 'core/yoga.html')

def pilates(request):
    return render(request, 'core/pilates.html')

def impressum(request):
    return render(request, 'core/impressum.html')

# 2026-12-15: Abschaltung kurse.mileja.duckdns.org. Traefik leitet die alte
# Adresse auf diese Seite um (?next=<ursprünglicher Pfad samt Query>).
ALTE_ADRESSE = 'kurse.mileja.duckdns.org'
ABSCHALTDATUM = '22.12.2026'


def _sicheres_ziel(request):
    """Ziel aus der rohen Query nehmen, nur lokale Pfade (kein Open Redirect)."""
    qs = request.META.get('QUERY_STRING', '')
    ziel = qs.split('next=', 1)[1] if qs.startswith('next=') else '/'
    if not ziel.startswith('/') or ziel.startswith('//') or ziel.startswith('/\\'):
        return '/'
    return ziel


def adresse_geaendert(request):
    return render(request, 'core/adresse_geaendert.html', {
        'ziel': _sicheres_ziel(request),
        'alte_adresse': ALTE_ADRESSE,
        'abschaltdatum': ABSCHALTDATUM,
    })
