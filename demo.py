"""
demo.py — Démonstration interactive du pipeline complet d'orientation santé.

Lance: python demo.py
Puis suivez les instructions à l'écran.

Modes:
  1. Démonstration auto (3 profils types)
  2. Session interactive (entrez vos propres données)
  3. Démonstration conversation (posez des questions)
"""

import sys
import os

# Add current dir to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from moteur_fiscal import valider_extraction_fiscale
from eligibility_engine import EligibilityEngine, DossierSante, dossier_depuis_validation
from agent_orientation_sante import (
    OrchestrateurSante, AgentCollecte, AgentEligibilite,
    AgentOrientation, AgentConversation, ollama_call,
)

PROFILS_TYPES = [
    {
        "nom": "Célibataire modeste (situation régulière)",
        "ocr": {
            "revenu_fiscal_de_reference": 9200,
            "nombre_de_parts_fiscales": 1.5,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        },
        "age": 35, "nb_foyer": 1, "reg": True, "res": True, "dept": "974",
    },
    {
        "nom": "Personne en situation irrégulière (RFR faible)",
        "ocr": {
            "revenu_fiscal_de_reference": 4000,
            "nombre_de_parts_fiscales": 1.0,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        },
        "age": 45, "nb_foyer": 1, "reg": False, "res": True, "dept": "75",
    },
    {
        "nom": "Couuple senior — RFR limite CSS participation",
        "ocr": {
            "revenu_fiscal_de_reference": 20000,
            "nombre_de_parts_fiscales": 2.0,
            "situation_du_foyer": "M",
            "annee_des_revenus": 2024,
        },
        "age": 62, "nb_foyer": 2, "reg": True, "res": True, "dept": "35",
    },
    {
        "nom": "Foyer aisé — non éligible aux aides",
        "ocr": {
            "revenu_fiscal_de_reference": 60000,
            "nombre_de_parts_fiscales": 2.0,
            "situation_du_foyer": "M",
            "annee_des_revenus": 2024,
        },
        "age": 50, "nb_foyer": 2, "reg": True, "res": True, "dept": "974",
    },
]


def demo_auto():
    """Démonstration auto avec profils types."""
    print("\n" + "═" * 60)
    print("  DÉMONSTRATION AUTOMATIQUE — PROFILS TYPES")
    print("═" * 60)

    orch = OrchestrateurSante(mode_conversation="local")

    for i, profil in enumerate(PROFILS_TYPES, 1):
        print(f"\n{'─' * 60}")
        print(f"  PROFIL {i}: {profil['nom']}")
        print(f"{'─' * 60}")

        resultat = orch.traiter(
            donnees_ocr=profil["ocr"],
            age=profil["age"],
            nb_foyer=profil["nb_foyer"],
            situation_reguliere=profil["reg"],
            residence_stable=profil["res"],
            dept=profil["dept"],
        )
        print(resultat["synthese"])

        # Questions de démonstration
        print(f"\n  💬 Exemples de questions:")
        questions = ["Suis-je éligible à la CSS ?", "C'est quoi l'AME ?", "Quels documents fournir ?"]
        for q in questions:
            print(f"  Q: {q}")
            print(f"  R: {orch.poser_question(q)}")
            print()

    input("\n[Entrée pour revenir au menu] ")


def demo_interactive():
    """Session interactive: l'utilisateur entre ses propres données."""
    print("\n" + "═" * 60)
    print("  SESSION INTERACTIVE — VOS DONNÉES")
    print("═" * 60)

    # Collecte des données fiscales
    print("\n📋 Données fiscales (simulant l'extraction OCR de votre avis d'imposition):")
    try:
        rfr = int(input("  RFR (revenu fiscal de référence) en €: "))
        parts = float(input("  Nombre de parts fiscales (ex: 1, 1.5, 2): "))
        situation = input("  Situation (C/M/P/D/V): ").strip().upper()
        annee = int(input("  Année des revenus (ex: 2024): "))
    except (ValueError, EOFError):
        print("  Entrée invalide.")
        return

    donnees_ocr = {
        "revenu_fiscal_de_reference": rfr,
        "nombre_de_parts_fiscales": parts,
        "situation_du_foyer": situation,
        "annee_des_revenus": annee,
    }

    # Validation fiscale
    print("\n🔍 Validation fiscale...")
    resultat_fiscal = valider_extraction_fiscale(donnees_ocr)
    if not resultat_fiscal["valide"]:
        print("  ❌ Données invalides:")
        for err in resultat_fiscal["messages_erreur"]:
            print(f"     • {err}")
        return
    print("  ✅ Données validées")

    # Collecte contexte
    print("\n👤 Contexte personnel:")
    try:
        age = int(input("  Votre âge: "))
        nb_foyer = int(input("  Nombre de bénéficiaires dans le foyer: "))
        reg = input("  Situation régulière (oui/non): ").strip().lower() in ("oui", "o", "1")
        res = input("  Résidence stable ≥ 3 mois (oui/non): ").strip().lower() in ("oui", "o", "1")
        dept = input("  Département (ex: 974): ").strip()
    except (ValueError, EOFError):
        print("  Entrée invalide, utilisation des valeurs par défaut.")
        age, nb_foyer, reg, res, dept = 35, 1, True, True, ""

    # Pipeline complet
    orch = OrchestrateurSante(mode_conversation="local")
    resultat = orch.traiter(
        donnees_ocr=donnees_ocr,
        age=age, nb_foyer=nb_foyer,
        situation_reguliere=reg, residence_stable=res, dept=dept,
    )
    print(f"\n{resultat['synthese']}")

    # Mode conversation
    print("\n" + "─" * 60)
    print("  💬 MODE CONVERSATION (tapez 'quitter' pour stopper)")
    print("─" * 60)
    print("  Posez vos questions sur: CSS, AME, PUMA, documents, démarches...")

    while True:
        try:
            question = input("\n  Vous > ").strip()
        except EOFError:
            break
        if question.lower() in ("quitter", "q", "exit", "bye"):
            break
        if not question:
            continue
        reponse = orch.poser_question(question)
        print(f"  Assistant > {reponse}")

    print("\n  Merci d'avoir utilisé l'assistant d'orientation santé 💙")


def demo_conversation_llm():
    """Démo avec LLM local (Ollama)."""
    print("\n" + "═" * 60)
    print("  DÉMONSTRATION CONVERSATION LLM (Ollama)")
    print("═" * 60)

    # Vérifier qu'Ollama est disponible
    print("\n  Vérification d'Ollama...")
    test_resp = ollama_call("Dis 'bonjour' en une phrase.", model="llama3.2")
    if test_resp.startswith("[Erreur"):
        print(f"  {test_resp}")
        print("  Bascule en mode local (rule-based).")
        input("\n[Entrée pour continuer en mode local] ")
        demo_interactive()
        return

    print("  ✅ Ollama disponible!")

    # Dossier de test
    orch = OrchestrateurSante(mode_conversation="llm", llm_call=ollama_call)
    resultat = orch.traiter(
        donnees_ocr={
            "revenu_fiscal_de_reference": 9200,
            "nombre_de_parts_fiscales": 1.5,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        },
        age=35, situation_reguliere=True,
    )
    print(resultat["synthese"])

    print("\n  💬 Posez vos questions (tapez 'quitter' pour stopper):")
    while True:
        try:
            question = input("\n  Vous > ").strip()
        except EOFError:
            break
        if question.lower() in ("quitter", "q", "exit"):
            break
        if not question:
            continue
        reponse = orch.poser_question(question)
        print(f"  LLM > {reponse}")


# ──────────────────────────────────────────────
# Menu
# ──────────────────────────────────────────────

MENU = """
╔══════════════════════════════════════════════════════════╗
║   ASSISTANT MULTI-AGENTS D'ORIENTATION SANTÉ             ║
║   Aides: CSS · AME · PUMA · Orientation parcours          ║
╠══════════════════════════════════════════════════════════╣
║                                                           ║
║   1. Démonstration auto (4 profils types)                 ║
║   2. Session interactive (vos propres données)            ║
║   3. Démonstration conversation LLM (Ollama)              ║
║   4. Lancer la suite de tests                             ║
║   q. Quitter                                              ║
║                                                           ║
╚══════════════════════════════════════════════════════════╝
"""


def main():
    while True:
        print(MENU)
        choix = input("  Choix > ").strip().lower()
        if choix == "1":
            demo_auto()
        elif choix == "2":
            demo_interactive()
        elif choix == "3":
            demo_conversation_llm()
        elif choix == "4":
            os.system(f"{sys.executable} test_complet.py")
            input("\n[Entrée pour continuer] ")
        elif choix in ("q", "quit", "exit"):
            print("  À bientôt 💙")
            break
        else:
            print("  Choix invalide.")


if __name__ == "__main__":
    main()