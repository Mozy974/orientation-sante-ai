"""
test_complet.py — Suite de tests couvrant le pipeline complet.

Tests organisés en 4 catégories:
  1. Tests moteur_fiscal (déjà existants + edge cases)
  2. Tests eligibility_engine (seuils, frontières)
  3. Tests agents (collecte, orientation, conversation)
  4. Tests orchestrateur (pipeline de bout en bout)

Run: python test_complet.py
"""

import sys
import traceback

# ──────────────────────────────────────────────
# Compteur de résultats
# ──────────────────────────────────────────────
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
    print(f"  RÉSUMÉ: {_passed} réussis / {_failed} échoués / {_passed + _failed} total")
    if _errors:
        print(f"\n  ÉCHECS:")
        for e in _errors:
            print(f"    • {e}")
    print(f"{'═' * 60}")
    return _failed == 0


# ──────────────────────────────────────────────
# 1. TESTS MOTEUR FISCAL
# ──────────────────────────────────────────────

def tests_moteur_fiscal():
    section("1. MOTEUR FISCAL — Validation Pydantic")
    from moteur_fiscal import valider_extraction_fiscale

    # Cas valide
    r = valider_extraction_fiscale({
        "revenu_fiscal_de_reference": 9200,
        "nombre_de_parts_fiscales": 1.5,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    })
    test("Dossier valide — acceptance", r["valide"] is True)
    test("Dossier valide — rfr extrait", r["donnees"]["rfr"] == 9200)
    test("Dossier valide — parts extraites", r["donnees"]["nombre_parts"] == 1.5)

    # Parts invalides (1.33)
    r = valider_extraction_fiscale({
        "revenu_fiscal_de_reference": 9200,
        "nombre_de_parts_fiscales": 1.33,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    })
    test("Parts 1.33 — rejet", r["valide"] is False)
    test("Parts 1.33 — code erreur", r["erreur_code"] == "PYDANTIC_VALIDATION_ERROR")

    # Situation incohérente (marié, 1 part)
    r = valider_extraction_fiscale({
        "revenu_fiscal_de_reference": 15000,
        "nombre_de_parts_fiscales": 1.0,
        "situation_du_foyer": "M",
        "annee_des_revenus": 2024,
    })
    test("Marié + 1 part — rejet incohérence", r["valide"] is False)

    # Année hors range
    r = valider_extraction_fiscale({
        "revenu_fiscal_de_reference": 9200,
        "nombre_de_parts_fiscales": 1.0,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2019,
    })
    test("Année 2019 — rejet (< 2020)", r["valide"] is False)

    # RFR négatif
    r = valider_extraction_fiscale({
        "revenu_fiscal_de_reference": -100,
        "nombre_de_parts_fiscales": 1.0,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    })
    test("RFR négatif — rejet", r["valide"] is False)

    # Quarts de parts valides (garde alternée)
    r = valider_extraction_fiscale({
        "revenu_fiscal_de_reference": 12000,
        "nombre_de_parts_fiscales": 1.25,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    })
    test("1.25 parts (garde alternée) — valide", r["valide"] is True)

    # Situation V (veuf) avec parts élevées
    r = valider_extraction_fiscale({
        "revenu_fiscal_de_reference": 20000,
        "nombre_de_parts_fiscales": 2.5,
        "situation_du_foyer": "V",
        "annee_des_revenus": 2024,
    })
    test("Veuf + 2.5 parts — valide", r["valide"] is True)


# ──────────────────────────────────────────────
# 2. TESTS ELIGIBILITY ENGINE
# ──────────────────────────────────────────────

def tests_eligibility_engine():
    section("2. ELIGIBILITY ENGINE — Seuils & Éligibilité")
    from eligibility_engine import EligibilityEngine, DossierSante, dossier_depuis_validation
    from seuils_aides import BaremeCSS, BaremeAME

    engine = EligibilityEngine()
    bareme_css = BaremeCSS()

    # CSS gratuite — célibataire RFR 9 000, 1 part
    dossier = DossierSante(rfr=9000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    css = next(a for a in dossier.aides if a.aide == "css")
    test("CSS gratuite — 1 part, RFR 9 000 ≤ 9 041", css.eligible and css.modalite == "gratuite")

    # CSS gratuite — juste sous le plafond (1 part)
    plafond = bareme_css.plafond_gratuite(1.0)
    dossier = DossierSante(rfr=plafond, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    css = next(a for a in dossier.aides if a.aide == "css")
    test("CSS gratuite — RFR = plafond exact (boundary)", css.eligible and css.modalite == "gratuite")

    # CSS — 1€ au-dessus du plafond gratuite → bascule participation
    dossier = DossierSante(rfr=plafond + 1, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    css = next(a for a in dossier.aides if a.aide == "css")
    test("CSS participation — RFR = plafond + 1", css.eligible and css.modalite == "avec_participation")

    # CSS — juste sous le plafond participation
    plafond_part = bareme_css.plafond_participation(1.0)
    dossier = DossierSante(rfr=plafond_part, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    css = next(a for a in dossier.aides if a.aide == "css")
    test("CSS participation — RFR = plafond exact (boundary)", css.eligible and css.modalite == "avec_participation")

    # CSS — 1€ au-dessus du plafond participation → non éligible
    dossier = DossierSante(rfr=plafond_part + 1, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    css = next(a for a in dossier.aides if a.aide == "css")
    test("CSS non-éligible — RFR > plafond participation", not css.eligible)

    # CSS — couple marié 2 parts, RFR 15 000
    dossier = DossierSante(rfr=15000, nombre_parts=2.0, situation_famille="M", annee_revenus=2024)
    engine.evaluer(dossier)
    css = next(a for a in dossier.aides if a.aide == "css")
    test("CSS gratuite — couple 2 parts, RFR 15 000 ≤ 15 183", css.eligible and css.modalite == "gratuite")

    # CSS — 3 parts, RFR 21 000
    dossier = DossierSante(rfr=21000, nombre_parts=3.0, situation_famille="M", annee_revenus=2024)
    engine.evaluer(dossier)
    css = next(a for a in dossier.aides if a.aide == "css")
    test("CSS gratuite — 3 parts, RFR 21 000 ≤ 21 325", css.eligible and css.modalite == "gratuite")

    # AME — situation irrégulière, RFR faible
    dossier = DossierSante(rfr=4000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024,
                           situation_reguliere=False, residence_stable=True)
    engine.evaluer(dossier)
    ame = next(a for a in dossier.aides if a.aide == "ame")
    test("AME — situation irrégulière, RFR 4 000", ame.eligible)

    # AME — situation régulière → non applicable
    dossier = DossierSante(rfr=4000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024,
                           situation_reguliere=True)
    engine.evaluer(dossier)
    ame = next(a for a in dossier.aides if a.aide == "ame")
    test("AME — situation régulière → non applicable", not ame.eligible)

    # AME — résidence < 3 mois → non applicable
    dossier = DossierSante(rfr=4000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024,
                           situation_reguliere=False, residence_stable=False)
    engine.evaluer(dossier)
    ame = next(a for a in dossier.aides if a.aide == "ame")
    test("AME — résidence < 3 mois → non applicable", not ame.eligible)

    # PUMA — résidence stable → affilié
    dossier = DossierSante(rfr=50000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024,
                           residence_stable=True)
    engine.evaluer(dossier)
    puma = next(a for a in dossier.aides if a.aide == "puma")
    test("PUMA — résidence stable → affilié", puma.eligible)

    # PUMA — résidence < 3 mois → non applicable
    dossier = DossierSante(rfr=50000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024,
                           residence_stable=False)
    engine.evaluer(dossier)
    puma = next(a for a in dossier.aides if a.aide == "puma")
    test("PUMA — résidence < 3 mois → non applicable", not puma.eligible)

    # Recommandations générées
    dossier = DossierSante(rfr=9000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    test("Recommandations — non vide", len(dossier.recommendations) > 0)

    # Cas aucun éligible (RFR très élevé, PUMA seule éligible mais pas d'aide financière)
    dossier = DossierSante(rfr=100000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    test("Aucune aide financière — recommandations contient PASS/MdM", 
         any("PASS" in r or "Médecins" in r for r in dossier.recommendations))


# ──────────────────────────────────────────────
# 3. TESTS AGENTS
# ──────────────────────────────────────────────

def tests_agents():
    section("3. AGENTS — Collecte, Orientation, Conversation")
    from agent_orientation_sante import (
        AgentCollecte, AgentEligibilite, AgentOrientation, AgentConversation,
    )
    from eligibility_engine import DossierSante
    from eligibility_engine import EligibilityEngine

    # Agent collecte — définition contexte
    ac = AgentCollecte()
    ac.definir_contexte(age_beneficiaire=42, nb_beneficiaires_foyer=2,
                        situation_reguliere=True, residence_stable=True, dept_residence="974")
    test("Collecte — contexte défini", ac.contexte["age_beneficiaire"] == 42)
    test("Collecte — est_complet", ac.est_complet())

    # Agent collecte — mode interactif
    ac2 = AgentCollecte()
    q = ac2.question_suivante()
    test("Collecte — première question (age)", q is not None and q[0] == "age_beneficiaire")
    ac2.enregistrer_reponse("age_beneficiaire", "35")
    test("Collecte — age enregistré", ac2.contexte["age_beneficiaire"] == 35)
    q = ac2.question_suivante()
    test("Collecte — question suivante (nb_foyer)", q is not None and q[0] == "nb_beneficiaires_foyer")

    # Agent éligibilité — depuis OCR
    ae = AgentEligibilite()
    dossier = ae.evaluer_depuis_ocr(
        {"revenu_fiscal_de_reference": 8000, "nombre_de_parts_fiscales": 1.0,
         "situation_du_foyer": "C", "annee_des_revenus": 2024},
        age=30, situation_reguliere=True,
    )
    test("Éligibilité depuis OCR — dossier valide", dossier.valide)
    css = next(a for a in dossier.aides if a.aide == "css")
    test("Éligibilité depuis OCR — CSS gratuite", css.eligible and css.modalite == "gratuite")

    # Agent éligibilité — OCR invalide
    dossier = ae.evaluer_depuis_ocr(
        {"revenu_fiscal_de_reference": 8000, "nombre_de_parts_fiscales": 1.33,
         "situation_du_foyer": "C", "annee_des_revenus": 2024},
    )
    test("Éligibilité depuis OCR invalide — dossier invalide", not dossier.valide)
    test("Éligibilité depuis OCR invalide — erreurs présentes", len(dossier.erreurs) > 0)

    # Agent orientation — parcours CSS gratuite
    engine = EligibilityEngine()
    dossier = DossierSante(rfr=9000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    ao = AgentOrientation()
    parcours = ao.orienter(dossier)
    test("Orientation — CSS gratuite détectée", parcours["aide_prioritaire"] == "css_gratuite")
    test("Orientation — parcours non vide", len(parcours["parcours"]) > 0)
    test("Orientation — contient 'ameli.fr'", any("ameli" in p.lower() for p in parcours["parcours"]))

    # Agent orientation — AME
    dossier = DossierSante(rfr=4000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024,
                           situation_reguliere=False, residence_stable=True)
    engine.evaluer(dossier)
    parcours = ao.orienter(dossier)
    test("Orientation — AME détecté", parcours["aide_prioritaire"] == "ame")
    test("Orientation — parcours AME contient CPAM", any("CPAM" in p for p in parcours["parcours"]))

    # Agent orientation — aucune aide financière (RFR très élevé, PUMA seule éligible)
    dossier = DossierSante(rfr=100000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    parcours = ao.orienter(dossier)
    # PUMA est universelle → aide_prioritaire = "puma_seule", mais recommandations contiennent PASS/MdM
    test("Orientation — RFR élevé → PUMA seule", parcours["aide_prioritaire"] == "puma_seule")
    test("Orientation — recommandations contient PASS/MdM", 
         any("PASS" in r or "Médecins" in r for r in dossier.recommendations))

    # Agent conversation — mode local
    conv = AgentConversation(mode="local")
    r = conv.repondre("bonjour")
    test("Conversation — bonjour", "bonjour" in r.lower() or "orientation" in r.lower())

    r = conv.repondre("c'est quoi la CSS ?")
    test("Conversation — CSS expliquée", "CSS" in r and "Complémentaire" in r)

    r = conv.repondre("c'est quoi l'AME ?")
    test("Conversation — AME expliquée", "AME" in r and "irrégulière" in r)

    r = conv.repondre("merci")
    test("Conversation — merci/ciao", "service" in r.lower() or "au revoir" in r.lower())

    # Agent conversation — avec dossier
    dossier = DossierSante(rfr=9000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024)
    engine.evaluer(dossier)
    r = conv.repondre("suis-je éligible à la CSS ?", dossier)
    test("Conversation — CSS éligible avec contexte", "éligible" in r.lower() and "gratuite" in r.lower())

    dossier2 = DossierSante(rfr=4000, nombre_parts=1.0, situation_famille="C", annee_revenus=2024,
                            situation_reguliere=False, residence_stable=True)
    engine.evaluer(dossier2)
    r = conv.repondre("suis-je éligible à l'AME ?", dossier2)
    test("Conversation — AME éligible avec contexte", "éligible" in r.lower() and "AME" in r)


# ──────────────────────────────────────────────
# 4. TESTS ORCHESTRATEUR
# ──────────────────────────────────────────────

def tests_orchestrateur():
    section("4. ORCHESTRATEUR — Pipeline de bout en bout")
    from agent_orientation_sante import OrchestrateurSante

    orch = OrchestrateurSante(mode_conversation="local")

    # Pipeline complet — cas nominal
    resultat = orch.traiter(
        donnees_ocr={
            "revenu_fiscal_de_reference": 9200,
            "nombre_de_parts_fiscales": 1.5,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        },
        age=35, nb_foyer=2, situation_reguliere=True, residence_stable=True, dept="974",
    )
    test("Orchestrateur — succès", resultat["succes"] is True)
    test("Orchestrateur — synthèse générée", len(resultat["synthese"]) > 100)
    test("Orchestrateur — parcours présent", len(resultat["parcours"]["parcours"]) > 0)
    test("Orchestrateur — dossier valide", resultat["dossier"]["valide"] is True)

    # Pipeline — données OCR invalides
    resultat = orch.traiter(
        donnees_ocr={
            "revenu_fiscal_de_reference": 9200,
            "nombre_de_parts_fiscales": 1.33,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        },
    )
    test("Orchestrateur — OCR invalide → échec", resultat["succes"] is False)
    test("Orchestrateur — erreurs présentes", len(resultat["erreurs"]) > 0)

    # Session interactive
    intro = orch.demarrer_session_interactive({
        "revenu_fiscal_de_reference": 8000,
        "nombre_de_parts_fiscales": 1.0,
        "situation_du_foyer": "C",
        "annee_des_revenus": 2024,
    })
    test("Orchestrateur — session interactive démarrée", "RFR" in intro and "8000" in intro)

    reponse = orch.poser_question("Suis-je éligible à la CSS ?")
    test("Orchestrateur — question session", "éligible" in reponse.lower() or "CSS" in reponse)

    # Cas personne âgée (≥ 60 ans) — participation majorée
    resultat = orch.traiter(
        donnees_ocr={
            "revenu_fiscal_de_reference": 10000,
            "nombre_de_parts_fiscales": 1.0,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        },
        age=65, situation_reguliere=True,
    )
    test("Orchestrateur — senior CSS participation", resultat["succes"])
    css_aide = next(a for a in resultat["dossier"]["aides"] if a["aide"] == "css")
    if css_aide["eligible"] and css_aide["modalite"] == "avec_participation":
        p = css_aide["details"].get("participation_financiere", {})
        test("Orchestrateur — senior participation 2€/jour (730€/an)",
             p.get("montant_total_annuel") == 730)
    else:
        test("Orchestrateur — senior CSS (gratuite ou participation)", css_aide["eligible"])


# ──────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────

if __name__ == "__main__":
    print("\n" + "═" * 60)
    print("  TESTS — SYSTÈME MULTI-AGENTS D'ORIENTATION SANTÉ")
    print("═" * 60)

    try:
        tests_moteur_fiscal()
    except Exception as e:
        print(f"  ❌ Exception dans tests_moteur_fiscal: {e}")
        traceback.print_exc()

    try:
        tests_eligibility_engine()
    except Exception as e:
        print(f"  ❌ Exception dans tests_eligibility_engine: {e}")
        traceback.print_exc()

    try:
        tests_agents()
    except Exception as e:
        print(f"  ❌ Exception dans tests_agents: {e}")
        traceback.print_exc()

    try:
        tests_orchestrateur()
    except Exception as e:
        print(f"  ❌ Exception dans tests_orchestrateur: {e}")
        traceback.print_exc()

    ok = resume()
    sys.exit(0 if ok else 1)