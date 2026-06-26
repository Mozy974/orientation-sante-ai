"""
benchmark_concurrence.py — Démontre la race condition de l'ancien Orchestrateur stateful
et prouve l'isolation du nouvel Orchestrateur stateless.

Simule le scénario exact décrit:
  1. Patient A (RFR modeste, éligible CSS) soumet son avis d'imposition.
  2. Patient B (RFR élevé, non éligible) soumet le sien "simultanément".
  3. Patient A demande: "Suis-je éligible à la CSS ?"

Avec l'ancien orchestrateur (self.dossier partagé):
  → La réponse utilise les données du Patient B (écrasées). FAUTE.

Avec le nouvel orchestrateur stateless + store:
  → La réponse utilise les données du Patient A (isolées par session_id). CORRECT.
"""

import sys
import os
import threading
import time
import json
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_orientation_sante import (
    OrchestrateurSante,
    OrchestrateurSanteStateless,
)
from state_store import MemoryStore, SQLiteStore
from eligibility_engine import EligibilityEngine


# ──────────────────────────────────────────────
# Profils patients
# ──────────────────────────────────────────────

PATIENT_A = {
    "nom": "Patient A (modeste)",
    "session_id": "whatsapp:+262****0001",
    "donnees_ocr": {
        "revenu_fiscal_de_reference": 9200,
        "nombre_de_parts_fiscales": 1.5,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    },
    "age": 35,
    "question": "Suis-je éligible à la CSS ?",
    # Patient A est éligible → la réponse doit contenir "éligible" et "gratuite"
    "attendu_contient": ["éligible", "gratuite"],
    "attendu_ne_contient_pas": ["non éligible", "Non éligible"],
}

PATIENT_B = {
    "nom": "Patient B (aisé)",
    "session_id": "whatsapp:+262****0002",
    "donnees_ocr": {
        "revenu_fiscal_de_reference": 60000,
        "nombre_de_parts_fiscales": 2.0,
        "situation_du_foyer": "M",
        "annee_des_revenus": 2024,
    },
    "age": 50,
    "question": "Suis-je éligible à la CSS ?",
    # Patient B n'est pas éligible → la réponse doit dire "non éligible"
    "attendu_contient": ["non éligible", "Non éligible"],
    "attendu_ne_contient_pas": ["gratuite", "éligible à la CSS GRATUITE"],
}

PATIENT_C = {
    "nom": "Patient C (irrégulier, AME)",
    "session_id": "whatsapp:+262****0003",
    "donnees_ocr": {
        "revenu_fiscal_de_reference": 4000,
        "nombre_de_parts_fiscales": 1.0,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    },
    "age": 45,
    "situation_reguliere": False,
    "question": "C'est quoi l'AME ?",
    "attendu_contient": ["éligible"],
    "attendu_ne_contient_pas": ["non éligible"],
}


# ──────────────────────────────────────────────
# Test 1: ANCIEN Orchestrateur (stateful — DOIT ÉCHOUER)
# ──────────────────────────────────────────────

def test_ancien_orchestrateur():
    """
    Démontre la race condition:
    Le Patient A soumet, puis le Patient B écrase self.dossier, puis A pose sa question.
    L'orchestrateur répond avec les données de B → FAUTE.
    """
    print("\n" + "═" * 70)
    print("  TEST 1: ANCIEN Orchestrateur (stateful — self.dossier partagé)")
    print("  ATTENDU: Race condition → Patient A reçoit la réponse du Patient B")
    print("═" * 70)

    orch = OrchestrateurSante(mode_conversation="local")

    # 1. Patient A soumet
    print(f"\n  1. {PATIENT_A['nom']} soumet son avis d'imposition (RFR {PATIENT_A['donnees_ocr']['revenu_fiscal_de_reference']}€)")
    orch.traiter(
        donnees_ocr=PATIENT_A["donnees_ocr"],
        age=PATIENT_A["age"],
    )
    print(f"     → self.dossier.rfr = {orch.dossier.rfr}€")

    # 2. Patient B soumet (écrase self.dossier)
    print(f"\n  2. {PATIENT_B['nom']} soumet son avis d'imposition (RFR {PATIENT_B['donnees_ocr']['revenu_fiscal_de_reference']}€)")
    orch.traiter(
        donnees_ocr=PATIENT_B["donnees_ocr"],
        age=PATIENT_B["age"],
    )
    print(f"     → self.dossier.rfr = {orch.dossier.rfr}€ (ÉCRASÉ !)")

    # 3. Patient A pose sa question
    print(f"\n  3. {PATIENT_A['nom']} demande: \"{PATIENT_A['question']}\"")
    reponse_A = orch.poser_question(PATIENT_A["question"])
    print(f"     → Réponse: {reponse_A[:200]}...")

    # Vérification: le Patient A (RFR 9200€, éligible CSS gratuite) reçoit-il
    # la réponse du Patient B (RFR 60000€, non éligible) ?
    fuite = "non éligible" in reponse_A.lower() or "Non éligible" in reponse_A

    print(f"\n  {'❌ FAIL (race condition confirmée)' if fuite else '✅ PASS (isolation inattendue)'}: ", end="")
    if fuite:
        print(f"Patient A a reçu la réponse du Patient B (fuite de données !)")
        print(f"     self.dossier.rfr = {orch.dossier.rfr}€ (données du Patient B)")
        print(f"     Le Patient A (RFR 9200€) a été informé qu'il n'est pas éligible à la CSS")
        print(f"     alors qu'il y avait droit. SES DONNÉES ONT ÉTÉ ÉCRASÉES.")
    else:
        print(f"Isolation correcte (non attendu pour l'ancien orchestrateur)")

    return not fuite  # True si isolation correcte (devrait être False)


# ──────────────────────────────────────────────
# Test 2: NOUVEL Orchestrateur (stateless — DOIT PASSER)
# ──────────────────────────────────────────────

def test_nouvel_orchestrateur():
    """
    Démontre l'isolation:
    Le Patient A soumet, le Patient B soumet, puis A pose sa question.
    L'orchestrateur charge le dossier de A depuis le store → réponse correcte.
    """
    print("\n" + "═" * 70)
    print("  TEST 2: NOUVEL Orchestrateur (stateless + MemoryStore)")
    print("  ATTENDU: Isolation → Patient A reçoit SA propre réponse")
    print("═" * 70)

    store = MemoryStore()
    orch = OrchestrateurSanteStateless(state_store=store, mode_conversation="local")

    # 1. Patient A soumet
    print(f"\n  1. {PATIENT_A['nom']} soumet (session: {PATIENT_A['session_id']})")
    orch.traiter_document(
        session_id=PATIENT_A["session_id"],
        donnees_ocr=PATIENT_A["donnees_ocr"],
        age=PATIENT_A["age"],
    )
    dossier_A = store.get(PATIENT_A["session_id"])
    print(f"     → store['{PATIENT_A['session_id']}'].rfr = {dossier_A.rfr}€")

    # 2. Patient B soumet (NE PEUT PAS écraser A car session_id différent)
    print(f"\n  2. {PATIENT_B['nom']} soumet (session: {PATIENT_B['session_id']})")
    orch.traiter_document(
        session_id=PATIENT_B["session_id"],
        donnees_ocr=PATIENT_B["donnees_ocr"],
        age=PATIENT_B["age"],
    )
    dossier_B = store.get(PATIENT_B["session_id"])
    print(f"     → store['{PATIENT_B['session_id']}'].rfr = {dossier_B.rfr}€")
    print(f"     → store['{PATIENT_A['session_id']}'].rfr = {store.get(PATIENT_A['session_id']).rfr}€ (INTACT)")

    # 3. Patient A pose sa question
    print(f"\n  3. {PATIENT_A['nom']} demande: \"{PATIENT_A['question']}\"")
    reponse_A = orch.recevoir_message(PATIENT_A["session_id"], PATIENT_A["question"])
    print(f"     → Réponse: {reponse_A[:200]}...")

    # 4. Patient B pose sa question
    print(f"\n  4. {PATIENT_B['nom']} demande: \"{PATIENT_B['question']}\"")
    reponse_B = orch.recevoir_message(PATIENT_B["session_id"], PATIENT_B["question"])
    print(f"     → Réponse: {reponse_B[:200]}...")

    # Vérifications
    # Patient A doit être éligible (CSS gratuite)
    A_correct = all(kw.lower() in reponse_A.lower() for kw in PATIENT_A["attendu_contient"])
    A_pas_fuite = not any(kw.lower() in reponse_A.lower() for kw in PATIENT_A["attendu_ne_contient_pas"])
    # Patient B doit être non éligible
    B_correct = any(kw.lower() in reponse_B.lower() for kw in PATIENT_B["attendu_contient"])

    isolation_ok = A_correct and A_pas_fuite and B_correct

    print(f"\n  {'✅ PASS' if isolation_ok else '❌ FAIL'}: ", end="")
    if isolation_ok:
        print(f"Isolation correcte !")
        print(f"     Patient A (RFR 9200€) → éligible CSS gratuite ✅")
        print(f"     Patient B (RFR 60000€) → non éligible ✅")
        print(f"     Aucune fuite de données entre les sessions.")
    else:
        print(f"ÉCHEC d'isolation")

    return isolation_ok


# ──────────────────────────────────────────────
# Test 3: Concurrence réelle avec threads
# ──────────────────────────────────────────────

def test_concurrence_threads():
    """
    Lance 3 patients en parallèle avec ThreadPoolExecutor.
    Simule des requêtes HTTP simultanées sur l'API.
    """
    print("\n" + "═" * 70)
    print("  TEST 3: Concurrence réelle (3 patients en parallèle, 50 itérations)")
    print("  ATTENDU: 0 fuite de données sur 150 requêtes")
    print("═" * 70)

    store = MemoryStore()
    orch = OrchestrateurSanteStateless(state_store=store, mode_conversation="local")

    patients = [PATIENT_A, PATIENT_B, PATIENT_C]
    iterations = 50
    total = len(patients) * iterations
    fuites = 0
    lock = threading.Lock()

    def scenario_patient(patient):
        nonlocal fuites
        for i in range(iterations):
            sid = f"{patient['session_id']}#{i}"
            # Soumission
            orch.traiter_document(
                session_id=sid,
                donnees_ocr=patient["donnees_ocr"],
                age=patient.get("age", 35),
                situation_reguliere=patient.get("situation_reguliere", True),
            )
            # Petite pause pour encourager l'entrelacement
            time.sleep(0.0001)

            # Question
            reponse = orch.recevoir_message(sid, patient["question"])

            # Vérification: la réponse doit correspondre AU PATIENT
            # Au moins un des mots attendus doit être présent
            attendu = patient["attendu_contient"]
            if not any(kw.lower() in reponse.lower() for kw in attendu):
                with lock:
                    fuites += 1
                    if fuites <= 3:
                        print(f"  ⚠️ Fuite détectée: {patient['nom']} iter {i}")
                        print(f"     Attendu un de {attendu} dans la réponse")
                        print(f"     Reçu: {reponse[:150]}")

    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(scenario_patient, p) for p in patients]
        for f in as_completed(futures):
            f.result()

    print(f"\n  Résultat: {total - fuites}/{total} requêtes correctes ({fuites} fuite(s))")
    print(f"  {'✅ PASS' if fuites == 0 else '❌ FAIL'}: {'Aucune fuite' if fuites == 0 else f'{fuites} fuites détectées'}")
    return fuites == 0


# ──────────────────────────────────────────────
# Test 4: Persistance SQLite (survit au redémarrage)
# ──────────────────────────────────────────────

def test_persistance_sqlite():
    """
    Vérifie que le store SQLite persiste les données entre deux instances
    d'orchestrateur (simule un redémarrage du serveur).
    """
    print("\n" + "═" * 70)
    print("  TEST 4: Persistance SQLite (survie au redémarrage)")
    print("  ATTENDU: Les sessions survivent entre deux instances")
    print("═" * 70)

    db_path = "/tmp/test_sante_benchmark.db"
    if os.path.exists(db_path):
        os.remove(db_path)

    # Instance 1: création de session
    store1 = SQLiteStore(db_path=db_path)
    orch1 = OrchestrateurSanteStateless(state_store=store1, mode_conversation="local")
    orch1.traiter_document(
        session_id="patient_persistant",
        donnees_ocr=PATIENT_A["donnees_ocr"],
        age=PATIENT_A["age"],
    )
    print(f"\n  1. Instance 1: session créée (RFR {PATIENT_A['donnees_ocr']['revenu_fiscal_de_reference']}€)")
    print(f"     store1.count() = {store1.count()}")

    # Instance 2: redémarrage (nouveau store, même fichier)
    store2 = SQLiteStore(db_path=db_path)
    orch2 = OrchestrateurSanteStateless(state_store=store2, mode_conversation="local")
    print(f"\n  2. Instance 2 (redémarrage): store2.count() = {store2.count()}")

    # Vérification: la session est toujours là
    reponse = orch2.recevoir_message("patient_persistant", "Suis-je éligible à la CSS ?")
    print(f"\n  3. Question après redémarrage: \"{reponse[:150]}...\"")

    ok = "éligible" in reponse.lower() and "gratuite" in reponse.lower()
    print(f"\n  {'✅ PASS' if ok else '❌ FAIL'}: {'Session persistée correctement' if ok else 'Perte de session'}")

    # Cleanup
    os.remove(db_path)
    return ok


# ──────────────────────────────────────────────
# Test 5: Summary table
# ──────────────────────────────────────────────

def print_summary(results: dict):
    print("\n" + "═" * 70)
    print("  TABLEAU RÉCAPITULATIF")
    print("═" * 70)
    print(f"  {'Test':<50} {'Résultat':>10}")
    print("  " + "─" * 60)
    for nom, passed in results.items():
        status = "✅ PASS" if passed else "❌ FAIL"
        print(f"  {nom:<50} {status:>10}")
    print("  " + "─" * 60)
    total = len(results)
    ok = sum(1 for v in results.values() if v)
    print(f"  {'Total':<50} {ok}/{total:>6}")
    print("═" * 70)


# ──────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────

if __name__ == "__main__":
    print("╔" + "═" * 68 + "╗")
    print("║  BENCHMARK DE CONCURRENCE — Architecture Stateless vs Stateful       ║")
    print("╚" + "═" * 68 + "╝")

    results = {}

    results["Ancien Orchestrateur (race condition)"] = test_ancien_orchestrateur()
    results["Nouvel Orchestrateur (isolation)"] = test_nouvel_orchestrateur()
    results["Concurrence 150 requêtes parallèles"] = test_concurrence_threads()
    results["Persistance SQLite (redémarrage)"] = test_persistance_sqlite()

    print_summary(results)

    # Exit code: 0 si tous les nouveaux tests passent ET l'ancien échoue
    expected = {
        "Ancien Orchestrateur (race condition)": False,  # DOIT échouer
        "Nouvel Orchestrateur (isolation)": True,
        "Concurrence 150 requêtes parallèles": True,
        "Persistance SQLite (redémarrage)": True,
    }

    all_ok = all(results[k] == v for k, v in expected.items())
    sys.exit(0 if all_ok else 1)