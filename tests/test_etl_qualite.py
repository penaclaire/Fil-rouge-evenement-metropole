"""Tests ajoutés par le groupe : contrôles bloquants et Dataset Card du pipeline."""
import pytest
import yaml

from etl.card import build_card
from etl.config import Config
from etl.quality import QualityError, assert_quality, check_database, check_events
from tests.test_clean_events import raw
from transform.clean_events import validate_and_clean

STATS = {"entree": 100, "sortie": 95, "rejets": 5, "sans_geoloc": 1}
MESURES_OK = {"nb_heures_comptees": 10, "nb_passages_negatifs": 0, "nb_lignes_event_zone": 3,
              "nb_indices": 5, "nb_indices_zero": 0, "nb_indices_sans_capteur": 0}


def test_taux_de_rejet_trop_eleve_bloque_le_chargement():
    ev, _ = validate_and_clean(raw())
    rep = check_events({**STATS, "rejets": 20}, [ev], max_reject_rate=0.10, max_sans_geoloc=0.05)
    assert not rep["checks"]["taux_rejet_ok"]
    with pytest.raises(QualityError):
        assert_quality(rep)


def test_indice_a_zero_bloque_la_publication():
    assert check_database(MESURES_OK)["passed"]
    rep = check_database({**MESURES_OK, "nb_indices_zero": 1})
    assert not rep["checks"]["indice_jamais_zero"]
    with pytest.raises(QualityError):
        assert_quality(rep)


def test_dataset_card_yaml_valide_et_limites_presentes():
    report = {"run_id": "test", "fichiers": {"indice": "indice.parquet", "evenements": "evenements.parquet"},
              "volumes": {"lignes_indice": 1500, "evenements_charges": 95, "evenements_bruts": 100, "occurrences": 200},
              "rejets_par_raison": {"titre_vide": 5},
              "controles": {"avant_chargement": {"checks": {"uid_unique": True}}},
              "resultats": {"couverture": {"pct_sans_compteur": 33.6, "pct_sans_indice_calculable": 59.1},
                            "statuts_indice": {"ok": 10}, "top10": []}}
    card = build_card(Config(), report, "abc123")
    meta = yaml.safe_load(card.split("---")[1])
    assert meta["size_categories"] == ["1K<n<10K"] and meta["configs"][0]["data_files"] == "indice.parquet"
    assert "pas un taux d'usage" in card and "SYNTHÉTIQUE" in card and "abc123" in card
