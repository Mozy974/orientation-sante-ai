"""
eligibility_engine.py — Moteur déterministe d'éligibilité aux aides santé.

Évalue en règles pures (sans LLM) l'éligibilité d'un foyer fiscal à:
  - CSS gratuite (Complémentaire Santé Solidaire sans participation)
  - CSS avec participation
  - AME (Aide Médicale de l'État)
  - PUMA (Protection Universelle Maladie)

Le moteur consomme les données validées par moteur_fiscal.py et les barèmes
de seuils_aides.py. Toutes les décisions sont tracées et justifiées.
"""

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Optional
from seuils_aides import (
    BaremeCSS, BaremeAME, BaremePUMA, PASS_ANNUEL_2024,
    css_participation_annuelle, parts_vers_nb_personnes,
    AIDES_COMPLEMENTAIRES,
)

# ──────────────────────────────────────────────
# Types de sortie
# ──────────────────────────────────────────────

@dataclass
class AideResultat:
    """Résultat d'éligibilité pour une aide spécifique."""
    aide: str
    nom: str
    eligible: bool
    modalite: str  # "gratuite", "avec_participation", "non_applicable"
    details: dict = field(default_factory=dict)
    motif_refus: Optional[str] = None
    demarche: str = ""
    documents_requis: list[str] = field(default_factory=list)


@dataclass
class DossierSante:
    """
    Dossier consolidé: données fiscales validées + contexte utilisateur.
    C'est l'objet qui circule entre les agents.
    """
    # Données fiscales (depuis moteur_fiscal.py)
    rfr: int
    nombre_parts: float
    situation_famille: str
    annee_revenus: int
    # Contexte utilisateur (collecté par l'agent conversation)
    age_beneficiaire: int = 35
    nb_beneficiaires_foyer: int = 1
    situation_reguliere: bool = True  # True = en situation régulière, False = irrégulière
    residence_stable: bool = True     # résidence en France ≥ 3 mois
    dept_residence: str = ""
    # Résultats
    aides: list[AideResultat] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    # Méta
    valide: bool = True
    erreurs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ──────────────────────────────────────────────
# Moteur d'éligibilité
# ──────────────────────────────────────────────

class EligibilityEngine:
    """Moteur déterministe: règles → aide."""

    def __init__(self):
        self.bareme_css = BaremeCSS()
        self.bareme_ame = BaremeAME()
        self.bareme_puma = BaremePUMA()

    # ─── CSS ───

    def evaluer_css(self, dossier: DossierSante) -> AideResultat:
        """Évalue l'éligibilité à la CSS (gratuite ou avec participation)."""
        info = AIDES_COMPLEMENTAIRES["css"]
        result = AideResultat(
            aide="css",
            nom=info["nom"],
            eligible=False,
            modalite="non_applicable",
            demarche=info["demarche"],
            documents_requis=info["documents"],
        )

        # Prérequis: situation régulière
        if not dossier.situation_reguliere:
            result.motif_refus = "CSS réservée aux personnes en situation régulière. " \
                                 "Considérer l'AME (Aide Médicale de l'État)."
            return result

        parts = dossier.nombre_parts
        rfr = dossier.rfr

        plafond_gratuite = self.bareme_css.plafond_gratuite(parts)
        plafond_participation = self.bareme_css.plafond_participation(parts)

        if rfr <= plafond_gratuite:
            result.eligible = True
            result.modalite = "gratuite"
            result.details = {
                "plafond_rfr_gratuite": plafond_gratuite,
                "rfr_declare": rfr,
                "marge": plafond_gratuite - rfr,
                "participation_financiere": 0,
                "nombre_parts": parts,
            }
            return result

        if rfr <= plafond_participation:
            # CSS avec participation
            participation = css_participation_annuelle(
                dossier.age_beneficiaire, dossier.nb_beneficiaires_foyer
            )
            result.eligible = True
            result.modalite = "avec_participation"
            result.details = {
                "plafond_rfr_participation": plafond_participation,
                "rfr_declare": rfr,
                "marge": plafond_participation - rfr,
                "nombre_parts": parts,
                "participation_financiere": participation,
            }
            return result

        result.motif_refus = (
            f"RFR ({rfr}€) > plafond CSS ({plafond_participation}€) "
            f"pour {parts} part(s). Non éligible."
        )
        return result

    # ─── AME ───

    def evaluer_ame(self, dossier: DossierSante) -> AideResultat:
        """Évalue l'éligibilité à l'Aide Médicale de l'État."""
        info = AIDES_COMPLEMENTAIRES["aide_medical_etat"]
        result = AideResultat(
            aide="ame",
            nom=info["nom"],
            eligible=False,
            modalite="non_applicable",
            demarche=info["demarche"],
            documents_requis=info["documents"],
        )

        # Prérequis: situation irrégulière (sinon → CSS)
        if dossier.situation_reguliere:
            result.motif_refus = "L'AME est réservée aux personnes en situation irrégulière. " \
                                 "Vous êtes en situation régulière: la CSS est plus appropriée."
            return result

        # Prérequis: résidence stable ≥ 3 mois
        if not dossier.residence_stable:
            result.motif_refus = "Résidence en France < 3 mois: condition de stabilité non remplie."
            return result

        # Estimation du nombre de personnes au foyer
        nb_personnes = max(dossier.nb_beneficiaires_foyer, parts_vers_nb_personnes(dossier.nombre_parts))
        seuil = self.bareme_ame.seuil_annuel(nb_personnes)
        rfr_estime = dossier.rfr  # AME utilise les ressources, pas strictement le RFR

        if rfr_estime <= seuil:
            result.eligible = True
            result.modalite = "gratuite"
            result.details = {
                "seuil_ressources": round(seuil, 2),
                "rfr_declare": rfr_estime,
                "marge": round(seuil - rfr_estime, 2),
                "nb_personnes_foyer": nb_personnes,
            }
        else:
            result.motif_refus = (
                f"Ressources ({rfr_estime}€) > seuil AME ({round(seuil,2)}€) "
                f"pour {nb_personnes} personne(s)."
            )
        return result

    # ─── PUMA ───

    def evaluer_puma(self, dossier: DossierSante) -> AideResultat:
        """Évalue l'affiliation à la PUMA."""
        info = AIDES_COMPLEMENTAIRES["puma"]
        result = AideResultat(
            aide="puma",
            nom=info["nom"],
            eligible=False,
            modalite="non_applicable",
            demarche=info["demarche"],
            documents_requis=info["documents"],
        )

        if not dossier.residence_stable:
            result.motif_refus = "Résidence en France < 3 mois: condition de stabilité non remplie."
            return result

        result.eligible = True
        result.modalite = "affiliation"
        result.details = {
            "affiliation": "Droit ouvert (résidence stable ≥ 3 mois)",
            "seuil_exoneration_cotisation": round(self.bareme_puma.seuil_exoneration_cotisation, 2),
            "exonere_cotisation": dossier.rfr < self.bareme_puma.seuil_exoneration_cotisation,
            "rfr_declare": dossier.rfr,
        }
        return result

    # ─── Pipeline complet ───

    def evaluer(self, dossier: DossierSante) -> DossierSante:
        """Évalue toutes les aides et peuple le dossier."""
        dossier.aides = [
            self.evaluer_css(dossier),
            self.evaluer_ame(dossier),
            self.evaluer_puma(dossier),
        ]
        # Recommandations prioritaires
        self._generer_recommandations(dossier)
        return dossier

    def _generer_recommandations(self, dossier: DossierSante) -> None:
        """Génère les recommandations priorisées."""
        recs = []
        for aide in dossier.aides:
            if aide.eligible and aide.modalite == "gratuite":
                if aide.aide == "css":
                    recs.append(
                        f"⭐ PRIORITÉ: Demander la CSS gratuite sur ameli.fr. "
                        f"RFR {dossier.rfr}€ ≤ plafond {aide.details.get('plafond_rfr_gratuite','?')}€. "
                        f"Aucune participation financière. Couvre 100% du reste à charge."
                    )
                elif aide.aide == "ame":
                    recs.append(
                        f"⭐ PRIORITÉ: Déposer une demande AME à la CPAM. "
                        f"Ressources ≤ seuil. Soins 100% couverts (y compris hospitalisation)."
                    )
                elif aide.aide == "puma":
                    recs.append(
                        f"ℹ️ PUMA: Vous êtes affilié(e) à l'Assurance Maladie. "
                        f"Cotisation: {'exonérée' if aide.details.get('exonere_cotisation') else 'due (travailleur non-salarié)'}."
                    )
            elif aide.eligible and aide.modalite == "avec_participation":
                p = aide.details.get("participation_financiere", {})
                recs.append(
                    f"✅ CSS avec participation: {p.get('montant_mensuel','?')}€/mois "
                    f"({p.get('montant_total_annuel','?')}€/an). "
                    f"Demander sur ameli.fr."
                )
        # Fallback: si ni CSS ni AME ne sont éligibles (PUMA = affiliation seule, pas d'aide financière)
        aides_financieres = [a for a in dossier.aides if a.aide in ("css", "ame") and a.eligible]
        if not aides_financieres:
            recs.append(
                "⚠️ Aucune aide financière identifiée (CSS/AME). Considérer: PASS (Permanences d'Accès aux Soins de Santé), "
                "médecine de ville avec tarif conventionné, ou associations (Médecins du Monde, Croix-Rouge)."
            )
        dossier.recommendations = recs


# ──────────────────────────────────────────────
# Interface: moteur_fiscal → eligibility_engine
# ──────────────────────────────────────────────

def dossier_depuis_validation(
    donnees_validees: dict,
    age: int = 35,
    nb_foyer: int = 1,
    situation_reguliere: bool = True,
    residence_stable: bool = True,
    dept: str = "",
) -> DossierSante:
    """
    Construit un DossierSante à partir de la sortie de moteur_fiscal.valider_extraction_fiscale().
    
    Usage:
        resultat = valider_extraction_fiscale(donnees_ocr)
        if resultat["valide"]:
            dossier = dossier_depuis_validation(resultat["donnees"], age=42, ...)
    """
    d = donnees_validees
    return DossierSante(
        rfr=d["rfr"],
        nombre_parts=d["nombre_parts"],
        situation_famille=d["situation_famille"],
        annee_revenus=d["annee_revenus"],
        age_beneficiaire=age,
        nb_beneficiaires_foyer=nb_foyer,
        situation_reguliere=situation_reguliere,
        residence_stable=residence_stable,
        dept_residence=dept,
    )