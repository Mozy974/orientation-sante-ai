"""
test_api.py — Tests de l'API FastAPI v2.0 (stateless).

Couvre tous les endpoints avec TestClient. Inclut les tests d'isolation de session.
Run: python test_api.py
"""

import sys
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi.testclient import TestClient
from api import app, configure
from state_store import MemoryStore, SQLiteStore

# Reset la configuration avant les tests
configure(MemoryStore())

client = TestClient(app)

_passed = 0
_failed = 0
_errors: list[str] = []


def test(nom: str, condition: bool, detail: str = ""):
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  ✅ {nom}")
    else:
        _failed += 1
        _errors.append(f"{nom}: {detail}")
        print(f"  ❌ {nom} — {detail}")


def section(titre: str):
    print(f"\n{'─' * 60}")
    print(f"  {titre}")
    print(f"{'─' * 60}")


def resume():
    print(f"\n{'═' * 60}")
    print(f"  RÉSUMÉ API: {_passed} réussis / {_failed} échoués / {_passed + _failed} total")
    if _errors:
        print(f"\n  ÉCHECS:")
        for e in _errors:
            print(f"    • {e}")
    print(f"{'═' * 60}")
    return _failed == 0


# ──────────────────────────────────────────────
# Données de test
# ──────────────────────────────────────────────

DOSSIER_MODESTE = {
    "donnees_fiscales": {
        "revenu_fiscal_de_reference": 9200,
        "nombre_de_parts_fiscales": 1.5,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    },
    "contexte": {
        "age_beneficiaire": 35,
        "nb_beneficiaires_foyer": 1,
        "situation_reguliere": True,
        "residence_stable": True,
        "dept_residence": "974",
    },
}

DOSSIER_IRREGULIER = {
    "donnees_fiscales": {
        "revenu_fiscal_de_reference": 4000,
        "nombre_de_parts_fiscales": 1.0,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    },
    "contexte": {
        "age_beneficiaire": 45,
        "nb_beneficiaires_foyer": 1,
        "situation_reguliere": False,
        "residence_stable": True,
        "dept_residence": "75",
    },
}

DOSSIER_AISE = {
    "donnees_fiscales": {
        "revenu_fiscal_de_reference": 60000,
        "nombre_de_parts_fiscales": 2.0,
        "situation_du_foyer": "M",
        "annee_des_revenus": 2024,
    },
    "contexte": {
        "age_beneficiaire": 50,
        "nb_beneficiaires_foyer": 2,
        "situation_reguliere": True,
        "residence_stable": True,
        "dept_residence": "974",
    },
}

DOSSIER_INVALIDE = {
    "donnees_fiscales": {
        "revenu_fiscal_de_reference": 9200,
        "nombre_de_parts_fiscales": 1.33,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    },
    "contexte": {},
}

DOSSIER_SENIOR = {
    "donnees_fiscales": {
        "revenu_fiscal_de_reference": 10000,
        "nombre_de_parts_fiscales": 1.0,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    },
    "contexte": {
        "age_beneficiaire": 65,
        "nb_beneficiaires_foyer": 1,
        "situation_reguliere": True,
        "residence_stable": True,
        "dept_residence": "",
    },
}


# ──────────────────────────────────────────────
# Tests
# ──────────────────────────────────────────────

def tests_health():
    section("1. HEALTH CHECK & RÉFÉRENTIEL")
    r = client.get("/")
    test("GET / — status 200", r.status_code == 200)
    test("GET / — status ok", r.json()["status"] == "ok")
    test("GET / — store_type présent", "store_type" in r.json())
    test("GET / — sessions_count présent", "sessions_count" in r.json())
    test("GET / — endpoints listés", len(r.json()["endpoints"]) > 5)

    r = client.get("/api/aides")
    test("GET /api/aides — status 200", r.status_code == 200)
    test("GET /api/aides — css présente", "css" in r.json())
    test("GET /api/aides — ame présente", "aide_medical_etat" in r.json())

    r = client.get("/api/seuils")
    test("GET /api/seuils — status 200", r.status_code == 200)
    test("GET /api/seuils — PASS annuel", "pass_annuel_2024" in r.json())
    test("GET /api/seuils — css_gratuite", "css_gratuite" in r.json())


def tests_validation_fiscale():
    section("2. VALIDATION FISCALE")
    r = client.post("/api/validation-fiscale", json={
        "revenu_fiscal_de_reference": 9200,
        "nombre_de_parts_fiscales": 1.5,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    })
    test("Validation valide — status 200", r.status_code == 200)
    test("Validation valide — valide=True", r.json()["valide"] is True)
    test("Validation valide — rfr extrait", r.json()["donnees"]["rfr"] == 9200)

    r = client.post("/api/validation-fiscale", json={
        "revenu_fiscal_de_reference": 9200,
        "nombre_de_parts_fiscales": 1.33,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    })
    test("Validation 1.33 parts — invalide", r.json()["valide"] is False)

    r = client.post("/api/validation-fiscale", json={
        "revenu_fiscal_de_reference": -100,
        "nombre_de_parts_fiscales": 1.0,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    })
    test("Validation RFR négatif — status 422", r.status_code == 422)


def tests_eligibilite():
    section("3. ÉLIGIBILITÉ — Pipeline complet (stateless)")

    r = client.post("/api/eligibilite", json=DOSSIER_MODESTE)
    test("Éligibilité modeste — status 200", r.status_code == 200)
    test("Éligibilité modeste — succes", r.json()["succes"] is True)
    test("Éligibilité modeste — dossier présent", r.json()["dossier"] is not None)
    test("Éligibilité modeste — parcours présent", r.json()["parcours"] is not None)

    aides = r.json()["dossier"]["aides"]
    css = next(a for a in aides if a["aide"] == "css")
    test("Éligibilité modeste — CSS gratuite", css["eligible"] and css["modalite"] == "gratuite")

    r = client.post("/api/eligibilite", json=DOSSIER_IRREGULIER)
    test("Éligibilité irrégulier — succes", r.json()["succes"] is True)
    aides = r.json()["dossier"]["aides"]
    ame = next(a for a in aides if a["aide"] == "ame")
    test("Éligibilité irrégulier — AME éligible", ame["eligible"])

    r = client.post("/api/eligibilite", json=DOSSIER_AISE)
    test("Éligibilité aisé — succes", r.json()["succes"] is True)
    aides = r.json()["dossier"]["aides"]
    css = next(a for a in aides if a["aide"] == "css")
    test("Éligibilité aisé — CSS non éligible", not css["eligible"])
    test("Éligibilité aisé — recommandations PASS",
         any("PASS" in rec for rec in r.json()["dossier"]["recommendations"]))

    r = client.post("/api/eligibilite", json=DOSSIER_INVALIDE)
    test("Éligibilité invalide — succes=False", r.json()["succes"] is False)

    r = client.post("/api/eligibilite", json=DOSSIER_SENIOR)
    test("Éligibilité senior — succes", r.json()["succes"] is True)
    aides = r.json()["dossier"]["aides"]
    css = next(a for a in aides if a["aide"] == "css")
    if css["eligible"] and css["modalite"] == "avec_participation":
        p = css["details"].get("participation_financiere", {})
        test("Éligibilité senior — participation 730€/an", p.get("montant_total_annuel") == 730)
    else:
        test("Éligibilité senior — CSS éligible", css["eligible"])


def tests_css_seul():
    section("4. CSS SEULE")
    r = client.post("/api/eligibilite/css", json=DOSSIER_MODESTE)
    test("CSS seul — status 200", r.status_code == 200)
    test("CSS seul — succes", r.json()["succes"] is True)
    test("CSS seul — 1 seule aide", len(r.json()["dossier"]["aides"]) == 1)
    test("CSS seul — gratuite", r.json()["dossier"]["aides"][0]["modalite"] == "gratuite")


def tests_orientation():
    section("5. ORIENTATION")
    r = client.post("/api/orientation", json=DOSSIER_MODESTE)
    test("Orientation — status 200", r.status_code == 200)
    test("Orientation — aide_prioritaire CSS", r.json()["aide_prioritaire"] == "css_gratuite")
    test("Orientation — parcours non vide", len(r.json()["parcours"]) > 0)

    r = client.post("/api/orientation", json=DOSSIER_INVALIDE)
    test("Orientation invalide — status 422", r.status_code == 422)


def tests_conversation():
    section("6. CONVERSATION — Stateless & Session")

    # FAQ
    r = client.post("/api/conversation", json={"message": "bonjour"})
    test("Conversation FAQ — status 200", r.status_code == 200)
    test("Conversation FAQ — réponse non vide", len(r.json()["reponse"]) > 10)

    r = client.post("/api/conversation", json={"message": "c'est quoi la CSS ?"})
    test("Conversation FAQ — CSS expliquée", "CSS" in r.json()["reponse"])

    # Stateless (avec données fiscales, sans session)
    r = client.post("/api/conversation", json={
        "message": "Suis-je éligible à la CSS ?",
        "donnees_fiscales": DOSSIER_MODESTE["donnees_fiscales"],
        "contexte": DOSSIER_MODESTE["contexte"],
    })
    test("Conversation stateless — status 200", r.status_code == 200)
    test("Conversation stateless — mentionne éligible", "éligible" in r.json()["reponse"].lower())

    # Session (stateful via store)
    r = client.post("/api/session", json={
        "donnees_fiscales": DOSSIER_MODESTE["donnees_fiscales"],
        "contexte": DOSSIER_MODESTE["contexte"],
    })
    test("Session — créée", r.status_code == 200)
    session_id = r.json()["session_id"]
    test("Session — intro contient RFR", "9200" in r.json()["intro"])

    r = client.post("/api/conversation", json={
        "message": "Suis-je éligible à la CSS ?",
        "session_id": session_id,
    })
    test("Conversation session — status 200", r.status_code == 200)
    test("Conversation session — éligible", "éligible" in r.json()["reponse"].lower())

    r = client.delete(f"/api/session/{session_id}")
    test("Session — supprimée", r.status_code == 200)

    r = client.post("/api/conversation", json={"message": "test", "session_id": "fake"})
    test("Session inexistante — 404", r.status_code == 404)


def tests_isolation_session():
    """Tests d'isolation: deux sessions concurrentes ne se mélangent pas."""
    section("7. ISOLATION DES SESSIONS (concurrence)")

    # Réinitialiser le store
    configure(MemoryStore())

    # Créer session A (modeste) et session B (aisé) avec session_id custom
    r_A = client.post("/api/session", json={
        "donnees_fiscales": DOSSIER_MODESTE["donnees_fiscales"],
        "contexte": DOSSIER_MODESTE["contexte"],
        "session_id": "patient_A",
    })
    test("Session A — créée", r_A.status_code == 200)

    r_B = client.post("/api/session", json={
        "donnees_fiscales": DOSSIER_AISE["donnees_fiscales"],
        "contexte": DOSSIER_AISE["contexte"],
        "session_id": "patient_B",
    })
    test("Session B — créée", r_B.status_code == 200)

    # Patient A demande son éligibilité
    r_qA = client.post("/api/conversation", json={
        "message": "Suis-je éligible à la CSS ?",
        "session_id": "patient_A",
    })
    test("Patient A — réponse reçue", r_qA.status_code == 200)
    test("Patient A — éligible CSS (correct)",
         "éligible" in r_qA.json()["reponse"].lower())

    # Patient B demande son éligibilité
    r_qB = client.post("/api/conversation", json={
        "message": "Suis-je éligible à la CSS ?",
        "session_id": "patient_B",
    })
    test("Patient B — réponse reçue", r_qB.status_code == 200)
    test("Patient B — non éligible (correct)",
         "éligible" not in r_qB.json()["reponse"].lower() or
         "non" in r_qB.json()["reponse"].lower())

    # L'ordre ne change pas les réponses
    r_qA2 = client.post("/api/conversation", json={
        "message": "Suis-je éligible à la CSS ?",
        "session_id": "patient_A",
    })
    test("Patient A (2e question) — toujours éligible",
         "éligible" in r_qA2.json()["reponse"].lower() and "gratuite" in r_qA2.json()["reponse"].lower())


def tests_edge_cases():
    section("8. EDGE CASES & ERREURS")

    configure(MemoryStore())  # Reset

    # RFR manquant → 422
    r = client.post("/api/eligibilite", json={
        "donnees_fiscales": {
            "nombre_de_parts_fiscales": 1.0,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        }
    })
    test("RFR manquant — 422", r.status_code == 422)

    # Boundary: RFR = plafond CSS gratuite
    r = client.post("/api/eligibilite", json={
        "donnees_fiscales": {
            "revenu_fiscal_de_reference": 9041,
            "nombre_de_parts_fiscales": 1.0,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        }
    })
    css = next(a for a in r.json()["dossier"]["aides"] if a["aide"] == "css")
    test("Boundary RFR=plafond — CSS gratuite", css["modalite"] == "gratuite")

    # RFR = plafond + 1 → participation
    r = client.post("/api/eligibilite", json={
        "donnees_fiscales": {
            "revenu_fiscal_de_reference": 9042,
            "nombre_de_parts_fiscales": 1.0,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        }
    })
    css = next(a for a in r.json()["dossier"]["aides"] if a["aide"] == "css")
    test("Boundary RFR=plafond+1 — participation", css["modalite"] == "avec_participation")

    # Swagger
    r = client.get("/docs")
    test("GET /docs — Swagger UI", r.status_code == 200)

    r = client.get("/openapi.json")
    test("GET /openapi.json — schema", r.status_code == 200)


def tests_sqlite_store():
    """Test l'API avec SQLiteStore au lieu de MemoryStore."""
    section("9. STORE SQLITE — Persistance API")

    db_path = "/tmp/test_api_sante.db"
    if os.path.exists(db_path):
        os.remove(db_path)

    configure(SQLiteStore(db_path=db_path))

    # Créer une session
    r = client.post("/api/session", json={
        "donnees_fiscales": DOSSIER_MODESTE["donnees_fiscales"],
        "contexte": DOSSIER_MODESTE["contexte"],
        "session_id": "sqlite_patient_test",
    })
    test("SQLite session — créée", r.status_code == 200)

    # Vérifier le health endpoint rapporte le bon store
    r = client.get("/")
    test("SQLite — store_type = SQLiteStore", r.json()["store_type"] == "SQLiteStore")
    test("SQLite — sessions_count = 1", r.json()["sessions_count"] == 1)

    # Conversation via session SQLite
    r = client.post("/api/conversation", json={
        "message": "Suis-je éligible à la CSS ?",
        "session_id": "sqlite_patient_test",
    })
    test("SQLite conversation — status 200", r.status_code == 200)
    test("SQLite conversation — éligible", "éligible" in r.json()["reponse"].lower())

    # Suppression
    r = client.delete("/api/session/sqlite_patient_test")
    test("SQLite session — supprimée", r.status_code == 200)

    # Cleanup
    if os.path.exists(db_path):
        os.remove(db_path)

    # Re-reset vers MemoryStore pour les autres tests
    configure(MemoryStore())


# ──────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────

if __name__ == "__main__":
    print("\n" + "═" * 60)
    print("  TESTS API v2.0 — FASTAPI STATELESS")
    print("═" * 60)

    for fn in [tests_health, tests_validation_fiscale, tests_eligibilite,
               tests_css_seul, tests_orientation, tests_conversation,
               tests_isolation_session, tests_edge_cases, tests_sqlite_store]:
        try:
            fn()
        except Exception as e:
            import traceback
            print(f"  ❌ Exception dans {fn.__name__}: {e}")
            traceback.print_exc()

    ok = resume()
    sys.exit(0 if ok else 1)