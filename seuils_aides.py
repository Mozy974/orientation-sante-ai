"""
seuils_aides.py — Base de données des seuils et barèmes des aides santé françaises.

Sources: ameli.fr, service-public.fr — barèmes 2024 (basés sur revenus 2023).
PASS 2024 = 10 224,36 €/an (852,03 €/mois).

Toutes les valeurs sont en euros annuels (RFR = Revenu Fiscal de Référence).
"""

from dataclasses import dataclass

PASS_ANNUEL_2024 = 10_224.36
PASS_MENSUEL_2024 = 852.03

# ──────────────────────────────────────────────
# CSS — Complémentaire Santé Solidaire
# ──────────────────────────────────────────────

@dataclass(frozen=True)
class BaremeCSS:
    """Barème CSS 2024 (revenus 2023)."""
    # Plafonds RFR annuels pour CSS SANS participation (gratuite)
    gratuite: dict[float, float] = None  # parts → plafond RFR
    # Plafonds RFR annuels pour CSS AVEC participation
    participation: dict[float, float] = None
    # Montant de la participation annuelle par bénéficiaire
    participation_montant: dict[str, int] = None  # tranche âge → €/an
    # Plafond de participation familial
    participation_plafond_familial: int = None

    def __post_init__(self):
        object.__setattr__(self, 'gratuite', {
            1.0: 9_041, 1.5: 12_112, 2.0: 15_183, 2.5: 18_254,
            3.0: 21_325, 3.5: 24_396, 4.0: 27_467,
        })
        object.__setattr__(self, 'participation', {
            1.0: 12_314, 1.5: 16_510, 2.0: 20_705, 2.5: 24_900,
            3.0: 29_096, 3.5: 33_291, 4.0: 37_486,
        })
        object.__setattr__(self, 'participation_montant', {
            "moins_de_60": 1,    # 1 €/jour ≈ 365 €/an
            "plus_de_60": 2,      # 2 €/jour ≈ 730 €/an
        })
        object.__setattr__(self, 'participation_plafond_familial', {
            "moins_de_60": 550,   # plafond familial annuel
            "plus_de_60": 1100,
        })

    def plafond_gratuite(self, parts: float) -> float:
        """Retourne le plafond RFR pour CSS gratuite selon le nombre de parts."""
        parts_arrondi = round(parts * 4) / 4  # arrondi au quart le plus proche
        if parts_arrondi in self.gratuite:
            return self.gratuite[parts_arrondi]
        if parts_arrondi <= 4.0:
            return self.gratuite[4.0]  # fallback
        # Au-delà de 4 parts: +3 071 € par demi-part supplémentaire
        demi_parts_sup = (parts_arrondi - 4.0) * 2
        return self.gratuite[4.0] + demi_parts_sup * 1_535.50

    def plafond_participation(self, parts: float) -> float:
        """Retourne le plafond RFR pour CSS avec participation."""
        parts_arrondi = round(parts * 4) / 4
        if parts_arrondi in self.participation:
            return self.participation[parts_arrondi]
        if parts_arrondi <= 4.0:
            return self.participation[4.0]
        demi_parts_sup = (parts_arrondi - 4.0) * 2
        return self.participation[4.0] + demi_parts_sup * 2_097.50


# ──────────────────────────────────────────────
# AME — Aide Médicale de l'État (étrangers en situation irrégulière)
# ──────────────────────────────────────────────

@dataclass(frozen=True)
class BaremeAME:
    """Barème AME 2024. Basé sur le PASS, calculé par personne (pas par foyer)."""
    # Seuil: ressources mensuelles ≤ 63,22 % du PASS mensuel
    seuil_mensuel_par_personne: float = 0.6322 * PASS_MENSUEL_2024  # ≈ 538.61 €
    # Le seuil est par personne; on ajoute 50% du PASS par personne supplémentaire
    majoration_par_personne_sup: float = 0.5 * PASS_MENSUEL_2024

    def seuil_annuel(self, nb_personnes: int) -> float:
        """Seuil annuel de ressources pour l'AME selon le nombre de personnes au foyer."""
        if nb_personnes <= 1:
            return self.seuil_mensuel_par_personne * 12
        return (self.seuil_mensuel_par_personne + (nb_personnes - 1) * self.majoration_par_personne_sup) * 12


# ──────────────────────────────────────────────
# ACS — Aide au paiement d'une Complémentaire Santé
# NOTE: Fusionnée dans la CSS depuis le 1er novembre 2019.
# Maintenue pour historique/rétro-compatibilité.
# ──────────────────────────────────────────────

# ──────────────────────────────────────────────
# PUMA — Protection Universelle Maladie
# ──────────────────────────────────────────────

@dataclass(frozen=True)
class BaremePUMA:
    """
    PUMA: Affiliation universelle. Pas de condition de ressources.
    Condition: résider en France de manière stable (≥ 3 mois).
    Le seuil de ressources pour exonération de la cotisation
    (travailleurs non-salariés) est 70% du PASS.
    """
    seuil_exoneration_cotisation: float = 0.70 * PASS_ANNUEL_2024  # ≈ 7 157,05 €


# ──────────────────────────────────────────────
# Aides complémentaires
# ──────────────────────────────────────────────

AIDES_COMPLEMENTAIRES = {
    "aide_medical_etat": {
        "nom": "Aide Médicale de l'État (AME)",
        "cible": "Étrangers en situation irrégulière résidant en France depuis > 3 mois",
        "duree": "1 an renouvelable",
        "demarche": "CPAM du lieu de résidence",
        "documents": [
            "Justificatif d'identité (passeport, titre de séjour périmé...)",
            "Justificatif de domicile (quittance de loyer, attestation hébergement...)",
            "3 derniers bulletins de salaire ou attestation ASSEDIC",
            "Photo d'identité",
            "RIB",
        ],
    },
    "css": {
        "nom": "Complémentaire Santé Solidaire (CSS)",
        "cible": "Résidents français avec RFR sous plafond",
        "duree": "1 an renouvelable",
        "demarche": "CPAM en ligne (ameli.fr) ou par courrier",
        "documents": [
            "Avis d'imposition (avis d'impôt sur le revenu) de l'année précédente",
            "Déclaration de ressources complémentaire (formulaire S3711)",
            "RIB",
        ],
    },
    "puma": {
        "nom": "Protection Universelle Maladie (PUMA)",
        "cible": "Toute personne résidant en France ≥ 3 mois de manière stable",
        "duree": "Permanente (tant que les conditions sont remplies)",
        "demarche": "CPAM — formulaire S1101",
        "documents": [
            "Pièce d'identité",
            "Justificatif de résidence en France (≥ 3 mois)",
            "Si activité non-salariée: justificatif de revenus",
        ],
    },
    "acs_historique": {
        "nom": "ACS (historique — fusionnée dans CSS depuis nov. 2019)",
        "cible": "N/A — remplacée par CSS avec participation",
        "duree": "N/A",
        "demarche": "N/A",
        "documents": [],
    },
}

# ──────────────────────────────────────────────
# CSS — montants de participation 2024
# ──────────────────────────────────────────────

def css_participation_annuelle(age: int, nb_beneficiaires: int = 1) -> dict:
    """
    Calcule le montant de participation CSS selon l'âge du bénéficiaire.
    
    Returns:
        dict avec montant_par_personne, plafond_familial, montant_total
    """
    bareme = BaremeCSS()
    tranche = "plus_de_60" if age >= 60 else "moins_de_60"
    
    # Montants officiels 2024 (décret du 27 nov. 2023)
    montants = {
        "moins_de_60": {
            "par_personne": 365,      # 1€/jour
            "plafond_familial": 550,   # plafond annuel pour le foyer
        },
        "plus_de_60": {
            "par_personne": 730,      # 2€/jour
            "plafond_familial": 1100,
        },
    }
    
    m = montants[tranche]
    total_brut = m["par_personne"] * nb_beneficiaires
    total = min(total_brut, m["plafond_familial"])
    
    return {
        "tranche_age": tranche,
        "montant_par_personne": m["par_personne"],
        "plafond_familial": m["plafond_familial"],
        "montant_total_annuel": total,
        "montant_mensuel": round(total / 12, 2),
    }


# ──────────────────────────────────────────────
# Facteur de modulation selon composition du foyer
# ──────────────────────────────────────────────

def parts_vers_nb_personnes(nombre_parts: float) -> int:
    """
    Estimation du nombre de personnes au foyer à partir du nombre de parts fiscales.
    Approximation: 1 part = 1 adulte, 0.5 part = 1 enfant (garde alternée: 0.25).
    """
    if nombre_parts < 1.5:
        return 1
    elif nombre_parts < 2.0:
        return 2
    elif nombre_parts < 2.5:
        return 2
    elif nombre_parts < 3.0:
        return 3
    elif nombre_parts < 3.5:
        return 3
    else:
        return int(nombre_parts)  # approximation grossière au-delà