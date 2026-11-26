"""Tests ajoutés par le groupe (en plus de la spécification fournie)."""
from datetime import datetime, timezone

from tests.test_clean_events import raw
from transform.clean_events import deduplicate, match_venue, normalize_name, validate_and_clean

REF = [{"name": "Le 106 – Salle des Musiques Actuelles", "city": "Rouen", "lat": 49.4365, "lon": 1.0786},
       {"name": "Kindarena", "city": "Rouen", "lat": 49.4479, "lon": 1.0634},
       {"name": "Théâtre des Arts", "city": "Rouen", "lat": 49.4412, "lon": 1.0866}]


def test_variantes_de_saisie_des_lieux_rapprochees():
    """Variantes réellement rencontrées dans l'agenda : collées, en majuscules, avec sigle ou préfixe."""
    for saisie, attendu in [("Le106", "Le 106 – Salle des Musiques Actuelles"),
                            ("le 106 - SMAC", "Le 106 – Salle des Musiques Actuelles"),
                            ("KINDARENA", "Kindarena"),
                            ("Palais des sports Kindarena", "Kindarena"),
                            ("Opéra de Rouen - Théâtre des Arts", "Théâtre des Arts")]:
        assert match_venue(normalize_name(saisie), "Rouen", REF)["name"] == attendu, saisie
    # même nom mais autre ville : pas de rapprochement
    assert match_venue(normalize_name("Kindarena"), "Le Havre", REF) is None


def test_une_date_incoherente_parmi_d_autres_est_ignoree_sans_rejet():
    ev, r = validate_and_clean(raw(timings=[
        {"begin": "2026-06-14T20:00:00+02:00", "end": "2026-06-14T23:00:00+02:00"},
        {"begin": "2026-06-15T23:00:00+02:00", "end": "2026-06-15T20:00:00+02:00"},   # fin < début
        {"begin": "2026-06-14T20:00:00+02:00", "end": "2026-06-14T23:00:00+02:00"},   # occurrence répétée
    ]))
    assert r is None
    assert ev.occurrences == [(datetime(2026, 6, 14, 18, tzinfo=timezone.utc),
                               datetime(2026, 6, 14, 21, tzinfo=timezone.utc))]
    assert "dates_ignorees" in ev.flags


def test_statuts_openagenda_complet_et_annule_distingues():
    """Un événement complet (5) a lieu : il ne doit pas être confondu avec un annulé (6)."""
    assert validate_and_clean(raw(status=5))[0].status == "complet"
    assert validate_and_clean(raw(status=6))[0].status == "annule"
    assert validate_and_clean(raw(status=99))[0].status == "inconnu"


def test_doublon_metier_garde_la_version_la_plus_recente():
    a, _ = validate_and_clean(raw(uid=1, updatedAt="2026-05-01T00:00:00Z"))
    b, _ = validate_and_clean(raw(uid=2, updatedAt="2026-06-01T00:00:00Z"))
    kept, rej = deduplicate([a, b])
    assert [e.uid for e in kept] == [2] and rej == [{"reason": "doublon_metier", "uid": 1}]
